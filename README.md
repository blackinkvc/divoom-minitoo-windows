# Divoom MiniToo · Windows

把 Divoom MiniToo（160×128 蓝牙副屏）当 Windows 副屏用。

> **前提：电脑要有蓝牙。** 这块屏只走蓝牙 Classic SPP，USB-C 口在官方固件里只供电、不传数据，
> 所以第一次要先在系统里配对一次（详见[首次运行引导](#首次运行引导)）。

> **在线下载页**：<https://blackinkvc.github.io/divoom-minitoo-windows/>
> —— 卡片预览、上手步骤、常见问题、更新日志都在上面，下载按钮直接给最新版。

## 下载

到 [Releases](../../releases) 拿 `divoom-minitoo-win.zip`，解压后：

- `MiniTooDashboard.exe` — 看板主程序，**双击后自动进安装引导**，走完四步就能用
- `divoom.exe` — 命令行工具，推图/切表盘/查链路
- `installer.bat` — 一键装到 `%LOCALAPPDATA%\DivoomMiniToo` 并建桌面快捷方式

不需要装 Python，两个 exe 都是自包含单文件。

## 首次运行引导

双击 `MiniTooDashboard.exe`（或装好的「MiniToo 看板」快捷方式），浏览器会自动打开安装引导：

1. **配对蓝牙** — 一键跳到 Windows 蓝牙设置，添加 `MiniToo`
2. **连接设备** — 选 RFCOMM / COM，填 MAC，「测试连接」真推一帧验证
3. **卡片与亮度** — 六张卡片缩略图点一张，亮度随手拉
4. **收尾** — 建桌面快捷方式、加开机自启

之后随时可从看板顶部 **引导** 按钮重看：`/setup` 是安装引导，`/guide` 是完整使用引导
（含卡片说明、摇杆绑法、亮度上限、屏幕直投、常见问题）。

## 设备按键与摇杆

MiniToo 的摇杆左右可以直接切看板卡片：看板里「设备按键与摇杆」卡片 → 选「上一张/下一张」→
点**学习** → 20 秒内拨一下摇杆。学完写进配置，重启不丢。
某些固件不上报按键时，用顶部 **上一张 / 下一张** 或键盘 `←` `→`。

## 先做这个（不想走引导就手动）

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
dashboard/      看板 Web UI（minitoo_web / minitoo_dash / minitoo_push / minitoo_update / clock / setup / guide）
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
