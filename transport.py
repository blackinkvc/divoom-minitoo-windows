#!/usr/bin/env python3
"""跨平台 SPP 传输层。

macOS: 复用外部 daemon（IOBluetooth），命令文本写 /tmp/divoom.fifo。
Windows: 已配对设备暴露为虚拟 COM 口，用 pyserial 按 MAC 找到 outgoing 口直写。
协议字节由 protocol.py 生成，两边完全一致。

外部 daemon 不在本仓库内，需用户自行获取；出处与许可说明见 NOTICE.md。
"""
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

import protocol

IS_WIN = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"

MACOS_FIFO = Path(os.environ.get("DIVOOM_FIFO", "/tmp/divoom.fifo"))
MACOS_DV = Path(os.environ.get("DIVOOM_MAC_DV", ""))
MACOS_LOG = Path("/tmp/divoom-send.log")

SPP_UUID = "00001101-0000-1000-8000-00805F9B34FB"


def normalize_mac(mac: str) -> str:
    return "".join(c for c in mac.upper() if c.isalnum())


def mac_variants(mac: str) -> set[str]:
    """MAC 在 Windows hwid 里可能正序或小端，两种都认。"""
    h = normalize_mac(mac)
    if len(h) != 12:
        return {h}
    le = "".join(reversed([h[i:i + 2] for i in range(0, 12, 2)]))
    return {h, le}


# ---------------------------------------------------------------- Windows

def rfcomm_available() -> bool:
    """Windows 上 Python 是否暴露 AF_BLUETOOTH/BTPROTO_RFCOMM（3.11+ 有）。"""
    if not IS_WIN:
        return False
    return hasattr(socket, "AF_BLUETOOTH") and hasattr(socket, "BTPROTO_RFCOMM")

def list_bt_ports(mac: str | None = None) -> list[dict]:
    """列出蓝牙 SPP 虚拟串口。给 mac 时优先匹配该设备的 outgoing 口。"""
    if not IS_WIN:
        return []
    try:
        import serial.tools.list_ports
    except ImportError:
        return []
    variants = mac_variants(mac) if mac else set()
    out = []
    for p in serial.tools.list_ports.comports():
        hwid = (p.hwid or "").upper()
        is_spp = "BTHENUM" in hwid and SPP_UUID in hwid
        desc = p.description or ""
        if not is_spp and "Bluetooth" not in desc and "蓝牙" not in desc:
            continue
        addr = ""
        if is_spp and "_" in hwid:
            addr = hwid.rsplit("&", 1)[-1].split("_")[0]
        direction = "outgoing" if addr and addr != "000000000000" else (
            "incoming" if addr else "unknown")
        matched = bool(variants and addr in variants)
        out.append({"device": p.device, "description": desc, "hwid": hwid,
                    "address": addr, "direction": direction, "matched": matched})
    return out


def find_com_port(mac: str) -> str | None:
    """按 MAC 找 outgoing COM 口；找不到就让用户在设置里配对/手动加传出端口。"""
    ports = list_bt_ports(mac)
    for p in ports:
        if p["matched"] and p["direction"] == "outgoing":
            return p["device"]
    for p in ports:
        if p["direction"] == "outgoing":
            return p["device"]
    return None


def _win_com_for_mac_registry(mac: str) -> str | None:
    """兜底：从注册表按 MAC 反查 COM 口（list_ports 认不出时）。"""
    if not IS_WIN:
        return None
    try:
        import winreg
    except ImportError:
        return None
    variants = mac_variants(mac)
    base = r"SYSTEM\CurrentControlSet\Enum\BTHENUM"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
            i = 0
            while True:
                try:
                    parent = winreg.EnumKey(root, i)
                    i += 1
                except OSError:
                    break
                if "LOCALMFG" not in parent:
                    continue
                with winreg.OpenKey(root, parent) as k:
                    j = 0
                    while True:
                        try:
                            child = winreg.EnumKey(k, j)
                            j += 1
                        except OSError:
                            break
                        if not any(v in child.upper() for v in variants):
                            continue
                        sub = base + "\\" + parent + "\\" + child + "\\Device Parameters"
                        try:
                            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub) as d:
                                return winreg.QueryValueEx(d, "PortName")[0]
                        except OSError:
                            pass
    except OSError:
        pass
    return None


class BlobUploadMixin:
    """0x8B 推图握手流程，RFCOMM 与 COM 两条链路共用。

    子类需提供 write(bytes) 和 wait_for(predicate, timeout, label)。
    关键点（真机实测）：announce 只发一次，等 READY 最长 6s；重复发
    announce 会让设备把同一份载荷入队两次，反而更慢（重复时 READY 要
    2.4s，单次只要 0.36s）。
    """

    def upload_blob(self, blob: bytes, delay_ms: int = protocol.CHUNK_GAP_MS,
                    verbose: bool = False) -> dict:
        announce, chunks = protocol.upload_packets(blob)
        t0 = time.monotonic()
        last_err = None
        for _ in range(2):
            self.write(announce)
            try:
                self.wait_for(
                    lambda op, b, raw: True if (op == 0x8B and b[:2] == b"\x00\x01") else None,
                    6.0, "READY")
                break
            except TimeoutError as e:
                last_err = e
        else:
            raise TimeoutError("announce 两次均无 READY（%s）" % last_err)
        t_ready = time.monotonic()

        for raw in chunks:
            self.write(raw)
            if delay_ms:
                time.sleep(delay_ms / 1000.0)
        t_sent = time.monotonic()

        retries: dict[int, int] = {}

        def on_done(op, body, raw):
            if op == 0xBD and body[:2] == b"\x13\x01":
                return "DONE"
            if op == 0x8B and len(body) >= 3 and body[0] == 1:
                idx = int.from_bytes(body[1:3], "little")
                retries[idx] = retries.get(idx, 0) + 1
                if retries[idx] > 3 or idx >= len(chunks):
                    raise RuntimeError("块 %d 重传超限" % idx)
                self.write(chunks[idx])
            return None

        self.wait_for(on_done, 10.0 + len(chunks) * 0.05, "DONE")
        t_done = time.monotonic()
        return {
            "size": len(blob), "chunks": len(chunks),
            "ready_ms": round((t_ready - t0) * 1000),
            "send_ms": round((t_sent - t_ready) * 1000),
            "ack_ms": round((t_done - t_sent) * 1000),
            "total_ms": round((t_done - t0) * 1000),
            "retx": sum(retries.values()),
        }


class RfcommTransport(BlobUploadMixin):
    """Windows 原生 RFCOMM（推荐）：直连设备 SPP channel 1。

    为什么不用 COM 口：Windows 把 SPP 虚拟成串口后，每条新连接首包常丢，
    且 COM 口会被同设备的音频 profile 干扰（表现为偶发卡死）。直连 socket
    没有这层转发，READY 约 30-60ms（COM 口实测要 2.4s 左右）。

    提供与 WinSerialTransport 相同的 send(frames) 接口，另加
    wait_for()/send_blob() 供 0x8B 握手流程使用。
    """

    def __init__(self, mac: str, channel: int = 1, timeout: float = 8.0):
        if not rfcomm_available():
            raise RuntimeError("当前 Python 不支持 AF_BLUETOOTH RFCOMM（需 3.11+）")
        self.mac = mac
        self.channel = channel
        self.sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                                  socket.BTPROTO_RFCOMM)
        self.sock.settimeout(timeout)
        self.dec = protocol.Decoder()
        self.queue: deque[bytes] = deque()
        self.sock.connect((mac, channel))

    def write(self, data: bytes):
        self.sock.sendall(data)

    def _pump(self):
        try:
            data = self.sock.recv(4096)
        except socket.timeout:
            return
        if not data:
            raise ConnectionError("设备断开连接")
        for raw in self.dec.feed(data):
            if raw[3:6] == protocol.HEARTBEAT_PREFIX:
                continue  # 心跳不是 ACK
            self.queue.append(raw)

    def wait_for(self, predicate, timeout: float, label: str):
        """轮询回包直到 predicate 返回非 None。"""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            while self.queue:
                raw = self.queue.popleft()
                op, body = protocol.parse_resp(raw)
                got = predicate(op, body, raw)
                if got is not None:
                    return got
            self.sock.settimeout(max(0.05, min(0.25, end - time.monotonic())))
            self._pump()
        raise TimeoutError("等待 %s 超时" % label)

    def send(self, frames: list[tuple[bytes, int]], progress=None):
        total = len(frames)
        for idx, (data, delay_ms) in enumerate(frames):
            self.write(data)
            if delay_ms:
                time.sleep(delay_ms / 1000.0)
            if progress:
                progress(idx + 1, total)
        return total

    def read(self, size: int = 256) -> bytes:
        try:
            return self.sock.recv(size)
        except socket.timeout:
            return b""

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class WinSerialTransport(BlobUploadMixin):
    """Windows SPP：打开 COM 口，按帧写入。

    一次会话内保持串口打开；帧间按 delay_ms 休眠。写失败会重开一次串口重试
    （设备行为：睡眠或手机抢连会让链路掉线，需要重连一次）。

    注意这是回退路径：COM 口每条新连接首包容易丢、READY 等待约 2.4s，
    能用 RFCOMM 就别用这个。
    """

    def __init__(self, mac: str, port: str | None = None, baudrate: int = 115200):
        self.mac = mac
        self.port = port or find_com_port(mac) or _win_com_for_mac_registry(mac)
        if not self.port:
            raise RuntimeError(
                "找不到设备 COM 口。请先在 Windows 蓝牙设置里配对 MiniToo，"
                "然后到「更多蓝牙选项 → COM 端口 → 添加 → 传出」手动添加。"
            )
        self.baudrate = baudrate
        self.ser = None
        self.dec = protocol.Decoder()
        self.queue: deque[bytes] = deque()

    def open(self):
        import serial
        self.ser = serial.Serial(
            port=self.port, baudrate=self.baudrate,
            bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE, timeout=0.2, write_timeout=2,
        )
        time.sleep(0.2)  # pyserial FAQ: 打开时 RTS/DTR 有毛刺
        self.ser.reset_input_buffer()

    def _ensure(self):
        if self.ser is None or not self.ser.is_open:
            self.open()

    def write(self, data: bytes):
        self._ensure()
        try:
            self.ser.write(data)
            self.ser.flush()
        except Exception:
            try:
                if self.ser:
                    self.ser.close()
            except Exception:
                pass
            self.ser = None
            self.open()
            self.ser.write(data)
            self.ser.flush()

    def send(self, frames: list[tuple[bytes, int]], progress=None):
        """frames: [(帧, 发完延迟 ms)]，与 protocol.parse_command 对齐。"""
        self._ensure()
        total = len(frames)
        for idx, (data, delay_ms) in enumerate(frames):
            self.write(data)
            if delay_ms:
                time.sleep(delay_ms / 1000.0)
            if progress:
                progress(idx + 1, total)
        return total

    def read(self, size: int = 256) -> bytes:
        if self.ser is None or not self.ser.is_open:
            return b""
        return self.ser.read(size) or b""

    def _pump(self):
        self._ensure()
        n = self.ser.in_waiting
        if not n:
            time.sleep(0.01)
            return
        for raw in self.dec.feed(self.ser.read(n)):
            if raw[3:6] == protocol.HEARTBEAT_PREFIX:
                continue
            self.queue.append(raw)

    def wait_for(self, predicate, timeout: float, label: str):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            while self.queue:
                raw = self.queue.popleft()
                op, body = protocol.parse_resp(raw)
                got = predicate(op, body, raw)
                if got is not None:
                    return got
            self._pump()
        raise TimeoutError("等待 %s 超时" % label)

    def close(self):
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None


# ---------------------------------------------------------------- macOS

class MacFifoTransport:
    """macOS：命令文本写 Swift daemon 的 FIFO。daemon 自己负责 RFCOMM。"""

    def __init__(self, fifo: Path = MACOS_FIFO, dv: Path = MACOS_DV):
        self.fifo = fifo
        self.dv = dv

    def available(self) -> bool:
        if self.fifo.exists():
            return True
        # DIVOOM_MAC_DV 未设置时 Path("") 会指向当前目录，不能当存在判断
        return bool(str(self.dv)) and self.dv.exists()

    def send_command(self, tokens: list[str]):
        if not self.fifo.exists():
            raise RuntimeError(
                "macOS 蓝牙 daemon 未启动（FIFO 不存在）。请先运行 dv start <MAC>。"
            )
        with open(self.fifo, "w", encoding="utf-8") as fh:
            fh.write(" ".join(tokens) + "\n")

    def rawfile(self, path: str, delay_ms: int = 40):
        self.send_command(["rawfile", path, str(delay_ms)])

    def close(self):
        pass


def open_windows_transport(mac: str, port: str | None = None,
                           force_com: bool = False):
    """Windows 建链：默认 RFCOMM 直连，失败回退 COM 口（补丁 §1）。

    回退是有代价的：COM 口每次新建连接首包容易丢、且要等约 2.4s，所以只在
    RFCOMM 不可用（老 Python / 蓝牙栈不支持）或显式要 --com 时才走。
    """
    if not force_com and port is None and rfcomm_available():
        try:
            return RfcommTransport(mac)
        except Exception as e:
            print("[transport] RFCOMM 失败（%s: %s），回退 COM 口"
                  % (type(e).__name__, e), file=sys.stderr)
    return WinSerialTransport(mac, port)


def default_transport(mac: str | None = None, port: str | None = None):
    """按平台返回传输实例；调用方负责 close()。"""
    if IS_WIN:
        if not mac:
            raise RuntimeError("Windows 需要 MAC 地址（DIVOOM_MAC 或 --mac）")
        return open_windows_transport(mac, port)
    if IS_MAC:
        return MacFifoTransport()
    raise RuntimeError("未支持的平台: " + platform.system())
