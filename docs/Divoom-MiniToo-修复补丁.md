# divoom.exe 修复补丁（3 处改动）

结论：**帧构造/校验和是对的，不要动。** 要改的是「用哪个通道」和「缺一条推图命令」。

---

## 1. transport.py — 换成直连 RFCOMM channel 1

现状：pyserial 开 `COMx`（SPP 虚拟口）。可用，但每条新连接的首包会丢，且 COM 口会被音频 profile 干扰。

改为原生蓝牙 socket（Python 3.11 Windows 上 `AF_BLUETOOTH=32`、`BTPROTO_RFCOMM=3` 都可用）：

```python
import socket

class RfcommTransport:
    def __init__(self, mac: str, channel: int = 1, timeout: float = 8.0):
        self.sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                                  socket.BTPROTO_RFCOMM)
        self.sock.settimeout(timeout)
        self.sock.connect((mac, channel))      # channel 恒为 1

    def write(self, data: bytes):
        self.sock.sendall(data)

    def read(self, n: int = 4096) -> bytes:
        try:
            return self.sock.recv(n)
        except socket.timeout:
            return b""

    def close(self):
        try: self.sock.shutdown(socket.SHUT_RDWR)
        except OSError: pass
        self.sock.close()
```

`--com` 可以保留作为回退（COM4 实测也能跑通，但每次要多等约 2.4s 重试）。

---

## 2. protocol.py:65 — rawfile 用 utf-8 读二进制，必崩

现状：

```python
File "protocol.py", line 65, in frames_for_raw_file
UnicodeDecodeError: 'utf-8' codec can't decode byte 0xff in position 0
```

任何 JPEG/PNG 都会被这行打死。改为二进制读取；只有确实是 `.txt`/`.hex` 文本帧描述时才走文本解析：

```python
def frames_for_raw_file(path):
    raw = open(path, "rb").read()          # 不要 decode
    if raw[:1] in (b"{", b"\x01") or _looks_like_hex_text(raw):
        return frames_from_hex_text(raw.decode("utf-8", "replace"))
    return frames_from_binary(raw)         # 原样发送
```

---

## 3. protocol.py — 新增 0x8B 推图（这是设备真正接受的图像命令）

`0x44` 不是这台设备的推图命令。MiniToo 用 `0x8B = SPP_APP_NEW_GIF_CMD2020`：

```
信封   01 | len:u16le | opcode | body | ck:u16le | 02
       len = len(body)+3 ; ck = sum(len_bytes + opcode + body) & 0xffff   # 你原有公式, 不要改

announce  8B 00 total:u32le
chunk     8B 01 total:u32le index:u16le data[<=256]

JPEG 容器 23 | count:u8 | period_ms:u16be | rows=08 | cols=0A | 01 | jpeg_size:u32be | JPEG
          rows=8, cols=10 -> 8*16=128 高, 10*16=160 宽

回包 (外层 opcode 04, body = <echo_op> 55 <data>)
       READY 04 8b 55 00 01          允许发块
       重传  04 8b 55 01 idx:u16le   重发该块 (最多 3 次)
       DONE  04 bd 55 13 01          传输完成
       心跳  04 f7 55 ...            必须丢弃, 不是 ACK
```

```python
import io, struct
from PIL import Image, ImageOps

SIZE, MAX_BLOB, CHUNK = (160, 128), 16000, 256

def jpeg_blob(image, period_ms=1000, quality=72):
    img = ImageOps.exif_transpose(image).convert("RGBA")
    flat = Image.new("RGBA", img.size, (0, 0, 0, 255)); flat.alpha_composite(img)
    rgb = ImageOps.contain(flat.convert("RGB"), SIZE, Image.Resampling.NEAREST)
    canvas = Image.new("RGB", SIZE)
    canvas.paste(rgb, ((SIZE[0]-rgb.width)//2, (SIZE[1]-rgb.height)//2))
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=quality, subsampling=0, optimize=True)
    jpeg = buf.getvalue()
    out = bytearray(struct.pack(">BBHBB", 0x23, 1, period_ms, 8, 10))
    out += b"\x01" + struct.pack(">I", len(jpeg)) + jpeg
    if len(out) > MAX_BLOB:
        raise ValueError(f"载荷 {len(out)}B 超 16KB, 请降 quality")
    return bytes(out)

def upload_packets(blob):
    total = struct.pack("<I", len(blob))
    announce = frame(0x8B, b"\x00" + total)
    chunks = [frame(0x8B, b"\x01" + total + struct.pack("<H", i) + blob[o:o+CHUNK])
              for i, o in enumerate(range(0, len(blob), CHUNK))]
    return announce, chunks
```

传输时序（真机实测，MiniToo 已确认出画面）：

```
send(announce) → 等 READY(单次, 超时 6s; 实测 359ms 就到) → 逐块 send + 12ms 间隔
→ 等 DONE(超时 10s + 0.05s*块数), 期间若收到"重传 idx"则补发该块
```

⚠️ 不要把 announce 反复重发。首包丢失是假象：**重复即可**让设备把同一份载荷入队两次，反而变慢（实测重复时 READY 要 2.4s，单次只要 0.36s）。

---

## 4. divoom.py — 加子命令 + 修 --mac 不生效

```python
sub.add_parser("image").add_argument("path")     # send image <path>
```

`rawfile` 那个独立子命令没接 `--mac`：把 `rawfile` 也挂到带 `--mac/--com` 的主 parser 下，或统一走 `send rawfile`。

---

## 5. 别让设备切走

上传成功后**不要再发 `0x45`（face/表盘切换）**。某些固件切表盘会让刚推的图只闪一下就被顶掉。
