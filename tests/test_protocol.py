#!/usr/bin/env python3
"""协议层回归测试：验证 Python 实现与 Swift 字节级一致。"""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import protocol


class TestProtocol(unittest.TestCase):
    def test_checksum(self):
        # Swift: checksum([0x04,0x00,0x8b,0x00,0x00,0x00,0x01]) -> sum=0x90
        self.assertEqual(protocol.checksum(bytes([4, 0, 0x8B, 0, 0, 0, 1])),
                         bytes([0x90, 0x00]))
        self.assertEqual(protocol.checksum(bytes([0xFF, 0xFF])), bytes([0xFE, 0x01]))

    def test_frame_shape(self):
        # frame(0x8B, 00 00 00 01) -> 01 07 00 8b 00 00 00 01 cs_lo cs_hi 02
        f = protocol.frame(0x8B, bytes([0, 0, 0, 1]))
        self.assertEqual(f[0], 0x01)
        self.assertEqual(f[-1], 0x02)
        self.assertEqual(f[1] | (f[2] << 8), 4 + 3)
        self.assertEqual(f[3], 0x8B)
        self.assertEqual(f[4:8], bytes([0, 0, 0, 1]))
        self.assertEqual(len(f), 1 + (4 + 3) + 2 + 1)  # 起始 + payload + cs + 结束

    def test_known_frames(self):
        # 对照 Swift framesForFace / framesForClock 手工算出的字节
        self.assertEqual(protocol.frames_for_face(3)[0],
                         bytes([0x01, 0x04, 0x00, 0x45, 0x05, 0x4E, 0x00, 0x02]))
        self.assertEqual(protocol.frames_for_face(3)[1],
                         bytes([0x01, 0x05, 0x00, 0xBD, 0x17, 0x03, 0xDC, 0x00, 0x02]))
        self.assertEqual(protocol.frames_for_clock()[0],
                         bytes([0x01, 0x0A, 0x00, 0x45, 0, 0, 0, 1, 0, 0, 0,
                                0x50, 0x00, 0x02]))

    def test_escape(self):
        os.environ["DIVOOM_ESCAPE"] = "1"
        try:
            f = protocol.frame(0x01, b"\x02")
            self.assertIn(bytes([0x03, 0x05]), f)  # 0x02 -> 03 05
        finally:
            os.environ.pop("DIVOOM_ESCAPE", None)

    def test_rawfile(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.raw"
            p.write_text("# comment\nraw 8b 00 00 00 00 00\nraw 74 01\n", encoding="ascii")
            frames = protocol.frames_for_raw_file(str(p))
            self.assertEqual(len(frames), 2)
            self.assertEqual(frames[0][3], 0x8B)
            self.assertEqual(frames[1][3], 0x74)

    def test_build_rawfile(self):
        blob = bytes(range(256)) * 2 + b"tail"
        txt = protocol.build_rawfile(blob)
        lines = txt.strip().split("\n")
        # 516 字节 -> 3 块（256/256/4）+ 1 行 announce
        self.assertEqual(len(lines), 4)
        self.assertTrue(lines[0].startswith("raw 8b 00 "))
        self.assertEqual(int(lines[0].split("#")[0].strip().split()[-4:][0], 16)
                         | (int(lines[0].split()[-3], 16) << 8)
                         | (int(lines[0].split()[-2], 16) << 16)
                         | (int(lines[0].split()[-1], 16) << 24), len(blob))
        self.assertIn("raw 8b 01", lines[1])

    def test_framed_packets(self):
        a = protocol.frame(0x8B, b"\x01\x02")
        b = protocol.frame(0xBD, b"\x17\x03")
        stream = b"garbage" + a + b"\x00\x01" + b
        self.assertEqual(protocol.framed_packets(stream), [a, b])

    def test_blob_header(self):
        blob = protocol.encode_blob([b"\xff\xd8\xff", b"\xff\xd9"], 1000)
        self.assertEqual(blob[:6], bytes([0x23, 2, 0x03, 0xE8, 0x08, 0x0A]))
        self.assertEqual(blob[6], 0x01)
        self.assertEqual(struct.unpack(">I", blob[7:11])[0], 3)

    # ---------------------------------------------------- 补丁带来的新行为

    def test_rawfile_binary_safe(self):
        """补丁 §2：二进制 rawfile 不能再用 utf-8 文本读，否则必崩。"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "frame.raw"
            payload = bytes([0x01, 0x05, 0x00, 0xFF, 0xD8, 0xFF, 0x00, 0x02])
            p.write_bytes(payload)
            frames = protocol.frames_for_raw_file(str(p))
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0], payload)          # 原样透传

    def test_rawfile_hex_text_still_works(self):
        """文本 hex 描述（插件产物）仍要能解析。"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.raw"
            p.write_bytes(b"raw 8b 00 00 00 00 00\n")
            frames = protocol.frames_for_raw_file(str(p))
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0][3], 0x8B)

    def test_blob_limit(self):
        """载荷超 16000B 必须提前拦住，而不是发出去被设备丢。"""
        big = [b"\xff" * 9000, b"\xff" * 9000]
        with self.assertRaises(ValueError):
            protocol.encode_blob(big, 1000)

    def test_upload_packets(self):
        """announce 头是 8B 00 + u32le 总长；chunk 是 8B 01 + 总长 + u16 索引。"""
        blob = bytes(range(256)) * 2 + b"xyz"       # 515B -> 3 块
        announce, chunks = protocol.upload_packets(blob)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(announce[3], 0x8B)
        self.assertEqual(announce[4], 0x00)
        self.assertEqual(struct.unpack("<I", announce[5:9])[0], len(blob))
        self.assertEqual(chunks[0][4], 0x01)
        self.assertEqual(struct.unpack("<I", chunks[0][5:9])[0], len(blob))
        self.assertEqual(struct.unpack("<H", chunks[0][9:11])[0], 0)
        self.assertEqual(struct.unpack("<H", chunks[-1][9:11])[0], 2)
        # 尾块：信封(01 + len2 + op + cs2 + 02 = 7) + body(1 类型 + 4 总长 + 2 索引 + 3 数据)
        self.assertEqual(len(chunks[-1]), 7 + 10)
        # 每块数据部分不超过 256
        for c in chunks:
            body = c[4:-3]
            self.assertLessEqual(len(body) - 7, protocol.MAX_CHUNK)

    def test_decoder_and_resp(self):
        """设备回包：01 ... 04 <echo_op> 55 ... 02，心跳要能识别。"""
        ready = protocol.frame(0x04, b"\x8b\x55\x00\x01")
        done = protocol.frame(0x04, b"\xbd\x55\x13\x01")
        hb = protocol.frame(0x04, b"\xf7\x55\x00")
        dec = protocol.Decoder()
        got = dec.feed(b"junk" + ready + hb + done)
        self.assertEqual(len(got), 3)
        op, body = protocol.parse_resp(got[0])
        self.assertEqual(op, 0x8B)
        self.assertEqual(body, b"\x00\x01")
        self.assertEqual(got[1][3:6], protocol.HEARTBEAT_PREFIX)
        op2, body2 = protocol.parse_resp(got[2])
        self.assertEqual((op2, body2), (0xBD, b"\x13\x01"))

    def test_decoder_rejects_bad_checksum(self):
        bad = bytearray(protocol.frame(0x04, b"\x8b\x55\x00\x01"))
        bad[-2] ^= 0xFF
        self.assertEqual(protocol.Decoder().feed(bytes(bad)), [])

    def test_frames_for_raw_ignores_non_hex(self):
        """Swift compactMap 行为：非 hex token 跳过，仍能取到 opcode。"""
        f = protocol.frames_for_raw("raw 8b 00 00")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0][3], 0x8B)


if __name__ == "__main__":
    unittest.main(verbosity=2)
