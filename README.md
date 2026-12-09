# Divoom MiniToo · Windows

把 Divoom MiniToo（160×128 蓝牙副屏）当 Windows 副屏用。

## 下载

到 [Releases](../../releases) 拿 `divoom-minitoo-win.zip`，解压后：

- `MiniTooDashboard.exe` — 看板主程序，双击即用（浏览器里配置）
- `divoom.exe` — 命令行工具，推图/切表盘/查链路

不需要装 Python，两个 exe 都是自包含单文件。

## 先做这个

Windows 设置 → 蓝牙和其他设备 → 添加设备 → 蓝牙 → 配对 `Divoom MiniToo-Audio`，
然后设 MAC：

```cmd
setx DIVOOM_MAC B1:21:81:FC:8A:C7
```

看板直接用（界面里也能改 MAC）；CLI 用 `divoom.exe ports` 确认链路。

详细说明见 [README-WINDOWS.md](README-WINDOWS.md)。

## 协议要点

`0x8B` announce → 设备回 READY → 逐块（256B / 12ms）→ DONE。
announce 只发一次；推完不要再发 `0x45` 切表盘；单份载荷上限 16000B。
完整信封格式见 [README-WINDOWS.md](README-WINDOWS.md#推图协议改代码前先看)。

## 源码 / 自行构建

```
protocol.py     帧构造、校验和、blob 编码、分块、回包解析
transport.py    RFCOMM 直连 + COM 回退 + macOS FIFO
divoom.py       CLI
dashboard/      看板 Web UI（minitoo_web / minitoo_dash / minitoo_push）
tests/          15 个协议单测
docs/           协议逆向记录与修复补丁
```

本地构建（Windows）：

```powershell
pip install -r requirements.txt
pyinstaller --onefile --name divoom divoom.py
cd dashboard
pyinstaller --onefile --noconsole --icon minitoo.ico --name MiniTooDashboard minitoo_web.py
```

仓库推 tag `v*` 时 GitHub Actions 会自动构建两个 exe 并挂到 Release。
