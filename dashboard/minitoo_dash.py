#!/usr/bin/env python3
"""MiniToo 副屏看板 —— 渲染 160x128 仪表盘并定时推送到设备。

这就是 divoom.exe 原本该做的事: 把本机信息推到副屏显示。
exe 缺 0x8B 推图命令 + rawfile 读二进制会崩, 所以用已验证的通道重做。

用法:
  python minitoo_dash.py                      # 默认 2s 刷新, 常驻运行, Ctrl+C 停
  python minitoo_dash.py --interval 5
  python minitoo_dash.py --once               # 只推一帧就退出
  python minitoo_dash.py --preview dash.png   # 只渲染成本地图片, 不连设备
"""
import argparse
import os
import shutil
import socket
import sys
import time
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

import minitoo_push as mp

W, H = 160, 128
FONT_PATHS = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\Deng.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    r"C:\Windows\Fonts\segoeui.ttf",
]


def load_font(size):
    for p in FONT_PATHS:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


def bars(draw, x, y, w, h, frac, color, bg=(38, 38, 44)):
    draw.rectangle([x, y, x + w, y + h], fill=bg)
    fill = max(0, min(1, frac))
    if fill > 0:
        draw.rectangle([x, y, x + int(w * fill), y + h], fill=color)


_primed = [False]


def collect():
    d = {"cpu": None, "mem": None, "disk": None, "bat": None, "bat_chg": False, "net": None}
    try:
        import psutil
    except ImportError:
        return d
    try:
        if not _primed[0]:
            # 首次必须阻塞采样, 它的返回值就是有效值; 再调一次 None 会因间隔过短返回 0
            d["cpu"] = psutil.cpu_percent(interval=0.15)
            _primed[0] = True
        else:
            d["cpu"] = psutil.cpu_percent(interval=None)
        d["mem"] = psutil.virtual_memory().percent
        d["disk"] = psutil.disk_usage(os.path.abspath(os.sep)).percent
        b = psutil.sensors_battery()
        if b:
            d["bat"] = b.percent
            d["bat_chg"] = b.power_plugged
    except Exception:
        pass
    return d


def render(idx=0, total=0):
    im = Image.new("RGB", (W, H), (10, 10, 14))
    g = ImageDraw.Draw(im)
    now = datetime.now()
    f_big = load_font(28)
    f_mid = load_font(12)
    f_sm = load_font(10)

    # 顶部时间(左) + 日期星期(右)
    g.text((6, 6), now.strftime("%H:%M"), font=f_big, fill=(255, 255, 255))
    g.text((106, 8), f"{now.month:02d}/{now.day:02d}", font=f_mid, fill=(150, 150, 160))
    g.text((106, 24), f"周{'一二三四五六日'[now.weekday()]}", font=f_mid, fill=(150, 150, 160))
    g.line([(0, 44), (W, 44)], fill=(40, 40, 48))

    s = collect()
    rows = []
    if s["cpu"] is not None:
        rows.append(("CPU", s["cpu"] / 100, (0, 200, 120)))
        rows.append(("MEM", s["mem"] / 100, (0, 160, 255)))
    if s["disk"] is not None:
        rows.append(("DSK", s["disk"] / 100, (255, 170, 0)))
    if s["bat"] is not None:
        rows.append(("BAT", s["bat"] / 100, (255, 90, 90) if s["bat"] < 20 else (120, 220, 90)))

    y = 50
    for label, frac, col in rows[:3]:
        g.text((5, y + 1), label, font=f_sm, fill=(140, 140, 150))
        g.text((40, y + 1), f"{int(frac * 100):3d}%", font=f_sm, fill=(235, 235, 240))
        bars(g, 72, y + 2, 82, 9, frac, col)
        y += 16

    # 底部状态
    g.line([(0, 108), (W, 108)], fill=(40, 40, 48))
    g.text((5, 112), "● LIVE" if total else "● 看板", font=f_sm, fill=(0, 220, 140))
    if total:
        g.text((108, 112), f"{idx % 9999}", font=f_sm, fill=(110, 110, 120))
    if s.get("bat_chg"):
        g.text((140, 112), "CHG", font=f_sm, fill=(255, 210, 0))
    return im


def connect(args, retries=3):
    for i in range(retries):
        try:
            link = mp.RfcommLink(args.mac, args.channel)
            print(f"链路: RFCOMM {args.mac} ch{args.channel}")
            return link
        except Exception as e:
            print(f"连接失败 ({type(e).__name__}: {e})")
            time.sleep(1.5)
    if args.serial:
        print(f"回退串口 {args.serial}")
        return mp.SerialLink(args.serial)
    raise SystemExit("无法连接设备: 检查设备是否开机/在范围内")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=float, default=2.0, help="刷新秒数")
    ap.add_argument("--mac", default=os.environ.get("DIVOOM_MAC", "B1:21:81:FC:8A:C7"))
    ap.add_argument("--channel", type=int, default=1)
    ap.add_argument("--serial", default=None, help="回退 COM 口, 如 COM4")
    ap.add_argument("--quality", type=int, default=70)
    ap.add_argument("--delay", type=int, default=10, help="块间隔 ms")
    ap.add_argument("--once", action="store_true", help="只推一帧")
    ap.add_argument("--frames", type=int, default=0, help="推 N 帧后退出(0=一直推)")
    ap.add_argument("--preview", default=None, help="只渲染到本地文件")
    ap.add_argument("--brightness", type=int, default=None)
    a = ap.parse_args()

    if a.preview:
        img = render(0, 0)
        img.save(a.preview)
        print(f"已渲染 {a.preview} ({img.size[0]}x{img.size[1]})")
        return

    import io
    try:
        import psutil  # noqa: F401
        psutil.cpu_percent(interval=None)   # 预热, 首次调用返回 0
    except ImportError:
        print("提示: 未装 psutil, 只显示时间日期 (python -m pip install psutil)")

    link = None
    idx = 0
    t_start = time.time()
    try:
        while True:
            if link is None:
                link = connect(a)
                if a.brightness is not None:
                    link.send(mp.packet(0x32, bytes([a.brightness])))
                    time.sleep(0.3)
            idx += 1
            total = 0 if a.once else idx
            img = render(idx, total)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=a.quality, subsampling=0, optimize=True)
            jpeg = buf.getvalue()
            try:
                r = mp.push(link, [jpeg], 60000, a.delay, False)
                print(f"[{datetime.now():%H:%M:%S}] 帧 {idx}  {r['size']}B  "
                      f"READY {r['ready_ms']}ms  上传 {r['send_ms']}ms  ACK {r['ack_ms']}ms  retx {r['retx']}")
            except (TimeoutError, ConnectionError, OSError) as e:
                print(f"[{datetime.now():%H:%M:%S}] 传输异常: {type(e).__name__}: {e} → 重连")
                try:
                    link.close()
                except Exception:
                    pass
                link = None
                continue
            if a.once:
                print("单帧完成")
                break
            if a.frames and idx >= a.frames:
                print(f"{a.frames} 帧完成")
                break
            elapsed = time.time() - t_start + idx * a.interval
            wait = a.interval - (r["total_ms"] / 1000)
            if wait > 0:
                time.sleep(wait)
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        if link:
            link.close()


if __name__ == "__main__":
    main()
