#!/usr/bin/env python3
"""跨平台 SPP 传输层。

macOS: 复用已构建的 Swift daemon（IOBluetooth），命令写 /tmp/divoom.fifo。
Windows: 已配对设备暴露为虚拟 COM 口，用 pyserial 按 MAC 找到 outgoing 口直写。
协议字节由 protocol.py 生成，两边完全一致。
"""
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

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


class WinSerialTransport:
    """Windows SPP：打开 COM 口，按帧写入。

    一次会话内保持串口打开；帧间按 delay_ms 休眠。写失败会重开一次串口重试
    （对应 Swift 的 ensureChannelOpen：睡眠/手机抢连会掉链）。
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
        return self.fifo.exists() or (self.dv and self.dv.exists())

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


def default_transport(mac: str | None = None, port: str | None = None):
    """按平台返回传输实例；调用方负责 close()。"""
    if IS_WIN:
        if not mac:
            raise RuntimeError("Windows 需要 MAC 地址（DIVOOM_MAC 或 --mac）")
        return WinSerialTransport(mac, port)
    if IS_MAC:
        return MacFifoTransport()
    raise RuntimeError("未支持的平台: " + platform.system())
