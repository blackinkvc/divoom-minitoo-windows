#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MiniToo 副屏看板 · 浏览器设置版

起一个本地服务, 浏览器里配置看板并实时推送到 160x128 副屏。

  python minitoo_web.py              # 起服务并自动打开浏览器
  python minitoo_web.py --no-open    # 只起服务
  python minitoo_web.py --port 9000

功能:
  · 看板卡片: 标准 / 大字时钟 / 极简 / 指标墙 / 价格牌 / Token 单价
  · 屏幕直投: 把电脑屏幕(可框选区域)实时投到副屏
  · 独立时钟页: /clock 全屏大时钟, 双击 clock.html 也能直接用
  · 亮度: 下发后读设备回执, 并可用「画面增益」补偿面板本身的上限

传输走已验证通道: RFCOMM channel 1 (0x8B + JPEG 容器)。
"""
import argparse
import base64
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import request as urlreq
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

import minitoo_push as mp
import minitoo_update as mu

APP_VERSION = mu.APP_VERSION
W, H = 160, 128
# 打包成 exe 后 __file__ 指向临时解压目录, 数据必须落到 exe 旁边或 LOCALAPPDATA
if getattr(sys, "frozen", False):
    HERE = os.path.dirname(os.path.abspath(sys.executable))
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
RES = getattr(sys, "_MEIPASS", HERE)      # 打包进 exe 的静态资源目录
if not os.path.isdir(RES):
    RES = HERE

DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or HERE, "MiniTooDashboard")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError:
    DATA_DIR = HERE

# pythonw(无控制台)运行时 stdout 为 None, 重定向到日志文件, 否则 print 会直接崩
if sys.stdout is None or sys.stderr is None:
    _logf = open(os.path.join(DATA_DIR, "dashboard.log"), "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = _logf
    if sys.stderr is None:
        sys.stderr = _logf
BG_PATH = os.path.join(DATA_DIR, "bg_upload.png")
CFG_FILE = os.path.join(DATA_DIR, "config.json")
TOKEN_FILE = os.path.join(DATA_DIR, "token_prices.json")
MAX_JPEG = 15500

FONT_SETS = {
    "bold": [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc",
             r"C:\Windows\Fonts\Deng.ttf",
             "/System/Library/Fonts/Hiragino Sans GB.ttc",
             "/System/Library/Fonts/STHeiti Medium.ttc",
             r"C:\Windows\Fonts\segoeui.ttf"],
    "sans": [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\segoeui.ttf",
             r"C:\Windows\Fonts\simhei.ttf",
             "/System/Library/Fonts/Hiragino Sans GB.ttc",
             "/System/Library/Fonts/STHeiti Light.ttc"],
    "mono": [r"C:\Windows\Fonts\consolab.ttf", r"C:\Windows\Fonts\consola.ttf",
             "/System/Library/Fonts/SFNSMono.ttf",
             "/System/Library/Fonts/Supplemental/Andale Mono.ttf"],
}
_fonts = {}


def font(size, kind="sans"):
    key = (kind, size)
    if key not in _fonts:
        f = None
        for p in FONT_SETS.get(kind, FONT_SETS["sans"]):
            if os.path.exists(p):
                try:
                    f = ImageFont.truetype(p, size)
                    break
                except OSError:
                    continue
        _fonts[key] = f or ImageFont.load_default()
    return _fonts[key]


THEMES = {
    "dark": dict(bg=(12, 13, 17), fg=(245, 247, 250), sub=(140, 145, 158), line=(38, 41, 50),
                 bar=(36, 39, 48), c_cpu=(0, 205, 125), c_mem=(0, 165, 255),
                 c_disk=(255, 172, 40), c_bat=(126, 220, 96), c_low=(255, 92, 92), light=False),
    "ocean": dict(bg=(5, 18, 30), fg=(226, 245, 255), sub=(96, 158, 196), line=(20, 48, 68),
                  bar=(16, 40, 56), c_cpu=(0, 214, 170), c_mem=(70, 180, 255),
                  c_disk=(255, 190, 70), c_bat=(120, 230, 160), c_low=(255, 110, 110), light=False),
    "amber": dict(bg=(26, 16, 6), fg=(255, 233, 198), sub=(186, 146, 96), line=(58, 38, 18),
                  bar=(52, 34, 16), c_cpu=(120, 220, 100), c_mem=(90, 180, 255),
                  c_disk=(255, 176, 40), c_bat=(160, 230, 110), c_low=(255, 110, 90), light=False),
    "mono": dict(bg=(0, 0, 0), fg=(255, 255, 255), sub=(122, 122, 126), line=(44, 44, 44),
                 bar=(34, 34, 34), c_cpu=(235, 235, 235), c_mem=(200, 200, 200),
                 c_disk=(170, 170, 170), c_bat=(220, 220, 220), c_low=(255, 255, 255), light=False),
    "light": dict(bg=(242, 243, 246), fg=(18, 20, 26), sub=(118, 122, 134), line=(204, 206, 214),
                  bar=(214, 216, 222), c_cpu=(0, 150, 92), c_mem=(0, 110, 200),
                  c_disk=(196, 124, 0), c_bat=(58, 152, 58), c_low=(204, 56, 56), light=True),
}

LABELS = {"cpu": "CPU", "mem": "MEM", "disk": "DSK", "bat": "BAT"}
ORDER = ["cpu", "mem", "disk", "bat"]
LAYOUTS = ["standard", "clock", "minimal", "wall", "price", "token"]
LAY_SHORT = {"standard": "标准", "clock": "大字时钟", "minimal": "极简",
             "wall": "指标墙", "price": "价格牌", "token": "Token 单价"}

# 涨红跌绿（国内习惯）, 不用欧美那套
UP = (255, 92, 92)
DOWN = (76, 200, 120)
FLAT = (150, 160, 175)

TOKEN_DATE = "2026-12-09"
# 内置一份算价库快照, 离线也有一份完整名单; 网页里可改可增删
DEFAULT_TOKENS = [
    {"name": "GPT-6 Luna", "inp": 0.10, "out": 0.50, "cur": "USD"},
    {"name": "Claude Sonnet 5", "inp": 2.00, "out": 10.00, "cur": "USD"},
    {"name": "Gemini 3.6 Flash", "inp": 0.75, "out": 3.75, "cur": "USD"},
    {"name": "Grok 4.7", "inp": 2.00, "out": 6.00, "cur": "USD"},
    {"name": "Mistral Large 4", "inp": 0.70, "out": 2.10, "cur": "USD"},
    {"name": "DeepSeek V4.1 Flash", "inp": 0.15, "out": 0.60, "cur": "USD"},
    {"name": "DeepSeek V4-Pro", "inp": 0.66, "out": 1.98, "cur": "USD"},
    {"name": "Qwen3.8-Max", "inp": 12.00, "out": 36.00, "cur": "CNY"},
    {"name": "豆包 Seed-2.0-mini", "inp": 0.40, "out": 4.00, "cur": "CNY"},
    {"name": "Kimi K3.1 Pro", "inp": 13.00, "out": 68.00, "cur": "CNY"},
    {"name": "GLM-5.3-Flash", "inp": 0.80, "out": 2.80, "cur": "CNY"},
    {"name": "GLM-5.3", "inp": 8.00, "out": 28.00, "cur": "CNY"},
    {"name": "混元 Hy4 Flash", "inp": 0.50, "out": 2.00, "cur": "CNY"},
    {"name": "ERNIE-5.5-Flash-Preview", "inp": 1.00, "out": 4.00, "cur": "CNY"},
    {"name": "MiniMax M3.1 Flash", "inp": 1.00, "out": 4.00, "cur": "CNY"},
]

DEFAULT_PRICES = [
    {"name": "BTC", "value": "62840", "change": 1.2},
    {"name": "ETH", "value": "3120", "change": -0.8},
    {"name": "USD/CNY", "value": "7.24", "change": 0.1},
]

DEFAULT_CFG = {
    "layout": "standard",          # standard | clock | minimal | wall | price | token
    "theme": "dark",
    "interval": 2.0,
    "brightness": 100,
    # json = App 用的绝对档位（0-100 每一档都算数），raw = 二进制 0x32。
    # 0x32 在部分固件上是「循环档位」：每发一次就 OFF→LOW→MED→HIGH 轮一格，
    # 所以默认必须是 json，绝不能拿 0x32 当绝对值反复重发。
    "bright_channel": "json",      # json | raw | auto(先 json 没回执再 raw)
    "bright_every": 1,             # 每 N 帧补发一次亮度, 0=只在连接时发
    "boost": 100,                  # 画面增益 %, 只提亮内容不改背光; 100 = 原样
    "quality": 70,
    "transport": "rfcomm",         # rfcomm | serial
    "serial_port": "COM4",
    "mac": os.environ.get("DIVOOM_MAC", "B1:21:81:FC:8A:C7"),
    "channel": 1,
    "show_sec": False,
    "show_date": True,
    "show_week": True,
    "metrics": ["cpu", "mem", "disk"],
    "custom_text": "",
    "bg": False,
    "mirror": False,               # 屏幕直投
    "mirror_area": "",             # 空=整个虚拟屏; 或 x,y,w,h (物理像素)
    "mirror_fps": 1.0,
    "mirror_quality": 55,
    "mirror_stretch": False,
    "mirror_sharp": True,
    "fx": 7.20,                    # USD -> CNY
    "prices": DEFAULT_PRICES,
    "keymap": {},                  # 摇杆/按键绑定: {"next":"8b:0100...","prev":"..."}
    "keys_on": True,               # 按键接管总开关
    "setup_done": False,           # 首次运行引导是否走完
    "cfg_rev": 0,                  # 配置结构版本, 用来做一次性迁移
    "update_token": "",            # 可选: 私有库检查更新用的只读 token
    "update_auto": True,           # 启动时静默查一次新版
    "update_last": 0,              # 上次检查时间戳
    "update_seen": "",             # 已提醒过的版本, 同一个版本只提示一次
}

CFG_KEYS = set(DEFAULT_CFG.keys())

# 摇杆/按键能绑的动作
KEY_ACTS = {
    "prev": "上一张卡片",
    "next": "下一张卡片",
    "toggle": "暂停/继续",
    "bright_up": "亮度 +25",
    "bright_down": "亮度 −25",
    "mirror": "屏幕直投开关",
    "push": "立刻推送一帧",
}


def _norm(k, v):
    """把浏览器 / 磁盘里来的值收敛到安全范围。"""
    try:
        if k == "interval":
            return max(0.4, min(60.0, float(v)))
        if k == "brightness":
            return max(0, min(100, int(v)))
        if k == "bright_every":
            return max(0, min(600, int(v)))
        if k == "boost":
            return max(100, min(180, int(v)))
        if k == "quality":
            return max(25, min(95, int(v)))
        if k == "mirror_fps":
            return max(0.5, min(3.0, float(v)))
        if k == "mirror_quality":
            return max(30, min(85, int(v)))
        if k == "fx":
            return max(1.0, min(20.0, float(v)))
        if k == "metrics":
            v = [m for m in v if m in ORDER] if isinstance(v, list) else []
            return [m for m in ORDER if m in v]
        if k == "custom_text":
            return str(v)[:20]
        if k == "mirror_area":
            return str(v).strip().replace(" ", "")[:24]
        if k == "transport":
            return v if v in ("rfcomm", "serial") else "rfcomm"
        if k == "bright_channel":
            return v if v in ("auto", "raw", "json") else "auto"
        if k == "layout":
            return v if v in LAYOUTS else "standard"
        if k == "theme":
            return v if v in THEMES else "dark"
        if k == "prices":
            out = []
            for it in (v if isinstance(v, list) else [])[:12]:
                if not isinstance(it, dict):
                    continue
                try:
                    chg = float(it.get("change") or 0)
                except (TypeError, ValueError):
                    chg = 0.0
                out.append({"name": str(it.get("name", "")).strip()[:12],
                            "value": str(it.get("value", "")).strip()[:12],
                            "change": max(-100.0, min(100.0, chg))})
            return out
        if k == "keymap":
            out = {}
            if isinstance(v, dict):
                for act, sig in v.items():
                    if act in KEY_ACTS and isinstance(sig, str) and 3 <= len(sig) <= 96:
                        out[act] = sig.lower()
            return out
        if k in ("mirror", "mirror_stretch", "mirror_sharp",
                 "show_sec", "show_date", "show_week", "bg", "keys_on", "setup_done",
                 "update_auto"):
            return bool(v)
        if k == "update_token":
            return str(v or "").strip()[:200]
        if k == "update_last":
            return max(0.0, float(v or 0))
        if k == "update_seen":
            return str(v or "").strip()[:32]
    except (TypeError, ValueError):
        return DEFAULT_CFG[k]
    return v


# ---------------- Token 价格数据 ----------------
TOKEN = {"date": TOKEN_DATE, "rows": [dict(r) for r in DEFAULT_TOKENS]}


def load_tokens():
    global TOKEN
    try:
        if os.path.exists(TOKEN_FILE):
            with open(TOKEN_FILE, encoding="utf-8") as f:
                j = json.load(f)
            rows = []
            for r in j.get("rows") or []:
                name = str(r.get("name", "")).strip()
                if not name:
                    continue
                try:
                    inp = float(r.get("inp"))
                except (TypeError, ValueError):
                    continue
                try:
                    out = float(r["out"]) if r.get("out") not in (None, "") else None
                except (TypeError, ValueError):
                    out = None
                cur = "CNY" if str(r.get("cur", "USD")).upper() == "CNY" else "USD"
                rows.append({"name": name[:24], "inp": inp, "out": out, "cur": cur})
            if rows:
                TOKEN = {"date": str(j.get("date") or TOKEN_DATE), "rows": rows}
                return TOKEN
    except Exception:
        pass
    TOKEN = {"date": TOKEN_DATE, "rows": [dict(r) for r in DEFAULT_TOKENS]}
    return TOKEN


def save_tokens(rows, date=None):
    global TOKEN
    data = {"date": date or datetime.now().strftime("%Y-%m-%d"), "rows": rows}
    try:
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    TOKEN = data
    return TOKEN


def conv_money(val, src, show, fx):
    if val is None:
        return None
    v = float(val)
    if src != show and fx:
        if src == "USD" and show == "CNY":
            v *= fx
        elif src == "CNY" and show == "USD":
            v /= fx
    return v


def money(v, cur):
    if v is None:
        return "-"
    sym = "¥" if cur == "CNY" else "$"
    return f"{sym}{v:.2f}"


# ---------------- 配置持久化 ----------------
def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        if os.path.exists(CFG_FILE):
            with open(CFG_FILE, encoding="utf-8") as f:
                disk = json.load(f)
            for k, v in (disk or {}).items():
                if k in CFG_KEYS:
                    cfg[k] = _norm(k, v)
    except Exception:
        pass
    # 老配置里 bright_channel=auto + 每 20 帧补发 0x32，正是「亮度自己乱跳」的来源。
    # 一次性迁到 json 绝对档位 + 每帧补发；用户之后自己改过就不再动。
    if int(cfg.get("cfg_rev") or 0) < 1:
        if cfg.get("bright_channel") in ("auto", "raw"):
            cfg["bright_channel"] = "json"
        if int(cfg.get("bright_every") or 0) not in (0, 1):
            cfg["bright_every"] = 1
        cfg["cfg_rev"] = 1
    return cfg


def save_cfg(cfg):
    try:
        with open(CFG_FILE, "w", encoding="utf-8") as f:
            json.dump({k: cfg[k] for k in CFG_KEYS if k in cfg}, f,
                      ensure_ascii=False, indent=2)
    except OSError:
        pass


# ---------------- 采样 ----------------
_last_cpu = [0.0]


def collect():
    d = {"cpu": 0.0, "mem": 0.0, "disk": 0.0, "bat": None, "bat_chg": False}
    try:
        import psutil
    except ImportError:
        return d
    try:
        gap = time.monotonic() - _last_cpu[0]
        if gap < 0.25:
            time.sleep(0.25 - gap)
        d["cpu"] = psutil.cpu_percent(interval=None)
        _last_cpu[0] = time.monotonic()
        d["mem"] = psutil.virtual_memory().percent
        d["disk"] = psutil.disk_usage(os.path.abspath(os.sep)).percent
        b = psutil.sensors_battery()
        if b:
            d["bat"] = b.percent
            d["bat_chg"] = bool(b.power_plugged)
    except Exception:
        pass
    return d


def metrics_of(cfg, snap):
    th = THEMES.get(cfg["theme"], THEMES["dark"])
    on = set(cfg.get("metrics") or [])
    out = []
    for k in ORDER:
        if k not in on:
            continue
        v = snap.get(k)
        if v is None:
            continue
        pct = float(v)
        col = th["c_low"] if (k == "bat" and pct < 20) else th["c_" + k]
        out.append((LABELS[k], pct, col))
    return out


def _bar(g, x, y, w, h, frac, color, bg):
    g.rectangle([x, y, x + w - 1, y + h - 1], fill=bg)
    frac = max(0.0, min(1.0, frac))
    if frac > 0:
        g.rectangle([x, y, x + max(1, int(w * frac)) - 1, y + h - 1], fill=color)


def _boost(img, pct):
    """画面增益: 只改内容亮度/对比, 不动硬件背光。"""
    try:
        pct = int(pct or 100)
    except (TypeError, ValueError):
        pct = 100
    if pct <= 100:
        return img
    img = ImageEnhance.Brightness(img).enhance(pct / 100.0)
    if pct > 115:
        img = ImageEnhance.Contrast(img).enhance(1 + (pct - 100) / 600.0)
    return img


def _bg_layer(cfg):
    if cfg.get("bg") and os.path.exists(BG_PATH):
        try:
            base = Image.open(BG_PATH).convert("RGB")
            base = ImageOps.fit(base, (W, H), Image.Resampling.LANCZOS)
            dark = Image.new("RGB", (W, H), (0, 0, 0))
            return Image.blend(base, dark, 0.45)
        except Exception:
            pass
    return None


def _time_str(cfg, now):
    s = "%H:%M:%S" if cfg["show_sec"] else "%H:%M"
    return now.strftime(s)


def _date_str(cfg, now):
    ds = now.strftime("%m/%d")
    if cfg["show_week"]:
        ds += " 周" + "一二三四五六日"[now.weekday()]
    return ds


# ---------------- 屏幕直投 ----------------
def parse_area(s):
    """'x,y,w,h' -> (x, y, w, h); 空/非法 -> None"""
    if not s:
        return None
    try:
        parts = [int(float(v)) for v in str(s).replace(" ", "").split(",")]
        if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
            return tuple(parts)
    except (TypeError, ValueError):
        pass
    return None


def grab_screen(area=None):
    """抓一帧屏幕。area = (x, y, w, h), None = 整个虚拟屏。"""
    if sys.platform.startswith("win"):
        from PIL import ImageGrab
        try:
            if area:
                box = (area[0], area[1], area[0] + area[2], area[1] + area[3])
                return ImageGrab.grab(bbox=box, all_screens=True).convert("RGB")
            return ImageGrab.grab(all_screens=True).convert("RGB")
        except Exception:
            if area:
                box = (area[0], area[1], area[0] + area[2], area[1] + area[3])
                return ImageGrab.grab(bbox=box).convert("RGB")
            return ImageGrab.grab().convert("RGB")
    # macOS / Linux 回退（macOS 需要「屏幕录制」权限）
    tmp = os.path.join(DATA_DIR, "shot.png")
    cmd = ["screencapture", "-x"]
    if area:
        cmd += ["-R%d,%d,%d,%d" % area]
    cmd.append(tmp)
    subprocess.run(cmd, check=True, capture_output=True, timeout=10)
    return Image.open(tmp).convert("RGB")


def render_mirror(cfg):
    area = parse_area(cfg.get("mirror_area"))
    img = grab_screen(area)
    if cfg.get("mirror_stretch"):
        out = img.resize((W, H), Image.Resampling.LANCZOS)
    else:
        out = ImageOps.fit(img, (W, H), Image.Resampling.LANCZOS,
                           centering=(0.5, 0.5))
    if cfg.get("mirror_sharp"):
        out = out.filter(ImageFilter.UnsharpMask(radius=1.1, percent=150, threshold=2))
    return _boost(out, cfg.get("boost", 100))


# ---------------- 渲染 ----------------
RUNTIME = {"token_i": 0, "price_i": 0}


def render(cfg, snap, now=None):
    th = THEMES.get(cfg["theme"], THEMES["dark"])
    now = now or datetime.now()

    if cfg.get("mirror"):
        return render_mirror(cfg)

    lay = cfg.get("layout", "standard")
    if lay == "token":
        img = draw_token(cfg, th, now)
        return _boost(img, cfg.get("boost", 100))
    if lay == "price":
        img = draw_price(cfg, th, now)
        return _boost(img, cfg.get("boost", 100))

    im = _bg_layer(cfg) or Image.new("RGB", (W, H), th["bg"])
    g = ImageDraw.Draw(im)
    ms = metrics_of(cfg, snap)

    if lay == "clock":
        t = _time_str(cfg, now)
        g.text((80, 46), t, font=font(24 if cfg["show_sec"] else 40, "mono"),
               fill=th["fg"], anchor="mm")
        if cfg["show_date"]:
            g.text((80, 84), _date_str(cfg, now), font=font(11, "sans"),
                   fill=th["sub"], anchor="mm")
        _footer(g, cfg, th, snap, 108)

    elif lay == "minimal":
        t = _time_str(cfg, now)
        g.text((80, 56), t, font=font(24 if cfg["show_sec"] else 42, "mono"),
               fill=th["fg"], anchor="mm")
        if cfg["show_date"]:
            g.text((80, 90), _date_str(cfg, now), font=font(11, "sans"),
                   fill=th["sub"], anchor="mm")
        if (cfg.get("custom_text") or "").strip():
            _footer(g, cfg, th, snap, 108)

    elif lay == "wall":
        g.text((7, 3), _time_str(cfg, now), font=font(11, "mono"), fill=th["fg"])
        if cfg["show_date"]:
            g.text((153, 4), _date_str(cfg, now), font=font(9, "sans"),
                   fill=th["sub"], anchor="ra")
        g.line([(0, 18), (W, 18)], fill=th["line"])
        cells = list(ms[:4])
        while len(cells) < 4:
            cells.append(("TIME", None, th["fg"]))
        for i, (label, pct, col) in enumerate(cells):
            cx, cy = (0, 20) if i == 0 else (80, 20) if i == 1 else (0, 74) if i == 2 else (80, 74)
            g.text((cx + 7, cy + 4), label, font=font(9, "sans"), fill=th["sub"])
            if pct is None:
                g.text((cx + 7, cy + 15), now.strftime("%H:%M"), font=font(18, "mono"),
                       fill=th["fg"])
                continue
            g.text((cx + 7, cy + 14), f"{int(pct)}", font=font(26, "mono"), fill=col)
            nw = g.textlength(f"{int(pct)}", font=font(26, "mono"))
            g.text((cx + 10 + nw, cy + 26), "%", font=font(9, "sans"), fill=th["sub"])
            _bar(g, cx + 7, cy + 45, 66, 5, pct / 100, col, th["bar"])

    else:  # standard
        if not ms:
            t = _time_str(cfg, now)
            g.text((80, 56), t, font=font(24 if cfg["show_sec"] else 40, "mono"),
                   fill=th["fg"], anchor="mm")
            if cfg["show_date"]:
                g.text((80, 90), _date_str(cfg, now), font=font(11, "sans"),
                       fill=th["sub"], anchor="mm")
            _footer(g, cfg, th, snap, 108)
        else:
            sec = cfg["show_sec"]
            g.text((6, 2), _time_str(cfg, now), font=font(20 if sec else 27, "mono"),
                   fill=th["fg"])
            if cfg["show_date"]:
                g.text((153, 6), now.strftime("%m/%d"), font=font(9 if sec else 11, "sans"),
                       fill=th["sub"], anchor="ra")
            if cfg["show_week"]:
                g.text((153, 20), "周" + "一二三四五六日"[now.weekday()],
                       font=font(9 if sec else 11, "sans"), fill=th["sub"], anchor="ra")
            g.line([(0, 42), (W, 42)], fill=th["line"])
            y = 48
            for label, pct, col in ms[:3]:
                g.text((5, y + 1), label, font=font(9, "bold"), fill=th["sub"])
                g.text((33, y + 1), f"{int(pct):3d}%", font=font(9, "mono"), fill=th["fg"])
                _bar(g, 68, y + 3, 86, 8, pct / 100, col, th["bar"])
                y += 17
            g.line([(0, 104), (W, 104)], fill=th["line"])
            _footer(g, cfg, th, snap, 108)
    return _boost(im, cfg.get("boost", 100))


def _card_head(g, cfg, th, now, title):
    ds = now.strftime("%m/%d")
    g.text((6, 3), ds, font=font(9, "mono"), fill=th["sub"])
    if cfg.get("show_week"):
        # 星期是用汉字写的, 必须走中文字体, 等宽字体里没有这些字形
        g.text((6 + g.textlength(ds, font=font(9, "mono")) + 3, 4),
               "周" + "一二三四五六日"[now.weekday()], font=font(9, "sans"), fill=th["sub"])
    g.text((W - 6, 3), title, font=font(9, "bold"), fill=th["sub"], anchor="ra")
    g.line([(4, 17), (W - 4, 17)], fill=th["line"])


def draw_price(cfg, th, now):
    im = Image.new("RGB", (W, H), th["bg"])
    g = ImageDraw.Draw(im)
    _card_head(g, cfg, th, now, "PRICE")
    prices = cfg.get("prices") or []
    if not prices:
        g.text((80, 70), "NO DATA", font=font(14, "bold"), fill=th["sub"], anchor="mm")
        return im

    idx = RUNTIME["price_i"] % len(prices)
    it = prices[idx]
    name = str(it.get("name", "?"))[:12]
    value = str(it.get("value", "?"))[:12]
    try:
        chg = float(it.get("change") or 0)
    except (TypeError, ValueError):
        chg = 0.0
    color = UP if chg > 0 else (DOWN if chg < 0 else FLAT)

    g.text((7, 24), name, font=font(13, "bold"), fill=th["sub"])
    g.text((W - 7, 20), value, font=font(26, "mono"), fill=th["fg"], anchor="ra")
    g.text((7, 56), ("+" if chg >= 0 else "") + f"{chg:.2f}%",
           font=font(19, "mono"), fill=color)
    if chg > 0:
        g.polygon([(W - 40, 70), (W - 16, 70), (W - 28, 56)], fill=color)
    elif chg < 0:
        g.polygon([(W - 40, 56), (W - 16, 56), (W - 28, 70)], fill=color)

    g.line([(6, 92), (W - 6, 92)], fill=th["line"])
    dot = 8
    for i in range(min(len(prices), 10)):
        c = th["fg"] if i == idx else th["bar"]
        g.ellipse([dot, 100, dot + 7, 107], fill=c)
        dot += 13
    g.text((W - 7, 99), f"{idx + 1}/{len(prices)}", font=font(9, "mono"),
           fill=th["sub"], anchor="ra")
    return im


def draw_token(cfg, th, now):
    im = Image.new("RGB", (W, H), th["bg"])
    g = ImageDraw.Draw(im)
    _card_head(g, cfg, th, now, "TOKEN /1M")

    rows = TOKEN["rows"]
    total = len(rows)
    if not total:
        g.text((80, 70), "NO PRICE DATA", font=font(13, "bold"), fill=th["sub"], anchor="mm")
        return im

    idx = RUNTIME["token_i"] % total
    rnd = RUNTIME["token_i"] // total
    cur = ("CNY", "USD")[rnd % 2]          # 一轮人民币、一轮美元
    it = rows[idx]
    fx = float(cfg.get("fx") or 7.2)
    inp = conv_money(it["inp"], it["cur"], cur, fx)
    out = conv_money(it.get("out"), it["cur"], cur, fx)

    name = it["name"]
    fs = 14
    while fs > 9 and g.textlength(name, font=font(fs, "bold")) > W - 14:
        fs -= 1
    g.text((7, 23), name, font=font(fs, "bold"), fill=th["fg"])
    g.line([(7, 41), (W - 7, 41)], fill=th["line"])

    acc = (255, 190, 90) if cur == "CNY" else th["c_cpu"]
    g.text((7, 48), "IN ", font=font(11, "bold"), fill=th["sub"])
    g.text((W - 7, 45), money(inp, cur), font=font(17, "mono"), fill=acc, anchor="ra")
    g.text((7, 74), "OUT", font=font(11, "bold"), fill=th["sub"])
    g.text((W - 7, 71), money(out, cur), font=font(17, "mono"),
           fill=(255, 160, 70), anchor="ra")

    g.line([(6, 101), (W - 6, 101)], fill=th["line"])
    dot = 7
    for i in range(min(total, 10)):
        c = acc if i == idx else th["bar"]
        g.ellipse([dot, 106, dot + 5, 111], fill=c)
        dot += 9
    g.text((W - 7, 104), f"{idx + 1}/{total}", font=font(9, "mono"),
           fill=th["sub"], anchor="ra")
    # 快照日期放到网页上看, 屏上不挤——8px 字在 128 高里容不下 descender
    return im


def _footer(g, cfg, th, snap, y):
    txt = (cfg.get("custom_text") or "").strip()
    if not txt:
        g.ellipse([5, y + 3, 12, y + 10], fill=th["c_cpu"])
        g.text((16, y), "LIVE", font=font(9, "bold"), fill=th["c_cpu"])
    else:
        g.text((5, y), txt[:16], font=font(9, "sans"), fill=th["fg"])
    if snap.get("bat") is not None and snap.get("bat_chg"):
        g.text((153, y), "CHG", font=font(9, "bold"), fill=th.get("c_disk"), anchor="ra")


def encode(img, quality):
    for q in range(int(quality), 24, -8):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=q, subsampling=0, optimize=True)
        data = buf.getvalue()
        if len(data) <= MAX_JPEG:
            return data
    raise ValueError("图像压缩后仍超过 15500B, 请降低质量或换简单布局")


def png_of(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def bright_frame(ch, level):
    if ch == "json":
        body = json.dumps({"Command": "Channel/SetBrightness", "Brightness": level},
                          separators=(",", ":")).encode()
        return mp.packet(0x01, body)
    return mp.packet(0x32, bytes([max(0, min(100, level))]))


def friendly_error(why):
    """把底层异常翻成能看懂的一句话: 用户看的是『连不上』, 不是 AttributeError。"""
    s = str(why)
    low = s.lower()
    if "af_bluetooth" in low:
        return "这台电脑的 Python 没有蓝牙套接字（仅 Windows 版支持 RFCOMM）"
    if "10060" in s or "timed out" in low or "timeout" in low:
        return "连不上设备 · 确认 MiniToo 已开机、已配对，且没被手机占着"
    if "10049" in s or "getaddrinfo" in low:
        return "MAC 地址无效 · 回设置里核对一下"
    if "10048" in s or "address already in use" in low:
        return "设备通道被占用 · 关掉手机 App 或蓝牙串口助手再重连"
    if "connection reset" in low or "断开" in s:
        return "设备断开了 · 会自动重连"
    return s if len(s) <= 80 else s[:78] + "…"


def page_of(name, title=""):
    """从 exe 内嵌资源或源码目录读静态页。"""
    for p in (os.path.join(RES, name), os.path.join(HERE, name)):
        try:
            with open(p, encoding="utf-8") as f:
                return f.read()
        except OSError:
            continue
    return ("<!doctype html><meta charset='utf-8'><body style='background:#0b0d12;"
            "color:#e6e8ee;font:14px system-ui;display:flex;height:100vh;"
            "align-items:center;justify-content:center'>" +
            (title or name) + " 缺失，请从压缩包里重新解压</body>")


def page_html():
    """首页：把 __VER__ 换成真实版本号，免得忘改一处。"""
    return PAGE.replace("__VER__", APP_VERSION)


def clock_html():
    return page_of("clock.html", "时钟页")


# ---------------- 看板服务 ----------------
class Dash:
    def __init__(self, cfg):
        self.cfg = dict(cfg)
        self.lock = threading.RLock()
        self.snap = collect()
        self.link = None
        self.paused = False
        self.frames = 0
        self.last = None
        self.error = None
        self.transport = "-"
        self.log = deque(maxlen=40)
        self.wake = threading.Event()
        self.stop = threading.Event()
        self._push_lock = threading.RLock()   # 连接流程会重入(connect -> send_brightness), 必须可重入
        self.last_img = None
        self.bright = {"ask": None, "ack": None, "ch": "-", "at": ""}
        self._last_bright = None
        self._bright_pending = None             # 等推送锁空出来的亮度请求
        self._last_bright_at = 0.0               # 上次下发亮度的时间, 用来限流补发
        self.events = deque(maxlen=24)          # 设备主动发来的帧(按键/摇杆/播报)
        self.events_n = 0
        self.learn = {"act": None, "until": 0.0, "sig": None, "err": ""}
        self._up_lock = threading.RLock()
        self._up_cancel = threading.Event()
        self.update = {"state": "idle", "pct": 0, "got": 0, "total": 0,
                       "info": {}, "error": "", "msg": "", "new_file": "", "sha": ""}
        load_tokens()

    # -- 日志 --
    def note(self, msg, kind="info"):
        self.log.appendleft({"t": datetime.now().strftime("%H:%M:%S"), "msg": msg, "kind": kind})

    # -- 配置 --
    def update_cfg(self, new):
        with self.lock:
            for k, v in new.items():
                if k in CFG_KEYS:
                    self.cfg[k] = _norm(k, v)
            cfg = dict(self.cfg)
            save_cfg(cfg)
        self.wake.set()
        if cfg["brightness"] != self._last_bright:
            self._last_bright = cfg["brightness"]
            self.want_brightness(cfg["brightness"])

    def want_brightness(self, level):
        """想立刻改亮度, 但不让 HTTP 线程卡在推送后面（一次推送要 1-2 秒）。

        能马上拿到推送锁就当场发；拿不到就记下来, 下一帧推送**开始前**先发亮度。
        这样拖滑杆不会觉得「按了没反应」。
        """
        self._bright_pending = level
        if self._push_lock.acquire(blocking=False):
            try:
                lv, self._bright_pending = self._bright_pending, None
            finally:
                self._push_lock.release()
            if lv is not None:
                self.send_brightness(lv, read_ack=False)

    # -- 连接 --
    def connect(self):
        cfg = self.cfg
        if self.link:
            try:
                self.link.close()
            except Exception:
                pass
            self.link = None
        if cfg["transport"] == "serial":
            self.link = mp.SerialLink(cfg["serial_port"])
            self.transport = f"串口 {cfg['serial_port']}"
        else:
            self.link = mp.RfcommLink(cfg["mac"], cfg["channel"])
            self.transport = f"RFCOMM ch{cfg['channel']}"
        self.link.on_frame = self.on_frame
        self.note(f"已连接 · {self.transport}", "ok")
        self.error = None
        self.send_brightness(cfg["brightness"])

    # -- 设备按键 / 摇杆 --
    @staticmethod
    def frame_sig(raw):
        """把设备帧压成一个可比对的签名，用来认「同一个键」。"""
        if len(raw) >= 8 and raw[3] == 0x04 and raw[5] == 0x55:
            return "%02x:%s" % (raw[4], bytes(raw[6:-3]).hex())
        if len(raw) >= 8:
            return "raw:%s" % bytes(raw[3:-3]).hex()
        return ""

    def on_frame(self, raw):
        """设备主动发来的每一帧都走这里：先记录，再看是不是按键。"""
        try:
            op = raw[3] if len(raw) > 3 else 0
            sig = self.frame_sig(raw)
            self.events_n += 1
            if op not in (0x8B, 0xBD, 0x32) or len(raw) > 9:
                self.events.appendleft({
                    "t": datetime.now().strftime("%H:%M:%S"),
                    "op": "%02x" % op,
                    "hex": raw.hex(" ")[:60],
                    "sig": sig,
                })
            # 推图/亮度的回包是程序自己触发的，不当按键
            if op in (0x8B, 0xBD, 0x32) or not sig:
                return
            lm = self.learn
            if lm["act"] and time.monotonic() < lm["until"]:
                act = lm["act"]
                with self.lock:
                    km = dict(self.cfg.get("keymap") or {})
                    km[act] = sig
                    self.cfg["keymap"] = km
                    save_cfg(dict(self.cfg))
                lm.update({"act": None, "sig": sig, "err": ""})
                self.note(f"已学习「{KEY_ACTS.get(act, act)}」→ {sig}", "ok")
                return
            if not self.cfg.get("keys_on", True):
                return
            km = self.cfg.get("keymap") or {}
            for act, bound in km.items():
                if bound and bound == sig:
                    self.note(f"设备按键 → {KEY_ACTS.get(act, act)}")
                    self.do_action(act)
                    break
        except Exception:
            pass      # 设备回调里绝不能抛: 抛了会把推送线程带崩

    def do_action(self, act):
        if act == "prev":
            self.step_layout(-1, "设备按键")
        elif act == "next":
            self.step_layout(1, "设备按键")
        elif act == "toggle":
            self.paused = not self.paused
            self.note("已暂停" if self.paused else "已继续")
            if not self.paused:
                self.wake.set()
        elif act in ("bright_up", "bright_down"):
            lv = self.cfg.get("brightness", 100) + (25 if act == "bright_up" else -25)
            lv = max(0, min(100, lv))
            self.cfg["brightness"] = lv
            self._last_bright = lv
            save_cfg(dict(self.cfg))
            self.send_brightness(lv)
        elif act == "mirror":
            self.update_cfg({"mirror": not self.cfg.get("mirror")})
        elif act == "push":
            self.wake.set()

    def step_layout(self, delta, src=""):
        """上一张 / 下一张卡片，切完立刻推一帧，保证跟手。"""
        with self.lock:
            if self.cfg.get("mirror"):
                self.cfg["mirror"] = False
                self.note("屏幕直投占着屏，先切回看板")
            cur = self.cfg.get("layout") or "standard"
            i = LAYOUTS.index(cur) if cur in LAYOUTS else 0
            nxt = LAYOUTS[(i + delta) % len(LAYOUTS)]
            self.cfg["layout"] = nxt
            save_cfg(dict(self.cfg))
        self.note(f"{src or '切换'} → {LAY_SHORT.get(nxt, nxt)}")
        self.wake.set()
        threading.Thread(target=self._push_quiet, daemon=True).start()
        return nxt

    def _push_quiet(self):
        try:
            self.push_frame()
        except Exception as e:
            self.drop(f"{type(e).__name__}: {e}")

    def learn_start(self, act):
        if act not in KEY_ACTS:
            return {"ok": False, "error": "未知动作"}
        self.learn = {"act": act, "until": time.monotonic() + 25, "sig": None, "err": ""}
        self.note(f"学习「{KEY_ACTS[act]}」：现在按一下设备上的摇杆/按键", "warn")
        return {"ok": True, "learn": self.learn}

    def learn_cancel(self):
        self.learn = {"act": None, "until": 0.0, "sig": None, "err": ""}
        return {"ok": True}

    # -- 检查更新 / 拉取更新 --
    def up_state(self):
        with self._up_lock:
            st = dict(self.update)
        st["cur_ver"] = APP_VERSION
        st["can_apply"] = mu.can_self_replace()
        return st

    def up_set(self, **kw):
        with self._up_lock:
            self.update.update(kw)

    def up_check(self, silent=False):
        with self._up_lock:
            if self.update["state"] in ("checking", "downloading"):
                return {"ok": False, "error": "正忙，先等这次结束"}
            self.update.update({"state": "checking", "error": "", "pct": 0,
                                "got": 0, "total": 0, "msg": "正在连接 GitHub…"})
        token = self.cfg.get("update_token") or ""

        def work():
            r = mu.check(token)
            now = time.time()
            if r.get("ok"):
                has = bool(r.get("has_new"))
                msg = ("有新版本 %s" % r["latest"]) if has else "已是最新版本"
                self.up_set(state="done", info=r, error="", msg=msg)
                self.cfg["update_last"] = now
                if has:
                    seen = self.cfg.get("update_seen")
                    if seen != r["tag"]:
                        self.cfg["update_seen"] = r["tag"]
                        self.note("发现新版 %s（当前 v%s），可点「下载并重启」"
                                  % (r["latest"], APP_VERSION), "warn")
                elif not silent:
                    self.note("检查更新：已是最新版 v%s" % APP_VERSION, "ok")
                save_cfg(self.cfg)
            else:
                self.up_set(state="error", error=r.get("error") or "检查失败", info={})
                if not silent:
                    self.note("检查更新失败：%s" % (r.get("error") or "未知原因"), "err")
        threading.Thread(target=work, daemon=True).start()
        return {"ok": True, "started": True, "silent": silent}

    def up_download(self):
        with self._up_lock:
            st = self.update
            if st["state"] == "downloading":
                return {"ok": False, "error": "已经在下载了"}
            info = dict(st.get("info") or {})
            if not info.get("api_url") and not info.get("browser_url"):
                return {"ok": False, "error": "先点「检查更新」"}
            if info.get("has_new") is False:
                return {"ok": False, "error": "已经是最新版，不需要下载"}
        token = self.cfg.get("update_token") or ""
        if mu.can_self_replace():
            dest = os.path.join(mu.exe_dir(), mu.NEW_NAME)
            if not mu.dir_writable(mu.exe_dir()):
                return {"ok": False, "error": "程序所在目录不可写，无法自动替换；"
                                              "请到 Release 页面手动下载。"}
        else:
            upd = os.path.join(DATA_DIR, "update")
            try:
                os.makedirs(upd, exist_ok=True)
            except OSError:
                upd = DATA_DIR
            dest = os.path.join(upd, info.get("asset") or mu.EXE_NAME)
        self._up_cancel.clear()
        self.up_set(state="downloading", pct=0, got=0,
                    total=int(info.get("size") or 0), error="", msg="正在下载…",
                    new_file=dest)

        def progress(done, total):
            pct = int(done * 100 / total) if total else 0
            self.up_set(got=done, total=total, pct=pct)

        def work():
            try:
                r = mu.download(info, dest, token=token, progress=progress,
                                cancel=self._up_cancel.is_set)
                vmsg = "校验通过" if r.get("verified") else "已下载（该版本没提供摘要）"
                self.up_set(state="ready", pct=100, got=r["size"], msg="下载完成，%s" % vmsg,
                            new_file=dest, sha=r.get("sha256", ""))
                self.note("新版已下载：%s（%s，%s）" % (os.path.basename(dest),
                                                       mu.fmt_size(r["size"]), vmsg), "ok")
            except Exception as e:
                cancelled = "取消" in str(e)
                self.up_set(state="idle" if cancelled else "error", pct=0,
                            error="" if cancelled else "%s" % e,
                            msg="已取消" if cancelled else "下载失败")
                if not cancelled:
                    self.note("下载失败：%s" % e, "err")
        threading.Thread(target=work, daemon=True).start()
        return {"ok": True, "started": True, "dest": dest}

    def up_cancel(self):
        self._up_cancel.set()
        return {"ok": True, "msg": "正在取消…"}

    def up_apply(self):
        with self._up_lock:
            f = self.update.get("new_file") or ""
            if self.update["state"] != "ready":
                return {"ok": False, "error": "还没下载完成"}
        ok, err, bat = mu.prepare_apply(f)
        if not ok:
            return {"ok": False, "error": err}
        self.up_set(state="applying", msg="正在重启并替换…")
        try:
            mu.launch_bat(bat)
        except Exception as e:
            self.up_set(state="ready", error=str(e), msg="启动更新脚本失败")
            return {"ok": False, "error": "启动更新脚本失败：%s" % e}
        self.note("正在替换为 v%s 并重启…" % ((self.update.get("info") or {}).get("latest") or ""), "warn")
        return {"ok": True, "restart": True, "bat": bat}

    def bright_channel_eff(self, channel=None):
        ch = channel or self.cfg.get("bright_channel", "json")
        return ch if ch in ("json", "raw", "auto") else "json"

    def send_brightness(self, level, channel=None, read_ack=False):
        """下发亮度。

        默认走 JSON 的 `Channel/SetBrightness` —— 这是 App 用的通道，0-100 每一档
        都算绝对档位（Windows 日志里实测过 100 个不同值）。

        二进制的 `0x32` 在部分固件上是**循环档位**：每发一次就往
        OFF → LOW → MED → HIGH 轮一格，跟传进去的数字无关。所以它不能当绝对值用，
        更不能每隔几十帧重发 —— 那正是「有时候亮有时候暗」的来源。
        """
        with self._push_lock:
            if not self.link:
                return None
            try:
                level = max(0, min(100, int(level)))
            except (TypeError, ValueError):
                return None
            ch_cfg = self.bright_channel_eff(channel)
            self._last_bright_at = time.monotonic()
            order = (["json"] if ch_cfg == "json" else
                     ["raw"] if ch_cfg == "raw" else ["json", "raw"])
            stamp = datetime.now().strftime("%H:%M:%S")
            for ch in order:
                try:
                    self.link.send(bright_frame(ch, level))
                except Exception as e:
                    self.error = f"亮度下发失败: {e}"
                    continue
                if not read_ack:
                    # 拖动滑杆时不等回执, 只有点档位按钮才读
                    self.bright = {"ask": level, "ack": None, "ch": ch, "at": stamp}
                    time.sleep(0.02)
                    return self.bright
                try:
                    val = self.link.wait_for(
                        lambda op, b, raw: (b[0] if (op == 0x32 and b) else None),
                        0.6, "亮度回执")
                    self.bright = {"ask": level, "ack": int(val), "ch": ch, "at": stamp}
                    if int(val) == level:
                        self.note(f"亮度 {level}% · 设备回报 {int(val)}", "ok")
                    else:
                        # 回执不等于请求值 = 这条通道在设备上不是绝对档位
                        self.note(f"设备回报 {int(val)}%，与请求 {level}% 不一致 · "
                                  f"该通道多半是循环档，换 JSON", "err")
                    time.sleep(0.06)
                    return self.bright
                except TimeoutError:
                    self.bright = {"ask": level, "ack": None, "ch": ch, "at": stamp}
                    continue
                except Exception as e:
                    self.error = f"亮度回执异常: {e}"
                    break
            if read_ack:
                self.note(f"亮度 {level}% · 无回执（{ch_cfg} 通道被忽略?）", "err")
            return self.bright

    def drop(self, why):
        self.error = friendly_error(why)
        self.note(self.error, "err")
        if self.link:
            try:
                self.link.close()
            except Exception:
                pass
        self.link = None

    # -- 推一帧 --
    def push_frame(self):
        with self.lock:
            cfg = dict(self.cfg)
        with self._push_lock:
            if not self.link:
                self.connect()
            # 拖滑杆时积下来的亮度, 在每次推图**之前**先落地（推完再发会被固件回弹覆盖）
            pend, self._bright_pending = self._bright_pending, None
            if pend is not None:
                self.send_brightness(pend, read_ack=False)
            if not cfg.get("mirror"):
                self.snap = collect()
            img = render(cfg, self.snap)
            self.last_img = img
            q = cfg["mirror_quality"] if cfg.get("mirror") else cfg["quality"]
            jpeg = encode(img, q)
            t0 = time.monotonic()
            r = mp.push(self.link, [jpeg], 60000, 10, False)
            r["ms"] = round((time.monotonic() - t0) * 1000)
            r["at"] = datetime.now().strftime("%H:%M:%S")
            self.frames += 1
            self.last = r
            self.error = None
            lay = "屏幕直投" if cfg.get("mirror") else cfg.get("layout")
            self.log.appendleft({"t": r["at"],
                                 "msg": f"{lay} · {r['size']}B · 上传 {r['ms']}ms · 重传 {r['retx']}",
                                 "kind": "ok"})
            # 0x8B 推图后固件可能把背光拉回场景默认值, 补一次绝对亮度。
            # 只有 JSON 通道能这么补；0x32 是循环档位, 补一次就跳一格。
            # 再加 1.2s 最小间隔：屏幕直投 3fps 时不至于每秒发三遍。
            every = int(cfg.get("bright_every") or 0)
            if every > 0 and self.frames % every == 0 \
                    and self.bright_channel_eff() != "raw" \
                    and time.monotonic() - self._last_bright_at >= 1.2:
                self.send_brightness(cfg["brightness"], read_ack=False)
            if not cfg.get("mirror"):
                if cfg.get("layout") == "price":
                    RUNTIME["price_i"] += 1
                elif cfg.get("layout") == "token":
                    RUNTIME["token_i"] += 1
            return r

    def preview_png(self, layout=None):
        with self.lock:
            cfg = dict(self.cfg)
        with self._push_lock:
            if layout and layout in LAYOUTS:
                return png_of(render(dict(cfg, layout=layout, mirror=False), self.snap))
            if cfg.get("mirror") and self.last_img is not None:
                return png_of(self.last_img)
            return png_of(render(cfg, self.snap))

    def state(self):
        with self.lock:
            cfg = {k: v for k, v in self.cfg.items() if not k.startswith("_")}
        return {"cfg": cfg, "paused": self.paused,
                "version": APP_VERSION, "update": self.up_state(),
                "connected": self.link is not None, "transport": self.transport,
                "frames": self.frames, "last": self.last, "error": self.error,
                "bright": self.bright,
                "tokens": TOKEN,
                "events": list(self.events)[:12], "events_n": self.events_n,
                "keyacts": KEY_ACTS, "layshort": LAY_SHORT,
                "learn": {"act": self.learn["act"],
                          "left": max(0, round(self.learn["until"] - time.monotonic())),
                          "sig": self.learn["sig"]},
                "log": list(self.log)[:24]}

    # -- 主循环 --
    def loop(self):
        fails = 0
        while not self.stop.is_set():
            with self.lock:
                cfg = dict(self.cfg)
            if self.paused:
                self.wake.wait(0.4)
                self.wake.clear()
                continue
            t0 = time.monotonic()
            try:
                self.push_frame()
                fails = 0
            except Exception as e:
                fails += 1
                self.drop(f"{type(e).__name__}: {e}")
                self.wake.wait(min(6.0, 1.5 * fails))
                self.wake.clear()
                continue
            gap = (1.0 / max(0.5, cfg["mirror_fps"])) if cfg.get("mirror") else cfg["interval"]
            wait = max(0.15, gap - (time.monotonic() - t0))
            self.wake.wait(wait)
            self.wake.clear()


# ---------------- HTTP ----------------
PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>MiniToo 看板设置</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;background:#0b0d12;color:#e6e8ee;
  font:13px/1.55 system-ui,"Segoe UI","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
.topbar{display:flex;align-items:center;gap:9px;padding:9px 14px;background:#10141c;
  border-bottom:1px solid #1d222d;position:sticky;top:0;z-index:6;flex-wrap:wrap}
.topbar b{font-size:13px;font-weight:600}
.topbar .sp{flex:1}
.badge{font-size:11px;padding:3px 9px;border-radius:999px;background:#171c26;color:#8b93a7;
  border:1px solid #242a37;white-space:nowrap}
.badge.ok{color:#6fe0a2;border-color:#1f6b43;background:#10241a}
.badge.err{color:#ffb0bd;border-color:#6b3040;background:#211318}
.badge.click{cursor:pointer}
.badge.click:hover{border-color:#3a4460;color:#c6cddb}
.badge.up{color:#ffd76f;border-color:#6b5a1f;background:#221c10}
.badge.up:hover{color:#ffe6a6;border-color:#8a7328}
.upd{padding:9px 11px;border-radius:9px;background:#10141c;border:1px solid #222836;
  font-size:12px;color:#a9b1c3;line-height:1.55}
.upd b{color:#e6e8ee;font-weight:600}
.upd.ok{border-color:#1f6b43;background:#0f2018}
.upd.warn{border-color:#6b5a1f;background:#201b10;color:#f0dfae}
.upd.err{border-color:#4a2430;background:#1c1216;color:#ffb0bd}
.bar{height:6px;border-radius:999px;background:#1a1f2b;overflow:hidden;margin:8px 0 2px;display:none}
.bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,#1d6fe0,#41a0ff);
  border-radius:999px;transition:width .25s}
.bar.on{display:block}
.updmeta{display:flex;justify-content:space-between;font-size:11px;color:#6c7486;margin-top:5px}
.updnotes{max-height:120px;overflow:auto;margin-top:8px;padding:8px 10px;border-radius:8px;
  background:#0d1118;border:1px solid #1e2431;font-size:11.5px;color:#9aa3b5;
  white-space:pre-wrap;word-break:break-word;line-height:1.5}
.tokw{display:flex;gap:6px;margin-top:6px}
.topbar button{padding:5px 12px;font-size:12px}
.topbar .nav{display:flex}
.topbar .nav button:first-child{border-radius:9px 0 0 9px}
.topbar .nav button:last-child{border-radius:0 9px 9px 0;border-left:0}
.app{display:grid;grid-template-columns:344px minmax(0,1fr);gap:14px;padding:14px;max-width:1240px;margin:0 auto}
.card{background:#141821;border:1px solid #242a37;border-radius:14px;padding:14px}
.card+.card{margin-top:14px}
h3{margin:0 0 10px;font-size:12px;letter-spacing:.08em;color:#8b93a7;font-weight:600;text-transform:uppercase}
h3 .sub{font-size:10.5px;letter-spacing:0;text-transform:none;color:#6c7486;font-weight:400;margin-left:6px}
.screen{background:#000;border-radius:10px;padding:6px;display:flex;justify-content:center;border:1px solid #242a37}
#preview{width:320px;height:256px;image-rendering:pixelated;display:block;border-radius:6px}
.meta{display:flex;justify-content:space-between;color:#6c7486;font-size:11px;margin-top:8px}
.status{margin-top:10px;padding:8px 10px;border-radius:8px;background:#10141c;border:1px solid #222836;
  font-size:12px;color:#a9b1c3;line-height:1.5}
.status b{color:#e6e8ee;font-weight:600}
.status.err{border-color:#4a2430;background:#1c1216;color:#ffb0bd}
.btns{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin-top:10px}
.btns3{display:grid;grid-template-columns:repeat(3,1fr);gap:7px;margin-top:8px}
.btns5{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;margin-top:8px}
button{cursor:pointer;border:1px solid #2b3343;background:#1a1f2b;color:#dfe3ec;border-radius:9px;
  padding:8px 4px;font-size:12px;font-family:inherit;transition:.15s}
button:hover{background:#222836;border-color:#3a4460}
button:disabled{opacity:.5;cursor:default}
button.primary{background:#1d6fe0;border-color:#2b82ff;color:#fff}
button.primary:hover{background:#2580f0}
button.on{background:#3a2130;border-color:#6b3040;color:#ffb0bd}
button.danger{color:#a9b1c3}
button.danger:hover{background:#3a2028;border-color:#6b3444;color:#ffb0bd}
.log{height:168px;overflow:auto;font:11px/1.6 ui-monospace,Consolas,monospace;color:#8b93a7}
.log div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.log .ok{color:#69d69b}.log .err{color:#ff8f9f}
.log .t{color:#5a6070;margin-right:6px}
.sec{margin-bottom:14px}
.sec:last-child{margin-bottom:0}
.row{display:flex;align-items:center;gap:10px;margin:7px 0}
.row label{flex:0 0 62px;color:#9aa2b4;font-size:12px}
.row.col{align-items:flex-start;flex-direction:column;gap:6px}
select,input[type=text],input[type=number]{flex:1;min-width:0;background:#0d1118;border:1px solid #262d3b;
  color:#dfe3ec;border-radius:8px;padding:6px 8px;font:inherit;font-size:12px;outline:none}
select:focus,input:focus{border-color:#2b82ff}
input[type=range]{flex:1;min-width:0;accent-color:#2b82ff;height:18px}
.val{flex:0 0 48px;text-align:right;color:#7f8798;font:11px ui-monospace,Consolas,monospace}
.chips{display:flex;flex-wrap:wrap;gap:6px;flex:1;min-width:0}
.chip{padding:4px 10px;border-radius:999px;border:1px solid #262d3b;background:#0d1118;color:#8b93a7;
  cursor:pointer;font-size:11px;user-select:none;white-space:nowrap}
.chip.on{background:#12321f;border-color:#1f6b43;color:#6fe0a2}
.switch{display:flex;align-items:center;gap:7px;cursor:pointer;color:#c4cad8;font-size:12px;white-space:nowrap}
.switch input{accent-color:#2b82ff;width:15px;height:15px;flex:0 0 auto}
.grid2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}
.grid2>.card{margin-top:0}
@media (max-width:1080px){
  .app{grid-template-columns:1fr}
  .grid2{grid-template-columns:1fr}
  #preview{width:280px;height:224px}
}
main .card{margin-top:0}
footer{color:#5a6070;font-size:11px;margin-top:14px;text-align:center}
.hint{color:#6c7486;font-size:11px;margin:4px 0 0}
.portrow{padding:5px 7px;border-radius:7px;cursor:pointer;font-size:12px;margin-top:3px;
  color:#9aa4b8;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.portrow:hover{background:#1b2230}
.portrow b{color:#dfe3ec;font-weight:600}
.tagx{display:inline-block;margin-left:6px;padding:0 5px;border-radius:5px;font-size:10px;
  background:#232a38;color:#9aa4b8}
#row_port input{min-width:0;flex:1}
.bs{font:11.5px/1.6 ui-monospace,Consolas,monospace;color:#a9b1c3;background:#10141c;
  border:1px solid #222836;border-radius:8px;padding:7px 9px;margin-top:8px}
.bs.ok{color:#6fe0a2;border-color:#1f6b43}
.bs.err{color:#ffb0bd;border-color:#4a2430}
.tblwrap{max-height:236px;overflow:auto;margin:2px 0 8px;border-radius:8px}
.tok{width:100%;border-collapse:collapse;font-size:12px;table-layout:fixed}
.tok th,.tok td{padding:4px 3px;border-bottom:1px solid #1e2431;text-align:left;overflow:hidden}
.tok th{color:#7c8496;font-weight:600;font-size:11px;position:sticky;top:0;background:#141821}
.tok th:nth-child(1),.tok td:nth-child(1){width:38%}
.tok th:nth-child(2),.tok td:nth-child(2){width:20%}
.tok th:nth-child(3),.tok td:nth-child(3){width:21%}
.tok th:nth-child(4),.tok td:nth-child(4){width:15%}
.tok th:nth-child(5),.tok td:nth-child(5){width:6%;text-align:center}
.tok input,.tok select{width:100%;background:#0d1118;border:1px solid #222836;color:#dfe3ec;
  border-radius:6px;padding:4px 5px;font:inherit;font-size:11px}
.tok select{padding:4px 2px}
.tok .del{color:#7c8496;cursor:pointer;border:0;background:none;padding:2px 4px;font-size:12px}
.tok .del:hover{color:#ff8f9f}
</style>
</head>
<body>
<div class="topbar">
  <b>MiniToo 看板</b>
  <span class="badge" id="layBadge">标准</span>
  <span class="badge" id="devBadge">设备检测中…</span>
  <span class="badge" id="brightBadge">亮度 —</span>
  <span class="badge click" id="verBadge" title="点一下检查更新">v__VER__</span>
  <div class="sp"></div>
  <div class="nav">
    <button id="btnPrev" title="上一张卡片（键盘 ←）">◀ 上一张</button>
    <button id="btnNext" title="下一张卡片（键盘 →）">下一张 ▶</button>
  </div>
  <button id="btnClock" title="全屏时钟页">时钟</button>
  <button id="btnGuide" title="使用说明">引导</button>
  <button id="btnReload" title="刷新页面（F5），不会断设备">刷新</button>
  <button id="btnQuitTop" class="danger" title="结束看板服务">退出</button>
</div>
<div class="app">
  <aside>
    <div class="card">
      <div class="screen"><img id="preview" src="/api/preview.png" alt="preview"/></div>
      <div class="meta"><span>160 × 128 · 实时预览</span><span id="frames">帧 0</span></div>
      <div class="status" id="status">正在连接设备…</div>
      <div class="btns">
        <button id="btnPush" class="primary">立即推送</button>
        <button id="btnPause">暂停</button>
        <button id="btnRe">重连</button>
        <button id="btnQuit" class="danger">退出服务</button>
      </div>
    </div>
    <div class="card">
      <h3>日志</h3>
      <div class="log" id="log"></div>
    </div>
  </aside>

  <main>
    <div class="grid2">
      <div class="card sec">
        <h3>外观</h3>
        <div class="row"><label>模板</label><select id="layout"></select></div>
        <div class="row"><label>配色</label><select id="theme"></select></div>
        <div class="row"><label>背景图</label>
          <input type="file" id="bgfile" accept="image/*" style="flex:1;min-width:0;font-size:11px;color:#8b93a7"/>
        </div>
        <div class="row"><label>底图</label>
          <label class="switch"><input type="checkbox" id="bg"/> 启用（自动压暗）</label>
        </div>
        <div class="row"><label>底部文字</label><input type="text" id="custom_text" maxlength="16" placeholder="留空显示 LIVE"/></div>
      </div>

      <div class="card sec">
        <h3>显示内容</h3>
        <div class="row col"><label>系统指标</label>
          <div class="chips" id="metrics"></div>
        </div>
        <div class="hint">标准布局取前 3 个，指标墙最多 4 个</div>
        <div class="row" style="margin-top:12px"><label>时钟</label>
          <label class="switch"><input type="checkbox" id="show_sec"/> 显示秒</label>
        </div>
        <div class="row"><label>日期</label>
          <label class="switch"><input type="checkbox" id="show_date"/> 显示日期</label>
          <label class="switch"><input type="checkbox" id="show_week"/> 星期</label>
        </div>
      </div>

      <div class="card sec">
        <h3>亮度 <span class="sub">下发后读设备回执</span></h3>
        <div class="row"><label>亮度</label><input type="range" id="brightness" min="0" max="100" step="5"/><span class="val" id="brightness_v"></span></div>
        <div class="row"><label>通道</label>
          <select id="bright_channel">
            <option value="json">JSON 绝对档位（推荐）</option>
            <option value="auto">自动（先 JSON，没回执再 0x32）</option>
            <option value="raw">二进制 0x32（部分固件是循环档）</option>
          </select>
        </div>
        <div class="row"><label>补发</label><input type="number" id="bright_every" min="0" max="600" step="1"/><span class="hint" style="flex:1">每 N 帧重发（0=只在连接时发，1=每帧补发）</span></div>
        <div class="hint">0x32 在有的固件上是「轮档」：发一次就 OFF→LOW→MED→HIGH 跳一格，跟数字无关。
          所以默认走 JSON；选 0x32 时不会再自动重发，免得亮度自己乱跳。</div>
        <div class="bs" id="brightStatus">—</div>
        <div class="btns5" id="brightTest">
          <button data-b="0">0</button><button data-b="25">25</button><button data-b="50">50</button>
          <button data-b="75">75</button><button data-b="100">100</button>
        </div>
        <div class="row" style="margin-top:12px"><label>增益</label><input type="range" id="boost" min="100" max="170" step="5"/><span class="val" id="boost_v"></span></div>
        <div class="hint">增益只提亮画面内容，不改变背光上限；面板本身最高约 300 nit，比手机屏暗是正常的。</div>
      </div>

      <div class="card sec">
        <h3>刷新与传输</h3>
        <div class="row"><label>间隔</label><input type="range" id="interval" min="1" max="30" step="0.5"/><span class="val" id="interval_v"></span></div>
        <div class="row"><label>画质</label><input type="range" id="quality" min="30" max="90" step="5"/><span class="val" id="quality_v"></span></div>
        <div class="row"><label>通道</label>
          <select id="transport">
            <option value="rfcomm">蓝牙 RFCOMM ch1（推荐）</option>
            <option value="serial">串口 COM</option>
          </select>
        </div>
        <div class="row" id="row_port"><label>端口</label><input type="text" id="serial_port" placeholder="COM4"/>
          <button id="btnPorts">扫描</button><button id="btnProbe">探测</button></div>
        <div class="hint" id="port_list" style="display:none"></div>
        <div class="hint" id="port_res" style="display:none"></div>
        <div class="row"><label>设备 MAC</label><input type="text" id="mac"/></div>
        <div class="hint">改通道后点「重连」生效</div>
      </div>

      <div class="card sec">
        <h3>屏幕直投 <span class="sub">把电脑画面投到副屏</span></h3>
        <div class="row"><label>开关</label>
          <label class="switch"><input type="checkbox" id="mirror"/> 启用（看板暂停，改投屏幕）</label>
        </div>
        <div class="row"><label>区域</label><input type="text" id="mirror_area" placeholder="留空=整个屏幕；或 x,y,w,h"/></div>
        <div class="row"><label>帧率</label><input type="range" id="mirror_fps" min="0.5" max="3" step="0.5"/><span class="val" id="mirror_fps_v"></span></div>
        <div class="row"><label>画质</label><input type="range" id="mirror_quality" min="30" max="85" step="5"/><span class="val" id="mirror_quality_v"></span></div>
        <div class="row"><label>填充</label>
          <label class="switch"><input type="checkbox" id="mirror_stretch"/> 拉伸铺满（默认等比裁切）</label>
        </div>
        <div class="row"><label>锐化</label>
          <label class="switch"><input type="checkbox" id="mirror_sharp"/> 文字更清楚</label>
        </div>
        <div class="hint">区域按<b>物理像素</b>给（高 DPI 屏别用逻辑像素）。想让副屏只显示某个窗口，把窗口拖到固定位置后量一下即可。</div>
      </div>

      <div class="card sec">
        <h3>设备按键与摇杆 <span class="sub">拨一下摇杆就能换卡片</span></h3>
        <div class="row"><label>接管</label>
          <label class="switch"><input type="checkbox" id="keys_on"/> 让设备按键控制看板</label>
          <span class="val" id="evN">0 帧</span>
        </div>
        <div class="row"><label>绑定</label>
          <select id="keyAct"></select>
          <button id="keyLearn" class="primary" style="flex:none;padding:6px 12px">学习</button>
        </div>
        <div class="bs" id="learnState">选一个动作 → 点学习 → 20 秒内拨一下摇杆或按一下键。</div>
        <div class="row" style="margin-top:6px"><label>已绑</label>
          <div class="bs" id="keyMap" style="flex:1;margin-top:0">还没绑定任何按键</div>
          <button id="keyClear" style="flex:none;padding:6px 10px">清除</button>
        </div>
        <details style="margin-top:8px">
          <summary style="cursor:pointer;color:#7c8496;font-size:11.5px">最近收到的设备信号（诊断用）</summary>
          <div class="log" id="evLog" style="height:104px;margin-top:6px"></div>
        </details>
        <div class="hint">有些固件不发按键信号（它在本地就把画面切走了）。那种情况用顶部 <b>上一张 / 下一张</b>，或键盘 <b>← →</b>，效果一样。</div>
      </div>

      <div class="card sec">
        <h3>Token 单价 <span class="sub" id="tdate">—</span></h3>
        <div class="row"><label>汇率</label><input type="number" id="fx" step="0.01" min="1" max="20"/><span class="hint" style="flex:1">1 USD = ? CNY</span></div>
        <div class="tblwrap">
          <table class="tok">
            <thead><tr><th>模型</th><th>输入</th><th>输出</th><th>币种</th><th></th></tr></thead>
            <tbody id="tokRows"></tbody>
          </table>
        </div>
        <div class="btns3">
          <button id="tokAdd">+ 加一行</button>
          <button id="tokSave" class="primary">保存</button>
          <button id="tokReset">恢复内置</button>
        </div>
        <div class="hint">单价 = 每 100 万 token。设备上轮播：一轮人民币、一轮美元。</div>
      </div>
    </div>

    <div class="card sec" style="margin-top:14px">
      <h3>价格牌内容 <span class="sub">模板选「价格牌」后生效</span></h3>
      <div class="tblwrap" style="max-height:180px">
        <table class="tok">
          <thead><tr><th>名称</th><th>价格</th><th>涨跌 %</th><th></th></tr></thead>
          <tbody id="priceRows"></tbody>
        </table>
      </div>
      <div class="btns3" style="grid-template-columns:1fr 1fr">
        <button id="priceAdd">+ 添加一行</button>
        <button id="priceSave" class="primary">保存价格牌</button>
      </div>
      <div class="hint">涨红跌绿。改动保存后立即重推。</div>
    </div>

    <div class="card sec" style="margin-top:14px">
      <h3>版本与更新 <span class="sub" id="updSub">当前 v__VER__</span></h3>
      <div class="upd" id="updBox">还没检查过。</div>
      <div class="bar" id="updBar"><i></i></div>
      <div class="updmeta"><span id="updGot"></span><span id="updPct"></span></div>
      <div class="btns3" style="grid-template-columns:1fr 1fr">
        <button id="updCheck">检查更新</button>
        <button id="updGo" class="primary" disabled>下载并重启</button>
      </div>
      <div class="btns3" style="grid-template-columns:1fr 1fr">
        <button id="updPage">打开发布页</button>
        <button id="updCancel" disabled>取消下载</button>
      </div>
      <details style="margin-top:10px">
        <summary>高级：更新源与 token</summary>
        <div class="row" style="margin-top:8px"><label>自动检查</label>
          <input type="checkbox" id="updAuto" style="width:auto;margin-left:2px"/>
          <span class="hint" style="flex:1">启动时静默查一次（6 小时一次）</span></div>
        <div class="row" style="margin-top:6px"><label>只读 token</label>
          <input type="password" id="updToken" placeholder="仓库公开可留空"/></div>
        <div class="tokw"><button id="updSave" style="flex:1">保存设置</button></div>
        <div class="hint">仓库若是私有的，匿名的更新查询会 404；在 GitHub → Settings →
          Developer settings → Personal access tokens 生成一个只有 <b>repo</b> 读权限的
          token 填进来即可（存在本机 config.json，不外传）。</div>
      </details>
      <div class="hint">更新只动 <b>exe 自己</b>：新文件下载到同目录并校验 sha256，
        退出后由一段脚本替换再重启，配置和价格表都保留。</div>
    </div>

    <footer>改动会自动保存并立即重推 · 建议保持本页开着</footer>
  </main>
</div>
<script>
const $ = id => document.getElementById(id);
const LAYOUTS = [["standard","标准（时间+指标）"],["clock","大字时钟"],["minimal","极简"],
                 ["wall","指标墙 2×2"],["price","价格牌（轮播）"],["token","Token 单价（轮播）"]];
const LAYNAME = {};  LAYOUTS.forEach(p => LAYNAME[p[0]] = p[1]);
const THEMES = [["dark","暗黑"],["ocean","深海"],["amber","暖橙"],["mono","纯黑"],["light","浅色"]];
const METRICS = [["cpu","CPU"],["mem","内存"],["disk","磁盘"],["bat","电量"]];
let CFG = {}, TOK = {date:"", rows:[]}, lastPng = 0, saveTm = null, KEYACTS = {};

async function act(a){
  await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json"},
    body: JSON.stringify({act:a})});
  poll();
  setTimeout(()=>refreshPreview(true), 700);
  setTimeout(()=>refreshPreview(true), 2200);
}

async function quitApp(){
  if(!confirm("退出后副屏会停在最后一帧，需要重新双击快捷方式才能恢复推送。确定退出？")) return;
  try{
    await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({act:"quit"})});
  }catch(e){}
  document.body.innerHTML = '<div style="display:flex;height:100vh;align-items:center;justify-content:center;'
    + 'flex-direction:column;gap:10px;color:#8b93a7;font-size:14px">'
    + '<div style="font-size:18px;color:#e6e8ee">服务已退出</div>'
    + '<div>可以关掉这个页面了。重新双击桌面快捷方式即可再次启用。</div></div>';
}

function fillSelect(el, arr){ el.innerHTML = arr.map(([v,t])=>`<option value="${v}">${t}</option>`).join(""); }
function esc(s){ return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/"/g,"&quot;").replace(/</g,"&lt;"); }

function fillMetrics(on){
  $("metrics").innerHTML = METRICS.map(([v,t])=>
    `<div class="chip${on.includes(v)?" on":""}" data-m="${v}">${t}</div>`).join("");
  $("metrics").querySelectorAll(".chip").forEach(c=>c.onclick=()=>{ c.classList.toggle("on"); save(); });
}

function fillTokens(t){
  TOK = t || {date:"", rows:[]};
  $("tdate").textContent = TOK.date ? ("快照 " + TOK.date) : "";
  $("tokRows").innerHTML = (TOK.rows||[]).map((r,i)=>`<tr>
    <td class="n"><input data-i="${i}" data-k="name" value="${esc(r.name)}"></td>
    <td><input data-i="${i}" data-k="inp" value="${r.inp}"></td>
    <td><input data-i="${i}" data-k="out" value="${r.out == null ? "" : r.out}"></td>
    <td><select data-i="${i}" data-k="cur">
      <option${r.cur==="CNY"?" selected":""}>CNY</option>
      <option${r.cur==="USD"?" selected":""}>USD</option></select></td>
    <td><button class="del" data-del="${i}">✕</button></td></tr>`).join("");
  $("tokRows").querySelectorAll("[data-del]").forEach(b=>{
    b.onclick = ()=>{ const rows = readTokens(); rows.splice(Number(b.dataset.del),1); fillTokens({date:TOK.date, rows}); };
  });
}

function readTokens(){
  const out = [];
  $("tokRows").querySelectorAll("tr").forEach(tr=>{
    const o = {};
    tr.querySelectorAll("[data-k]").forEach(inp=>{ o[inp.dataset.k] = inp.value; });
    o.inp = parseFloat(o.inp); o.out = o.out === "" ? null : parseFloat(o.out);
    if (o.name && isFinite(o.inp)) out.push(o);
  });
  return out;
}

function fillPrices(list){
  $("priceRows").innerHTML = (list||[]).map((p,i)=>`<tr>
    <td class="n"><input data-p="${i}" data-k="name" value="${esc(p.name)}"></td>
    <td><input data-p="${i}" data-k="value" value="${esc(p.value)}"></td>
    <td><input data-p="${i}" data-k="change" value="${p.change == null ? 0 : p.change}"></td>
    <td><button class="del" data-pdel="${i}">✕</button></td></tr>`).join("");
  $("priceRows").querySelectorAll("[data-pdel]").forEach(b=>{
    b.onclick = ()=>{ const arr = readPrices(); arr.splice(Number(b.dataset.pdel),1); fillPrices(arr); save(); };
  });
}
function readPrices(){
  const out = [];
  $("priceRows").querySelectorAll("tr").forEach(tr=>{
    const o = {};
    tr.querySelectorAll("[data-k]").forEach(inp=>{ o[inp.dataset.k] = inp.value; });
    o.change = parseFloat(o.change); if(!isFinite(o.change)) o.change = 0;
    out.push(o);
  });
  return out;
}

function apply(c){
  $("layout").value = c.layout; $("theme").value = c.theme;
  $("interval").value = c.interval; $("quality").value = c.quality;
  $("brightness").value = c.brightness; $("bright_channel").value = c.bright_channel;
  $("bright_every").value = c.bright_every; $("boost").value = c.boost; $("fx").value = c.fx;
  $("show_sec").checked = !!c.show_sec; $("show_date").checked = !!c.show_date; $("show_week").checked = !!c.show_week;
  $("custom_text").value = c.custom_text || "";
  $("transport").value = c.transport; $("serial_port").value = c.serial_port || "COM4";
  $("mac").value = c.mac; $("bg").checked = !!c.bg;
  $("mirror").checked = !!c.mirror; $("mirror_area").value = c.mirror_area || "";
  $("mirror_fps").value = c.mirror_fps; $("mirror_quality").value = c.mirror_quality;
  $("mirror_stretch").checked = !!c.mirror_stretch; $("mirror_sharp").checked = !!c.mirror_sharp;
  $("keys_on").checked = c.keys_on !== false;
  fillMetrics(c.metrics || []);
  fillPrices(c.prices || []);
  syncVals(); togglePort();
}

function syncVals(){
  $("interval_v").textContent = Number($("interval").value).toFixed(1) + "s";
  $("brightness_v").textContent = $("brightness").value + "%";
  $("quality_v").textContent = $("quality").value;
  $("boost_v").textContent = $("boost").value + "%";
  $("mirror_fps_v").textContent = Number($("mirror_fps").value).toFixed(1) + "fps";
  $("mirror_quality_v").textContent = $("mirror_quality").value;
}
function togglePort(){ $("row_port").style.display = $("transport").value === "serial" ? "flex" : "none"; }

function collect(){
  return {
    layout: $("layout").value, theme: $("theme").value,
    interval: parseFloat($("interval").value), brightness: parseInt($("brightness").value),
    bright_channel: $("bright_channel").value, bright_every: parseInt($("bright_every").value) || 0,
    boost: parseInt($("boost").value), quality: parseInt($("quality").value),
    transport: $("transport").value, serial_port: $("serial_port").value.trim() || "COM4",
    mac: $("mac").value.trim(),
    show_sec: $("show_sec").checked, show_date: $("show_date").checked, show_week: $("show_week").checked,
    custom_text: $("custom_text").value, bg: $("bg").checked,
    mirror: $("mirror").checked, mirror_area: $("mirror_area").value.trim(),
    mirror_fps: parseFloat($("mirror_fps").value), mirror_quality: parseInt($("mirror_quality").value),
    mirror_stretch: $("mirror_stretch").checked, mirror_sharp: $("mirror_sharp").checked,
    fx: parseFloat($("fx").value) || 7.2,
    metrics: [...$("metrics").querySelectorAll(".chip.on")].map(e=>e.dataset.m),
    prices: readPrices()
  };
}

function save(){
  clearTimeout(saveTm);
  saveTm = setTimeout(async ()=>{
    syncVals();
    await fetch("/api/config", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify(collect())});
    refreshPreview(true);
  }, 200);
}

async function refreshPreview(force){
  const now = Date.now();
  if(!force && now - lastPng < 900) return;
  lastPng = now;
  $("preview").src = "/api/preview.png?t=" + now;
}

function renderStatus(s){
  const box = $("status");
  $("frames").textContent = "帧 " + s.frames;
  $("layBadge").textContent = s.cfg && s.cfg.mirror ? "屏幕直投" : (LAYNAME[s.cfg.layout] || s.cfg.layout);
  $("devBadge").textContent = s.connected ? "设备在线" : "未连接";
  $("devBadge").className = "badge " + (s.connected ? "ok" : "err");

  const b = s.bright || {};
  const bb = $("brightBadge"), bs = $("brightStatus");
  if (b.ask == null){ bb.textContent = "亮度 —"; bb.className = "badge"; bs.textContent = "还没下发过亮度"; bs.className = "bs"; }
  else {
    const ack = b.ack == null ? "无回执" : ("设备回执 " + b.ack);
    bb.textContent = "亮度 " + b.ask + "% · " + (b.ack == null ? "未确认" : b.ack);
    bb.className = "badge " + (b.ack == null ? "err" : "ok");
    bs.className = "bs " + (b.ack == null ? "err" : "ok");
    bs.innerHTML = `请求 ${b.ask}% · ${ack} · ${b.ch} 通道 · ${b.at || ""}`
      + (b.ack == null ? "<br/>设备没回这条命令 —— 换个通道再试，或它就是被固件忽略了。" : "");
  }

  if(s.error){ box.className = "status err"; box.innerHTML = "⚠ " + s.error; }
  else if(s.paused){ box.className = "status"; box.innerHTML = "<b>已暂停</b> · 设备保持最后一帧"; }
  else if(s.connected){
    const l = s.last;
    box.className = "status";
    box.innerHTML = `<b>${s.transport}</b> · 运行中` +
      (l ? `<br/>${l.size}B · 上传 ${l.ms}ms · 重传 ${l.retx} · ${l.at}` : "");
  } else { box.className = "status"; box.innerHTML = "正在连接设备…"; }
  $("btnPause").textContent = s.paused ? "继续" : "暂停";
  $("btnPause").className = s.paused ? "on" : "";
  $("log").innerHTML = (s.log||[]).map(e=>`<div class="${e.kind}"><span class="t">${e.t}</span>${e.msg}</div>`).join("");
  renderKeys(s);
}

function renderKeys(s){
  const ev = s.events || [], acts = s.keyacts || {};
  $("evN").textContent = (s.events_n || 0) + " 帧";
  $("keys_on").checked = s.cfg.keys_on !== false;
  const lm = s.learn || {};
  if(lm.act){
    $("learnState").className = "bs";
    $("learnState").textContent = "正在听「" + (acts[lm.act]||lm.act) + "」… 还剩 "
      + lm.left + " 秒，去拨一下摇杆 / 按一下键";
  } else if(lm.sig){
    $("learnState").className = "bs ok";
    $("learnState").textContent = "已学会：" + lm.sig;
  } else {
    $("learnState").className = "bs";
    $("learnState").textContent = "选一个动作 → 点学习 → 20 秒内拨一下摇杆或按一下键。";
  }
  const km = s.cfg.keymap || {}, ks = Object.keys(km);
  $("keyMap").className = "bs";
  $("keyMap").innerHTML = ks.length
    ? ks.map(k=>`${acts[k]||k} = ${km[k]}`).join("<br/>")
    : "还没绑定任何按键";
  $("evLog").innerHTML = ev.length
    ? ev.map(e=>`<div><span class="t">${e.t}</span>op ${e.op} · ${e.hex}</div>`).join("")
    : '<div style="color:#5a6070">还没收到设备主动发来的信号</div>';
}

async function poll(){
  try{
    const s = await (await fetch("/api/state")).json();
    renderStatus(s);
    renderUpdate(s.update, s.version);
    refreshPreview(false);
  }catch(e){}
}

// ---------------- 版本与更新 ----------------
const REPO = "blackinkvc/divoom-minitoo-windows";
let UPD = null;

function updAct(act, extra){
  return fetch("/api/update", {method:"POST", headers:{"Content-Type":"application/json"},
    body: JSON.stringify(Object.assign({act:act}, extra||{}))}).then(r=>r.json());
}

function renderUpdate(u, ver){
  if(!u) return;
  UPD = u;
  const st = u.state || "idle", info = u.info || {};
  const has = !!info.has_new, ready = st === "ready";
  const cur = "v" + (u.cur_ver || ver || "?");

  // 顶部徽章：有新版变金色，点一下就是检查更新
  const bd = $("verBadge");
  bd.textContent = cur + (has ? " · 有新版" : "");
  bd.className = "badge click" + (has ? " up" : "");
  bd.title = has ? ("发现新版 v" + info.latest + "，点开下面的「版本与更新」") : "点一下检查更新";

  const box = $("updBox"), bar = $("updBar");
  $("updSub").textContent = "当前 " + cur;
  let cls = "upd", msg = "";
  if(st === "checking"){
    msg = "正在连接 GitHub 查最新版本…";
  } else if(st === "downloading"){
    msg = "正在下载新版… " + (u.pct || 0) + "%";
  } else if(st === "ready"){
    cls = "upd ok";
    msg = "新版已下载并校验通过，点「下载并重启」完成更新。";
  } else if(st === "applying"){
    cls = "upd warn";
    msg = "正在重启并替换程序… 页面稍后会连不上，属于正常。";
  } else if(st === "error"){
    cls = "upd err";
    msg = "⚠ " + (u.error || "出错了");
  } else if(info.ok !== undefined && has){
    cls = "upd warn";
    msg = "<b>发现新版 v" + info.latest + "</b>" +
          (info.published ? " · 发布于 " + info.published : "") +
          (info.size_h ? " · " + info.size_h : "");
    if(info.prerelease) msg += " · 预发布";
    if(!u.can_apply && info.apply_why) msg += "<br/>" + info.apply_why;
    if(info.error_no_asset) msg += "<br/>" + info.error_no_asset;
  } else if(info.ok){
    cls = "upd ok";
    msg = "已是最新版本 " + cur + (info.published ? "（发布 " + info.published + "）" : "");
  } else if(u.msg){
    msg = u.msg;
  } else {
    msg = "还没检查过。点「检查更新」问问 GitHub。";
  }
  box.className = cls; box.innerHTML = msg;
  if(info.notes && has) box.innerHTML += `<div class="updnotes">${esc(info.notes)}</div>`;

  bar.className = "bar" + ((st === "downloading") ? " on" : "");
  bar.firstElementChild.style.width = (u.pct || 0) + "%";
  $("updGot").textContent = (st === "downloading")
    ? fmtSize(u.got) + " / " + fmtSize(u.total) : "";
  $("updPct").textContent = (st === "downloading") ? (u.pct || 0) + "%" : "";

  $("updCheck").disabled = (st === "checking" || st === "downloading");
  $("updCheck").textContent = st === "checking" ? "检查中…" : "检查更新";
  $("updGo").disabled = !(ready || (has && st !== "applying" && st !== "downloading"));
  const canApply = u.can_apply !== false;
  $("updGo").textContent = ready ? (canApply ? "下载完成 · 重启更新" : "重新下载")
    : (canApply ? "下载并重启" : "仅下载新版");
  $("updCancel").disabled = st !== "downloading";
}

async function doCheck(){
  $("updCheck").disabled = true;
  $("updCheck").textContent = "检查中…";
  $("updBox").className = "upd";
  $("updBox").textContent = "正在连接 GitHub 查最新版本…";
  try{
    const r = await updAct("check");
    if(!r.ok && r.error){
      $("updBox").className = "upd err";
      $("updBox").textContent = "⚠ " + r.error;
      return;
    }
  }catch(e){
    $("updBox").className = "upd err";
    $("updBox").textContent = "⚠ 请求失败：" + e;
    return;
  }
  setTimeout(poll, 800);
}

async function doGo(){
  if(!UPD) return;
  if(UPD.state === "ready"){
    if(!confirm("现在替换程序并重启？\n\n副屏会中断几秒，配置、价格表、按键绑定都保留。")) return;
    const r = await updAct("apply");
    if(!r.ok || !r.restart){
      $("updBox").className = "upd err";
      $("updBox").textContent = "⚠ " + (r.error || "替换失败，试试手动下载");
      return;
    }
    document.body.innerHTML =
      '<div style="display:flex;height:100vh;align-items:center;justify-content:center;'
      + 'flex-direction:column;gap:12px;color:#8b93a7;font:14px system-ui;text-align:center">'
      + '<div style="font-size:20px;color:#e6e8ee">正在更新并重启…</div>'
      + '<div>程序退出后会自动替换成新版再打开，大约 5–10 秒。</div>'
      + '<div style="color:#5a6070">如果它没自己回来，双击桌面上的 MiniToo 看板即可。</div></div>';
    return;
  }
  const r = await updAct("download");
  if(!r.ok){
    $("updBox").className = "upd err";
    $("updBox").textContent = "⚠ " + (r.error || "下载启动失败");
    return;
  }
  setTimeout(poll, 500);
}

function fmtSize(n){
  n = Number(n) || 0;
  if(n < 1024) return n + " B";
  if(n < 1048576) return (n/1024).toFixed(0) + " KB";
  if(n < 1073741824) return (n/1048576).toFixed(1) + " MB";
  return (n/1073741824).toFixed(2) + " GB";
}
function esc(s){
  return String(s).replace(/[&<>]/g, c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
}

async function boot(){
  fillSelect($("layout"), LAYOUTS); fillSelect($("theme"), THEMES);
  const s = await (await fetch("/api/state")).json();
  CFG = s.cfg; KEYACTS = s.keyacts || {}; apply(CFG); fillTokens(s.tokens); renderStatus(s);
  renderUpdate(s.update, s.version);
  $("updAuto").checked = CFG.update_auto !== false;
  $("updToken").value = CFG.update_token || "";

  ["layout","theme","show_sec","show_date","show_week","transport","bg",
   "bright_channel","mirror","mirror_stretch","mirror_sharp"].forEach(id=>{
    $(id).addEventListener("change", ()=>{ if(id==="transport") togglePort(); save(); });
  });
  ["interval","brightness","quality","boost","mirror_fps","mirror_quality"].forEach(id=>{
    $(id).addEventListener("input", syncVals);
    $(id).addEventListener("change", save);
  });
  ["custom_text","serial_port","mac","mirror_area","fx"].forEach(id=>$(id).addEventListener("input", save));
  $("bright_every").addEventListener("change", save);

  $("bgfile").addEventListener("change", async ev=>{
    const f = ev.target.files[0]; if(!f) return;
    const b64 = await new Promise(r=>{ const fr = new FileReader(); fr.onload=()=>r(fr.result); fr.readAsDataURL(f); });
    await fetch("/api/bg", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({data:b64})});
    $("bg").checked = true; save(); refreshPreview(true);
  });

  $("brightTest").querySelectorAll("button").forEach(b=>{
    b.onclick = async ()=>{
      b.disabled = true;
      // test:1 才读回执；这样「设备回报」能验证通道，拖动滑杆则不等
      await fetch("/api/bright", {method:"POST", headers:{"Content-Type":"application/json"},
                                  body: JSON.stringify({level: Number(b.dataset.b), test: true})});
      b.disabled = false; poll();
    };
  });

  $("tokAdd").onclick = ()=>{
    const rows = readTokens();
    rows.push({name:"NEW", inp:1, out:2, cur:"CNY"});
    fillTokens({date:TOK.date, rows});
  };
  $("tokSave").onclick = async ()=>{
    await fetch("/api/tokens", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({rows: readTokens(), date: TOK.date})});
    const s2 = await (await fetch("/api/state")).json();
    fillTokens(s2.tokens); refreshPreview(true);
  };
  $("tokReset").onclick = async ()=>{
    if(!confirm("恢复成内置的那份快照？当前的改动会丢掉。")) return;
    await fetch("/api/tokens", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({reset: true})});
    const s2 = await (await fetch("/api/state")).json();
    fillTokens(s2.tokens); refreshPreview(true);
  };

  $("priceAdd").onclick = ()=>{
    const arr = readPrices();
    arr.push({name:"NEW", value:"0", change:0});
    fillPrices(arr); save();
  };
  $("priceSave").onclick = save;

  $("btnClock").onclick = ()=> window.open("/clock", "_blank");
  $("btnGuide").onclick = ()=> window.open("/guide", "_blank");
  $("btnReload").onclick = ()=> { refreshPreview(true); poll(); location.reload(); };
  $("btnPrev").onclick = ()=> act("prev");
  $("btnNext").onclick = ()=> act("next");
  $("btnQuitTop").onclick = quitApp;
  $("btnQuit").onclick = quitApp;

  // 版本与更新
  $("verBadge").onclick = ()=> doCheck();
  $("updCheck").onclick = ()=> doCheck();
  $("updGo").onclick = doGo;
  $("updCancel").onclick = ()=>{ updAct("cancel").then(poll); };
  $("updPage").onclick = ()=>{
    const u = UPD || {}, info = u.info || {};
    window.open(info.page || ("https://github.com/" + REPO + "/releases"), "_blank");
  };
  $("updSave").onclick = async ()=>{
    const r = await updAct("save", {token: $("updToken").value.trim(), auto: $("updAuto").checked});
    $("updBox").className = "upd ok";
    $("updBox").textContent = r.ok
      ? ("已保存" + ($("updToken").value.trim() ? "（token 只存在本机）" : "（未填 token）") +
         "，重新点「检查更新」试试。")
      : ("保存失败：" + (r.error || "未知"));
  };
  $("btnPush").onclick = async ()=>{ await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({act:"push"})}); poll(); };
  $("btnPause").onclick = async ()=>{ await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({act:"toggle"})}); poll(); };
  $("btnRe").onclick = async ()=>{ await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({act:"reconnect"})}); poll(); };

  // 串口扫描 / 探测：插上 USB 线后点「扫描」，多了新口才说明能走线
  const KIND = {bt:"蓝牙", usb:"USB", other:"其他"};
  $("btnPorts").onclick = async ()=>{
    const box = $("port_list"), btn = $("btnPorts");
    btn.disabled = true; box.style.display = "block"; box.textContent = "扫描中…";
    try{
      const r = await (await fetch("/api/action", {method:"POST",
        headers:{"Content-Type":"application/json"}, body: JSON.stringify({act:"ports"})})).json();
      if(!r.ok){ box.textContent = r.error || "没找到串口"; return; }
      const cur = $("serial_port").value.trim();
      box.innerHTML = r.ports.map(p=>{
        const tag = KIND[p.kind] || p.kind;
        const extra = p.kind === "usb" ? " · 线" : (p.kind === "bt" ? " · 无线" : "");
        const mark = p.device === cur ? " ←当前" : "";
        return `<div class="portrow" data-p="${p.device}"><b>${p.device}</b>
          <span class="tagx">${tag}${extra}</span> ${p.description || ""}${mark}</div>`;
      }).join("");
      box.querySelectorAll(".portrow").forEach(el=>{
        el.onclick = ()=>{ $("serial_port").value = el.dataset.p; save(); box.querySelectorAll(".portrow").forEach(x=>x.style.background=""); el.style.background = "#1b2230"; };
      });
      const usb = r.ports.filter(p=>p.kind === "usb").length;
      box.insertAdjacentHTML("afterbegin",
        `<div style="color:${usb ? "#7fd4a0" : "#c9a227"}">` +
        (usb ? `发现 ${usb} 个 USB 串口。点一行填进「端口」，再点「探测」——有回包才算这条线能跑协议。`
             : "没有 USB 串口：插着线也不出现新口。这说明这个 USB 口只供电，控制和推图只能走蓝牙。") +
        `</div>`);
    }catch(e){ box.textContent = "扫描失败：" + e; }
    finally{ btn.disabled = false; }
  };
  $("btnProbe").onclick = async ()=>{
    const port = $("serial_port").value.trim(), box = $("port_res"), btn = $("btnProbe");
    if(!port) { box.style.display="block"; box.textContent = "先点「扫描」选一个端口。"; return; }
    btn.disabled = true; box.style.display = "block";
    box.style.color = "#9aa4b8"; box.textContent = `正在向 ${port} 发探针（最多 3 秒）…`;
    try{
      const r = await (await fetch("/api/action", {method:"POST",
        headers:{"Content-Type":"application/json"}, body: JSON.stringify({act:"probe", port})})).json();
      box.style.color = r.ok ? "#7fd4a0" : "#e07a7a";
      box.textContent = r.ok
        ? `${port} 有协议回包（${r.ms}ms）：${r.reply}`
        : `${port} 不通：${r.error || "无回包"}`;
      if(r.ok){
        $("transport").value = "serial"; togglePort(); save();
        box.textContent += "  —— 已切到串口通道，点「重连」即可。";
      }
    }catch(e){ box.style.color = "#e07a7a"; box.textContent = "探测失败：" + e; }
    finally{ btn.disabled = false; }
  };

  // 设备按键
  fillSelect($("keyAct"), Object.entries(KEYACTS));
  $("keyLearn").onclick = async ()=>{
    const r = await (await fetch("/api/learn", {method:"POST",
      headers:{"Content-Type":"application/json"}, body: JSON.stringify({act: $("keyAct").value})})).json();
    if(!r.ok) alert(r.error || "开始学习失败");
    poll();
  };
  $("keyClear").onclick = async ()=>{
    if(!confirm("清掉所有按键绑定？")) return;
    await fetch("/api/config", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({keymap:{}})});
    poll();
  };
  $("keys_on").addEventListener("change", ()=>{
    fetch("/api/config", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({keys_on: $("keys_on").checked})}).then(poll);
  });

  // 键盘 ← → 也能切卡片（焦点不在输入框里时）
  document.addEventListener("keydown", ev=>{
    const t = ev.target;
    if(t && /INPUT|SELECT|TEXTAREA/.test(t.tagName)) return;
    if(ev.key === "ArrowLeft") { ev.preventDefault(); act("prev"); }
    if(ev.key === "ArrowRight"){ ev.preventDefault(); act("next"); }
  });

  poll(); setInterval(poll, 1200);
}
boot();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    dash = None

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            self._send(200, page_html().encode("utf-8"), "text/html; charset=utf-8")
        elif p in ("/clock", "/clock.html"):
            self._send(200, clock_html().encode("utf-8"), "text/html; charset=utf-8")
        elif p in ("/setup", "/setup.html"):
            self._send(200, page_of("setup.html", "安装引导").encode("utf-8"),
                       "text/html; charset=utf-8")
        elif p in ("/guide", "/guide.html"):
            self._send(200, page_of("guide.html", "使用引导").encode("utf-8"),
                       "text/html; charset=utf-8")
        elif p == "/api/state":
            self._json(self.dash.state())
        elif p == "/api/update":
            self._json(self.dash.up_state())
        elif p == "/api/preview.png":
            lay = (parse_qs(urlparse(self.path).query).get("layout") or [None])[0]
            try:
                self._send(200, self.dash.preview_png(lay), "image/png")
            except Exception as e:
                self._json({"error": str(e)}, 500)
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        p = urlparse(self.path).path
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        d = self.dash
        if p == "/api/config":
            d.update_cfg(data)
            d.wake.set()
            self._json({"ok": True})
        elif p == "/api/action":
            act = data.get("act")
            if act == "toggle":
                d.paused = not d.paused
                d.note("已暂停" if d.paused else "已继续")
                if not d.paused:
                    d.wake.set()
            elif act == "push":
                ok, err = True, ""
                try:
                    d.push_frame()
                except Exception as e:
                    ok, err = False, f"{type(e).__name__}: {e}"
                    d.drop(err)
                d.wake.set()
                self._json({"ok": ok, "error": err})
                return
            elif act in ("next", "prev"):
                lay = d.step_layout(1 if act == "next" else -1, "网页按钮")
                self._json({"ok": True, "layout": lay})
                return
            elif act == "test":
                ok, err = True, ""
                try:
                    d.connect()
                    time.sleep(0.2)
                    d.push_frame()
                except Exception as e:
                    ok = False
                    err = friendly_error(f"{type(e).__name__}: {e}")
                    d.drop(f"{type(e).__name__}: {e}")
                d.wake.set()
                self._json({"ok": ok, "error": err, "transport": d.transport,
                            "bright": d.bright})
                return
            elif act == "ports":
                ports = mp.list_ports()
                self._json({"ok": bool(ports), "ports": ports,
                            "error": "" if ports else "没找到任何串口（USB 线插着也不出现新的口，就是设备只供电）"})
                return
            elif act == "probe":
                port = str(data.get("port") or "").strip()
                if not port:
                    self._json({"ok": False, "error": "先选一个端口"})
                    return
                r = mp.probe_port(port)
                if r.get("ok"):
                    d.note(f"USB/串口探测：{port} 有协议回包（{r['ms']}ms）", "ok")
                else:
                    d.note(f"USB/串口探测：{port} 没通", "err")
                self._json(r)
                return
            elif act == "bluetooth":
                if not IS_WIN:
                    self._json({"ok": False, "error": "这条只在 Windows 上有效"})
                    return
                try:
                    subprocess.Popen(["cmd", "/c", "start", "", "ms-settings:bluetooth"],
                                     close_fds=True)
                    self._json({"ok": True})
                except Exception as e:
                    self._json({"ok": False, "error": str(e)})
                return
            elif act in ("shortcut", "autostart"):
                ok, err, path = make_shortcut(autostart=(act == "autostart"))
                self._json({"ok": ok, "error": err, "path": path})
                return
            elif act == "reconnect":
                try:
                    d.connect()
                except Exception as e:
                    d.drop(f"连接失败: {e}")
                d.wake.set()
            elif act == "clock":
                # 时钟页面「投到 MiniToo」：切成大字时钟并立刻推一帧
                d.update_cfg({"layout": "clock", "mirror": False})
                ok, err = True, ""
                try:
                    d.push_frame()
                except Exception as e:
                    ok, err = False, f"{type(e).__name__}: {e}"
                    d.drop(err)
                d.wake.set()
                self._json({"ok": ok, "error": err})
                return
            elif act == "quit":
                d.paused = True
                d.stop.set()
                d.note("收到退出请求, 服务即将停止")
                try:
                    save_cfg(d.cfg)
                except Exception:
                    pass
                self._json({"ok": True, "bye": True})
                exit_service(self.server, d)
                return
            self._json({"ok": True, "paused": d.paused})
        elif p == "/api/learn":
            if data.get("cancel"):
                self._json(d.learn_cancel())
            else:
                self._json(d.learn_start(str(data.get("act") or "")))
        elif p == "/api/setup":
            new = {"setup_done": True}
            if data.get("layout"):
                new["layout"] = data.get("layout")
            for k in ("mac", "transport", "serial_port", "channel", "brightness"):
                if data.get(k) not in (None, ""):
                    new[k] = data.get(k)
            d.update_cfg(new)
            d.wake.set()
            self._json({"ok": True, "cfg": d.cfg})
        elif p == "/api/bg":
            try:
                b64 = data.get("data", "")
                if "," in b64:
                    b64 = b64.split(",", 1)[1]
                blob = base64.b64decode(b64)
                img = Image.open(io.BytesIO(blob)).convert("RGB")
                img.save(BG_PATH, format="PNG")
                d.note(f"背景图已更新 {img.size[0]}x{img.size[1]}")
                self._json({"ok": True})
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
        elif p == "/api/bright":
            try:
                level = int(data.get("level", d.cfg.get("brightness", 100)))
            except (TypeError, ValueError):
                level = 100
            if not d.link:
                self._json({"ok": False, "error": "还没连上设备", "bright": d.bright})
                return
            d._last_bright = level
            d.cfg["brightness"] = level
            save_cfg(d.cfg)
            # 点档位按钮要看到「设备回报多少」，拖动滑杆则不等回执（等会把推送卡住）
            b = d.send_brightness(level, data.get("channel"), read_ack=bool(data.get("test")))
            self._json({"ok": True, "bright": b})
        elif p == "/api/tokens":
            if data.get("reset"):
                try:
                    if os.path.exists(TOKEN_FILE):
                        os.remove(TOKEN_FILE)
                except OSError:
                    pass
                load_tokens()
                d.wake.set()
                self._json({"ok": True, "tokens": TOKEN})
                return
            rows = []
            for r in (data.get("rows") or [])[:80]:
                if not isinstance(r, dict):
                    continue
                name = str(r.get("name", "")).strip()
                if not name:
                    continue
                try:
                    inp = float(r.get("inp"))
                except (TypeError, ValueError):
                    continue
                try:
                    out = float(r["out"]) if r.get("out") not in (None, "") else None
                except (TypeError, ValueError):
                    out = None
                cur = "CNY" if str(r.get("cur", "USD")).upper() == "CNY" else "USD"
                rows.append({"name": name[:24], "inp": inp, "out": out, "cur": cur})
            t = save_tokens(rows, data.get("date"))
            d.wake.set()
            self._json({"ok": True, "tokens": t})
        elif p == "/api/update":
            act = str(data.get("act") or "state")
            if act == "check":
                self._json(d.up_check())
                return
            if act == "download":
                self._json(d.up_download())
                return
            if act == "cancel":
                self._json(d.up_cancel())
                return
            if act == "apply":
                r = d.up_apply()
                self._json(r)
                if r.get("restart"):
                    exit_service(self.server, d, delay=1.2)
                return
            if act == "save":
                d.update_cfg({"update_token": str(data.get("token") or ""),
                              "update_auto": data.get("auto")})
                self._json({"ok": True,
                            "update_token": d.cfg.get("update_token", ""),
                            "update_auto": d.cfg.get("update_auto", True)})
                return
            self._json(d.up_state())
        else:
            self._send(404, b"not found", "text/plain")

    def _safe_push(self):
        try:
            self.dash.push_frame()
        except Exception as e:
            self.dash.drop(f"{type(e).__name__}: {e}")


IS_WIN = os.name == "nt"


def _launch_target():
    """快捷方式要指向谁：exe 版就是自己，源码版是 pythonw + 脚本。"""
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable), "", HERE
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = sys.executable
    return pyw, '"{0}"'.format(os.path.join(HERE, "minitoo_web.py")), HERE


def make_shortcut(autostart=False):
    """桌面快捷方式 / 开机启动项。返回 (ok, error, path)。"""
    if not IS_WIN:
        return False, "只在 Windows 上支持", ""
    target, args, work = _launch_target()
    icon = target if target.lower().endswith(".exe") else sys.executable
    name = "MiniToo看板.lnk" if autostart else "MiniToo 看板.lnk"
    folder = "Startup" if autostart else "Desktop"
    ps = ("$d=[Environment]::GetFolderPath('{f}');"
          "$p=Join-Path $d '{n}';"
          "$w=New-Object -ComObject WScript.Shell;"
          "$s=$w.CreateShortcut($p);"
          "$s.TargetPath='{t}';"
          "$s.Arguments='{a}';"
          "$s.WorkingDirectory='{c}';"
          "$s.IconLocation='{i},0';"
          "$s.Description='MiniToo 副屏看板';"
          "$s.Save();Write-Output $p"
          ).format(f=folder, n=name, t=target, a=args, c=work, i=icon)
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                            "-Command", ps],
                           capture_output=True, text=True, timeout=25,
                           creationflags=0x08000000)
        if r.returncode != 0:
            return False, (r.stderr or r.stdout or "PowerShell 出错").strip()[:200], ""
        return True, "", (r.stdout or "").strip()
    except Exception as e:
        return False, "{0}: {1}".format(type(e).__name__, e), ""


def exit_service(srv, dash=None, delay=0.8):
    """真正结束看板：先让 HTTP 响应发完，再关 socket。

    只 shutdown() 时, --noconsole 打包出来的进程可能留着不走（浏览器挂着
    长连接 / 线程池没散），所以最后用 os._exit 兜底。"""
    def _bye():
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass
        try:
            if dash is not None and dash.link:
                dash.link.close()
        except Exception:
            pass
        time.sleep(delay)
        os._exit(0)
    threading.Thread(target=_bye, daemon=True).start()


def auto_check_update(dash, min_gap=6 * 3600):
    """启动后静默查一次：默认开、同一次检查日间隔 6 小时。
    有没有新版都只写日志，不弹任何东西，不打断用屏。"""
    try:
        if not dash.cfg.get("update_auto"):
            return
        if time.time() - float(dash.cfg.get("update_last") or 0) < min_gap:
            return
        dash.up_check(silent=True)
    except Exception:
        pass


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def running_instance(port: int):
    """若该端口上已是本看板服务, 返回 {port, version, setup_done}; 否则 None。

    只认 /api/state 能解析出 cfg 的响应 —— 别的 http.server 会返回 HTML 目录页。
    """
    if not port_in_use(port):
        return None
    try:
        with urlreq.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=0.8) as r:
            data = json.loads(r.read().decode("utf-8"))
        if isinstance(data, dict) and "cfg" in data and "frames" in data:
            return {"port": port,
                    "version": str(data.get("version") or ""),
                    "setup_done": bool((data.get("cfg") or {}).get("setup_done"))}
    except Exception:
        pass
    return None


def _ver_lt(a, b):
    """a 比 b 旧? 解析不出来也算旧（老版本连 version 字段都没有）。"""
    ka, kb = mu.ver_key(a), mu.ver_key(b)
    if not ka or not kb:
        return True
    n = max(len(ka), len(kb))
    return ka + (0,) * (n - len(ka)) < kb + (0,) * (n - len(kb))


def _wait_port_free(port, tries=24, gap=0.25):
    for _ in range(tries):
        if not port_in_use(port):
            return True
        time.sleep(gap)
    return not port_in_use(port)


def _port_owner_pid(port):
    """谁在 LISTEN 这个端口。拿不到(权限/平台)就返回 None。

    psutil.net_connections() 在 macOS 上要 root、Windows 上也可能撞到受保护进程
    直接抛 AccessDenied，所以再退一层系统命令（netstat / lsof）。
    """
    try:
        import psutil
        for c in psutil.net_connections(kind="inet"):
            try:
                if c.laddr and c.laddr.port == port and c.status == psutil.CONN_LISTEN and c.pid:
                    return c.pid
            except Exception:
                continue
    except Exception:
        pass

    try:
        if IS_WIN:
            out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True,
                                 text=True, timeout=8,
                                 creationflags=0x08000000).stdout
            tag = ":{0}".format(port)
            for line in out.splitlines():
                parts = line.split()
                # 只看 LISTEN：本地地址是我们这个端口，外部地址是通配(0.0.0.0:0)。
                # 不去匹配 "LISTENING" 字样——某些语言的 Windows 会把状态名本地化。
                if len(parts) >= 5 and parts[0].upper() == "TCP" \
                        and parts[1].endswith(tag) \
                        and parts[2] in ("0.0.0.0:0", "[::]:0", "*:*", "[::1]:0") \
                        and parts[-1].isdigit():
                    return int(parts[-1])
        else:
            out = subprocess.run(["lsof", "-ti", "tcp:{0}".format(port), "-sTCP:LISTEN"],
                                 capture_output=True, text=True, timeout=8).stdout
            for line in out.split():
                return int(line)
    except Exception:
        pass
    return None


def stop_stale(port: int) -> bool:
    """把占着端口的旧版看板请走: 先礼貌发 quit, 不走再结束占端口的进程。

    onefile 打包的 exe 其实是「引导进程 + 子进程」两个同名进程, 子进程才是
    服务本体 —— 所以收进程时要**排除自己和自己的父进程**, 否则新版会把自己
    的引导进程干掉（临时目录不清理）。源码版同名进程一堆, 一律不动手。
    """
    try:
        req = urlreq.Request(f"http://127.0.0.1:{port}/api/action",
                             data=json.dumps({"act": "quit"}).encode("utf-8"),
                             headers={"Content-Type": "application/json"})
        urlreq.urlopen(req, timeout=1.2).read()
        print("已请求旧版退出", flush=True)
    except Exception:
        pass
    if _wait_port_free(port, tries=12):
        return True

    if not getattr(sys, "frozen", False):
        return _wait_port_free(port, tries=4)

    try:
        import psutil
        me, par = os.getpid(), os.getppid()
        mine = os.path.basename(sys.executable).lower()
        targets = set()

        owner = _port_owner_pid(port)
        if owner and owner not in (me, par):
            targets.add(owner)
        if not targets:                       # 拿不到端口属主时退回同名进程
            if mine.startswith("python"):
                # 源码运行: 同名进程全是用户的 python, 绝不能按名字乱杀
                print("拿不到端口属主，源码模式不结束进程", flush=True)
            else:
                for p in psutil.process_iter(["pid", "name"]):
                    try:
                        if p.pid not in (me, par) and (p.info.get("name") or "").lower() == mine:
                            targets.add(p.pid)
                    except Exception:
                        continue
        for pid in list(targets):             # 连同它的引导父进程一起收
            try:
                pp = psutil.Process(pid).ppid()
                if pp and pp not in (me, par) and \
                        (psutil.Process(pp).name() or "").lower() == mine:
                    targets.add(pp)
            except Exception:
                continue
        for pid in sorted(targets):
            try:
                print(f"结束旧进程 pid={pid}", flush=True)
                psutil.Process(pid).terminate()
            except Exception as e:
                print(f"结束 pid={pid} 失败: {e}", flush=True)
    except Exception as e:
        print(f"结束旧进程失败: {e}", flush=True)
    return _wait_port_free(port)


def _entry_url(info):
    """已有实例该给哪个页面: 1.3.0 以前没有 /setup, 别把人甩到 404。"""
    tail = "" if info.get("setup_done") else "setup"
    if tail and _ver_lt(info.get("version") or "", "1.3.0"):
        tail = ""
    return "http://127.0.0.1:{0}/{1}".format(info["port"], tail)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=17865)
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--setup", action="store_true", help="打开安装引导")
    a = ap.parse_args()

    # 已经在跑: 同版本就开浏览器复用; 旧版占着端口就先把它请走再自己起。
    # （老版本没有 /setup 路由，直接把浏览器甩过去就是一片 "not found"）
    live = running_instance(a.port)
    if live:
        ver = live.get("version") or "未知"
        if _ver_lt(ver, APP_VERSION):
            print(f"端口 {a.port} 上还跑着旧版 {ver}，正在结束它", flush=True)
            if stop_stale(a.port):
                live = None
            else:
                print("旧版没能结束，改用它的页面（可在任务管理器结束 MiniTooDashboard.exe）",
                      flush=True)
        elif _ver_lt(APP_VERSION, ver):
            print(f"已有更新版本 {ver} 在运行，交给它", flush=True)
    if live:
        url = _entry_url(live)
        print(f"服务已在运行: {url}", flush=True)
        if not a.no_open:
            webbrowser.open(url)
        return

    try:
        import psutil
        psutil.cpu_percent(interval=0.15)   # 预热: 首次必须阻塞采一次
        _last_cpu[0] = time.monotonic()
    except ImportError:
        print("提示: 未装 psutil, 只显示时间日期 (python -m pip install psutil)")

    dash = Dash(load_cfg())
    Handler.dash = dash
    th = threading.Thread(target=dash.loop, daemon=True)
    th.start()
    # 首屏先让设备跑起来, 4 秒后再静默查一次新版, 不抢带宽也不打断推送
    threading.Timer(4.0, lambda: auto_check_update(dash)).start()

    port = a.port
    # 端口预检: Windows 下 allow_reuse_address 会让两个进程绑同一端口而不报错,
    # 请求会被另一方抢走, 所以先探测再绑定。
    for _ in range(30):
        if not port_in_use(port):
            break
        port += 1
    srv = None
    for _ in range(10):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            port += 1
    if srv is None:
        raise SystemExit("找不到可用端口, 用 --port 指定")

    url = f"http://127.0.0.1:{port}/"
    # 首次运行（或 --setup）先走安装引导，老用户直接进看板
    first = a.setup or not dash.cfg.get("setup_done")
    entry = url + "setup" if first else url
    print(f"MiniToo 看板服务已启动: {url}", flush=True)
    print("  浏览器里可以改布局/配色/间隔/亮度, 改完自动推送。Ctrl+C 停止。", flush=True)
    if first:
        print("  首次运行: 已打开安装引导 (/setup)，走完就开始用。", flush=True)
    if not a.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(entry)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        dash.stop.set()
        if dash.link:
            try:
                dash.link.close()
            except Exception:
                pass
        srv.server_close()
        print("服务已退出", flush=True)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        import traceback
        traceback.print_exc()
        sys.stderr.flush()
        raise
