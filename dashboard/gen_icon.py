# -*- coding: utf-8 -*-
"""生成快捷方式用的 ico (多尺寸, 正方形画布内嵌 160x128 看板预览)"""
import os
import sys
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")
from PIL import Image

import minitoo_web as web

HERE = os.path.dirname(os.path.abspath(__file__))
snap = {"cpu": 46.0, "mem": 68.0, "disk": 55.0, "bat": None, "bat_chg": False}
cfg = dict(web.DEFAULT_CFG)
cfg.update(layout="standard", theme="dark", metrics=["cpu", "mem", "disk"])

shot = web.render(cfg, snap, datetime(2026, 12, 9, 9, 41, 0))
canvas = Image.new("RGB", (256, 256), (9, 10, 14))
w = 256
h = round(shot.height * w / shot.width)
canvas.paste(shot.resize((w, h), Image.Resampling.LANCZOS), (0, (256 - h) // 2))

out = os.path.join(HERE, "minitoo.ico")
canvas.save(out, format="ICO",
            sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("ico saved", out, os.path.getsize(out), "bytes")
