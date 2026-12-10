#!/usr/bin/env python3
"""Divoom MiniToo 推图器 — Windows / RFCOMM channel 1 / 0x8B 协议

用法:
  python minitoo_push.py <图片路径> [--mac B1:21:81:FC:8A:C7] [--quality 72]
                        [--delay 12] [--period 1000] [--serial COM4] [--fit contain]

协议 (逆向实证, 与 alvinunreal/PROTOCOL.md + minitoo-pixeldeck 一致):
  信封  01 | len:u16le | opcode | body | ck:u16le | 02
        len = len(body)+3 ; ck = sum(len_bytes + opcode + body) & 0xffff
  推图  0x8B  announce: 8B 00 total:u32le
              chunk   : 8B 01 total:u32le index:u16le data[<=256]
  回包  0x04  body = <echo_op> 55 <data>
        READY = (04, 8b, 55, 00, 01)   允许开始发块
        重传  = (04, 8b, 55, 01, idx:u16le)
        DONE  = (04, bd, 55, 13, 01)   传输完成
  心跳  (04, f7, 55, ...)  需丢弃, 不是 ACK

  JPEG 容器 (0x23):
    23 | count:u8 | period_ms:u16be | rows=08 | cols=0A | 01 | jpeg_size:u32be | JPEG
    rows=8, cols=10 -> 8*16=128 高, 10*16=160 宽
"""
import argparse
import io
import json
import os
import socket
import struct
import sys
import time
from collections import deque

try:
    from PIL import Image, ImageOps
except ImportError:
    sys.exit("需要 Pillow: python -m pip install pillow")

SIZE = (160, 128)
MAX_BLOB = 16000
CHUNK = 256
HEARTBEAT_PREFIX = bytes.fromhex("04 f7 55")


# ---------- 帧构造 ----------
def packet(opcode: int, body: bytes = b"") -> bytes:
    raw = bytearray(7 + len(body))
    raw[0] = 0x01
    raw[1:3] = (len(raw) - 4).to_bytes(2, "little")
    raw[3] = opcode & 0xFF
    raw[4:4 + len(body)] = body
    raw[-3:-1] = (sum(raw[1:-3]) & 0xFFFF).to_bytes(2, "little")
    raw[-1] = 0x02
    return bytes(raw)


# ---------- 解码 ----------
class Decoder:
    def __init__(self):
        self.buf = bytearray()

    def feed(self, data: bytes):
        self.buf.extend(data)
        out = []
        while self.buf:
            if self.buf[0] != 0x01:
                del self.buf[0]
                continue
            if len(self.buf) < 3:
                break
            n = int.from_bytes(self.buf[1:3], "little")
            if n < 3 or len(self.buf) < n + 4:
                break
            raw = bytes(self.buf[:n + 4])
            del self.buf[:n + 4]
            if raw[-1] != 0x02 or (sum(raw[1:-3]) & 0xFFFF) != int.from_bytes(raw[-3:-1], "little"):
                continue  # 坏帧丢弃
            out.append(raw)
        return out


def parse_resp(raw: bytes):
    """-> (echo_op, body) ; body 已去掉 55 标记"""
    if raw[3] != 0x04 or len(raw) < 8:
        return None, b""
    if raw[5] != 0x55:
        return None, b""
    return raw[4], bytes(raw[6:-3])


# ---------- 传输 ----------
class RfcommLink:
    def __init__(self, mac: str, channel: int = 1, timeout: float = 8.0):
        self.sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        self.sock.settimeout(timeout)
        self.sock.connect((mac, channel))
        self.dec = Decoder()
        self.queue = deque()
        self.on_frame = None          # 设备主动发来的每一帧(含按键/摇杆事件)都会回调

    def send(self, data: bytes):
        self.sock.sendall(data)

    def _pump(self):
        try:
            data = self.sock.recv(4096)
        except socket.timeout:
            return
        if not data:
            raise ConnectionError("设备断开连接")
        for raw in self.dec.feed(data):
            if self.on_frame:
                try:
                    self.on_frame(raw)
                except Exception:
                    pass
            if raw[3:6] == HEARTBEAT_PREFIX:
                continue
            self.queue.append(raw)

    def wait_for(self, predicate, timeout: float, label: str):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            while self.queue:
                raw = self.queue.popleft()
                op, body = parse_resp(raw)
                r = predicate(op, body, raw)
                if r is not None:
                    return r
            self.sock.settimeout(max(0.05, min(0.25, end - time.monotonic())))
            self._pump()
        raise TimeoutError(f"等待 {label} 超时")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class SerialLink:
    """COM 口回退路径 (设备对 COM4 上同样协议有响应)"""

    def __init__(self, port: str, baud: int = 115200, timeout: float = 8.0):
        import serial
        self.ser = serial.Serial(port, baud, bytesize=8, parity="N", stopbits=1,
                                 timeout=0.05, write_timeout=5)
        self.dec = Decoder()
        self.queue = deque()
        self.on_frame = None

    def send(self, data: bytes):
        n = self.ser.write(data)
        self.ser.flush()
        if n != len(data):
            raise IOError(f"短写: {n}/{len(data)}")

    def _pump(self):
        n = self.ser.in_waiting
        if n:
            for raw in self.dec.feed(self.ser.read(n)):
                if self.on_frame:
                    try:
                        self.on_frame(raw)
                    except Exception:
                        pass
                if raw[3:6] == HEARTBEAT_PREFIX:
                    continue
                self.queue.append(raw)
        else:
            time.sleep(0.01)

    def wait_for(self, predicate, timeout: float, label: str):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            while self.queue:
                raw = self.queue.popleft()
                op, body = parse_resp(raw)
                r = predicate(op, body, raw)
                if r is not None:
                    return r
            self._pump()
        raise TimeoutError(f"等待 {label} 超时")

    def close(self):
        self.ser.close()


# ---------- 端口枚举与探测 ----------
def list_ports() -> list:
    """列出本机所有串口，标出哪条是蓝牙 SPP、哪条是 USB 设备。

    「能不能不插蓝牙」这个问题，答案就在这张表里：如果插上 USB 线后
    多出一个 kind=usb 的口，说明设备在线上真的开了数据通道；没有就是只供电。
    """
    try:
        from serial.tools import list_ports as lp
    except ImportError:
        return []
    out = []
    try:
        items = list(lp.comports())
    except Exception:
        return []
    for p in items:
        hwid = (p.hwid or "")
        desc = p.description or ""
        dev = p.device or ""
        low = (hwid + " " + desc + " " + dev).lower()
        if "bthenum" in low or "bluetooth" in low or "spp" in low or "蓝牙" in low:
            kind = "bt"
        elif "usb" in low:
            kind = "usb"
        elif sys.platform == "darwin" and dev.startswith("/dev/cu.") \
                and "incoming" not in low and "debug-console" not in low:
            # macOS 把配对过的蓝牙 SPP 服务直接挂成 /dev/cu.<设备名>
            kind = "bt"
        else:
            kind = "other"
        out.append({"device": dev, "description": desc, "hwid": hwid,
                    "vid": p.vid, "pid": p.pid, "kind": kind})
    order = {"bt": 1, "usb": 0, "other": 2}
    return sorted(out, key=lambda x: (order.get(x["kind"], 3), x["device"]))


def probe_port(port: str, baud: int = 115200, timeout: float = 3.0) -> dict:
    """往这个口发一条 GET，看有没有设备协议回包。

    拿 `Device/GetStorageStatus` 当探针：它是 FINDINGS 里确认会回 JSON 的少数
    GET 之一；另外设备的 04 xx 55 短帧和 F7 心跳也一并算「这条线通了」。
    目的很直接——区分「这是一条能跑协议的数据线」和「这只是个充电口」。
    """
    res = {"port": port, "baud": baud, "ok": False, "reply": "",
           "frames": 0, "ms": None, "error": ""}
    t0 = time.monotonic()
    try:
        import serial
        ser = serial.Serial(port, baud, bytesize=8, parity="N", stopbits=1,
                            timeout=0.05, write_timeout=2)
    except Exception as e:
        res["error"] = f"打不开 {port}：{e}"
        return res
    try:
        time.sleep(0.2)          # pyserial: 开端口瞬间 DTR/RTS 有毛刺
        try:
            ser.reset_input_buffer()
        except Exception:
            pass
        body = json.dumps({"Command": "Device/GetStorageStatus"},
                          separators=(",", ":")).encode()
        ser.write(packet(0x01, body))
        ser.flush()
        dec = Decoder()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            n = ser.in_waiting
            if not n:
                time.sleep(0.02)
                continue
            for raw in dec.feed(ser.read(n)):
                res["frames"] += 1
                if raw[3] == 0x01:
                    text = raw[4:-3].decode("utf-8", "replace")
                else:
                    op, payload = parse_resp(raw)
                    if op is None:
                        op, payload = raw[3], raw[4:-3]
                    text = op.to_bytes(1, "big").hex() + " " + payload.hex()
                if text:
                    res["reply"] = text[:240]
                res["ok"] = True
                res["ms"] = int((time.monotonic() - t0) * 1000)
                return res
        res["error"] = (f"端口打开了，但 {timeout:.0f} 秒内没有回包"
                        "（多半只是供电口，或不是 Divoom 设备）")
    except Exception as e:
        res["error"] = f"{type(e).__name__}: {e}"
    finally:
        try:
            ser.close()
        except Exception:
            pass
    return res


# ---------- 图像 ----------
def prepare(path: str, fit: str, quality: int):
    img = Image.open(path)
    rgba = ImageOps.exif_transpose(img).convert("RGBA")
    flat = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
    flat.alpha_composite(rgba)
    rgb = flat.convert("RGB")
    if fit == "cover":
        rgb = ImageOps.fit(rgb, SIZE, Image.Resampling.NEAREST)
    elif fit == "stretch":
        rgb = rgb.resize(SIZE, Image.Resampling.NEAREST)
    else:
        scaled = ImageOps.contain(rgb, SIZE, Image.Resampling.NEAREST)
        canvas = Image.new("RGB", SIZE)
        canvas.paste(scaled, ((SIZE[0] - scaled.width) // 2, (SIZE[1] - scaled.height) // 2))
        rgb = canvas
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=quality, subsampling=0, optimize=True)
    return rgb, buf.getvalue()


def jpeg_blob(jpegs, period_ms: int) -> bytes:
    if not 1 <= len(jpegs) <= 255:
        raise ValueError("帧数需 1..255")
    out = bytearray(struct.pack(">BBHBB", 0x23, len(jpegs), period_ms, 8, 10))
    for jpeg in jpegs:
        out.extend(b"\x01" + struct.pack(">I", len(jpeg)) + jpeg)
    if len(out) > MAX_BLOB:
        raise ValueError(f"载荷 {len(out)}B 超过 {MAX_BLOB}B 预算, 请降质量/减帧")
    return bytes(out)


# ---------- 主流程 ----------
def push(link, jpegs, period_ms: int, delay_ms: int, verbose: bool, hold_ms: int = 0):
    blob = jpeg_blob(jpegs, period_ms)
    total = struct.pack("<I", len(blob))
    announce = packet(0x8B, b"\x00" + total)
    chunks = [packet(0x8B, b"\x01" + total + struct.pack("<H", i) + blob[o:o + CHUNK])
              for i, o in enumerate(range(0, len(blob), CHUNK))]

    if verbose:
        print(f"载荷 {len(blob)}B ({len(jpegs)} 帧, JPEG 共 {sum(len(j) for j in jpegs)}B) -> {len(chunks)} 块")
        print(f"announce: {announce.hex(' ')}")
        print(f"chunk[0]: {chunks[0][:20].hex(' ')} ...")

    t0 = time.monotonic()
    # 设备处理首包约需 2~4s, 单次 announce + 长等待即可; 反复重发反而让它重复入队
    last_err = None
    for attempt in range(1, 3):
        link.send(announce)
        try:
            link.wait_for(lambda op, b, raw: 1 if (op == 0x8B and b[:2] == b"\x00\x01") else None,
                          6.0, "READY")
            break
        except TimeoutError as e:
            last_err = e
            if verbose:
                print(f"  announce 第 {attempt} 次 6s 内无 READY, 再试一次")
    else:
        raise TimeoutError(f"announce 两次均无 READY ({last_err})")
    t_ready = time.monotonic()
    if verbose:
        print(f"READY  {(t_ready - t0) * 1000:.0f}ms")

    retries = {}
    for raw in chunks:
        link.send(raw)
        if delay_ms:
            time.sleep(delay_ms / 1000)
    t_sent = time.monotonic()
    if verbose:
        print(f"已发 {len(chunks)} 块  {(t_sent - t_ready) * 1000:.0f}ms")

    def done(op, body, raw):
        if op == 0xBD and body[:2] == b"\x13\x01":
            return "DONE"
        if op == 0x8B and len(body) >= 3 and body[0] == 1:
            idx = int.from_bytes(body[1:3], "little")
            retries[idx] = retries.get(idx, 0) + 1
            if retries[idx] > 3:
                raise RuntimeError(f"块 {idx} 重传超限")
            if verbose:
                print(f"  设备要求重传块 {idx}")
            link.send(chunks[idx])
        return None

    link.wait_for(done, 10.0 + len(chunks) * 0.05, "DONE")
    t_done = time.monotonic()
    if hold_ms:
        time.sleep(hold_ms / 1000)
    return dict(size=len(blob), chunks=len(chunks),
                frames=len(jpegs),
                ready_ms=round((t_ready - t0) * 1000),
                send_ms=round((t_sent - t_ready) * 1000),
                ack_ms=round((t_done - t_sent) * 1000),
                total_ms=round((t_done - t0) * 1000),
                retx=sum(retries.values()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image", nargs="+", help="一张或多张(多张=动画帧)")
    ap.add_argument("--mac", default=os.environ.get("DIVOOM_MAC", "B1:21:81:FC:8A:C7"))
    ap.add_argument("--channel", type=int, default=1)
    ap.add_argument("--serial", default=None, help="改用 COM 口, 如 COM4")
    ap.add_argument("--quality", type=int, default=72)
    ap.add_argument("--period", type=int, default=1000)
    ap.add_argument("--delay", type=int, default=12, help="块间隔 ms")
    ap.add_argument("--brightness", type=int, default=None, help="上传前先设亮度 0-100")
    ap.add_argument("--hold", type=int, default=0, help="DONE 后保持连接 ms")
    ap.add_argument("--fit", default="contain", choices=["contain", "cover", "stretch"])
    ap.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args()

    jpegs = []
    for p in a.image:
        rgb, jpeg = prepare(p, a.fit, a.quality)
        jpegs.append(jpeg)
        if not a.quiet:
            print(f"{p} -> {rgb.size[0]}x{rgb.size[1]} JPEG {len(jpeg)}B q={a.quality}")

    if a.serial:
        link = SerialLink(a.serial)
        print(f"链路: 串口 {a.serial}")
    else:
        try:
            link = RfcommLink(a.mac, a.channel)
            print(f"链路: RFCOMM {a.mac} ch{a.channel}")
        except Exception as e:
            print(f"RFCOMM 失败 ({type(e).__name__}: {e}), 回退串口 COM4")
            link = SerialLink("COM4")

    try:
        if a.brightness is not None:
            link.send(packet(0x32, bytes([max(0, min(100, a.brightness))])))
            print(f"预设亮度 {a.brightness}")
            time.sleep(0.4)
        r = push(link, jpegs, a.period, a.delay, not a.quiet, a.hold)
        print(f"完成: {r}")
    finally:
        link.close()


if __name__ == "__main__":
    main()
