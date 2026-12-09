# Divoom MiniToo · Windows 使用说明

两个 exe，各管一件事：

| exe | 用途 |
|---|---|
| `MiniTooDashboard.exe` | **看板主程序**：双击即用，第一次打开会带你走安装引导，之后在浏览器里改布局/配色/刷新率，实时预览并推屏。日常用这个。 |
| `divoom.exe` | **命令行工具**：推任意图片、切表盘、调亮度、查链路。适合脚本/自动化。 |

## 一分钟装好

1. 把压缩包解压到任意文件夹（别放在压缩包里直接双击）。
2. 双击 `installer.bat`：把两个 exe 复制到 `%LOCALAPPDATA%\DivoomMiniToo`，并在桌面建好
   **「MiniToo 看板」** 与 **「Divoom 推图」** 两个快捷方式。
   （不想跑 bat 也行：直接把 `MiniTooDashboard.exe` 拖到桌面。）
3. 双击桌面 **「MiniToo 看板」**。浏览器会自动打开**安装引导**，四步走完就能用：

| 引导步骤 | 干什么 |
|---|---|
| ① 配对蓝牙 | 一键打开 Windows 蓝牙设置，添加设备 → 选 `MiniToo` |
| ② 连接设备 | 选 RFCOMM / COM，填 MAC，「测试连接」会真推一帧验证 |
| ③ 卡片与亮度 | 六张卡片缩略图点选一张，亮度随手拉 |
| ④ 收尾 | 建桌面快捷方式、加开机自启，然后进看板 |

引导只自动弹一次。想重看：看板顶部 **引导** 按钮，或直接访问 `http://127.0.0.1:17865/setup`，
也可以在命令行加 `--setup` 强制打开。

## 日常使用引导

完整图文版在页面里：看板顶部 **引导** 按钮 → `http://127.0.0.1:17865/guide`。要点：

- **顶部工具栏**：`◀ 上一张 / 下一张 ▶`（键盘 `←` `→` 也行）· `时钟` · `引导` · `刷新` · `退出`
- **刷新**：只重载页面，不会断设备
- **退出**：真正结束服务进程。退出后屏停在最后一帧，双击快捷方式再开。
  想只暂停推送用左侧 `暂停`，服务还留着。
- **单实例**：已在运行时再双击 exe，只会再开一个标签页指向同一服务，不会开第二个

## 设备按键与摇杆

MiniToo 机身上有摇杆和按键。看板能把设备发回来的信号接住，绑成你要的动作：

1. 看板页面「设备按键与摇杆」卡片 → 「绑定」下拉选一个动作（上一张/下一张/暂停/亮度±25/直投开关/推一帧）
2. 点 **学习** → 20 秒内拨一下摇杆或按一下键
3. 抓到信号后显示「已学会」，写进 `config.json`，重启不丢
4. 之后拨同一方向 = 同一动作；换绑就重选再学；「清除」清空全部

`接管` 关掉就完全不理设备按键。诊断用的「最近收到的设备信号」能看到每一帧的原始字节。

> 有些固件根本不上报按键（它在本地就把画面切走了）。这种情况下事件列表会是空的，
> 用顶部 **上一张 / 下一张** 按钮或键盘 `←` `→`，效果一样。

## 前置：配对设备

1. Windows 设置 → 蓝牙和其他设备 → 添加设备 → 蓝牙 → 选 `Divoom MiniToo-Audio`
2. 记下 MAC：设置 → 蓝牙和其他设备 → MiniToo → 属性，或 `divoom.exe ports` 查看
3. 看板里填进「设备 MAC」即可；命令行用户可设一次环境变量：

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

双击运行，自动打开 `http://127.0.0.1:17865/`（首次是 `/setup` 引导）。浏览器里能：

- 六个模板：标准（时间+指标）/ 大字时钟 / 极简 / 指标墙 2×2 / **价格牌（轮播）** / **Token 单价（轮播）**
- 改时间/日期/CPU/内存/磁盘/电量各块的显示与配色
- **屏幕直投**：把电脑画面（可框选区域）实时投到副屏，开关一开就顶替看板
- 调刷新间隔、JPEG 质量
- 页面内实时预览，改完直接推屏
- 「传输」卡片里改 MAC、切 RFCOMM/COM
- **亮度**：下发后读设备回执，看到「设备回执 100」才算真生效；读不到就是被固件忽略了
- **Token 单价 / 价格牌**：网页里直接改表，15 个模型的内置快照随时可换
- **设备按键与摇杆**：学一次摇杆左右，之后直接拨摇杆换卡片
- **检查更新**：页面底部「版本与更新」卡片（或点顶部版本号徽章），可一键下载新版并自动重启替换
- 顶部 **刷新 / 退出**：退出会真的结束进程

重复启动只会再开一个标签页（单实例）。命令行方式：

```powershell
MiniTooDashboard.exe --port 9000 --no-open   # 只起服务，不开浏览器
MiniTooDashboard.exe --setup                 # 强制打开安装引导
```

配置和价格表存在 `%LOCALAPPDATA%\MiniTooDashboard\`（`config.json` / `token_prices.json`），
删掉即恢复默认（下次启动会重新弹安装引导）。

### 检查更新 / 拉取更新

页面最下的「版本与更新」卡片，或直接点顶部那个版本号徽章：

| 动作 | 说明 |
|---|---|
| 检查更新 | 查 GitHub Release 最新 tag，跟内置版本比对，几秒出结果 |
| 下载并重启 | 新 exe 下到程序同目录 → 校验大小 + sha256（Release 自带 digest）→ 通过才替换 |
| 打开发布页 | 兜底：手动下 zip 解压覆盖 |
| 取消下载 | 下载途中可中止，`.part` 临时文件会删干净 |

替换过程：点完先退出看板，`minitoo-update.bat` 轮询到进程消失 → `move` 覆盖 →
`start` 重新拉起 → 自删。副屏断 5–10 秒，`%LOCALAPPDATA%` 里的配置、价格表、
按键绑定都不动。**要求 exe 所在目录可写**（桌面、下载、`%LOCALAPPDATA%` 都行；
放 `Program Files` 会提示无法替换）。启动时默认静默查一次新版（6 小时一次），
有新版只在日志里记一笔，不会弹窗打断用屏。

**仓库是私有的**时，匿名查 Release 会 404。此时在卡片「高级」里填一个只有
**repo 读权限**的 token（存在本机 `config.json`），或者把仓库改成 public——
改成 public 后所有用户零配置就能查更新。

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
| `dashboard/` | 看板 Web UI 完整源码（minitoo_web / minitoo_dash / minitoo_push / minitoo_update / clock.html / setup.html / guide.html） |
| `tests/` | 15 个协议单测，构建时作为门禁 |
| `docs/` | 协议逆向与修复记录 |
