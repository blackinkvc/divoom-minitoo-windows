# Divoom MiniToo 工具集

把一块 160×128 的蓝牙像素屏当桌面副屏用。两个可独立使用的入口，共用同一份协议实现：

| 入口 | 平台 | 形态 | 适合 |
| --- | --- | --- | --- |
| **macOS 插件** | macOS | 本地 Web 服务（默认 8788），浏览器或中台内嵌 | 常驻副屏：四张卡片随点随切，页面里同步回显设备当前画面 |
| **Windows 看板** | Windows | 单文件 exe，双击进安装引导 | 不装 Python 直接用：六张卡片 + 摇杆学习 + 开机自启 |

> **前提：电脑要有蓝牙。** 这块屏只走蓝牙 Classic SPP，USB-C 口在官方固件里只供电、
> 不传数据，第一次必须先配对（Windows 见[安装引导](#windows)，macOS 见[接入蓝牙工具包](#macos)）。

> **在线下载页**：<https://blackinkvc.github.io/divoom-minitoo-windows/>

## 为什么是两个入口

传输层没法统一，协议层可以：

- macOS 上要有一条**常驻的 SPP 通道**，靠外部蓝牙工具包的守护进程维持（见下文，本仓库不含它）；
- Windows 上已配对设备会暴露成**虚拟串口**，用 pyserial 直接写。

所以 [protocol.py](protocol.py) 只负责把命令编译成字节，两个平台发送的字节完全一致；
[transport.py](transport.py) 按平台选通道。

## 目录

```
protocol.py          帧信封、校验和、opcode、0x23 载荷、0x8B 分块、回包解析
transport.py         通道：macOS 写 FIFO / Windows 写 COM 口
divoom.py            命令行工具（推图 / 切表盘 / 查链路）
plugin/macos/        macOS 插件：server.py（渲染 + HTTP）+ ui.html + run.command
dashboard/           Windows 看板 Web UI 与打包脚本
tests/               15 个协议单测（CI 门禁）
docs/                协议要点与修复记录
```

## Windows

到 [Releases](../../releases) 拿 `divoom-minitoo-win.zip`，解压后：

- `MiniTooDashboard.exe` — 看板主程序，**双击后自动进安装引导**，走完四步就能用
- `divoom.exe` — 命令行工具，推图/切表盘/查链路
- `installer.bat` — 一键装到 `%LOCALAPPDATA%\DivoomMiniToo` 并建桌面快捷方式

不需要装 Python，两个 exe 都是自包含单文件。

### 首次运行引导

双击 `MiniTooDashboard.exe`（或装好的「MiniToo 看板」快捷方式），浏览器自动打开引导：

1. **配对蓝牙** — 一键跳到 Windows 蓝牙设置，添加 `MiniToo`
2. **连接设备** — 选 RFCOMM / COM，填 MAC，「测试连接」真推一帧验证
3. **卡片与亮度** — 六张卡片缩略图点一张，亮度随手拉
4. **收尾** — 建桌面快捷方式、加开机自启

之后随时可从看板顶部 **引导** 按钮重看：`/setup` 是安装引导，`/guide` 是完整使用引导。
设备摇杆可学习成「上一张 / 下一张」，详见 [README-WINDOWS.md](README-WINDOWS.md)。

## macOS

### 接入蓝牙工具包

macOS 没有可用的标准串口通道，必须借一个外部的蓝牙工具包（含 `dv` 与
`divoom-send.app`）。**本仓库不包含、不分发它**——其仓库未给出许可证，且其中
`core/ezip/` 会修补厂商框架的编译产物，存在法律风险。原因与边界见 [NOTICE.md](NOTICE.md)。

自行取得后，把插件指向它即可，两种方式任选：

```bash
# 方式一：环境变量（推荐）
export DIVOOM_TOOLKIT=/path/to/divoom-minitoo-main

# 方式二：把工具包放在插件上层目录，插件会自己找到（core/dv 存在即认）
```

设备 MAC 默认从工具包的 `core/daemon.conf` 读，也可以用 `DIVOOM_MAC` 覆盖。

### 启动插件

```bash
cd plugin/macos
python3 -m venv ../.venv && ../.venv/bin/pip install psutil pillow
./run.command                     # 前台运行，默认 http://127.0.0.1:8788/
```

打开页面点卡片即推一帧；`/api/screen.png` 始终是设备上此刻那张图，可嵌到其它面板里做回显。

## 环境变量

| 变量 | 作用 | 默认 |
| --- | --- | --- |
| `DIVOOM_TOOLKIT` | 蓝牙工具包目录（含 `core/dv`） | 自动探测 |
| `DIVOOM_MAC` | 设备蓝牙地址 | 读工具包 `core/daemon.conf` |
| `MOSHAN_DIVOOM_PORT` | 插件监听端口 | `8788` |
| `MOSHAN_DIVOOM_DIR` | 状态与截图目录 | `~/.divoom-minitoo` |
| `PYTHON` | 指定解释器（插件启动脚本用） | 自动查找 |
| `DIVOOM_BRIGHT_OP` | 亮度 opcode（部分固件不是 `0x32`） | `32` |
| `DIVOOM_ESCAPE` | 置 `1` 打开信封转义，验证旧固件用 | 关 |

## 协议要点

`0x8B` announce → 设备回 READY → 逐块（256B / 12ms）→ DONE。
announce 只发一次；推完不要再发 `0x45` 切表盘；单份载荷上限 16000B。
信封格式与 opcode 表见 [docs/](docs/) 与 [README-WINDOWS.md](README-WINDOWS.md#推图协议改代码前先看)。

## 开发

```bash
python -m unittest discover -s tests -v     # 协议回归，CI 每次推送都跑
```

Windows 打包（本地）：

```powershell
pip install -r requirements.txt
pyinstaller --onefile --name divoom divoom.py
cd dashboard
pyinstaller --onefile --noconsole --icon minitoo.ico --name MiniTooDashboard minitoo_web.py
```

推 tag `v*` 时 GitHub Actions 自动构建两个 exe 并挂到 Release。

## 出处与致谢

设备的蓝牙协议未公开。本仓库的字节格式（帧信封、校验和、opcode 语义、`0x23`
载荷头、`0x8B` 分块握手）参考了社区逆向记录，主要来源是
[bugzmanov/divoom-minitoo](https://github.com/bugzmanov/divoom-minitoo) 的
`FINDINGS.md`。**本仓库的代码为独立实现，不含其任何源码或二进制。**

请阅读 [NOTICE.md](NOTICE.md) 了解具体归属、未包含的组件与商标声明。

## 许可

[MIT](LICENSE)。与 Divoom 无隶属或背书关系，*Divoom*、*MiniToo* 为其权利人的商标。
