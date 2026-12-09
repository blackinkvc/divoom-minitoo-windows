#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MiniToo 副屏看板 · 浏览器设置版

起一个本地服务, 浏览器里配置看板并实时推送到 160x128 副屏。

  python minitoo_web.py              # 起服务并自动打开浏览器
  python minitoo_web.py --no-open    # 只起服务
  python minitoo_web.py --port 9000

也可以在浏览器里传背景图、调亮度、换布局, 改完立刻重推。
传输走已验证通道: RFCOMM channel 1 (0x8B + JPEG 容器)。
"""
import argparse
import base64
import io
import json
import os
import socket
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import request as urlreq
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFont, ImageOps

import minitoo_push as mp

W, H = 160, 128
# 打包成 exe 后 __file__ 指向临时解压目录, 数据必须落到 exe 旁边或 LOCALAPPDATA
if getattr(sys, "frozen", False):
    HERE = os.path.dirname(os.path.abspath(sys.executable))
else:
    HERE = os.path.dirname(os.path.abspath(__file__))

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
MAX_JPEG = 15500

FONT_PATHS = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\Deng.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    r"C:\Windows\Fonts\segoeui.ttf",
]
_fonts = {}


def font(size):
    if size not in _fonts:
        f = None
        for p in FONT_PATHS:
            if os.path.exists(p):
                try:
                    f = ImageFont.truetype(p, size)
                    break
                except OSError:
                    continue
        _fonts[size] = f or ImageFont.load_default()
    return _fonts[size]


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

DEFAULT_CFG = {
    "layout": "standard",          # standard | clock | minimal | wall
    "theme": "dark",
    "interval": 2.0,
    "brightness": 100,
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
}

CFG_KEYS = set(DEFAULT_CFG.keys())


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


# ---------------- 渲染 ----------------
def render(cfg, snap, now=None):
    th = THEMES.get(cfg["theme"], THEMES["dark"])
    now = now or datetime.now()
    im = _bg_layer(cfg) or Image.new("RGB", (W, H), th["bg"])
    g = ImageDraw.Draw(im)
    lay = cfg.get("layout", "standard")
    ms = metrics_of(cfg, snap)

    if lay == "clock":
        t = _time_str(cfg, now)
        g.text((80, 48), t, font=font(28 if cfg["show_sec"] else 42), fill=th["fg"], anchor="mm")
        if cfg["show_date"]:
            ds = now.strftime("%m/%d")
            if cfg["show_week"]:
                ds += " 周" + "一二三四五六日"[now.weekday()]
            g.text((80, 84), ds, font=font(12), fill=th["sub"], anchor="mm")
        _footer(g, cfg, th, snap, 108)

    elif lay == "minimal":
        t = _time_str(cfg, now)
        g.text((80, 56), t, font=font(26 if cfg["show_sec"] else 44), fill=th["fg"], anchor="mm")
        if cfg["show_date"]:
            ds = now.strftime("%m/%d")
            if cfg["show_week"]:
                ds += " 周" + "一二三四五六日"[now.weekday()]
            g.text((80, 90), ds, font=font(11), fill=th["sub"], anchor="mm")
        if (cfg.get("custom_text") or "").strip():
            _footer(g, cfg, th, snap, 108)

    elif lay == "wall":
        g.text((7, 3), _time_str(cfg, now), font=font(12), fill=th["fg"])
        if cfg["show_date"]:
            ds = now.strftime("%m/%d")
            if cfg["show_week"]:
                ds += " 周" + "一二三四五六日"[now.weekday()]
            g.text((153, 4), ds, font=font(9), fill=th["sub"], anchor="ra")
        g.line([(0, 18), (W, 18)], fill=th["line"])
        cells = list(ms[:4])
        while len(cells) < 4:
            cells.append(("TIME", None, th["fg"]))
        for i, (label, pct, col) in enumerate(cells):
            cx, cy = (0, 20) if i == 0 else (80, 20) if i == 1 else (0, 74) if i == 2 else (80, 74)
            g.text((cx + 7, cy + 4), label, font=font(9), fill=th["sub"])
            if pct is None:
                g.text((cx + 7, cy + 15), now.strftime("%H:%M"), font=font(20), fill=th["fg"])
                continue
            g.text((cx + 7, cy + 14), f"{int(pct)}", font=font(26), fill=col)
            nw = g.textlength(f"{int(pct)}", font=font(26))
            g.text((cx + 10 + nw, cy + 27), "%", font=font(10), fill=th["sub"])
            _bar(g, cx + 7, cy + 45, 66, 5, pct / 100, col, th["bar"])

    else:  # standard
        if not ms:
            t = _time_str(cfg, now)
            g.text((80, 56), t, font=font(26 if cfg["show_sec"] else 42), fill=th["fg"], anchor="mm")
            if cfg["show_date"]:
                g.text((80, 90), now.strftime("%m/%d"), font=font(11), fill=th["sub"], anchor="mm")
            _footer(g, cfg, th, snap, 108)
        else:
            sec = cfg["show_sec"]
            g.text((6, 2), _time_str(cfg, now), font=font(21 if sec else 28), fill=th["fg"])
            if cfg["show_date"]:
                g.text((153, 6), now.strftime("%m/%d"), font=font(9 if sec else 11),
                       fill=th["sub"], anchor="ra")
            if cfg["show_week"]:
                g.text((153, 20), "周" + "一二三四五六日"[now.weekday()], font=font(9 if sec else 11),
                       fill=th["sub"], anchor="ra")
            g.line([(0, 42), (W, 42)], fill=th["line"])
            y = 48
            for label, pct, col in ms[:3]:
                g.text((5, y + 1), label, font=font(9), fill=th["sub"])
                g.text((33, y + 1), f"{int(pct):3d}%", font=font(9), fill=th["fg"])
                _bar(g, 68, y + 3, 86, 8, pct / 100, col, th["bar"])
                y += 17
            g.line([(0, 104), (W, 104)], fill=th["line"])
            _footer(g, cfg, th, snap, 108)
    return im


def _footer(g, cfg, th, snap, y):
    txt = (cfg.get("custom_text") or "").strip()
    if not txt:
        txt = "● LIVE"
    col = th["sub"] if cfg.get("custom_text") else th["c_cpu"]
    if not cfg.get("custom_text"):
        txt = "LIVE"
        g.ellipse([5, y + 3, 12, y + 10], fill=th["c_cpu"])
        g.text((16, y), txt, font=font(9), fill=col)
    else:
        g.text((5, y), txt[:16], font=font(9), fill=th["fg"])
    if snap.get("bat") is not None and snap.get("bat_chg"):
        g.text((153, y), "CHG", font=font(9), fill=th.get("c_disk"), anchor="ra")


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

    # -- 日志 --
    def note(self, msg, kind="info"):
        self.log.appendleft({"t": datetime.now().strftime("%H:%M:%S"), "msg": msg, "kind": kind})

    # -- 配置 --
    def update_cfg(self, new):
        with self.lock:
            for k, v in new.items():
                if k not in CFG_KEYS:
                    continue
                if k == "interval":
                    v = max(1.0, min(60.0, float(v)))
                elif k == "brightness":
                    v = max(0, min(100, int(v)))
                elif k == "quality":
                    v = max(25, min(95, int(v)))
                elif k == "metrics":
                    v = [m for m in v if m in ORDER] if isinstance(v, list) else []
                    v = [m for m in ORDER if m in v]
                elif k == "custom_text":
                    v = str(v)[:20]
                elif k == "transport":
                    v = v if v in ("rfcomm", "serial") else "rfcomm"
                self.cfg[k] = v
            cfg = dict(self.cfg)
        self.wake.set()
        if cfg["brightness"] != self.cfg.get("_last_bright"):
            self.cfg["_last_bright"] = cfg["brightness"]
            self.send_brightness(cfg["brightness"])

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
        self.note(f"已连接 · {self.transport}", "ok")
        self.error = None
        self.send_brightness(cfg["brightness"])

    def send_brightness(self, level):
        with self._push_lock:
            if not self.link:
                return
            try:
                self.link.send(mp.packet(0x32, bytes([int(level)])))
                time.sleep(0.25)
            except Exception as e:
                self.error = f"亮度设置失败: {e}"

    def drop(self, why):
        self.error = why
        self.note(why, "err")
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
            self.snap = collect()
            img = render(cfg, self.snap)
            jpeg = encode(img, cfg["quality"])
            t0 = time.monotonic()
            r = mp.push(self.link, [jpeg], 60000, 10, False)
            r["ms"] = round((time.monotonic() - t0) * 1000)
            r["at"] = datetime.now().strftime("%H:%M:%S")
            self.frames += 1
            self.last = r
            self.error = None
            self.log.appendleft({"t": r["at"],
                                 "msg": f"推送 {r['size']}B · 上传 {r['ms']}ms · 重传 {r['retx']}",
                                 "kind": "ok"})
            return r

    def preview_png(self):
        with self.lock:
            cfg = dict(self.cfg)
        return png_of(render(cfg, self.snap))

    def state(self):
        with self.lock:
            cfg = {k: v for k, v in self.cfg.items() if not k.startswith("_")}
        return {"cfg": cfg, "paused": self.paused,
                "connected": self.link is not None, "transport": self.transport,
                "frames": self.frames, "last": self.last, "error": self.error,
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
            wait = max(0.2, cfg["interval"] - (time.monotonic() - t0))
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
.app{display:grid;grid-template-columns:344px minmax(0,1fr);gap:14px;padding:14px;min-height:100vh;max-width:1180px;margin:0 auto}
.card{background:#141821;border:1px solid #242a37;border-radius:14px;padding:14px}
.card+.card{margin-top:14px}
h3{margin:0 0 10px;font-size:12px;letter-spacing:.08em;color:#8b93a7;font-weight:600;text-transform:uppercase}
.screen{background:#000;border-radius:10px;padding:6px;display:flex;justify-content:center;border:1px solid #242a37}
#preview{width:320px;height:256px;image-rendering:pixelated;display:block;border-radius:6px}
.meta{display:flex;justify-content:space-between;color:#6c7486;font-size:11px;margin-top:8px}
.status{margin-top:10px;padding:8px 10px;border-radius:8px;background:#10141c;border:1px solid #222836;font-size:12px;color:#a9b1c3}
.status b{color:#e6e8ee;font-weight:600}
.status.err{border-color:#4a2430;background:#1c1216;color:#ffb0bd}
.btns{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin-top:10px}
button{cursor:pointer;border:1px solid #2b3343;background:#1a1f2b;color:#dfe3ec;border-radius:9px;
  padding:8px 4px;font-size:12px;font-family:inherit;transition:.15s}
button:hover{background:#222836;border-color:#3a4460}
button.primary{background:#1d6fe0;border-color:#2b82ff;color:#fff}
button.primary:hover{background:#2580f0}
button.on{background:#3a2130;border-color:#6b3040;color:#ffb0bd}
button.danger{color:#a9b1c3}
button.danger:hover{background:#3a2028;border-color:#6b3444;color:#ffb0bd}
.log{height:176px;overflow:auto;font:11px/1.6 ui-monospace,Consolas,monospace;color:#8b93a7}
.log div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.log .ok{color:#69d69b}.log .err{color:#ff8f9f}
.log .t{color:#5a6070;margin-right:6px}
.sec{margin-bottom:14px}
.sec:last-child{margin-bottom:0}
.row{display:flex;align-items:center;gap:10px;margin:7px 0}
.row label{flex:0 0 62px;color:#9aa2b4;font-size:12px}
.row.col{align-items:flex-start;flex-direction:column;gap:6px}
select,input[type=text],input[type=number]{flex:1;min-width:0;background:#0d1118;border:1px solid #262d3b;color:#dfe3ec;
  border-radius:8px;padding:6px 8px;font:inherit;font-size:12px;outline:none}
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
</style>
</head>
<body>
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
        <div class="hint">点选要显示的指标（标准布局取前 3 个，指标墙最多 4 个）</div>
        <div class="row" style="margin-top:12px"><label>时钟</label>
          <label class="switch"><input type="checkbox" id="show_sec"/> 显示秒</label>
        </div>
        <div class="row"><label>日期</label>
          <label class="switch"><input type="checkbox" id="show_date"/> 显示日期</label>
          <label class="switch"><input type="checkbox" id="show_week"/> 星期</label>
        </div>
      </div>

      <div class="card sec">
        <h3>刷新</h3>
        <div class="row"><label>间隔</label><input type="range" id="interval" min="1" max="30" step="0.5"/><span class="val" id="interval_v"></span></div>
        <div class="row"><label>亮度</label><input type="range" id="brightness" min="0" max="100" step="5"/><span class="val" id="brightness_v"></span></div>
        <div class="row"><label>画质</label><input type="range" id="quality" min="30" max="90" step="5"/><span class="val" id="quality_v"></span></div>
      </div>

      <div class="card sec">
        <h3>传输</h3>
        <div class="row"><label>通道</label>
          <select id="transport">
            <option value="rfcomm">蓝牙 RFCOMM ch1（推荐）</option>
            <option value="serial">串口 COM</option>
          </select>
        </div>
        <div class="row" id="row_port"><label>端口</label><input type="text" id="serial_port" placeholder="COM4"/></div>
        <div class="row"><label>设备 MAC</label><input type="text" id="mac"/></div>
        <div class="hint">改通道后点「重连」生效</div>
      </div>
    </div>
    <footer>改动会自动保存并立即重推 · 建议保持本页开着</footer>
  </main>
</div>
<script>
const $ = id => document.getElementById(id);
const LAYOUTS = [["standard","标准（时间+指标）"],["clock","大字时钟"],["minimal","极简"],["wall","指标墙 2×2"]];
const THEMES = [["dark","暗黑"],["ocean","深海"],["amber","暖橙"],["mono","纯黑"],["light","浅色"]];
const METRICS = [["cpu","CPU"],["mem","内存"],["disk","磁盘"],["bat","电量"]];
let cfg = {}, dirty_tm = null, lastPng = 0;

function fillSelect(el, arr){ el.innerHTML = arr.map(([v,t])=>`<option value="${v}">${t}</option>`).join(""); }

function fillMetrics(on){
  $("metrics").innerHTML = METRICS.map(([v,t])=>
    `<div class="chip${on.includes(v)?" on":""}" data-m="${v}">${t}</div>`).join("");
  $("metrics").querySelectorAll(".chip").forEach(c=>c.onclick=()=>{ c.classList.toggle("on"); save(); });
}

function apply(c){
  $("layout").value = c.layout; $("theme").value = c.theme;
  $("interval").value = c.interval; $("brightness").value = c.brightness; $("quality").value = c.quality;
  $("show_sec").checked = !!c.show_sec; $("show_date").checked = !!c.show_date; $("show_week").checked = !!c.show_week;
  $("custom_text").value = c.custom_text || "";
  $("transport").value = c.transport; $("serial_port").value = c.serial_port || "COM4";
  $("mac").value = c.mac; $("bg").checked = !!c.bg;
  fillMetrics(c.metrics || []);
  syncVals(); togglePort();
}

function syncVals(){
  $("interval_v").textContent = Number($("interval").value).toFixed(1) + "s";
  $("brightness_v").textContent = $("brightness").value + "%";
  $("quality_v").textContent = $("quality").value;
}
function togglePort(){ $("row_port").style.display = $("transport").value === "serial" ? "flex" : "none"; }

function collect(){
  return {
    layout: $("layout").value, theme: $("theme").value,
    interval: parseFloat($("interval").value), brightness: parseInt($("brightness").value),
    quality: parseInt($("quality").value), transport: $("transport").value,
    serial_port: $("serial_port").value.trim() || "COM4", mac: $("mac").value.trim(),
    show_sec: $("show_sec").checked, show_date: $("show_date").checked, show_week: $("show_week").checked,
    custom_text: $("custom_text").value,
    bg: $("bg").checked,
    metrics: [...$("metrics").querySelectorAll(".chip.on")].map(e=>e.dataset.m)
  };
}

let saveTm = null;
function save(){
  clearTimeout(saveTm);
  saveTm = setTimeout(async ()=>{
    syncVals();
    await fetch("/api/config", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify(collect())});
    refreshPreview(true);
  }, 220);
}

async function refreshPreview(force){
  const now = Date.now();
  if(!force && now - lastPng < 900) return;
  lastPng = now;
  const img = $("preview");
  img.src = "/api/preview.png?t=" + now;
}

function renderStatus(s){
  const box = $("status");
  $("frames").textContent = "帧 " + s.frames;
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
  const lg = $("log");
  lg.innerHTML = (s.log||[]).map(e=>`<div class="${e.kind}"><span class="t">${e.t}</span>${e.msg}</div>`).join("");
}

async function poll(){
  try{
    const s = await (await fetch("/api/state")).json();
    renderStatus(s);
    refreshPreview(false);
  }catch(e){}
}

async function boot(){
  fillSelect($("layout"), LAYOUTS); fillSelect($("theme"), THEMES);
  const s = await (await fetch("/api/state")).json();
  cfg = s.cfg; apply(cfg); renderStatus(s);
  ["layout","theme","show_sec","show_date","show_week","transport","bg"].forEach(id=>{
    $(id).addEventListener("change", ()=>{ if(id==="transport") togglePort(); save(); });
  });
  ["interval","brightness","quality"].forEach(id=>{
    $(id).addEventListener("input", syncVals);
    $(id).addEventListener("change", save);
  });
  ["custom_text","serial_port","mac"].forEach(id=>$(id).addEventListener("input", save));

  $("bgfile").addEventListener("change", async ev=>{
    const f = ev.target.files[0]; if(!f) return;
    const b64 = await new Promise(r=>{ const fr = new FileReader(); fr.onload=()=>r(fr.result); fr.readAsDataURL(f); });
    await fetch("/api/bg", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({data:b64})});
    $("bg").checked = true; save(); refreshPreview(true);
  });

  $("btnPush").onclick = async ()=>{ await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({act:"push"})}); poll(); };
  $("btnPause").onclick = async ()=>{ await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({act:"toggle"})}); poll(); };
  $("btnRe").onclick = async ()=>{ await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({act:"reconnect"})}); poll(); };
  $("btnQuit").onclick = async ()=>{
    if(!confirm("退出后副屏会停在最后一帧，需要重新双击快捷方式才能恢复推送。确定退出？")) return;
    await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({act:"quit"})});
    document.body.innerHTML = '<div style="display:flex;height:100vh;align-items:center;justify-content:center;'
      + 'flex-direction:column;gap:10px;color:#8b93a7;font-size:14px">'
      + '<div style="font-size:18px;color:#e6e8ee">服务已退出</div>'
      + '<div>可以关掉这个页面了。重新双击桌面快捷方式即可再次启用。</div></div>';
  };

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
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif p == "/api/state":
            self._json(self.dash.state())
        elif p == "/api/preview.png":
            try:
                self._send(200, self.dash.preview_png(), "image/png")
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
                d.wake.set()
                threading.Thread(target=self._safe_push, daemon=True).start()
            elif act == "reconnect":
                try:
                    d.connect()
                except Exception as e:
                    d.drop(f"连接失败: {e}")
                d.wake.set()
            elif act == "quit":
                d.paused = True
                d.note("收到退出请求, 服务即将停止")
                self._json({"ok": True, "bye": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            self._json({"ok": True, "paused": d.paused})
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
        else:
            self._send(404, b"not found", "text/plain")

    def _safe_push(self):
        try:
            self.dash.push_frame()
        except Exception as e:
            self.dash.drop(f"{type(e).__name__}: {e}")


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def running_instance(port: int):
    """若该端口上已是本看板服务, 返回其 URL; 否则 None。

    只认 /api/state 能解析出 cfg 的响应 —— 别的 http.server 会返回 HTML 目录页。
    """
    if not port_in_use(port):
        return None
    try:
        with urlreq.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=0.8) as r:
            data = json.loads(r.read().decode("utf-8"))
        if isinstance(data, dict) and "cfg" in data and "frames" in data:
            return f"http://127.0.0.1:{port}/"
    except Exception:
        pass
    return None


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=17865)
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()

    # 已经在跑: 直接开浏览器, 不再起第二个实例
    live = running_instance(a.port)
    if live:
        print(f"服务已在运行: {live}", flush=True)
        if not a.no_open:
            webbrowser.open(live)
        return

    try:
        import psutil
        psutil.cpu_percent(interval=0.15)   # 预热: 首次必须阻塞采一次
        _last_cpu[0] = time.monotonic()
    except ImportError:
        print("提示: 未装 psutil, 只显示时间日期 (python -m pip install psutil)")

    dash = Dash(DEFAULT_CFG)
    Handler.dash = dash
    th = threading.Thread(target=dash.loop, daemon=True)
    th.start()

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
    print(f"MiniToo 看板服务已启动: {url}", flush=True)
    print("  浏览器里可以改布局/配色/间隔/亮度, 改完自动推送。Ctrl+C 停止。", flush=True)
    if not a.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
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
