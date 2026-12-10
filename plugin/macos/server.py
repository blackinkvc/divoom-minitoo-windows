#!/usr/bin/env python3
"""Divoom MiniToo 副屏插件服务（端口 8788）。

- 多卡片：sysmon 系统监控 / clock 大时钟 / price 价格牌
- 点卡片即切：切换后立刻推一帧到设备
- /api/screen.png 返回「此刻设备上显示的那张图」，中台 iframe 定时刷新即为回显
- 推送链路复用已打通的 core/dv（蓝牙 RFCOMM SPP），不碰 BLE/WiFi

只写自己 data 目录里的 state.json，不写中台其它数据。
"""
import csv
import io
import json
import os
import struct
import subprocess
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import psutil
from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------- 路径与常量
HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("MOSHAN_DIVOOM_DIR") or "~/.divoom-minitoo").expanduser()
DATA.mkdir(parents=True, exist_ok=True)
STATE_FILE = DATA / "state.json"
SCREEN_FILE = DATA / "screen.png"
RAW_FILE = Path("/tmp/minitoo-plugin-live.raw")

LOG = Path("/tmp/divoom-send.log")
FIFO = Path("/tmp/divoom.fifo")          # 蓝牙 daemon 的入口，没有它就发不出去


def _has_dv(p: Path) -> bool:
    return (p / "core" / "dv").exists()


def find_toolkit() -> Path:
    """定位外部的蓝牙工具包（含 core/dv 的那个目录）。

    工具包不在本仓库内（其许可限制见 NOTICE.md），因此这里只做探测，不做分发。
    顺序：环境变量 DIVOOM_TOOLKIT → 从插件目录向上三层找同级/同名克隆 → 家目录。
    都找不到就返回一个占位路径，插件仍可运行，只是推不了设备。
    """
    env = os.environ.get("DIVOOM_TOOLKIT", "").strip()
    if env:
        return Path(env).expanduser()

    bases = [HERE.parent, HERE.parent.parent, HERE.parent.parent.parent,
             Path.home(), Path.home() / "Documents"]
    for base in bases:
        if _has_dv(base):
            return base
        for name in ("divoom-minitoo", "divoom-minitoo-main", "divoom-minitoo-toolkit"):
            c = base / name
            if _has_dv(c):
                return c
            nested = c / "divoom-minitoo-main"      # 克隆里再套一层解压目录
            if _has_dv(nested):
                return nested
    return Path.home() / "divoom-minitoo"


TOOLKIT = find_toolkit()
DV = TOOLKIT / "core/dv"
DEV_CONF = TOOLKIT / "core/daemon.conf"

MAC_FALLBACK = os.environ.get("DIVOOM_MAC", "")


def _read_mac() -> str:
    """设备 MAC：环境变量优先，其次工具包里的 daemon.conf。"""
    if MAC_FALLBACK:
        return MAC_FALLBACK
    try:
        t = DEV_CONF.read_text(encoding="utf-8").strip()
        if t:
            return t.splitlines()[0].strip()
    except Exception:
        pass
    return ""


MAC = _read_mac()
DAEMON_RETRY = 90.0      # 拉起守护进程失败后，隔这么久再试
ONESHOT_GAP = 45.0       # 一次性连接兜底的最小间隔（每次都会重连，别太勤）
SKIP = "__skip__"        # 还没到重试时间，不算错误
# llmcost 插件的最新价格快照（每天更新）
TOKEN_CSV_DIR = Path.home() / "Documents/AI项目/13-算价/data/snapshots"

WIDTH, HEIGHT = 160, 128
FONT_REG = "/System/Library/Fonts/Supplemental/Andale Mono.ttf"
FONT_BOLD = "/System/Library/Fonts/SFNSMono.ttf"
BG = (12, 16, 22)
FG = (230, 238, 245)
DIM = (110, 128, 145)
ACCENT = (90, 220, 200)
BAR_BG = (38, 48, 60)
C_CPU, C_MEM, C_DSK = (255, 120, 90), (120, 200, 255), (180, 130, 255)
UP, DOWN, FLAT = (90, 220, 150), (255, 110, 100), (150, 160, 175)
WEEK = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]

CARDS = [
    {"id": "sysmon", "name": "系统监控", "desc": "时钟 / CPU / 内存 / 磁盘 / 网速"},
    {"id": "clock", "name": "大时钟", "desc": "复古翻页时钟 + 日期星期"},
    {"id": "price", "name": "价格牌", "desc": "自选价格轮播（可编辑）"},
    {"id": "token", "name": "Token 价格", "desc": "模型每百万 token 输入/输出价"},
]

DEFAULT_STATE = {
    "current": "sysmon",
    "interval": 3.0,
    "speed": 3400,
    "quality": 92,
    "prices": [
        {"name": "BTC", "value": "62840", "change": 1.2},
        {"name": "ETH", "value": "3120", "change": -0.8},
        {"name": "USD/CNY", "change": 0.1, "value": "7.24"},
    ],
}

state_lock = threading.Lock()
push_lock = threading.Lock()


def load_state():
    s = json.loads(json.dumps(DEFAULT_STATE))
    if STATE_FILE.exists():
        try:
            s.update(json.loads(STATE_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    return s


def save_state():
    STATE_FILE.write_text(json.dumps(STATE, ensure_ascii=False, indent=2), encoding="utf-8")


STATE = load_state()
RUNTIME = {"push_count": 0, "last_push": 0.0, "last_error": "", "price_index": 0,
           "link": "", "token_index": 0,
           "daemon_tried": 0.0, "oneshot_tried": 0.0}

TOKEN_CACHE = {"at": 0.0, "rows": [], "date": "", "fx": 7.2, "groups": {}}

# 人民币/美元换算率：优先取 llmcost 的 sources.json，取不到用兜底值
FX_FALLBACK = 7.2


def _load_fx():
    for p in [Path.home() / "Documents/AI项目/13-算价/data/sources.json",
              Path.home() / "Documents/AI项目/_插件/llmcost/seed/sources.json"]:
        try:
            v = json.loads(p.read_text(encoding="utf-8")).get("fx_usd_cny")
            if v and float(v) > 0:
                return float(v)
        except Exception:
            pass
    return FX_FALLBACK


def _to_float(s):
    try:
        return float(str(s).strip().replace("$", "").replace("¥", "").replace(",", ""))
    except (ValueError, TypeError):
        return None


def load_token_prices():
    """读 llmcost 最新快照。所有模型统一轮播，价格按轮换算成 CNY/USD。30 分钟缓存。"""
    now = time.time()
    if TOKEN_CACHE["rows"] and now - TOKEN_CACHE["at"] < 1800:
        return TOKEN_CACHE["rows"]
    rows = []
    fx = _load_fx()
    try:
        files = sorted(TOKEN_CSV_DIR.glob("api_prices_*.csv"), reverse=True)
        if files:
            with files[0].open(encoding="utf-8-sig", newline="") as f:
                for r in csv.DictReader(f):
                    name = (r.get("display") or r.get("model") or "").strip()
                    inp = _to_float(r.get("input"))
                    out = _to_float(r.get("output"))
                    if not name or inp is None:
                        continue
                    rows.append({
                        "name": name[:18],
                        "input": inp,               # 原始数值（源币种）
                        "output": out,              # 原始数值或 None
                        "cur": (r.get("currency") or "USD").strip(),  # 源币种
                    })
            TOKEN_CACHE["date"] = files[0].stem.replace("api_prices_", "")
    except Exception:
        pass
    TOKEN_CACHE["fx"] = fx
    TOKEN_CACHE["rows"] = rows
    TOKEN_CACHE["at"] = now
    return rows


# 一轮 = 所有模型轮一遍；每轮切换展示币种（CNY → USD → CNY…）
ROUND_CURS = ("CNY", "USD")


def token_at(index):
    """所有模型统一轮播；每播完一轮切换展示币种。

    返回 (item, show_cur, pos, total, round_no)。index 是全局递增游标。
    """
    rows = TOKEN_CACHE["rows"] or []
    total = len(rows)
    if not total:
        return None, "", 0, 0, 0
    pos_idx = index % total
    round_no = index // total
    show_cur = ROUND_CURS[round_no % len(ROUND_CURS)]
    return rows[pos_idx], show_cur, pos_idx + 1, total, round_no


def conv_price(val, src_cur, show_cur, fx):
    """把源币种价格换算成展示币种，保留 2 位。"""
    if val is None:
        return None
    if src_cur == show_cur:
        v = val
    elif src_cur == "USD" and show_cur == "CNY":
        v = val * fx
    elif src_cur == "CNY" and show_cur == "USD":
        v = val / fx if fx else val
    else:
        v = val
    return f"{v:.2f}"


# ---------------------------------------------------------------- 绘制工具
def font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def bar(d, x, y, w, h, pct, color):
    d.rectangle([x, y, x + w, y + h], fill=BAR_BG)
    fw = max(0, min(w, int(w * pct / 100)))
    if fw:
        d.rectangle([x, y, x + fw, y + h], fill=color)
    for i in range(1, 10):
        sx = x + int(w * i / 10)
        d.line([(sx, y), (sx, y + h)], fill=BG, width=1)


def base(d, now, title):
    d.text((6, 3), f"{now.month:02d}/{now.day:02d} {WEEK[now.weekday()]}",
           font=font(FONT_REG, 10), fill=ACCENT)
    d.text((WIDTH - 6, 3), title, font=font(FONT_REG, 10), fill=DIM, anchor="ra")
    d.line([(4, 17), (WIDTH - 4, 17)], fill=BAR_BG, width=1)


# 后台采样线程：CPU 与网速都在这里定时更新，绘图时只读缓存，不阻塞请求线程。
# 之前 draw_sysmon 里 cpu_percent(interval=1.0) 每次都阻塞整整 1 秒，
# 导致 /api/preview/sysmon.png 比其他预览慢 100 倍、页面出现卡顿感。
METRICS = {"cpu": 0.0, "down": 0.0, "up": 0.0}
_net_prev = None


def sample_metrics():
    global _net_prev
    psutil.cpu_percent(interval=None)  # 丢弃首次调用的无意义值
    while True:
        cpu = psutil.cpu_percent(interval=1.0)
        net = psutil.net_io_counters()
        if _net_prev is None:
            down = up = 0.0
        else:
            down = max(0, net.bytes_recv - _net_prev.bytes_recv) / 1024
            up = max(0, net.bytes_sent - _net_prev.bytes_sent) / 1024
        _net_prev = net
        METRICS.update(cpu=cpu, down=down, up=up)


def draw_sysmon(interval=1.0):
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    now = datetime.now()
    base(d, now, "MONITOR")

    # 全部读后台采样缓存，零阻塞
    cpu = METRICS["cpu"]
    down, up = METRICS["down"], METRICS["up"]
    mem = psutil.virtual_memory().percent
    disk = psutil.disk_usage("/").percent

    d.text((6, 21), f"{now.hour:02d}:{now.minute:02d}",
           font=font(FONT_BOLD, 36), fill=FG)
    d.text((WIDTH - 6, 33), f":{now.second:02d}",
           font=font(FONT_REG, 13), fill=ACCENT, anchor="ra")

    for i, (label, pct, color) in enumerate([
        ("CPU", cpu, C_CPU), ("MEM", mem, C_MEM), ("DSK", disk, C_DSK)
    ]):
        y = 62 + i * 17
        d.text((6, y - 1), label, font=font(FONT_BOLD, 11), fill=DIM)
        bar(d, 40, y, 78, 10, pct, color)
        d.text((WIDTH - 6, y - 1), f"{int(pct):3d}%",
               font=font(FONT_BOLD, 11), fill=color, anchor="ra")

    d.line([(4, 113), (WIDTH - 4, 113)], fill=BAR_BG, width=1)
    def fmt(kb):
        return f"{kb/1024:.1f}M" if kb >= 1024 else f"{kb:.0f}K"
    d.text((6, 115), f"^{fmt(up)} v{fmt(down)}", font=font(FONT_REG, 11), fill=ACCENT)
    ip = "?"
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.0.1", 80))
        ip = s.getsockname()[0]
        s.close()
    except OSError:
        pass
    d.text((WIDTH - 6, 116), ip, font=font(FONT_REG, 8), fill=DIM, anchor="ra")
    return img


def draw_clock():
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    now = datetime.now()
    base(d, now, "MINITOO")

    # 大时钟（带秒的暗色影子）
    d.text((8, 26), f"{now.hour:02d}:{now.minute:02d}",
           font=font(FONT_BOLD, 44), fill=FG)
    # 秒数放到独立一行，避免和分钟最后一位贴在一起
    d.text((WIDTH - 8, 66), f"SEC {now.second:02d}",
           font=font(FONT_BOLD, 13), fill=ACCENT, anchor="ra")

    d.line([(6, 84), (WIDTH - 6, 84)], fill=BAR_BG, width=1)
    d.text((6, 88), f"{now.month:02d}-{now.day:02d}",
           font=font(FONT_REG, 12), fill=DIM)
    d.text((WIDTH - 6, 88), f"{now.year} {WEEK[now.weekday()]}",
           font=font(FONT_BOLD, 10), fill=ACCENT, anchor="ra")
    d.text((6, 108), "DIVOOM MINITOO", font=font(FONT_REG, 10), fill=(70, 85, 100))
    return img


def draw_price():
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    now = datetime.now()
    base(d, now, "PRICE")

    prices = STATE.get("prices") or []
    if not prices:
        d.text((WIDTH // 2, HEIGHT // 2), "NO DATA", font=font(FONT_BOLD, 16),
               fill=DIM, anchor="mm")
        return img

    idx = RUNTIME["price_index"] % len(prices)
    it = prices[idx]
    name = str(it.get("name", "?"))
    value = str(it.get("value", "?"))
    chg = float(it.get("change", 0) or 0)
    color = UP if chg > 0 else (DOWN if chg < 0 else FLAT)
    arrow = "+" if chg >= 0 else ""

    d.text((8, 30), name, font=font(FONT_BOLD, 16), fill=DIM)
    d.text((WIDTH - 8, 24), value, font=font(FONT_BOLD, 30), fill=FG, anchor="ra")
    d.text((8, 64), f"{arrow}{chg:.2f}%", font=font(FONT_BOLD, 22), fill=color)
    if chg > 0:
        d.polygon([(WIDTH - 46, 74), (WIDTH - 16, 74), (WIDTH - 31, 54)], fill=color)
    elif chg < 0:
        d.polygon([(WIDTH - 46, 54), (WIDTH - 16, 54), (WIDTH - 31, 74)], fill=color)

    d.line([(6, 92), (WIDTH - 6, 92)], fill=BAR_BG, width=1)
    # 轮播小圆点
    dot_x = 8
    for i in range(len(prices)):
        c = ACCENT if i == idx else BAR_BG
        d.ellipse([dot_x, 101, dot_x + 7, 108], fill=c)
        dot_x += 13
    d.text((WIDTH - 8, 100), f"{idx+1}/{len(prices)}", font=font(FONT_REG, 10),
           fill=DIM, anchor="ra")
    return img


def draw_token():
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    now = datetime.now()
    base(d, now, "TOKEN /1M")

    load_token_prices()
    it, cur, pos, total, round_no = token_at(RUNTIME["token_index"])
    if not it:
        d.text((WIDTH // 2, HEIGHT // 2), "NO PRICE DATA",
               font=font(FONT_BOLD, 14), fill=DIM, anchor="mm")
        return img

    name = it["name"]
    fx = TOKEN_CACHE["fx"]
    # 源币种价格 → 展示币种（本轮统一）
    inp = conv_price(it["input"], it["cur"], cur, fx)
    out = conv_price(it["output"], it["cur"], cur, fx)
    symbol = "¥" if cur == "CNY" else "$"

    # 币种只靠下方价格行的 ¥/$ 体现，不再画角落徽标（长模型名会与之重叠）
    cur_color = (255, 190, 90) if cur == "CNY" else ACCENT

    # 模型名：按可用宽度自适应字号，长名字不被截断
    avail = WIDTH - 14
    fs = 14
    while fs > 9:
        f = font(FONT_BOLD, fs)
        if d.textlength(name, font=f) <= avail:
            break
        fs -= 1
    d.text((7, 24), name, font=font(FONT_BOLD, fs), fill=FG)
    d.line([(7, 43), (WIDTH - 7, 43)], fill=BAR_BG, width=1)

    # 输入价 / 输出价 两行
    d.text((7, 49), "IN ", font=font(FONT_BOLD, 12), fill=DIM)
    d.text((WIDTH - 7, 46), symbol + inp, font=font(FONT_BOLD, 19), fill=ACCENT, anchor="ra")
    d.text((7, 77), "OUT", font=font(FONT_BOLD, 12), fill=DIM)
    d.text((WIDTH - 7, 74), (symbol + out) if out else "-",
           font=font(FONT_BOLD, 19), fill=(255, 190, 90), anchor="ra")

    d.line([(6, 101), (WIDTH - 6, 101)], fill=BAR_BG, width=1)
    # 本轮轮播点 + 序号 + 快照日期
    dot_x = 8
    for i in range(min(total, 11)):
        c = cur_color if i == pos - 1 else BAR_BG
        d.ellipse([dot_x, 107, dot_x + 6, 113], fill=c)
        dot_x += 11
    d.text((WIDTH - 8, 105), f"{pos}/{total}", font=font(FONT_REG, 9),
           fill=DIM, anchor="ra")
    d.text((8, 116), TOKEN_CACHE["date"], font=font(FONT_REG, 8), fill=(70, 85, 100))
    return img


def render_card(card):
    """只渲染不推送，用于缩略图预览。"""
    if card == "clock":
        return draw_clock()
    if card == "price":
        return draw_price()
    if card == "token":
        return draw_token()
    return draw_sysmon(max(0.3, min(STATE["interval"], 1.0)))


def render_current():
    card = STATE["current"]
    advance = card in ("price", "token")
    return render_card(card), advance


# ---------------------------------------------------------------- 推送链路
def encode_blob(images, speed_ms, quality):
    blob = bytearray([0x23, len(images)])
    blob += struct.pack(">H", speed_ms)
    blob += bytes([0x08, 0x0A])
    for img in images:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        j = buf.getvalue()
        blob += b"\x01" + struct.pack(">I", len(j)) + j
    return bytes(blob)


def build_rawfile(blob):
    total = len(blob)
    lines = ["raw 8b 00 " + struct.pack("<I", total).hex(" ")]
    for idx, chunk in enumerate(
        blob[i:i + 256] for i in range(0, total, 256)
    ):
        lines.append("raw 8b 01 " + struct.pack("<I", total).hex(" ")
                     + " " + struct.pack("<H", idx).hex(" ")
                     + " " + chunk.hex(" "))
    RAW_FILE.write_text("\n".join(lines) + "\n", encoding="ascii")


def _drop_fifo():
    try:
        FIFO.unlink()
    except OSError:
        pass


def _explain(raw):
    """把 dv 的输出翻成一句人话，别再让面板显示 `exit status 1`。"""
    t = (raw or "").strip()
    low = t.lower()
    if "could not open rfcomm" in low:
        return ("蓝牙控制通道打不开：这台设备只允许一条 SPP 连接，"
                "多半是手机 App 还连着、或设备睡着了。先在手机上断开 App，"
                "不行再给设备断电重开")
    if "no daemon running" in low:
        return "蓝牙守护进程不在（正在自动拉起）"
    if "not permitted" in low or "privacy" in low or "tcc" in low:
        return "系统没给蓝牙权限：系统设置 → 隐私与安全 → 蓝牙，把 divoom-send 勾上"
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    return lines[-1][:180] if lines else "未知错误"


def _daemon_alive():
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            if "divoom-send" in (proc.info.get("exe") or ""):
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return False


def ensure_daemon():
    """没有守护进程就在后台拉一个；失败会节流，不会每帧都点一次。"""
    if FIFO.exists():
        return True
    if not DV.exists() or not MAC:
        return False
    now = time.time()
    if now - RUNTIME["daemon_tried"] < DAEMON_RETRY:
        return False
    RUNTIME["daemon_tried"] = now
    try:
        subprocess.Popen([str(DV), "start", MAC], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception as e:
        with state_lock:
            RUNTIME["last_error"] = f"拉起蓝牙守护进程失败: {e}"
        return False
    for _ in range(60):                 # 最多等 6 秒，别把推送线程卡死
        if FIFO.exists():
            return True
        time.sleep(0.1)
    return False


def link_send():
    """把 RAW_FILE 推给设备，返回 (ok, 通道 或 错误说明)。"""
    # A. 守护进程在：直接走 FIFO
    if FIFO.exists():
        p = subprocess.run([str(DV), "rawfile", str(RAW_FILE), "5"],
                           capture_output=True, text=True, timeout=25)
        if p.returncode == 0:
            return True, "daemon"
        out = (p.stdout or "") + (p.stderr or "")
        if "no daemon running" in out:
            _drop_fifo()                # 残留的坏 FIFO，删掉重来
        else:
            return False, _explain(out)
    # B. 没守护进程：后台拉一个，同时按间隔用一次性连接兜底
    ensure_daemon()
    if not MAC:
        return False, "未配置设备 MAC：设 DIVOOM_MAC，或在工具包的 core/daemon.conf 里写一行"
    if time.time() - RUNTIME["oneshot_tried"] < ONESHOT_GAP:
        return False, SKIP
    RUNTIME["oneshot_tried"] = time.time()
    p = subprocess.run([str(DV), "oneshot", MAC, "rawfile", str(RAW_FILE), "5"],
                       capture_output=True, text=True, timeout=45)
    # dv oneshot 里是 `open -W ... || true` 再 `cat 日志`，退出码恒为 0，
    # 所以只能看日志内容判断：有 ERROR / could not open 就是没连上。
    out = (p.stdout or "") + (p.stderr or "")
    if "ERROR:" in out or "could not open" in out.lower() or "result = 0x-1" in out:
        return False, _explain(out)
    if "result = 0x0" in out:
        return True, "oneshot"
    return False, _explain(out)


def push_frame():
    """渲染当前卡片、存 screen.png、推到设备。返回 (ok, msg)。"""
    if not DV.exists():
        return False, (f"未找到蓝牙工具包（当前探测到 {TOOLKIT}）：请把 DIVOOM_TOOLKIT "
                       "指向含 core/dv 的目录。该工具包需自行获取，见 NOTICE.md")
    with push_lock:
        try:
            img, advance = render_current()
            img.save(SCREEN_FILE)
            blob = encode_blob([img], int(STATE["speed"]), int(STATE["quality"]))
            build_rawfile(blob)
        except Exception as e:
            with state_lock:
                RUNTIME["last_error"] = f"渲染失败: {e}"
            return False, f"渲染失败: {e}"

        ok, msg = link_send()
        with state_lock:
            if ok:
                RUNTIME["push_count"] += 1
                RUNTIME["last_push"] = time.time()
                RUNTIME["last_error"] = ""
                RUNTIME["link"] = msg
                if advance:
                    if STATE["current"] == "price":
                        RUNTIME["price_index"] += 1
                    elif STATE["current"] == "token":
                        RUNTIME["token_index"] += 1
            elif msg != SKIP:           # 没到重试时间不算失败，别把上次的错误盖掉
                RUNTIME["last_error"] = msg
        return ok, ("ok" if ok else ("等待重试" if msg == SKIP else msg))


def push_loop():
    while True:
        try:
            push_frame()
        except Exception:
            pass
        time.sleep(max(0.5, float(STATE["interval"])))


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, mime):
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = urlparse(self.path).path.rstrip("/") or "/"
        if p == "/api/ping":
            return self._json({"ok": True, "svc": "divoom-minitoo"})
        if p == "/api/state":
            with state_lock:
                snap = dict(STATE)
                rt = dict(RUNTIME)
            load_token_prices()  # 确保日期已填充
            return self._json({
                "state": snap,
                "cards": CARDS,
                "token_date": TOKEN_CACHE["date"],
                "token_meta": {
                    "date": TOKEN_CACHE["date"],
                    "count": len(TOKEN_CACHE["rows"]),
                    "fx": TOKEN_CACHE["fx"],
                    "cny": sum(1 for r in TOKEN_CACHE["rows"] if r["cur"] == "CNY"),
                    "usd": sum(1 for r in TOKEN_CACHE["rows"] if r["cur"] == "USD"),
                },
                "device": {
                    "connected": self._link_ok(rt),
                    "mac": MAC,
                    "model": "Divoom MiniToo (160x128)",
                    "link": rt.get("link") or "",
                    "daemon": FIFO.exists(),      # 可用链路：FIFO 在才算数
                    "proc": self._daemon_alive(), # 原始进程，可能占着蓝牙却没有 FIFO
                    "fifo": FIFO.exists(),
                    "toolkit": str(TOOLKIT),
                    "toolkit_ok": DV.exists(),
                    "push_count": rt["push_count"],
                    "last_push": rt["last_push"],
                    "last_error": rt["last_error"],
                },
                "screen": "/api/screen.png?t=" + str(int(time.time())),
            })
        if p == "/api/screen.png":
            if not SCREEN_FILE.exists():
                push_frame()
            if SCREEN_FILE.exists():
                return self._file(SCREEN_FILE, "image/png")
            return self._json({"error": "no screen"}, 404)
        if p.startswith("/api/preview/"):
            card = p.split("/")[-1].replace(".png", "")
            if card not in [c["id"] for c in CARDS]:
                return self._json({"error": "unknown card"}, 404)
            img = render_card(card)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            body = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if p == "/" or p == "/index.html":
            return self._file(HERE / "ui.html", "text/html; charset=utf-8")
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        p = urlparse(self.path).path.rstrip("/")
        n = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        if p == "/api/switch":
            card = body.get("card")
            if card not in [c["id"] for c in CARDS]:
                return self._json({"ok": False, "error": "unknown card"}, 400)
            with state_lock:
                STATE["current"] = card
                RUNTIME["price_index"] = 0
                RUNTIME["token_index"] = 0
            save_state()
            ok, msg = push_frame()
            return self._json({"ok": ok, "card": card, "msg": msg})
        if p == "/api/prices":
            prices = body.get("prices")
            if not isinstance(prices, list):
                return self._json({"ok": False, "error": "prices must be a list"}, 400)
            with state_lock:
                STATE["prices"] = prices
                RUNTIME["price_index"] = 0
            save_state()
            if STATE["current"] == "price":
                push_frame()
            return self._json({"ok": True, "count": len(prices)})
        if p == "/api/settings":
            with state_lock:
                for k in ("interval", "speed", "quality"):
                    if k in body:
                        STATE[k] = body[k]
            save_state()
            return self._json({"ok": True})
        if p == "/api/push":
            ok, msg = push_frame()
            return self._json({"ok": ok, "msg": msg})
        return self._json({"error": "not found"}, 404)

    def _daemon_alive(self):
        return _daemon_alive()

    def _link_ok(self, rt=None):
        """在线判定：有守护进程，或者最近一次推图成功过。

        原来只看「守卫进程在不在」，一次性连接能推图时也一直显示未连接。
        """
        rt = rt or RUNTIME
        if FIFO.exists():
            return True
        try:
            base = max(8.0, float(STATE.get("interval", 3)) * 2.5)
        except (TypeError, ValueError):
            base = 8.0
        # 一次性连接是每隔 ONESHOT_GAP 秒才重连一次，在线窗口要跟着放大，
        # 否则会在这中间的几十秒里反复闪「设备离线」。
        gap = base if rt.get("link") == "daemon" else max(base, ONESHOT_GAP + 12.0)
        return (time.time() - rt.get("last_push", 0.0)) < gap


def main():
    threading.Thread(target=sample_metrics, daemon=True).start()
    threading.Thread(target=push_loop, daemon=True).start()
    port = int(os.environ.get("MOSHAN_DIVOOM_PORT", "8788"))
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.serve_forever()


if __name__ == "__main__":
    main()
