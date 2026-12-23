"""64-bit Python bridge for Mitsubishi MX Component V5 (GX Simulator2 / FX PLC).

Highlights:
- Loads the COM TypeLib embedded in local user-installed ActProgType64.exe / ActUtlType64.exe
  via `comtypes`, solving the `E_NOINTERFACE` error seen with `win32com` in 64-bit Python.
- Supports zero-config `ActProgType64` mode (no Communication Setup Utility required) as well as
  logical-station `ActUtlType64` mode for switching to physical PLCs.
- Accelerates contiguous bit reads (M/X/Y) ~15x via 16-bit packed `ReadDeviceBlock2`.
- Auto-discovers the local MX Component installation directory through environment variables,
  Windows COM/software registry keys, and common install paths (BYOI — no vendor binaries bundled).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .address_map import format_device_name

# ---- Public MX Component V5 numeric connection constants ----
CPU_FX3UCCPU = 0x0208          # FX3U / FX3UC
CPU_FX5UCPU = 0x0210           # FX5U / FX5UC
CPU_PRESETS: dict[str, int] = {
    "fx3u": CPU_FX3UCCPU,
    "fx3uc": CPU_FX3UCCPU,
    "fx5u": CPU_FX5UCPU,
}

UNIT_SIMULATOR = 0x0B          # GX Simulator (legacy)
UNIT_SIMULATOR2 = 0x30         # GX Simulator2 (GX Works2)
UNIT_SIMULATOR3 = 0x31         # GX Simulator3 (GX Works3)
UNIT_FXCPU = 0x0F              # Serial RS-232C direct to FX CPU
UNIT_FXETHER_DIRECT = 0x4B     # Ethernet direct to FX3U-ENET-ADP

PROTOCOL_SERIAL = 0x04
PROTOCOL_TCPIP = 0x05
PROTOCOL_SHAREDMEMORY = 0x06   # GX Simulator shared memory
PROTOCOL_USB = 0x0D

ERROR_HINTS: dict[int, str] = {
    0x00000000: "成功 (Success)",
    0x01010002: "超时：PLC 或仿真器未在规定时间内响应",
    0x01801001: "连接已打开（重复调用 Open）",
    0x01802001: "软元件名称或格式无效（如当前 CPU 不支持的软元件）",
    0x01802002: "软元件编号越界",
    0x01802007: "尚未打开连接（请先调用 connect()）",
    0x01808001: "通信线路尚未建立或连接异常",
    0x01809001: "GX Simulator2 尚未启动（请在 GX Works2 中打开工程并启动模拟）",
    0x01809002: "GX Simulator2 通信异常或 CPU 型号不匹配",
    0xF0000001: "未安装或未正确注册 MX Component",
}


def format_mx_error(rc: int) -> str:
    """Format an MX Component 32-bit return code with a human-readable hint."""
    code = rc & 0xFFFFFFFF
    hint = ERROR_HINTS.get(code, "请查阅 MX Component 错误码手册")
    return f"0x{code:08X} ({hint})"


class MXBridgeError(RuntimeError):
    """Raised when an MX Component COM call returns a non-zero error code."""

    def __init__(self, action: str, rc: int, detail: str = "") -> None:
        self.rc = rc & 0xFFFFFFFF
        msg = f"{action} 失败: {format_mx_error(rc)}"
        if detail:
            msg += f" | {detail}"
        super().__init__(msg)


def _normalize_control_candidate(path_like: str | Path) -> Path | None:
    """Accept either the ACT\\Control directory, an EXE path, or an MX Component root folder."""
    raw = str(path_like).strip().strip('"').strip("'")
    if not raw:
        return None
    p = Path(raw)
    if p.is_file() and p.name.lower() in ("actprogtype64.exe", "actutltype64.exe"):
        return p.parent
    for cand in (p, p / "Control", p / "ACT" / "Control"):
        if (cand / "ActProgType64.exe").is_file() or (cand / "ActUtlType64.exe").is_file():
            return cand
    return None


def _discover_from_registry() -> Path | None:
    """Query Windows COM / MELSOFT registry entries to locate ActProgType64.exe on any drive."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None

    # 1. Check COM ProgID -> CLSID -> LocalServer32 (most reliable across custom install paths)
    prog_ids = (
        "ActProgType64.ActProgWrap.1",
        "ActProgType64.ActProgWrap",
        "ActUtlType64.ActUtlWrap.1",
        "ActUtlType64.ActUtlWrap",
        "ActProgType64.ActProgType64",
        "ActUtlType64.ActUtlType64",
    )
    for prog_id in prog_ids:
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f"{prog_id}\\CLSID") as k:
                clsid, _ = winreg.QueryValueEx(k, "")
            for sub in (rf"CLSID\{clsid}\LocalServer32", rf"WOW6432Node\CLSID\{clsid}\LocalServer32"):
                try:
                    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, sub) as k:
                        cmd, _ = winreg.QueryValueEx(k, "")
                except OSError:
                    continue
                exe_str = cmd.strip().strip('"').split('"')[0]
                hit = _normalize_control_candidate(exe_str)
                if hit is not None:
                    return hit
        except OSError:
            pass

    # 2. Fallback: MELSOFT ACT software keys
    reg_paths = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\MITSUBISHI\SWnD5-ACT"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\MITSUBISHI\SWnD5-ACT"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\MITSUBISHI\MELSOFT\ACT"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\MITSUBISHI\MELSOFT\ACT"),
    ]
    for hive, subkey in reg_paths:
        try:
            with winreg.OpenKey(hive, subkey) as k:
                for val_name in ("Path", "InstallDir", "InstallPath", ""):
                    try:
                        val, _ = winreg.QueryValueEx(k, val_name)
                        if isinstance(val, str):
                            hit = _normalize_control_candidate(val)
                            if hit is not None:
                                return hit
                    except OSError:
                        continue
        except OSError:
            continue
    return None


def discover_mx_control_dir(explicit: str | Path | None = None) -> Path | None:
    """Locate the local MX Component `ACT\\Control` directory without hardcoded machine paths.

    Resolution order:
      1. Explicit `explicit` argument (`--control-dir` or `MXConfig.control_dir`)
      2. Environment variables `MX_COMPONENT_CONTROL_DIR` / `MX_COMPONENT_DIR`
      3. Windows COM / MELSOFT registry entries (`ActProgType64.exe` `LocalServer32`)
      4. Common default installation directories (`C:\\MELSEC\\Act\\Control`, etc.)
    """
    if explicit is not None:
        hit = _normalize_control_candidate(explicit)
        if hit is not None:
            return hit

    for env_key in ("MX_COMPONENT_CONTROL_DIR", "MX_COMPONENT_DIR"):
        env_val = os.environ.get(env_key, "")
        if env_val:
            hit = _normalize_control_candidate(env_val)
            if hit is not None:
                return hit

    reg_hit = _discover_from_registry()
    if reg_hit is not None:
        return reg_hit

    common_candidates = [
        Path(r"C:\MELSEC\Act\Control"),
        Path(r"C:\Program Files (x86)\MELSEC\Act\Control"),
        Path(r"C:\Program Files\MELSEC\Act\Control"),
        Path(r"D:\MELSEC\Act\Control"),
        Path(r"D:\Program Files (x86)\MELSEC\Act\Control"),
    ]
    for cand in common_candidates:
        hit = _normalize_control_candidate(cand)
        if hit is not None:
            return hit
    return None


@dataclass
class MXConfig:
    """Connection parameters for MX Component V5."""

    mode: str = "prog"                       # "prog" (zero-config) | "utl" (logical station)
    unit_type: int = UNIT_SIMULATOR2         # Default: GX Simulator2
    protocol_type: int = PROTOCOL_SHAREDMEMORY
    cpu_type: int = CPU_FX3UCCPU             # Default: FX3U/FX3UC
    target_simulator: int = 0                # Simulator instance index (default 0)
    timeout_ms: int = 5000
    logical_station_number: int = 1          # Used only when mode="utl"
    control_dir: Path | None = None          # Auto-discovered when None


class MXPLCBridge:
    """64-bit Python client for Mitsubishi GX Simulator2 / FX PLC via MX Component V5."""

    def __init__(
        self,
        config: MXConfig | None = None,
        mapping_path: str | Path | None = None,
    ) -> None:
        self.config = config or MXConfig()
        self._com: Any = None
        self._connected = False
        self._coinit_done = False
        self.name_to_addr: dict[str, str] = {}
        if mapping_path:
            self.load_mapping(mapping_path)

    @property
    def connected(self) -> bool:
        return self._connected

    def load_mapping(self, mapping_path: str | Path) -> None:
        """Load an optional JSON point mapping file (`name` -> `plc_address`)."""
        data = json.loads(Path(mapping_path).read_text(encoding="utf-8-sig"))
        points = data.get("points", data) if isinstance(data, dict) else data
        self.name_to_addr.clear()
        for pt in points:
            name = str(pt.get("name", "")).strip()
            plc_addr = str(pt.get("plc_address", "")).strip().upper()
            if name and plc_addr:
                self.name_to_addr[name] = plc_addr

    def resolve_address(self, name_or_addr: str) -> str:
        """Normalize a point name or HMI tag (e.g. `PLC1:M-0`) into MX format (`M0`)."""
        key = name_or_addr.strip()
        if key in self.name_to_addr:
            return self.name_to_addr[key]
        if ":" in key:
            key = key.split(":", 1)[1].strip()
        return key.replace("-", "").replace(" ", "").upper()

    def _ensure_com(self) -> Any:
        if self._com is not None:
            return self._com
        if sys.platform != "win32":
            raise RuntimeError("MX Component COM bridge requires Windows.")

        import comtypes
        import comtypes.client

        comtypes.CoInitialize()
        self._coinit_done = True

        ctrl_dir = discover_mx_control_dir(self.config.control_dir)
        if ctrl_dir is None:
            raise FileNotFoundError(
                "未自动找到本机 MX Component V5 的 ACT\\Control 目录。"
                "请确认已安装 MX Component V5，并通过 --control-dir 或环境变量 "
                "MX_COMPONENT_CONTROL_DIR 指定 ActProgType64.exe 所在目录。"
            )

        if self.config.mode == "utl":
            exe = ctrl_dir / "ActUtlType64.exe"
            if not exe.is_file():
                raise FileNotFoundError(f"未找到 MX Component 组件: {exe}")
            mod = comtypes.client.GetModule(str(exe))
            obj = comtypes.client.CreateObject(mod.ActUtlType64, interface=mod.IActUtlType64)
            obj.ActLogicalStationNumber = int(self.config.logical_station_number)
        else:
            exe = ctrl_dir / "ActProgType64.exe"
            if not exe.is_file():
                raise FileNotFoundError(f"未找到 MX Component 组件: {exe}")
            mod = comtypes.client.GetModule(str(exe))
            obj = comtypes.client.CreateObject(mod.ActProgType64, interface=mod.IActProgType64)
            obj.ActUnitType = int(self.config.unit_type)
            obj.ActProtocolType = int(self.config.protocol_type)
            obj.ActCpuType = int(self.config.cpu_type)
            obj.ActTargetSimulator = int(self.config.target_simulator)
            obj.ActTimeOut = int(self.config.timeout_ms)

        self._com = obj
        return self._com

    def connect(self) -> int:
        """Open connection to GX Simulator2 or PLC. Returns 0 on success."""
        com = self._ensure_com()
        rc = int(com.Open())
        if rc != 0:
            raise MXBridgeError("Open", rc)
        self._connected = True
        return 0

    def disconnect(self) -> None:
        """Close connection safely."""
        if self._com is not None and self._connected:
            try:
                self._com.Close()
            finally:
                self._connected = False

    def __enter__(self) -> MXPLCBridge:
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.disconnect()

    def get_cpu_type(self) -> tuple[str, int]:
        """Query the connected CPU name and numeric model code."""
        import comtypes

        com = self._ensure_com()
        cpu_name = comtypes.BSTR()
        cpu_code = ctypes.c_long(0)
        rc = ctypes.c_long(0)
        method = getattr(
            com,
            "_IActProgType64__com_GetCpuType",
            getattr(com, "_IActUtlType64__com_GetCpuType", None),
        )
        if method is None:
            res = com.GetCpuType()
            return str(res[0]), int(res[1])
        method(ctypes.byref(cpu_name), ctypes.byref(cpu_code), ctypes.byref(rc))
        if rc.value != 0:
            raise MXBridgeError("GetCpuType", rc.value)
        return str(cpu_name.value or ""), int(cpu_code.value)

    def read_device(self, name_or_addr: str) -> int:
        """Read a single device (32-bit signed int; 0/1 for bit devices)."""
        addr = self.resolve_address(name_or_addr)
        com = self._ensure_com()
        val = ctypes.c_long(0)
        rc = ctypes.c_long(0)
        method = getattr(
            com,
            "_IActProgType64__com_GetDevice",
            getattr(com, "_IActUtlType64__com_GetDevice", None),
        )
        if method is None:
            val_out, rc_out = com.GetDevice(addr)
            if rc_out != 0:
                raise MXBridgeError(f"GetDevice({addr})", rc_out)
            return int(val_out)
        method(addr, ctypes.byref(val), ctypes.byref(rc))
        if rc.value != 0:
            raise MXBridgeError(f"GetDevice({addr})", rc.value)
        return int(val.value)

    def write_device(self, name_or_addr: str, value: int) -> None:
        """Write a single device (0/1 for bit devices, integer for word devices)."""
        addr = self.resolve_address(name_or_addr)
        com = self._ensure_com()
        rc = ctypes.c_long(0)
        method = getattr(
            com,
            "_IActProgType64__com_SetDevice",
            getattr(com, "_IActUtlType64__com_SetDevice", None),
        )
        if method is None:
            rc_out = int(com.SetDevice(addr, int(value)))
            if rc_out != 0:
                raise MXBridgeError(f"SetDevice({addr}={value})", rc_out)
            return
        method(addr, ctypes.c_long(int(value)), ctypes.byref(rc))
        if rc.value != 0:
            raise MXBridgeError(f"SetDevice({addr}={value})", rc.value)

    def read_bit(self, name_or_addr: str) -> int:
        """Read a bit device (X/Y/M/S/T/C) and return 0 or 1."""
        return 1 if self.read_device(name_or_addr) else 0

    def write_bit(self, name_or_addr: str, state: int | bool) -> None:
        """Write a bit device (0 or 1)."""
        self.write_device(name_or_addr, 1 if state else 0)

    def read_bits_block(self, family: str, start_index: int, count: int) -> list[int]:
        """Batch-read contiguous bit devices via 16-bit aligned `ReadDeviceBlock2`.

        Reduces 16-bit polling latency on GX Simulator2 from ~986 ms to ~62 ms (~15.9x speedup).
        - `family`: 'M' (decimal), 'X' (octal, `start_index` in decimal), or 'Y' (octal).
        - Example: `family='X', start_index=0, count=8` reads X0..X7; `start_index=8` is X10.
        """
        if count <= 0:
            return []
        fam = family.strip().upper()
        if fam not in ("M", "X", "Y"):
            raise ValueError(f"read_bits_block 仅支持 M/X/Y，收到: {family!r}")
        aligned_start = (start_index // 16) * 16
        bit_offset = start_index - aligned_start
        total_bits = bit_offset + count
        word_count = (total_bits + 15) // 16
        start_dev = format_device_name(fam, aligned_start)
        words = self.read_words(start_dev, word_count, signed=False)
        out: list[int] = []
        for i in range(count):
            pos = bit_offset + i
            out.append((words[pos // 16] >> (pos % 16)) & 1)
        return out

    def read_word(self, name_or_addr: str, *, signed: bool = True) -> int:
        """Read a single 16-bit word device (D/R/T/C)."""
        addr = self.resolve_address(name_or_addr)
        com = self._ensure_com()
        val = ctypes.c_short(0)
        rc = ctypes.c_long(0)
        method = getattr(
            com,
            "_IActProgType64__com_GetDevice2",
            getattr(com, "_IActUtlType64__com_GetDevice2", None),
        )
        if method is None:
            raw = self.read_device(addr) & 0xFFFF
            return raw - 0x10000 if (signed and raw >= 0x8000) else raw
        method(addr, ctypes.byref(val), ctypes.byref(rc))
        if rc.value != 0:
            raise MXBridgeError(f"GetDevice2({addr})", rc.value)
        return int(val.value) if signed else (int(val.value) & 0xFFFF)

    def write_word(self, name_or_addr: str, value: int) -> None:
        """Write a single 16-bit word device (-32768..65535)."""
        addr = self.resolve_address(name_or_addr)
        v = int(value)
        if not (-32768 <= v <= 65535):
            raise ValueError(f"16 位字元件超出范围: {v}")
        if v > 32767:
            v -= 65536
        com = self._ensure_com()
        rc = ctypes.c_long(0)
        method = getattr(
            com,
            "_IActProgType64__com_SetDevice2",
            getattr(com, "_IActUtlType64__com_SetDevice2", None),
        )
        if method is None:
            self.write_device(addr, v)
            return
        method(addr, ctypes.c_short(v), ctypes.byref(rc))
        if rc.value != 0:
            raise MXBridgeError(f"SetDevice2({addr}={value})", rc.value)

    def read_words(self, start_addr: str, count: int, *, signed: bool = True) -> list[int]:
        """Batch-read `count` contiguous 16-bit words starting at `start_addr`."""
        if count <= 0:
            return []
        addr = self.resolve_address(start_addr)
        com = self._ensure_com()
        buf = (ctypes.c_short * count)()
        rc = ctypes.c_long(0)
        method = getattr(
            com,
            "_IActProgType64__com_ReadDeviceBlock2",
            getattr(com, "_IActUtlType64__com_ReadDeviceBlock2", None),
        )
        if method is None:
            raise RuntimeError("当前 COM 接口不支持 ReadDeviceBlock2")
        method(addr, ctypes.c_long(count), buf, ctypes.byref(rc))
        if rc.value != 0:
            raise MXBridgeError(f"ReadDeviceBlock2({addr}, {count})", rc.value)
        if signed:
            return [int(buf[i]) for i in range(count)]
        return [int(buf[i]) & 0xFFFF for i in range(count)]

    def write_words(self, start_addr: str, values: Iterable[int]) -> None:
        """Batch-write contiguous 16-bit words starting at `start_addr`."""
        vals = [int(v) for v in values]
        if not vals:
            return
        addr = self.resolve_address(start_addr)
        com = self._ensure_com()
        buf = (ctypes.c_short * len(vals))()
        for i, v in enumerate(vals):
            if not (-32768 <= v <= 65535):
                raise ValueError(f"第 {i} 个字超出 16 位范围: {v}")
            buf[i] = v - 65536 if v > 32767 else v
        rc = ctypes.c_long(0)
        method = getattr(
            com,
            "_IActProgType64__com_WriteDeviceBlock2",
            getattr(com, "_IActUtlType64__com_WriteDeviceBlock2", None),
        )
        if method is None:
            raise RuntimeError("当前 COM 接口不支持 WriteDeviceBlock2")
        method(addr, ctypes.c_long(len(vals)), buf, ctypes.byref(rc))
        if rc.value != 0:
            raise MXBridgeError(f"WriteDeviceBlock2({addr}, {len(vals)})", rc.value)

    def read_many(self, items: Iterable[str]) -> dict[str, int]:
        """Read multiple devices by name or address."""
        return {item: self.read_device(item) for item in items}


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Mitsubishi GX Simulator2 / FX3U 64-bit MX Component CLI tool"
    )
    p.add_argument("--mode", choices=["prog", "utl"], default="prog", help="prog=免配置直连(默认), utl=逻辑站号")
    p.add_argument("--cpu", choices=sorted(CPU_PRESETS.keys()), default="fx3u", help="目标 CPU 型号预设")
    p.add_argument("--station", type=int, default=1, help="mode=utl 时的逻辑站号 (默认 1)")
    p.add_argument("--control-dir", type=str, default="", help="手动指定 MX Component ACT\\Control 目录")
    p.add_argument("--mapping", type=str, default="", help="可选：JSON 点表路径")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("ping", help="测试连接并读取 CPU 型号")

    r = sub.add_parser("read", help="读取一个或多个软元件，如: read M0 Y0 D0 D10")
    r.add_argument("addrs", nargs="+")

    w = sub.add_parser("write", help="写入单个软元件，如: write M0 1 或 write D0 50")
    w.add_argument("addr")
    w.add_argument("value", type=int)

    rb = sub.add_parser("read-block", help="连续读取多个字，如: read-block D0 10")
    rb.add_argument("start")
    rb.add_argument("count", type=int)
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    cfg = MXConfig(
        mode=args.mode,
        cpu_type=CPU_PRESETS[args.cpu],
        logical_station_number=args.station,
        control_dir=Path(args.control_dir) if args.control_dir else None,
    )
    bridge = MXPLCBridge(cfg, mapping_path=args.mapping or None)
    try:
        with bridge:
            if args.cmd == "ping":
                cpu_name, cpu_code = bridge.get_cpu_type()
                print(json.dumps({"ok": True, "cpu_name": cpu_name, "cpu_code": f"0x{cpu_code:04X}"}, ensure_ascii=False))
            elif args.cmd == "read":
                res = bridge.read_many(args.addrs)
                print(json.dumps({"ok": True, "values": res}, ensure_ascii=False))
            elif args.cmd == "write":
                bridge.write_device(args.addr, args.value)
                readback = bridge.read_device(args.addr)
                print(json.dumps({"ok": True, "addr": bridge.resolve_address(args.addr), "written": args.value, "readback": readback}, ensure_ascii=False))
            elif args.cmd == "read-block":
                vals = bridge.read_words(args.start, args.count)
                print(json.dumps({"ok": True, "start": bridge.resolve_address(args.start), "values": vals}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
