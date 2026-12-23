# gx2-weintek-mx-bridge

[![CI](https://github.com/JAYLEN-666/gx2-weintek-mx-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/JAYLEN-666/gx2-weintek-mx-bridge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B%20(64--bit)-3776AB.svg)](https://www.python.org/)

**三菱 GX Works2（GX Simulator2 / FX3U）⇄ MX Component V5 ⇄ 威纶通 EasyBuilder Pro 在线模拟（Modbus TCP/IP）轻量级实时桥接网关。**

> 解决无实体 PLC 硬件时，三菱 **GX Simulator2** 与第三方主流触摸屏 **威纶通（Weintek）EasyBuilder Pro 在线模拟** 原生协议隔离、无法跨品牌软件联合仿真的痛点。

---

## 核心亮点

- **零配置免站号直连**：基于 64 位 Python + `comtypes` 直接加载本机 `ActProgType64.exe` 内嵌 COM TypeLib（彻底绕开 64 位 Python 下 `win32com` 报 `E_NOINTERFACE` 的坑），无需手动打开 `Communication Setup Utility` 配置逻辑站号；同时保留 `--mode utl` 逻辑站号模式，方便后期无缝切换真实 PLC。
- **自动探测本机 MX Component 目录**：无需改代码写死路径，自动按 `--control-dir` → 环境变量 `MX_COMPONENT_CONTROL_DIR` → Windows COM/MELSOFT 注册表 → 常见安装目录顺序查找。
- **16 位连续块读加速（实测提速 15.9×）**：将威纶通 `FC01/FC02` 连续线圈轮询按软元件族合并，通过 `ReadDeviceBlock2` 按 16 位字打包批量读取并自动换算 `X/Y` 八进制地址，告别“点一下等 1 秒”的卡顿感。
- **纯标准库 Modbus TCP 网关**：基于 `selectors + socket + struct` 单线程 STA 事件循环实现（启用 `TCP_NODELAY`），对 Windows COM 线程安全，完整支持 `FC01 / FC02 / FC03 / FC04 / FC05 / FC06 / FC15 / FC16`（兼容 32 位 IEEE-754 浮点数写入）。
- **纯净通用 + 插件可扩展**：核心网关与具体项目完全解耦；如需在网关层代算 HMI 动画或虚拟寄存器（实现威纶通 0 宏指令），只需继承 `VirtualDevicePlugin` 挂载即可（见 `examples/motor_virtual_plugin.py`）。

---

## 工作原理架构

```mermaid
flowchart LR
    HMI["威纶通 EasyBuilder Pro<br/>在线模拟 (MODBUS TCP/IP)"]
    GW["gx2-weintek-mx-bridge<br/>单线程 STA 事件循环<br/>127.0.0.1:5020 · TCP_NODELAY<br/>16位 ReadDeviceBlock2 块读加速"]
    MX["MX Component V5 (64-bit)<br/>ActProgType64.exe COM 接口<br/>共享内存协议 (0x06)"]
    PLC["三菱 GX Works2<br/>GX Simulator2 (FX3U/FX3UC)<br/>梯形图实时监视"]

    HMI <-- "Modbus TCP/IP<br/>FC01~FC16" --> GW
    GW <-- "COM TypeLib<br/>comtypes" --> MX
    MX <-- "Windows 共享内存" --> PLC
```

---

## 通信性能实测对比（GX Simulator2 · FX3U）

| 测试场景 | 优化前（逐位 `GetDevice`） | 优化后（`ReadDeviceBlock2` 块读） | 性能提升 |
| :--- | :---: | :---: | :---: |
| 读取 16 位元件（`M0～M15`） | `985.87 ms` | **`61.85 ms`** | 耗时降低 93.7%（**15.9×**） |
| 读取 8 位输入（`X0～X7`） | 约 `495 ms` | **`61.70 ms`** | **8.0×** |
| 读取 8 位输出（`Y0～Y7`） | 约 `495 ms` | **`61.90 ms`** | **8.0×** |
| 整屏 42 点混合轮询（`X/Y/M/D`） | 约 `2 040 ms` | **`247.50 ms`** | **8.2×**，交互即点即亮 |

---

## 前置依赖（BYOI — 请自行安装原厂软件）

本仓库**不包含任何三菱或威纶通原厂安装包、DLL 或头文件**，运行前请确保本机（Windows 10/11 64 位）已合法安装：

1. **Python 3.10+（64 位）**
2. **三菱 GX Works2**（含 GX Simulator2）
3. **三菱 MX Component V5**（需包含 64 位组件 `ActProgType64.exe`）
4. **威纶通 EasyBuilder Pro**

---

## 快速开始（三步跑通联调）

### 1. 安装依赖

```powershell
git clone https://github.com/JAYLEN-666/gx2-weintek-mx-bridge.git
cd gx2-weintek-mx-bridge
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

> 若只运行源码不安装包，也可直接 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`，然后双击根目录 `start_gateway.bat`。

### 2. 启动 GX Works2 仿真与实时网关

1. 在 **GX Works2** 中打开你的 FX3U 梯形图工程，点击 **调试 → 模拟开始/停止**，确认 GX Simulator2 显示绿色 `RUN`。
2. 启动网关（双击 `start_gateway.bat` 或终端运行）：

```powershell
gx2-weintek-gateway --host 127.0.0.1 --port 5020
```

看到类似输出即表示连接成功：

```text
=== Modbus TCP <-> MX Component 实时转发网关已启动 ===
监听地址: 127.0.0.1:5020
MX Component 已连接目标 CPU: FX3UC (0x00F3)
```

> 如果你的 MX Component 安装在非常规目录且未写注册表，可显式指定目录：
> ```powershell
> gx2-weintek-gateway --control-dir "C:\YourPath\MELSEC\Act\Control"
> ```

### 3. 配置威纶通 EasyBuilder Pro 并开启“在线模拟”

在 EasyBuilder Pro **系统参数设置 → 设备列表** 中新增一台 PLC：

| 参数项 | 推荐设置 |
| :--- | :--- |
| PLC 类型 | `MODBUS TCP/IP` |
| 接口类型 | `以太网 (Ethernet)` |
| IP 地址 | `127.0.0.1` |
| 端口号 | `5020` |
| 站号 | `1` |

按下方地址映射表绑定元件后，直接点击 **工程文件 → 在线模拟**，即可在威纶通模拟窗口与 GX Works2 梯形图之间双向实时联动！

---

## 标准地址映射表

威纶通采用 **1-based** 寻址，Modbus 协议帧为 **0-based**，三菱 FX 系列 `X/Y` 采用 **八进制**（例如 `X7` 的下一个是 `X10`），网关已自动处理全部进制转换：

| 威纶通 HMI 地址 | Modbus 协议地址 (0-based) | 对应 FX3U 软元件 | 说明 |
| :--- | :--- | :--- | :--- |
| `0x-1` ～ `0x-1000` | `0` ～ `999` | `M0` ～ `M999` | 内部辅助继电器（十进制，可读写） |
| `0x-1001` ～ `0x-1128` | `1000` ～ `1127` | `X0` ～ `X177` | 外部输入（八进制，便于仿真时在触摸屏触发输入） |
| `0x-2001` ～ `0x-2128` | `2000` ～ `2127` | `Y0` ～ `Y177` | 外部输出（八进制，实时回读输出线圈） |
| `1x-1` ～ `1x-128` | `0` ～ `127` | `Y0` ～ `Y177` | 兼容只读离散输入 |
| `4x-1` ～ `4x-8000` | `0` ～ `7999` | `D0` ～ `D7999` | 16 位数据寄存器（32 位浮点低字在前，如 `D12` 对应 `4x-13`） |
| `3x-1` ～ `3x-8000` | `0` ～ `7999` | `D0` ～ `D7999` | 兼容只读输入寄存器 |

> **示例**：
> - `M0` → `0x-1`
> - `X0` → `0x-1001`，`X7` → `0x-1008`，`X10`（八进制第 8 位）→ `0x-1009`
> - `Y0` → `0x-2001`，`Y10` → `0x-2009`
> - `D0` → `4x-1`，32 位浮点 `D12～D13` → `4x-13`（威纶通数据格式选 `32-bit Float`）

---

## 命令行调试工具（可选）

除了网关外，还内置了直接测试 MX Component 连通性与软元件读写的 CLI：

```powershell
# 测试与 GX Simulator2 连通性
gx2-mx-cli ping

# 读取单个或多个软元件
gx2-mx-cli read M0 Y0 D0 D12

# 写入软元件并自动回读
gx2-mx-cli write M0 1
gx2-mx-cli write D0 50

# 批量连续读取 10 个字
gx2-mx-cli read-block D0 10

# 切换至真实 PLC（使用 MX Component 逻辑站号 1）
gx2-weintek-gateway --mode utl --station 1
```

---

## 自定义虚拟遥测插件（零宏指令扩展）

如果不想在威纶通工程中编写复杂宏指令，可以通过继承 `VirtualDevicePlugin` 在网关高位寄存器区（如 `4x-9001..9010`）动态计算动画帧或模拟物理量，不占用 PLC 原有 `D0～D7999`。

仓库内置了一个通用示例 [examples/motor_virtual_plugin.py](examples/motor_virtual_plugin.py)：

```powershell
set PYTHONPATH=src
python examples/motor_virtual_plugin.py --port 5020
```

---

## 常见错误码排查

| MX 错误码 | 含义与解决方法 |
| :--- | :--- |
| `0x01809001` | GX Simulator2 尚未启动：请先在 GX Works2 中启动模拟并确认处于 `RUN` 状态 |
| `0x01809002` | 仿真器通信异常或 CPU 型号不匹配：核对 `--cpu`（如 `fx3u`）和 `--sim`（`sim2`/`sim3`）参数 |
| `0x01802001` | 软元件名称或范围无效：检查是否越过 FX3U 地址上限或非法的八进制编号 |
| `0xF0000001` | 本机未正确安装或注册 MX Component 64 位组件 |

---

## 运行离线单元测试

无需安装 GX Works2 或 MX Component 即可运行全套 Modbus 协议与环回 TCP 单元测试：

```powershell
set PYTHONPATH=src
python -m unittest discover -s tests -v
```

---

## 免责声明与开源协议

- Mitsubishi Electric、MELSOFT、GX Works2、MX Component 为三菱电机株式会社注册商标；Weintek、EasyBuilder Pro 为威纶通科技注册商标。本项目为独立开源工具，与上述厂商无官方隶属关系。
- 本项目采用 [MIT License](LICENSE) 开源，欢迎提 Issue 和 PR。
