# Divoom MiniToo · Windows 使用说明

两个 exe，各管一件事：

| exe | 用途 |
|---|---|
| `MiniTooDashboard.exe` | **看板主程序**：双击即用，浏览器里改布局/配色/刷新率，实时预览并推屏。日常用这个。 |
| `divoom.exe` | **命令行工具**：推任意图片、切表盘、调亮度、查链路。适合脚本/自动化。 |

## 前置：配对设备

1. Windows 设置 → 蓝牙和其他设备 → 添加设备 → 蓝牙 → 选 `Divoom MiniToo-Audio`
2. 记下 MAC：设置 → 蓝牙和其他设备 → MiniToo → 属性，或 `divoom.exe ports` 查看
3. 设环境变量（只需一次）：

```cmd
setx DIVOOM_MAC B1:21:81:FC:8A:C7
```

> 新开的命令行窗口才会继承 `setx` 的值。

## 链路：优先 RFCOMM，自动回退 COM

Windows 版有两个传输通道，程序自己选：

- **RFCOMM 直连（默认）**：直接连设备 SPP channel 1，READY 约 30–60ms，最稳。
  只需要配对成功，**不需要**手动加 COM 端口。
- **COM 口（回退）**：Python 不支持 RFCOMM 时才走。这条路径每条新连接首包容易丢，
  READY 要等约 2.4s，且会被设备音频 profile 干扰。要强制用它：`divoom.exe --com COM7 ...`

如果 RFCOMM 连不上，程序会打印一行 `[transport] RFCOMM 失败 ... 回退 COM 口` 再继续。

## 看板：MiniTooDashboard.exe

双击运行，自动打开 `http://127.0.0.1:17865/`。浏览器里能：

- 六个模板：标准（时间+指标）/ 大字时钟 / 极简 / 指标墙 2×2 / **价格牌（轮播）** / **Token 单价（轮播）**
- 改时间/日期/CPU/内存/磁盘/电量各块的显示与配色
- **屏幕直投**：把电脑画面（可框选区域）实时投到副屏，开关一开就顶替看板
- 调刷新间隔、JPEG 质量
- 页面内实时预览，改完直接推屏
- 「传输」卡片里改 MAC、切 RFCOMM/COM
- **亮度**：下发后读设备回执，看到「设备回执 100」才算真生效；读不到就是被固件忽略了
- **Token 单价 / 价格牌**：网页里直接改表，15 个模型的内置快照随时可换

重复启动只会再开一个标签页（单实例）。命令行方式：

```powershell
MiniTooDashboard.exe --port 9000 --no-open
```

配置和价格表存在 `%LOCALAPPDATA%\MiniTooDashboard\`（`config.json` / `token_prices.json`），
删掉即恢复默认。

### 亮度不够亮？先分清两件事

1. **背光**：`0x32` 命令 0–100，100 就是这面板的上限。MiniToo 是 160×128 的 IPS 小屏，
   满亮也就 250–300 nit，比手机屏暗一大截，这是硬件，不是把屏幕弄坏了。
   网页「亮度」卡片里点 `0 25 50 75 100` 会逐个下发并读回执——
   **回执数字跟着变**说明调节正常；**回执一直是同一个数**说明固件不听这个通道，
   换「只用 JSON 命令」再试。
2. **画面**：看板本身大面积深色底，看着就暗。要么换「浅色」配色，
   要么把「增益」从 100 拉到 115–135（只提亮画面内容，不改背光）。

推图（0x8B）之后固件有可能把背光按场景默认值拉回去，所以「补发」默认每 20 帧重发一次亮度，
觉得被拉低就把这个值调小。

### 独立时钟页

- 看板页面右上角「打开时钟页面」，或直接访问 `http://127.0.0.1:17865/clock`
- 压缩包里的 `clock.html` 双击也能用（不依赖服务，纯网页时钟）
- 快捷键：`F` 全屏、`S` 秒、`D` 日期、`T` 换主题、`H` 12/24 小时
- 「投到 MiniToo」会把设备切成大字时钟并立刻推一帧
- 主题、秒、日期、12/24 都记在浏览器本地，下次打开还是你上次的样子

### 屏幕直投

- 「区域」留空 = 整个虚拟屏（多显示器会拼成一张）；也可填 `x,y,w,h` 只投一块
- 坐标按**物理像素**给，高 DPI 屏别用逻辑像素（想只投某个窗口，把窗口拖到固定位置再量）
- 默认等比裁切铺满；勾「拉伸铺满」会变形但不裁边
- 帧率高/区域大时 CPU 会上去，1 fps 够用


源码运行（需要 `pip install pillow psutil`）：

```powershell
cd dashboard
python minitoo_web.py
```

## 命令行：divoom.exe

```powershell
divoom.exe ports                                  # 列蓝牙 SPP 串口
divoom.exe status                                 # 查链路（会尝试建链）
divoom.exe --mac XX:XX:XX:XX:XX:XX status         # 临时指定 MAC

divoom.exe image C:\pic.png                       # 推一张图到屏幕
divoom.exe image a.png b.png c.png --period 500   # 多张 = 动画
divoom.exe image pic.png --fit cover --quality 60 --brightness 70
divoom.exe image pic.png --preview                # 只看包，不连设备

divoom.exe send face 3                            # 切表盘
divoom.exe send brightness 60                     # 调亮度
divoom.exe send clock                             # 时钟表盘
divoom.exe rawfile C:\path\frame.raw 5            # 推 rawfile
```

`--mac` / `--com` 是全局参数，放在子命令前后都行。

## 推图协议（改代码前先看）

```
信封    01 | len:u16le | opcode | body | ck:u16le | 02
        len = len(body)+3 ; ck = sum(len_bytes + opcode + body) & 0xffff

announce  8B 00 total:u32le                    （只发一次，超时 6s）
设备回    04 8B 55 00 01                       (READY，实测 359ms)
chunk     8B 01 total:u32le index:u16le data[<=256]   （块间隔 12ms）
设备回    04 BD 55 13 01                       (DONE)
重传      04 8B 55 01 idx:u16le                → 补发该块，最多 3 次
心跳      04 F7 55 ...                         必须丢弃，不是 ACK

JPEG 容器 23 | count:u8 | period:u16be | 08 | 0A | 01 | jpeg_size:u32be | JPEG
          08 x 0A = 8x16 / 10x16 像素块 = 128 高 / 160 宽
          单份载荷上限 16000 B
```

**三个必须守住的点**：

1. **announce 只发一次**。反复重发会让设备把同一份载荷入队两次，READY 从 0.36s 涨到 2.4s。
2. **推送成功后不要再发 `0x45`**（切表盘）。某些固件会让刚推的画面闪一下就被顶掉。
3. **载荷超 16000B 要提前拦**，超了设备会直接丢。

## 已知坑

- **设备单客户端**：手机 App 连着时 SPP 被抢占，先断开手机上的 Divoom App。
- **COM 口号会变**：重启/重配对后可能变，别写死，用 `ports` 重查。
- **蓝牙关掉时**：`status` 会报连不上，先确认系统蓝牙是开的。
- **幻影端口**：只按 BTHENUM + SPP UUID 筛，不遍历打开所有 COM 口。

## 源码结构

| 文件 | 作用 |
|---|---|
| `protocol.py` | 帧构造/校验和/blob 编码/分块/回包解析 |
| `transport.py` | RFCOMM 直连 + COM 回退 + macOS FIFO 三条链路 |
| `divoom.py` | CLI 入口（image / send / rawfile / ports / status） |
| `dashboard/` | 看板 Web UI 完整源码（minitoo_web / minitoo_dash / minitoo_push / clock.html） |
| `tests/` | 15 个协议单测，构建时作为门禁 |
| `docs/` | 协议逆向与修复记录 |
