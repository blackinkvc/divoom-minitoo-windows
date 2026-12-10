#!/usr/bin/env python3
"""Divoom MiniToo 跨平台发送器 CLI。

兼容原 core/dv 的命令语法，但协议层是纯 Python（protocol.py），
macOS 走外部 daemon 的 FIFO，Windows 走 pyserial COM 口（daemon 不在本仓库，见 NOTICE.md）。

用法：
  python3 divoom.py ports                       # 列出蓝牙串口（Windows）
  python3 divoom.py status                      # 查看链路状态
  python3 divoom.py rawfile <path> [delay_ms]   # 推动画/rawfile
  python3 divoom.py face <id> | brightness <pct> | clock | raw <hex...>
  python3 divoom.py preview <rawfile>           # 只打印将要发送的帧，不连设备

环境变量：
  DIVOOM_MAC     设备蓝牙 MAC（Windows 必填；macOS 由 daemon.conf 提供）
  DIVOOM_COM     手动指定 COM 口（跳过自动发现）
  DIVOOM_FIFO    macOS daemon FIFO，默认 /tmp/divoom.fifo
"""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import protocol
import transport


def load_mac(cli_mac: str | None) -> str | None:
    if cli_mac:
        return cli_mac
    env = os.environ.get("DIVOOM_MAC") or os.environ.get("DIVOOM_ADDRESS")
    if env:
        return env
    # macOS 上从已构建的 daemon.conf 读，省得用户再填一次
    conf = Path(__file__).resolve().parent.parent / "divoom-minitoo-main/core/daemon.conf"
    if conf.exists():
        txt = conf.read_text(encoding="utf-8").strip()
        if txt and not txt.startswith("#"):
            return txt.split()[0]
    return None


def cmd_ports(args):
    mac = load_mac(args.mac)
    ports = transport.list_bt_ports(mac)
    if not ports:
        print("没有找到蓝牙 SPP 串口。请确认：")
        print("  1. Windows 蓝牙设置里已配对 MiniToo-Audio")
        print("  2. 设备支持经典蓝牙 SPP（不是纯 BLE）")
        print("  3. 若缺 COM 口：蓝牙设置 → 更多蓝牙选项 → COM 端口 → 添加 → 传出")
        return
    print("MAC:", mac or "(未设置)")
    for p in ports:
        flag = " <== 匹配" if p["matched"] else ""
        print("  %-8s %-10s addr=%-12s%s" %
              (p["device"], p["direction"], p["address"] or "?", flag))
        print("           " + p["description"])


def cmd_status(args):
    mac = load_mac(args.mac)
    print("平台:", platform_name())
    print("MAC :", mac or "(未设置)")
    if transport.IS_WIN:
        if not mac:
            print("链路: 缺少 MAC — 请设 DIVOOM_MAC 或传 --mac")
            return
        port = args.com or os.environ.get("DIVOOM_COM") or transport.find_com_port(mac)
        print("COM :", port or transport._win_com_for_mac_registry(mac) or "(未找到)")
        try:
            t = transport.WinSerialTransport(mac, port)
            t.open()
            print("链路: OK（串口已打开 " + t.port + "）")
            t.close()
        except Exception as e:
            print("链路: 失败 — " + str(e))
    else:
        t = transport.MacFifoTransport()
        print("FIFO:", str(t.fifo), "存在" if t.fifo.exists() else "不存在")
        print("链路:", "OK（daemon 在跑）" if t.fifo.exists() else "未就绪 — 请先启动蓝牙 daemon（见 NOTICE.md）")


def platform_name():
    import platform as p
    return p.system()


def build_frames(args) -> list[tuple[bytes, int]]:
    verb = args.command[0]
    if verb == "rawfile":
        path = args.command[1]
        delay = int(args.command[2]) if len(args.command) > 2 else 5
        return [(f, delay) for f in protocol.frames_for_raw_file(path)]
    return protocol.parse_command(args.command)


def prepare_image(path: str, fit: str = "contain", quality: int = 72):
    """图片 -> 160x128 JPEG。需 Pillow（仅 image 命令用，其余命令不依赖）。"""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise SystemExit("推图需要 Pillow：python -m pip install pillow")
    img = Image.open(path)
    rgba = ImageOps.exif_transpose(img).convert("RGBA")
    flat = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
    flat.alpha_composite(rgba)
    rgb = flat.convert("RGB")
    size = (protocol.WIDTH, protocol.HEIGHT) if hasattr(protocol, "WIDTH") else (160, 128)
    if fit == "cover":
        rgb = ImageOps.fit(rgb, size, Image.Resampling.NEAREST)
    elif fit == "stretch":
        rgb = rgb.resize(size, Image.Resampling.NEAREST)
    else:
        scaled = ImageOps.contain(rgb, size, Image.Resampling.NEAREST)
        canvas = Image.new("RGB", size)
        canvas.paste(scaled, ((size[0] - scaled.width) // 2,
                              (size[1] - scaled.height) // 2))
        rgb = canvas
    import io
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=quality, subsampling=0, optimize=True)
    return rgb, buf.getvalue()


def cmd_image(args):
    """推一张（或多张=动画）图片到设备，走 0x8B announce/READY/DONE 握手。"""
    jpegs = []
    for p in args.paths:
        rgb, jpeg = prepare_image(p, args.fit, args.quality)
        jpegs.append(jpeg)
        print("%s -> %dx%d JPEG %dB q=%d" % (p, rgb.size[0], rgb.size[1], len(jpeg), args.quality))
    blob = protocol.encode_blob(jpegs, args.period)
    print("载荷 %dB（%d 帧）" % (len(blob), len(jpegs)))
    if args.preview:
        announce, chunks = protocol.upload_packets(blob)
        print("announce:", announce.hex(" "))
        print("chunks:", len(chunks), "首块:", chunks[0][:24].hex(" "), "...")
        return
    link = _open_link(args)
    try:
        if args.brightness is not None:
            link.write(protocol.frames_for_brightness(args.brightness)[0])
            time.sleep(0.4)
        r = link.upload_blob(blob, delay_ms=args.delay)
        print("完成:", r)
    finally:
        link.close()


def _open_link(args):
    """按平台建立链路。Windows 优先 RFCOMM，失败回退 COM。"""
    if transport.IS_WIN:
        mac = load_mac(args.mac)
        if not mac:
            raise SystemExit("Windows 需要 MAC：设 DIVOOM_MAC 或传 --mac")
        return transport.open_windows_transport(
            mac, getattr(args, "com", None), force_com=bool(getattr(args, "com", None)))
    if transport.IS_MAC:
        t = transport.MacFifoTransport()
        if not t.available():
            raise SystemExit("macOS daemon 未就绪（FIFO 不存在）")
        return _MacBridge(t)
    raise SystemExit("未支持的平台")


class _MacBridge:
    """把 macOS 的 FIFO daemon 包成与 RFCOMM 相同的 write/wait_for 接口。

    推图在 macOS 侧仍由 Swift daemon 自己完成（它已经做过握手），
    这里把 blob 转成 rawfile 写进 FIFO 即可。
    """

    def __init__(self, fifo_transport):
        self.t = fifo_transport

    def write(self, data: bytes):
        raise SystemExit("macOS 上单帧命令请用 send 子命令，推图请用 image")

    def upload_blob(self, blob: bytes, delay_ms: int = 12, verbose: bool = False):
        import tempfile
        fd, name = tempfile.mkstemp(suffix=".raw")
        os.close(fd)
        path = Path(name)
        try:
            path.write_text(protocol.build_rawfile(blob), encoding="utf-8")
            self.t.rawfile(str(path), delay_ms)
        finally:
            try:
                path.unlink()
            except OSError:
                pass
        return {"size": len(blob), "via": "macos-daemon"}

    def close(self):
        self.t.close()


def cmd_send(args):
    frames = build_frames(args)
    if args.preview:
        for i, (f, d) in enumerate(frames):
            print("#%03d delay=%dms len=%d %s" % (i + 1, d, len(f), f.hex(" ")))
        print("total frames:", len(frames), " bytes:", sum(len(f) for f, _ in frames))
        return
    # 单条命令（face/brightness/clock/raw）不需要 0x8B 握手，直接写帧即可
    if transport.IS_MAC:
        t = transport.MacFifoTransport()
        if not t.available():
            raise SystemExit("macOS daemon 未就绪（FIFO 不存在）")
        try:
            if args.command[0] == "rawfile":
                delay = int(args.command[2]) if len(args.command) > 2 else 5
                t.rawfile(args.command[1], delay)
                print("已写 FIFO:", " ".join(args.command))
            else:
                t.send_command(args.command)
                print("已写 FIFO:", " ".join(args.command))
        finally:
            t.close()
        return

    link = _open_link(args)
    try:
        def progress(i, n):
            if i % 10 == 0 or i == n:
                print("  %d/%d" % (i, n), end="\r", flush=True)
        link.send(frames, progress)
        print("\n已发送 %d 帧（%s）" % (len(frames), getattr(link, "port", "RFCOMM")))
    finally:
        link.close()


def main():
    ap = argparse.ArgumentParser(description="Divoom MiniToo 跨平台发送器")
    ap.add_argument("--mac", help="设备蓝牙 MAC（Windows 必填）")
    ap.add_argument("--com", help="手动指定 COM 口（跳过 RFCOMM 直连）")
    sub = ap.add_subparsers(dest="action")

    sub.add_parser("ports", help="列出蓝牙 SPP 串口").set_defaults(func=cmd_ports)
    sub.add_parser("status", help="查看链路状态").set_defaults(func=cmd_status)

    # 推图（真正的出画面命令，走 0x8B 握手）
    pi = sub.add_parser("image", help="推图片到屏幕（可多张=动画帧）")
    pi.add_argument("paths", nargs="+", help="图片路径，多张会做成动画")
    pi.add_argument("--quality", type=int, default=72)
    pi.add_argument("--period", type=int, default=1000, help="动画帧间隔 ms")
    pi.add_argument("--delay", type=int, default=protocol.CHUNK_GAP_MS, help="块间隔 ms")
    pi.add_argument("--brightness", type=int, default=None)
    pi.add_argument("--fit", default="contain", choices=["contain", "cover", "stretch"])
    pi.add_argument("--preview", action="store_true", help="只打印包，不连设备")
    pi.set_defaults(func=cmd_image)

    p = sub.add_parser("send", help="发送命令")
    p.add_argument("command", nargs="+", help="face/brightness/clock/raw/rawfile...")
    p.add_argument("--preview", action="store_true", help="只打印帧，不连设备")
    p.set_defaults(func=cmd_send)

    # 兼容 dv 风格：divoom.py rawfile <path>（省略 send）
    # 补丁 §4：原来这个子命令把 mac/com 写死成 None，--mac 传了也不生效
    p2 = sub.add_parser("rawfile", help="推 rawfile（等价于 send rawfile）")
    p2.add_argument("path")
    p2.add_argument("delay", nargs="?", default="5")
    p2.add_argument("--preview", action="store_true", help="只打印帧，不连设备")
    p2.set_defaults(func=cmd_send, command=None)  # 在 main 里补 command

    args = ap.parse_args()
    if not args.action:
        ap.print_help()
        return
    # rawfile 子命令：把位置参数拼成 cmd_send 需要的 command 列表，
    # 同时 --mac/--com 由顶层 parser 解析后原样带进来（补丁 §4）
    if args.action == "rawfile":
        args.command = ["rawfile", args.path, args.delay]
    if not hasattr(args, "mac"):
        args.mac = None
    if not hasattr(args, "com"):
        args.com = None
    args.func(args)


if __name__ == "__main__":
    main()
