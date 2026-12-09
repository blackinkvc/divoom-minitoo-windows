#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MiniToo 看板 · 检查更新 / 拉取更新

干三件事：
  1. 查 GitHub Release，比对版本号，回答「有没有新版」；
  2. 把新版 exe 下载到本地，校验大小 / sha256 / PE 头；
  3. Windows 下由一段纯 ASCII 的 bat 在当前进程退出后自我替换并重启。

为什么 bat 里一个中文都不写：bat 只有 cmd 能读，而 cmd 按系统代码页（中文
Windows 是 936）解析文件；只要 bat 里出现中文路径就会乱码，文件名对不上。
所以 bat 全程只用 %~dp0 取自身所在目录，文件名固定为 ASCII，靠运行期展开
绕开编码问题。代价是：新 exe 必须能和旧 exe 放在同一个目录里。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

APP_VERSION = "1.4.0"
GH_REPO = "blackinkvc/divoom-minitoo-windows"
FEED = "https://api.github.com/repos/%s/releases/latest" % GH_REPO
UA = "MiniTooDashboard/" + APP_VERSION
EXE_NAME = "MiniTooDashboard.exe"
NEW_NAME = "MiniTooDashboard.new.exe"
UPD_BAT = "minitoo-update.bat"
CHUNK = 1 << 20


# ---------------------------------------------------------------- 版本号

def ver_key(s):
    """"v1.4.0" / "1.4" / "1.4.0-rc1" -> (1, 4, 0)；解析不出来给空元组。"""
    s = str(s or "").strip()
    if s[:1] in ("v", "V"):
        s = s[1:]
    m = re.match(r"(\d+(?:\.\d+)*)", s)
    if not m:
        return ()
    try:
        return tuple(int(x) for x in m.group(1).split("."))
    except ValueError:
        return ()


def is_newer(latest, current):
    a, b = ver_key(latest), ver_key(current)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return a > b


def fmt_size(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.0f %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "-"


# ---------------------------------------------------------------- HTTP

class _NoAuthRedirect(urllib.request.HTTPRedirectHandler):
    """GitHub 的 asset 会 302 到 objects.githubusercontent.com 的预签名地址。
    那里再带 Authorization 会被对象存储判「多种鉴权并存」直接 403，
    所以跟随时把头摘掉。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            try:
                new.remove_header("Authorization")
            except Exception:
                for k in list(new.headers):
                    if k.lower() == "authorization":
                        new.headers.pop(k, None)
        return new


_OPENER = urllib.request.build_opener(_NoAuthRedirect)


def _headers(token="", accept="application/vnd.github+json"):
    h = {"Accept": accept, "User-Agent": UA, "Cache-Control": "no-cache"}
    if token:
        h["Authorization"] = "Bearer " + token
    return h


def _explain(e):
    """把 urllib 的异常翻成用户能看懂的一句话。"""
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 404:
            return ("更新源返回 404：仓库还是私有的。在「更新」卡片里填一个只读 "
                    "token，或者把仓库改成公开。")
        if e.code in (401, 403):
            extra = ""
            try:
                msg = json.loads(e.read().decode("utf-8", "replace")).get("message")
                if msg:
                    extra = "（%s）" % msg
            except Exception:
                pass
            if e.code == 403 and not extra:
                extra = "（可能是 token 过期或触发了 API 限流）"
            return "没有访问权限 %d%s。token 无效、已过期或没有 repo 读权限。" % (e.code, extra)
        if 500 <= e.code < 600:
            return "GitHub 服务端错误 %d，稍后再试。" % e.code
        return "更新源返回 HTTP %d。" % e.code
    if isinstance(e, urllib.error.URLError):
        r = getattr(e, "reason", e)
        return "连不上 GitHub：%s。检查网络或代理设置。" % r
    if isinstance(e, TimeoutError) or "timed out" in str(e).lower():
        return "连接 GitHub 超时，检查网络或代理。"
    return "%s: %s" % (type(e).__name__, e)


# ---------------------------------------------------------------- 检查

def check(token="", feed=FEED, timeout=10):
    """返回 {ok, current, latest, has_new, ...} 或 {ok:False, error}"""
    try:
        req = urllib.request.Request(feed, headers=_headers(token))
        with _OPENER.open(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False, "error": _explain(e), "code": getattr(e, "code", 0),
                "current": APP_VERSION}

    if not isinstance(data, dict):
        return {"ok": False, "error": "更新源返回了预期之外的内容。",
                "current": APP_VERSION}

    latest = str(data.get("tag_name") or data.get("name") or "").strip()
    assets = data.get("assets") or []
    pick = None
    for a in assets:
        if isinstance(a, dict) and str(a.get("name")) == EXE_NAME:
            pick = a
            break
    if pick is None:
        for a in assets:
            if isinstance(a, dict) and str(a.get("name", "")).lower().endswith(".exe"):
                pick = a
                break

    info = {
        "ok": True,
        "current": APP_VERSION,
        "latest": latest.lstrip("vV") or latest,
        "tag": latest,
        "has_new": is_newer(latest, APP_VERSION),
        "prerelease": bool(data.get("prerelease")),
        "published": str(data.get("published_at") or "")[:16].replace("T", " "),
        "page": str(data.get("html_url") or ""),
        "notes": str(data.get("body") or "")[:1200],
        "repo": GH_REPO,
    }
    if pick:
        digest = str(pick.get("digest") or "")
        info.update({
            "asset": str(pick.get("name") or ""),
            "asset_id": pick.get("id"),
            "size": int(pick.get("size") or 0),
            "size_h": fmt_size(pick.get("size") or 0),
            "digest": digest if digest.startswith("sha256:") else "",
            "api_url": str(pick.get("url") or ""),
            "browser_url": str(pick.get("browser_download_url") or ""),
        })
    else:
        info["error_no_asset"] = "这个版本里没有找到 exe 资产。"
    info["can_apply"] = bool(pick) and can_self_replace()
    if pick and not can_self_replace():
        info["apply_why"] = ("当前不是 Windows 打包版，只能下载，不能自动替换。"
                             if os.name != "nt" else
                             "当前是用 Python 直接跑的源码，自动替换只对 exe 生效。")
    return info


# ---------------------------------------------------------------- 下载

def download(info, dest, token="", progress=None, cancel=None, timeout=30):
    """把 asset 下到 dest（就地覆盖），边下边算 sha256。
    progress(done, total) 会被反复调用；cancel() 返回 True 则中止。"""
    url = info.get("api_url") or info.get("browser_url")
    if not url:
        raise RuntimeError("这个版本没有可下载的 exe。")
    total = int(info.get("size") or 0)
    want = info.get("digest") or ""
    want = want[7:] if want.startswith("sha256:") else ""

    part = dest + ".part"
    h = hashlib.sha256()
    done = 0
    req = urllib.request.Request(
        url, headers=_headers(token, accept="application/octet-stream"))
    t0 = time.time()
    try:
        with _OPENER.open(req, timeout=timeout) as r, open(part, "wb") as f:
            while True:
                if cancel and cancel():
                    f.close()
                    _unlink(part)
                    raise RuntimeError("已取消")
                buf = r.read(CHUNK)
                if not buf:
                    break
                f.write(buf)
                h.update(buf)
                done += len(buf)
                if progress:
                    try:
                        progress(done, total)
                    except Exception:
                        pass
                if total and done > total + (1 << 20):
                    raise RuntimeError("下载内容比登记的大小多，已中止。")
        got = h.hexdigest()
        if total and done != total:
            _unlink(part)
            raise RuntimeError("下载不完整：%s / %s" % (fmt_size(done), fmt_size(total)))
        if want and got != want:
            _unlink(part)
            raise RuntimeError("文件校验不通过（sha256 不符），已丢弃，重试一次。")
        with open(part, "rb") as f:
            if f.read(2) != b"MZ":
                _unlink(part)
                raise RuntimeError("下载到的不是 Windows 程序（没有 MZ 头），已丢弃。")
        os.replace(part, dest)
        return {"path": dest, "size": done, "sha256": got,
                "secs": round(time.time() - t0, 1), "verified": bool(want)}
    except Exception:
        _unlink(part)
        raise


def _unlink(p):
    try:
        if os.path.exists(p):
            os.remove(p)
    except OSError:
        pass


# ---------------------------------------------------------------- 自我替换

def can_self_replace():
    return os.name == "nt" and bool(getattr(sys, "frozen", False))


def exe_dir():
    """新 exe / bat 要落到的目录：打包时是 exe 所在目录，源码跑时是脚本目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def dir_writable(d):
    try:
        p = os.path.join(d, ".mt-w-test")
        with open(p, "wb") as f:
            f.write(b"1")
        os.remove(p)
        return True
    except OSError:
        return False


BAT = """@echo off
setlocal
cd /d "%~dp0"
set "WAITPID=%PID%"
set "NEW=%NEW%"
set "OLD=%OLD%"
:wait
"%SystemRoot%\\System32\\tasklist.exe" /FI "PID eq %WAITPID%" /NH 2>nul | "%SystemRoot%\\System32\\find.exe" "%WAITPID%" >nul
if not errorlevel 1 (
  "%SystemRoot%\\System32\\ping.exe" -n 2 127.0.0.1 >nul 2>&1
  goto wait
)
move /y "%NEW%" "%OLD%" >nul 2>&1
if errorlevel 1 (
  echo failed to replace %OLD% > "update-failed.txt"
  start "" "%OLD%"
  exit /b 1
)
start "" "%OLD%"
(goto) 2>nul & del "%~f0"
"""


def build_bat(pid, new_name=NEW_NAME, old_name=EXE_NAME):
    return (BAT.replace("%PID%", str(int(pid)))
               .replace("%NEW%", new_name)
               .replace("%OLD%", old_name)
               .encode("ascii"))


def prepare_apply(new_path=None):
    """检查能不能替换，返回 (ok, err, bat_path)。不启动任何东西。"""
    if not can_self_replace():
        return False, "只有 Windows 的 exe 版本能自动替换。", ""
    d = exe_dir()
    if not dir_writable(d):
        return False, ("程序所在目录不可写（%s）。把它移到有写权限的地方，"
                       "比如桌面或 %%LOCALAPPDATA%%，再更新。" % d), ""
    new = new_path or os.path.join(d, NEW_NAME)
    if not os.path.exists(new):
        return False, "还没下载好新版文件。", ""
    if os.path.getsize(new) < 1 << 20:
        return False, "下载的文件太小，可能不完整，已跳过替换。", ""
    bat = os.path.join(d, UPD_BAT)
    try:
        with open(bat, "wb") as f:
            f.write(build_bat(os.getpid(), os.path.basename(new), EXE_NAME))
    except OSError as e:
        return False, "写更新脚本失败：%s" % e, ""
    return True, "", bat


def launch_bat(bat_path):
    """脱离父进程启动 bat：父进程马上要 os._exit，不能让它被一起带走。"""
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(["cmd", "/c", bat_path], cwd=os.path.dirname(bat_path),
                     creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    return True


if __name__ == "__main__":      # 手工排查用
    t = sys.argv[1] if len(sys.argv) > 1 else ""
    r = check(t)
    print(json.dumps(r, ensure_ascii=False, indent=2))
