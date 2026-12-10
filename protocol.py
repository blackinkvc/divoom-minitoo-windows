#!/usr/bin/env python3
"""MiniToo 线协议：把命令与动画载荷编译成 RFCOMM 上要写出去的字节流。

本模块与传输介质无关。传输层（macOS 的 FIFO / Windows 的串口）只负责把这里
产出的字节送出去，两边共用同一份编码结果，因此 Windows 与 macOS 发出的字节
完全一致。

线格式的出处
------------
MiniToo 没有公开协议文档，帧格式与 opcode 语义来自社区逆向记录，主要参考
bugzmanov/divoom-minitoo 的 FINDINGS.md（实时动画 `0x8B` 见 §8i，opcode
总表见 §9）。**本文件是按该格式重新实现的 Python 版本，不含其任何源码。**

帧信封
------
所有下行命令都是同一种信封::

    01  <len_lo> <len_hi>  <cmd> <args...>  <cs_lo> <cs_hi>  02
    │   └──── u16 小端 ────┘                └─ 小端校验和 ─┘   │
    └ 起始                                                      └ 结束

`len` = len(args) + 3（cmd 一个字节 + 校验和两个字节）。校验和是
`(len_lo + len_hi + cmd + args...)` 的低 16 位。设备回包用同一信封，但 cmd
固定为 `0x04`，其后第一个参数字节是「被回应命令的 opcode」，第二个是 `0x55`。

可选转义
--------
正文里的 `0x01/0x02/0x03` 会与信封标志冲突，规范允许把它们转义成
`0x03 + (byte + 0x03)`。MiniToo 实测不需要，默认关闭；置环境变量
`DIVOOM_ESCAPE=1` 可打开，用于验证旧固件。
"""
import os
import struct

# ---------------------------------------------------------------- 设备常量
WIDTH, HEIGHT = 160, 128

SOF, EOF = 0x01, 0x02
ESC_BYTE, ESC_SHIFT = 0x03, 0x03

# 信封里的命令字节（opcode）
OP_SET_MODE = 0x45          # SPP_SET_BOX_MODE：设显示模式
OP_BRIGHTNESS = 0x32        # SPP_SET_SYSTEM_BRIGHT：MiniToo 认这个；0x74 部分固件无效
OP_EXT = 0xBD               # SPP_DIVOOM_EXTERN_CMD：扩展命令分发器
OP_ANIM_STREAM = 0x8B       # SPP_APP_NEW_GIF_CMD2020：实时动画上传
OP_RESPONSE = 0x04          # 设备回包
RESP_MARKER = 0x55          # 回包正文前的固定标记

# 0xBD 下的一级扩展
EXT_SELECT_CUSTOM = 0x17    # 选 Custom 页（Channel/SetClockSelectId）

# 0x8B 上传序列的子类型
ANIM_ANNOUNCE = 0x00
ANIM_CHUNK = 0x01

# 动画载荷
BLOB_MAGIC = 0x23           # W2.c.r 载荷头
CELL_ROWS, CELL_COLS = 8, 10   # 16px 单元格：8*16=128 高、10*16=160 宽
FRAME_MARK = 0x01           # 每帧前的标记
MAX_BLOB = 16000            # 单份载荷上限，超了设备会丢
MAX_CHUNK = 256             # 0x8B 分块上限
CHUNK_GAP_MS = 12           # 分块之间的稳定间隔


# ---------------------------------------------------------------- 信封
def checksum(payload: bytes) -> bytes:
    """正文的 16 位和，小端。"""
    s = sum(payload)
    return bytes([s & 0xFF, (s >> 8) & 0xFF])


def escape_payload(payload: bytes) -> bytes:
    """把与信封标志冲突的 0x01..0x03 转义成 `0x03, byte+0x03`。"""
    out = bytearray()
    for b in payload:
        if SOF <= b <= ESC_SHIFT:
            out.extend((ESC_BYTE, b + ESC_SHIFT))
        else:
            out.append(b)
    return bytes(out)


def frame(command: int, args: bytes = b"") -> bytes:
    """按信封格式封一帧。`len` 是正文长度，含 cmd 与两个校验字节。"""
    length = len(args) + 3
    payload = bytes([length & 0xFF, (length >> 8) & 0xFF, command]) + args
    body = payload + checksum(payload)
    if os.environ.get("DIVOOM_ESCAPE") == "1":
        body = escape_payload(body)
    return bytes([SOF]) + body + bytes([EOF])


# ---------------------------------------------------------------- 下行命令
def frames_for_face(face_id: int) -> list[bytes]:
    """切到指定 Custom 页。

    两步：先 `0x45/0x05` 把视图切到 design（MiniToo 上不产生可见效果，保留是
    为了兼容其它机型），再由 `0xBD/0x17` 真正选中 Custom 编号。
    """
    return [frame(OP_SET_MODE, bytes([0x05])), frame(OP_EXT, bytes([EXT_SELECT_CUSTOM, face_id]))]


def frames_for_brightness(pct: int) -> list[bytes]:
    """设亮度百分比。opcode 默认 0x32，可用 `DIVOOM_BRIGHT_OP` 覆盖为其它固件值。"""
    op = int(os.environ.get("DIVOOM_BRIGHT_OP", "32"), 16)
    return [frame(op, bytes([pct]))]


def frames_for_clock() -> list[bytes]:
    """回到时钟视图：clock=0、12 小时制、无天气/温度/日历。"""
    return [frame(OP_SET_MODE, bytes([0, 0, 0, 1, 0, 0, 0]))]


def frames_for_raw(hex_string: str) -> list[bytes]:
    """把一行十六进制文本封成一帧：首字节是 opcode，其余是参数。

    非十六进制的 token 会被忽略而不是报错——插件产出的 rawfile 是
    `raw 8b 00 ...` 这种带动词的文本，靠忽略 `raw` 才能取到真正的 opcode。
    """
    values = bytearray()
    for token in hex_string.split():
        try:
            values.append(int(token, 16))
        except ValueError:
            continue
    return [frame(values[0], bytes(values[1:]))] if values else []


def frames_for_raw_file(path: str) -> list[bytes]:
    """读 rawfile 并转成待发帧列表。

    两种形态：一种是文本 hex 描述（每行一条命令），另一种是已封装好的二进制
    帧。一律按二进制读，含非 UTF-8 字节的文件不会被当成文本而崩溃。
    """
    with open(path, "rb") as fh:
        raw = fh.read()
    if not raw:
        return []
    if looks_like_hex_text(raw):
        built: list[bytes] = []
        for line in raw.decode("utf-8", "replace").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            frames = frames_for_raw(line)
            if not frames:
                raise ValueError("bad hex line: " + line)
            built.extend(frames)
        return built
    return [raw]


def looks_like_hex_text(raw: bytes) -> bool:
    """判断 rawfile 是文本 hex 描述还是二进制帧。"""
    sample = raw[:4096]
    if b"\x00" in sample:                 # 二进制帧里几乎不可能没有 NUL
        return False
    try:
        text = sample.decode("utf-8")
    except UnicodeDecodeError:
        return False
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        tokens = line.split()
        if tokens[0] in ("raw", "face", "brightness", "clock", "json"):
            return True
        try:
            [int(t, 16) for t in tokens]
            return True
        except ValueError:
            return False
    return False


# ---------------------------------------------------------------- 上行回包
HEARTBEAT_PREFIX = bytes([OP_RESPONSE, 0xF7, RESP_MARKER])


class Decoder:
    """从字节流里切出完整且校验正确的帧，其余字节丢弃。

    设备回包与心跳可能交错到达，也可能被串口切成半帧，所以需要一个带缓冲的
    增量解析器而不是逐次 `read()` 后直接比对。
    """

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self.buf.extend(data)
        out: list[bytes] = []
        while self.buf:
            if self.buf[0] != SOF:
                del self.buf[0]
                continue
            if len(self.buf) < 3:
                break
            length = int.from_bytes(self.buf[1:3], "little")
            if length < 3 or len(self.buf) < length + 4:
                break
            raw = bytes(self.buf[:length + 4])
            del self.buf[:length + 4]
            if raw[-1] != EOF:
                continue
            if (sum(raw[1:-3]) & 0xFFFF) != int.from_bytes(raw[-3:-1], "little"):
                continue
            out.append(raw)
        return out


def framed_packets(data: bytes) -> list[bytes]:
    """无缓冲版本的切帧，用于已完整读到的数据块。"""
    out: list[bytes] = []
    i = 0
    while i + 3 < len(data):
        if data[i] != SOF:
            i += 1
            continue
        length = data[i + 1] | (data[i + 2] << 8)
        total = length + 4
        if length < 3 or i + total > len(data):
            i += 1
            continue
        if data[i + total - 1] != EOF:
            i += 1
            continue
        out.append(data[i:i + total])
        i += total
    return out


def parse_resp(raw: bytes) -> tuple[int | None, bytes]:
    """回包 -> `(被回应的 opcode, 正文)`。正文已去掉 `0x55` 标记。

    不是 `0x04/0x55` 形态的一律返回 `(None, b"")`，调用方据此区分心跳与 ACK。
    """
    if len(raw) < 8 or raw[3] != OP_RESPONSE or raw[5] != RESP_MARKER:
        return None, b""
    return raw[4], bytes(raw[6:-3])


# ---------------------------------------------------------------- 动画载荷
def encode_blob(jpegs: list[bytes], speed_ms: int) -> bytes:
    """把若干 JPEG 帧打成 `0x23` 载荷：`magic, 帧数, speed(u16 BE), 8, 10`。

    每帧前缀是 `0x01` + 大端 u32 长度。cell 网格写死 8×10，因为设备只在
    160×128 这一种尺寸上工作。
    """
    if not 1 <= len(jpegs) <= 255:
        raise ValueError("帧数需在 1..255")
    blob = bytearray([BLOB_MAGIC, len(jpegs),
                      (speed_ms >> 8) & 0xFF, speed_ms & 0xFF, CELL_ROWS, CELL_COLS])
    for jpeg in jpegs:
        blob += bytes([FRAME_MARK]) + struct.pack(">I", len(jpeg)) + jpeg
    if len(blob) > MAX_BLOB:
        raise ValueError("载荷 %d 字节超上限 %d，请降低 JPEG 质量或减少帧数"
                         % (len(blob), MAX_BLOB))
    return bytes(blob)


def upload_packets(blob: bytes) -> tuple[bytes, list[bytes]]:
    """生成 `0x8B` 上传序列：一条 announce 加若干数据块。

    设备收到 announce 后回 READY，逐块收完回 DONE；块索引与总长都是小端。
    超过一个块的长度必须走这个握手流程，不能当裸帧发。
    """
    total = struct.pack("<I", len(blob))
    announce = frame(OP_ANIM_STREAM, bytes([ANIM_ANNOUNCE]) + total)
    chunks = [frame(OP_ANIM_STREAM,
                    bytes([ANIM_CHUNK]) + total + struct.pack("<H", idx) + blob[off:off + MAX_CHUNK])
              for idx, off in enumerate(range(0, len(blob), MAX_CHUNK))]
    return announce, chunks


def build_rawfile(blob: bytes) -> str:
    """把载荷切成 256 字节块，产出 rawfile 文本（每行一条 hex 命令）。"""
    total = len(blob)
    lines = ["raw 8b 00 " + struct.pack("<I", total).hex(" ")]
    for idx, chunk in enumerate(blob[off:off + MAX_CHUNK]
                                for off in range(0, total, MAX_CHUNK)):
        lines.append("raw 8b 01 " + struct.pack("<I", total).hex(" ")
                     + " " + struct.pack("<H", idx).hex(" ")
                     + " " + chunk.hex(" "))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 命令解析
def parse_command(tokens: list[str], default_delay_ms: int = 40) -> list[tuple[bytes, int]]:
    """命令行 token -> `[(要发的帧, 该帧之后的间隔 ms)]`。

    只覆盖实际用到的子集；未知动词直接抛 `ValueError`，由调用方转成用户可读
    的错误，而不是静默忽略。
    """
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
        return [(frame(0x01, " ".join(rest).encode("utf-8")), default_delay_ms)]
    raise ValueError("unknown command: " + " ".join(tokens))
