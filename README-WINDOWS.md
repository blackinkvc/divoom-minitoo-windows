# Divoom MiniToo 跨平台发送器 · Windows 使用说明

## 它是什么

一套纯 Python 的 MiniToo 蓝牙发送器。协议层（`protocol.py`）从 macOS 的 Swift 实现字节级移植，
已用同一份 rawfile 对照验证两端输出帧完全相同。传输层按平台分流：

- **macOS**：写 Swift daemon 的 FIFO `/tmp/divoom.fifo`（复用已打通的 IOBluetooth 链路）
- **Windows**：直接写蓝牙 SPP 暴露的虚拟 COM 口（pyserial），无需 Swift、无需额外 app

## Windows 前置条件

1. **配对设备**：Windows 设置 → 蓝牙和其他设备 → 添加设备 → 蓝牙 → 选 `Divoom MiniToo-Audio`
2. **确认 COM 口**：配对后设备管理器 → 端口(COM 和 LPT) 应出现
   `Standard Serial over Bluetooth link (COMx)`。
   - Windows 会生成 incoming + outgoing 两个口，发送要用 **outgoing**。
   - 若没出现：蓝牙设置 → 更多蓝牙选项 → COM 端口 → 添加 → **传出** → 选设备。
   - Win11 25H2 有报告升级后不生成 COM 口，需检查/重新配对。
3. **装依赖**：`pip install pyserial`（Python ≥ 3.9）
4. **记下 MAC**：设置 → 设备 → 已配对设备 → MiniToo → 属性，或用 `divoom.py ports` 看

## 使用

```powershell
# 1) 找到设备 COM 口（会自动按 MAC 匹配 outgoing 口）
set DIVOOM_MAC=B1:21:81:FC:8A:C7
python divoom.py ports
python divoom.py status

# 2) 推一张图（rawfile 由插件/镜像脚本生成）
python divoom.py rawfile C:\path\to\frame.raw 5

# 3) 其他命令
python divoom.py send face 3
python divoom.py send brightness 60
python divoom.py send clock

# 4) 只看将要发送的字节，不连设备
python divoom.py send face 3 --preview
```

若自动发现找不到 COM 口，可手动指定：

```powershell
set DIVOOM_COM=COM7
python divoom.py status
```

## 已知坑

- **两个 COM 口**：脚本按 MAC + outgoing 自动挑；若挑错，用 `DIVOOM_COM` 手动指定。
- **COM 口号会变**：重启/重配对后可能变，别写死，用 `ports` 重查。
- **单客户端**：手机 App 连着时 SPP 会被抢占，需断开手机 App 或关设备蓝牙。
- **掉链**：睡眠或距离远会断，发送器写失败会自动重开串口重试一次。
- **pyserial 打开毛刺**：打开后固定等 200ms 再发，已内置。
- **幻影端口**：不要遍历打开所有 COM 口，脚本只按 BTHENUM + SPP UUID 筛。

## 模块说明

| 文件 | 作用 |
|---|---|
| `protocol.py` | 帧构造、校验和、escape、动画 blob、256 字节分块、命令解析 |
| `transport.py` | Windows COM 口（pyserial）/ macOS FIFO；MAC 匹配、注册表兜底 |
| `divoom.py` | 命令行入口 |
| `tests/test_protocol.py` | 8 个协议单测 |
