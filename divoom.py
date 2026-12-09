#!/usr/bin/env python3
"""Divoom MiniToo 跨平台发送器 CLI。

兼容原 core/dv 的命令语法，但协议层是纯 Python（protocol.py），
macOS 走 Swift daemon FIFO，Windows 走 pyserial COM 口。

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
        print("链路:", "OK（daemon 在跑）" if t.fifo.exists() else "未就绪 — 请先启动 Swift daemon")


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


def cmd_send(args):
    frames = build_frames(args)
    if args.preview:
        for i, (f, d) in enumerate(frames):
            print("#%03d delay=%dms len=%d %s" % (i + 1, d, len(f), f.hex(" ")))
        print("total frames:", len(frames), " bytes:", sum(len(f) for f, _ in frames))
        return
    if transport.IS_WIN:
        mac = load_mac(args.mac)
        if not mac:
            raise SystemExit("Windows 需要 MAC：设 DIVOOM_MAC 或传 --mac")
        port = args.com or os.environ.get("DIVOOM_COM")
        t = transport.WinSerialTransport(mac, port)
    else:
        t = transport.MacFifoTransport()
    try:
        if isinstance(t, transport.MacFifoTransport):
            if not t.available():
                raise RuntimeError("macOS daemon 未就绪")
            # Mac 上 rawfile 直接交给 Swift，保持原有分块/ACK 行为
            if args.command[0] == "rawfile":
                delay = int(args.command[2]) if len(args.command) > 2 else 5
                t.rawfile(args.command[1], delay)
                print("已写 FIFO:", " ".join(args.command))
            else:
                t.send_command(args.command)
                print("已写 FIFO:", " ".join(args.command))
        else:
            def progress(i, n):
                if i % 10 == 0 or i == n:
                    print("  %d/%d" % (i, n), end="\r", flush=True)
            t.send(frames, progress)
            print("\n已发送 %d 帧到 %s" % (len(frames), t.port))
    finally:
        t.close()


def main():
    ap = argparse.ArgumentParser(description="Divoom MiniToo 跨平台发送器")
    ap.add_argument("--mac", help="设备蓝牙 MAC（Windows 必填）")
    ap.add_argument("--com", help="手动指定 COM 口")
    sub = ap.add_subparsers(dest="action")

    sub.add_parser("ports", help="列出蓝牙 SPP 串口").set_defaults(func=cmd_ports)
    sub.add_parser("status", help="查看链路状态").set_defaults(func=cmd_status)

    p = sub.add_parser("send", help="发送命令")
    p.add_argument("command", nargs="+", help="face/brightness/clock/raw/rawfile...")
    p.add_argument("--preview", action="store_true", help="只打印帧，不连设备")
    p.set_defaults(func=cmd_send)

    # 兼容 dv 风格：python divoom.py rawfile <path>（省略 send）
    p2 = sub.add_parser("rawfile", help="推 rawfile（等价于 send rawfile）")
    p2.add_argument("path")
    p2.add_argument("delay", nargs="?", default="5")
    p2.add_argument("--preview", action="store_true", help="只打印帧，不连设备")
    p2.set_defaults(func=lambda a: cmd_send(
        type("S", (), {"command": ["rawfile", a.path, a.delay],
                       "preview": a.preview, "mac": None, "com": None})()))

    args = ap.parse_args()
    if not args.action:
        ap.print_help()
        return
    args.func(args)


if __name__ == "__main__":
    main()
