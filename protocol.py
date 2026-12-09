#!/usr/bin/env python3
"""Divoom MiniToo 协议层：字节级移植自 core/divoom-send.swift。

与传输介质无关：只负责把命令/动画 blob 变成要写进 RFCOMM(SPP) 的字节流。
macOS 走 Swift daemon 的 FIFO，Windows 走 pyserial 的 COM 口，共用这一层。
"""
import os
import struct


def checksum(payload: bytes) -> bytes:
    """Swift: sum(payload) 的小端 16 位。"""
    s = sum(payload)
    return bytes([s & 0xFF, (s >> 8) & 0xFF])


def escape_payload(payload: bytes) -> bytes:
    """Swift escapePayload：0x01/0x02/0x03 → 0x03 + (byte+0x03)。

    默认不开（DIVOOM_ESCAPE=1 才开），保留以对齐 Swift 行为。
    """
    out = bytearray()
    for b in payload:
        if 0x01 <= b <= 0x03:
            out.append(0x03)
            out.append(b + 0x03)
        else:
            out.append(b)
    return bytes(out)


def frame(command: int, args: bytes = b"") -> bytes:
    """构造一帧：01 <len_lo> <len_hi> <cmd> <args> <cs_lo> <cs_hi> 02。

    len = len(args) + 3（cmd 自身 + 2 字节校验和）。
    """
    length = len(args) + 3
    payload = bytes([length & 0xFF, (length >> 8) & 0xFF, command]) + args
    body = payload + checksum(payload)
    if os.environ.get("DIVOOM_ESCAPE") == "1":
        body = escape_payload(body)
    return b"\x01" + body + b"\x02"


def frames_for_raw(hex_string: str) -> list[bytes]:
    """rawfile 里的一行，首个字节是 opcode，其余是参数。

    Swift 用 compactMap { UInt8($0, radix: 16) } —— 无法解析的 token 会被
    静默跳过。插件的 build_rawfile 生成的是 "raw 8b 00 ..." 这种命令行文本，
    靠跳过 "raw" 才能正确取到 opcode 0x8b，所以这里必须保持同样行为。
    """
    bs = bytearray()
    for p in hex_string.split():
        try:
            bs.append(int(p, 16))
        except ValueError:
            continue
    return [frame(bs[0], bytes(bs[1:]))] if bs else []


def frames_for_raw_file(path: str) -> list[bytes]:
    """读 rawfile（每行一条 raw 命令，# 开头是注释），返回帧列表。"""
    frames: list[bytes] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            hex_part = line.split("#", 1)[0]
            built = frames_for_raw(hex_part)
            if not built:
                raise ValueError("bad hex line: " + line)
            frames.extend(built)
    return frames


def frames_for_face(face_id: int) -> list[bytes]:
    return [frame(0x45, b"\x05"), frame(0xBD, bytes([0x17, face_id]))]


def frames_for_brightness(pct: int) -> list[bytes]:
    op = int(os.environ.get("DIVOOM_BRIGHT_OP", "32"), 16)
    return [frame(op, bytes([pct]))]


def frames_for_clock() -> list[bytes]:
    return [frame(0x45, bytes([0, 0, 0, 1, 0, 0, 0]))]


def framed_packets(data: bytes) -> list[bytes]:
    """从字节流里切出完整帧（对齐 Swift framedPackets，用于设备回包）。"""
    out: list[bytes] = []
    i = 0
    while i + 3 < len(data):
        if data[i] != 0x01:
            i += 1
            continue
        length = data[i + 1] | (data[i + 2] << 8)
        total = length + 4
        if length < 3 or total <= 0 or i + total > len(data):
            i += 1
            continue
        if data[i + total - 1] != 0x02:
            i += 1
            continue
        out.append(data[i:i + total])
        i += total
    return out


# ---------------------------------------------------------------- 动画载荷

def encode_blob(jpegs: list[bytes], speed_ms: int) -> bytes:
    """0x23 动画载荷头 + 每帧 01 + BE u32 长度 + JPEG。08 0a = 8x10 cells。"""
    blob = bytearray([0x23, len(jpegs),
                      (speed_ms >> 8) & 0xFF, speed_ms & 0xFF, 0x08, 0x0A])
    for j in jpegs:
        blob += b"\x01" + struct.pack(">I", len(j)) + j
    return bytes(blob)


def build_rawfile(blob: bytes) -> str:
    """把动画 blob 切成 256 字节块，产出 rawfile 文本（与插件 build_rawfile 一致）。"""
    total = len(blob)
    lines = ["raw 8b 00 " + struct.pack("<I", total).hex(" ")]
    for idx, chunk in enumerate(blob[i:i + 256] for i in range(0, total, 256)):
        lines.append("raw 8b 01 " + struct.pack("<I", total).hex(" ")
                     + " " + struct.pack("<H", idx).hex(" ")
                     + " " + chunk.hex(" "))
    return "\n".join(lines) + "\n"


def parse_command(tokens: list[str], default_delay_ms: int = 40) -> list[tuple[bytes, int]]:
    """与 Swift parseCommand 对齐。返回 [(帧, 该帧发送后延迟 ms)]。"""
    if not tokens:
        raise ValueError("empty command")
    verb, rest = tokens[0], tokens[1:]
    if verb == "face" and len(rest) == 1:
        return [(f, default_delay_ms) for f in frames_for_face(int(rest[0]))]
    if verb == "brightness" and len(rest) == 1:
        return [(f, default_delay_ms) for f in frames_for_brightness(int(rest[0]))]
    if verb == "clock":
        return [(f, default_delay_ms) for f in frames_for_clock()]
    if verb == "raw" and rest:
        return [(f, default_delay_ms) for f in frames_for_raw(" ".join(rest))]
    if verb == "rawfile" and 1 <= len(rest) <= 2:
        delay = int(rest[1]) if len(rest) == 2 else default_delay_ms
        return [(f, delay) for f in frames_for_raw_file(rest[0])]
    if verb == "json" and rest:
        raw = " ".join(rest).encode("utf-8")
        return [(frame(0x01, raw), default_delay_ms)]
    raise ValueError("unknown command: " + " ".join(tokens))
