"""Real-time Modbus TCP <-> MX Component V5 gateway for Weintek EasyBuilder Pro & GX Simulator2.

Architecture:
- Pure Python stdlib (`selectors` + `socket` + `struct`) Modbus TCP slave — zero external web/network deps.
- Single-threaded STA event loop: safe for Windows COM (`ActProgType64` / `ActUtlType64`), low-latency (`TCP_NODELAY`).
- Supports FC01, FC02, FC03, FC04, FC05, FC06, FC15 (0x0F), and FC16 (0x10).
- Contiguous M/X/Y bit reads are automatically coalesced into 16-bit `ReadDeviceBlock2` calls (~15.9x faster).
- Extensible via optional `VirtualDevicePlugin` instances for custom virtual registers/coils without touching core code.
"""
from __future__ import annotations

import argparse
import selectors
import socket
import struct
from datetime import datetime
from pathlib import Path
from typing import Any

from .address_map import (
    DEFAULT_ADDRESS_MAP,
    AddressMapConfig,
    format_device_name,
    map_coil_addr,
    map_coil_segment,
    map_discrete_segment,
    map_reg_addr,
)
from .mx_bridge import (
    CPU_PRESETS,
    MXBridgeError,
    MXConfig,
    MXPLCBridge,
    UNIT_SIMULATOR2,
    UNIT_SIMULATOR3,
)


def _ts() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


class VirtualDevicePlugin:
    """Optional extension hook for virtual telemetry registers or virtual control coils.

    Subclasses can claim high Modbus address ranges (for example `4x-9001..9010`)
    without occupying any PLC D/M/X/Y devices.
    """

    def handles_coils(self, start_proto: int, count: int) -> bool:
        return False

    def read_coils(self, start_proto: int, count: int, bridge: Any) -> list[int]:
        raise NotImplementedError

    def write_coil(self, proto_addr: int, bit_val: int, bridge: Any) -> str | None:
        return None

    def handles_registers(self, start_proto: int, count: int) -> bool:
        return False

    def read_registers(self, start_proto: int, count: int, bridge: Any) -> list[int]:
        raise NotImplementedError

    def write_register(self, proto_addr: int, reg_val: int, bridge: Any) -> str | None:
        return None

    def observe_bits(self, family: str, first_idx: int, bits: list[int]) -> None:
        """Passively observe PLC bits already polled by HMI to avoid extra COM round-trips."""

    def observe_regs(self, first_d: int, values: list[int]) -> None:
        """Passively observe PLC D registers already polled by HMI."""


class ModbusMXGateway:
    """Single-threaded STA-safe Modbus TCP -> MX Component real-time forwarding server."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 5020,
        mx_config: MXConfig | None = None,
        bridge: Any | None = None,
        address_map: AddressMapConfig = DEFAULT_ADDRESS_MAP,
        plugins: list[VirtualDevicePlugin] | None = None,
        verbose: bool = True,
    ) -> None:
        self.host = host
        self.port = port
        self.bridge = bridge if bridge is not None else MXPLCBridge(mx_config or MXConfig())
        self.address_map = address_map
        self.plugins: list[VirtualDevicePlugin] = list(plugins or [])
        self.verbose = verbose
        self.sel = selectors.DefaultSelector()
        self.buffers: dict[socket.socket, bytearray] = {}
        self._server_sock: socket.socket | None = None
        self._running = False

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(f"[{_ts()}] {msg}", flush=True)

    def _ensure_mx(self) -> None:
        if not getattr(self.bridge, "connected", False):
            self.bridge.connect()
            cpu_name, cpu_code = self.bridge.get_cpu_type()
            self._log(f"MX Component 已连接目标 CPU: {cpu_name} (0x{cpu_code:04X})")

    def _reconnect_mx(self) -> None:
        try:
            self.bridge.disconnect()
        except Exception:
            pass
        self.bridge.connect()

    @staticmethod
    def pack_bits(bits: list[int]) -> bytes:
        nbytes = (len(bits) + 7) // 8
        out = bytearray(nbytes)
        for i, b in enumerate(bits):
            if b:
                out[i // 8] |= 1 << (i % 8)
        return bytes(out)

    @staticmethod
    def exception_pdu(fc: int, exc_code: int) -> bytes:
        return struct.pack(">BB", fc | 0x80, exc_code)

    def handle_pdu(self, pdu: bytes) -> bytes:
        """Process a single Modbus PDU (without MBAP header) and return response PDU."""
        if not pdu:
            return self.exception_pdu(0, 0x01)
        fc = pdu[0]

        try:
            self._ensure_mx()
        except MXBridgeError as exc:
            self._log(f"[警告] 连接 GX Simulator2 失败: {exc}")
            return self.exception_pdu(fc, 0x0B)  # Gateway target failed to respond

        for attempt in range(2):
            try:
                return self._dispatch_fc(fc, pdu)
            except MXBridgeError as exc:
                if attempt == 0:
                    self._log(f"[重试] MX 通信异常 ({exc})，尝试自动重连...")
                    try:
                        self._reconnect_mx()
                        continue
                    except Exception:
                        pass
                self._log(f"[错误] 功能码 FC{fc:02d} 执行失败: {exc}")
                return self.exception_pdu(fc, 0x04)
            except Exception as exc:
                self._log(f"[错误] 协议解析失败 FC{fc:02d}: {exc}")
                return self.exception_pdu(fc, 0x03)
        return self.exception_pdu(fc, 0x04)

    def _dispatch_fc(self, fc: int, pdu: bytes) -> bytes:
        # FC01: Read Coils (0x) / FC02: Read Discrete Inputs (1x)
        if fc in (1, 2):
            if len(pdu) < 5:
                return self.exception_pdu(fc, 0x03)
            start, count = struct.unpack(">HH", pdu[1:5])
            if count < 1 or count > 2000:
                return self.exception_pdu(fc, 0x03)

            if fc == 1:
                for plugin in self.plugins:
                    if plugin.handles_coils(start, count):
                        bits = plugin.read_coils(start, count, self.bridge)
                        packed = self.pack_bits(bits)
                        return struct.pack(">BB", fc, len(packed)) + packed

            seg_mapper = map_coil_segment if fc == 1 else map_discrete_segment
            bits: list[int] = []
            i = 0
            while i < count:
                seg = seg_mapper(start + i, self.address_map)
                if seg is None:
                    bits.append(0)
                    i += 1
                    continue
                fam, first_idx = seg
                seg_len = 1
                while i + seg_len < count:
                    nxt = seg_mapper(start + i + seg_len, self.address_map)
                    if nxt is not None and nxt[0] == fam and nxt[1] == first_idx + seg_len:
                        seg_len += 1
                    else:
                        break
                try:
                    seg_bits = self.bridge.read_bits_block(fam, first_idx, seg_len)
                except MXBridgeError:
                    # Fallback to per-bit read if block boundary is rejected by target CPU
                    seg_bits = [
                        self.bridge.read_bit(format_device_name(fam, first_idx + k))
                        for k in range(seg_len)
                    ]
                for plugin in self.plugins:
                    plugin.observe_bits(fam, first_idx, seg_bits)
                bits.extend(seg_bits)
                i += seg_len
            packed = self.pack_bits(bits)
            return struct.pack(">BB", fc, len(packed)) + packed

        # FC03: Read Holding Registers (4x) / FC04: Read Input Registers (3x)
        if fc in (3, 4):
            if len(pdu) < 5:
                return self.exception_pdu(fc, 0x03)
            start, count = struct.unpack(">HH", pdu[1:5])
            if count < 1 or count > 125:
                return self.exception_pdu(fc, 0x03)

            for plugin in self.plugins:
                if plugin.handles_registers(start, count):
                    vals = plugin.read_registers(start, count, self.bridge)
                    body = struct.pack(f">{count}H", *(v & 0xFFFF for v in vals))
                    return struct.pack(">BB", fc, len(body)) + body

            first_dev = map_reg_addr(start, self.address_map)
            last_dev = map_reg_addr(start + count - 1, self.address_map)
            if first_dev is None or last_dev is None:
                return self.exception_pdu(fc, 0x02)
            vals = self.bridge.read_words(first_dev, count, signed=False)
            for plugin in self.plugins:
                plugin.observe_regs(start, vals)
            body = struct.pack(f">{count}H", *(v & 0xFFFF for v in vals))
            return struct.pack(">BB", fc, len(body)) + body

        # FC05: Write Single Coil (0x)
        if fc == 5:
            if len(pdu) < 5:
                return self.exception_pdu(fc, 0x03)
            addr, raw_val = struct.unpack(">HH", pdu[1:5])
            if raw_val not in (0x0000, 0xFF00):
                return self.exception_pdu(fc, 0x03)
            bit_val = 1 if raw_val == 0xFF00 else 0

            for plugin in self.plugins:
                if plugin.handles_coils(addr, 1):
                    note = plugin.write_coil(addr, bit_val, self.bridge)
                    if note:
                        self._log(f"[插件写入] {note}")
                    return pdu[:5]

            dev = map_coil_addr(addr, self.address_map)
            if dev is None:
                return self.exception_pdu(fc, 0x02)
            self.bridge.write_bit(dev, bit_val)
            self._log(f"[HMI 写入] 0x-{addr + 1} -> {dev} = {bit_val}")
            return pdu[:5]

        # FC06: Write Single Register (4x)
        if fc == 6:
            if len(pdu) < 5:
                return self.exception_pdu(fc, 0x03)
            addr, reg_val = struct.unpack(">HH", pdu[1:5])

            for plugin in self.plugins:
                if plugin.handles_registers(addr, 1):
                    note = plugin.write_register(addr, reg_val, self.bridge)
                    self._log(f"[插件写入] {note or f'4x-{addr + 1} = {reg_val}'}")
                    return pdu[:5]

            dev = map_reg_addr(addr, self.address_map)
            if dev is None:
                return self.exception_pdu(fc, 0x02)
            self.bridge.write_word(dev, reg_val)
            for plugin in self.plugins:
                plugin.observe_regs(addr, [reg_val])
            signed_val = reg_val - 65536 if reg_val >= 32768 else reg_val
            self._log(f"[HMI 写入] 4x-{addr + 1} -> {dev} = {signed_val} (u16={reg_val})")
            return pdu[:5]

        # FC15 (0x0F): Write Multiple Coils
        if fc == 15:
            if len(pdu) < 6:
                return self.exception_pdu(fc, 0x03)
            start, count, byte_count = struct.unpack(">HHB", pdu[1:6])
            if count < 1 or byte_count != (count + 7) // 8 or len(pdu) < 6 + byte_count:
                return self.exception_pdu(fc, 0x03)
            data = pdu[6 : 6 + byte_count]
            changed: list[str] = []
            for i in range(count):
                dev = map_coil_addr(start + i, self.address_map)
                if dev is None:
                    return self.exception_pdu(fc, 0x02)
                bit_val = 1 if (data[i // 8] & (1 << (i % 8))) else 0
                self.bridge.write_bit(dev, bit_val)
                changed.append(f"{dev}={bit_val}")
            self._log(f"[HMI 批量写位] {', '.join(changed)}")
            return struct.pack(">BHH", fc, start, count)

        # FC16 (0x10): Write Multiple Registers (e.g. 32-bit float / 32-bit int writes)
        if fc == 16:
            if len(pdu) < 6:
                return self.exception_pdu(fc, 0x03)
            start, count, byte_count = struct.unpack(">HHB", pdu[1:6])
            if count < 1 or byte_count != count * 2 or len(pdu) < 6 + byte_count:
                return self.exception_pdu(fc, 0x03)
            first_dev = map_reg_addr(start, self.address_map)
            last_dev = map_reg_addr(start + count - 1, self.address_map)
            if first_dev is None or last_dev is None:
                return self.exception_pdu(fc, 0x02)
            vals = list(struct.unpack(f">{count}H", pdu[6 : 6 + byte_count]))
            self.bridge.write_words(first_dev, vals)
            for plugin in self.plugins:
                plugin.observe_regs(start, vals)
            self._log(f"[HMI 批量写字] {first_dev}.. ({count}字) = {vals}")
            return struct.pack(">BHH", fc, start, count)

        return self.exception_pdu(fc, 0x01)  # Illegal function

    def _accept(self, server_sock: socket.socket) -> None:
        conn, peer = server_sock.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.setblocking(False)
        self.buffers[conn] = bytearray()
        self.sel.register(conn, selectors.EVENT_READ, data="client")
        self._log(f"HMI / 客户端已连入: {peer[0]}:{peer[1]}")

    def _close_client(self, conn: socket.socket) -> None:
        try:
            peer = conn.getpeername()
            peer_str = f"{peer[0]}:{peer[1]}"
        except Exception:
            peer_str = "client"
        try:
            self.sel.unregister(conn)
        except Exception:
            pass
        self.buffers.pop(conn, None)
        try:
            conn.close()
        except Exception:
            pass
        self._log(f"客户端已断开: {peer_str}")

    def _read_client(self, conn: socket.socket) -> None:
        try:
            chunk = conn.recv(4096)
        except OSError:
            self._close_client(conn)
            return
        if not chunk:
            self._close_client(conn)
            return
        buf = self.buffers[conn]
        buf.extend(chunk)

        while len(buf) >= 7:
            tid, pid, length, uid = struct.unpack(">HHHB", buf[:7])
            frame_len = 6 + length
            if length < 2 or length > 260:
                self._log(f"[警告] 收到非法 Modbus 帧长度 length={length}，断开连接")
                self._close_client(conn)
                return
            if len(buf) < frame_len:
                break
            pdu = bytes(buf[7:frame_len])
            del buf[:frame_len]

            resp_pdu = self.handle_pdu(pdu)
            resp_frame = struct.pack(">HHHB", tid, pid, len(resp_pdu) + 1, uid) + resp_pdu
            try:
                conn.sendall(resp_frame)
            except OSError:
                self._close_client(conn)
                return

    def start_listening(self) -> tuple[str, int]:
        """Bind and register the listening socket; returns actual (host, port)."""
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((self.host, self.port))
        server.listen(16)
        server.setblocking(False)
        self._server_sock = server
        self.sel.register(server, selectors.EVENT_READ, data="server")
        actual_host, actual_port = server.getsockname()[:2]
        self.host = actual_host
        self.port = actual_port
        self._running = True
        return actual_host, actual_port

    def poll_once(self, timeout: float = 0.5) -> None:
        """Process one event loop iteration (useful for embedding or testing)."""
        events = self.sel.select(timeout=timeout)
        for key, _ in events:
            if key.data == "server":
                self._accept(key.fileobj)
            else:
                self._read_client(key.fileobj)

    def stop(self) -> None:
        """Stop event loop and release sockets and COM session cleanly."""
        self._running = False
        for sock in list(self.buffers.keys()):
            self._close_client(sock)
        if self._server_sock is not None:
            try:
                self.sel.unregister(self._server_sock)
            except Exception:
                pass
            try:
                self._server_sock.close()
            except Exception:
                pass
            self._server_sock = None
        try:
            self.bridge.disconnect()
        except Exception:
            pass

    def serve_forever(self) -> None:
        self.start_listening()
        self._log("=== Modbus TCP <-> MX Component 实时转发网关已启动 ===")
        self._log(f"监听地址: {self.host}:{self.port}")
        self._log(
            "映射规则: 0x-1..1000=M0..M999 | 0x-1001..1128=X0..X177 | "
            "0x-2001..2128=Y0..Y177 | 4x-1..8000=D0..D7999"
        )
        try:
            self._ensure_mx()
        except Exception as exc:
            self._log(f"[待机] 暂未连上 GX Simulator2 ({exc})，待仿真器启动后收到请求会自动重连。")

        try:
            while self._running:
                self.poll_once(timeout=0.5)
        except KeyboardInterrupt:
            self._log("收到退出信号，正在关闭网关...")
        finally:
            self.stop()
            self._log("网关已安全关闭。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Weintek EasyBuilder Pro (Modbus TCP) <-> Mitsubishi GX Simulator2 (MX Component V5) Gateway"
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址 (默认 127.0.0.1)")
    parser.add_argument("--port", type=int, default=5020, help="Modbus TCP 端口 (默认 5020)")
    parser.add_argument("--mode", choices=["prog", "utl"], default="prog", help="prog=免站号直连(默认), utl=逻辑站号")
    parser.add_argument("--cpu", choices=sorted(CPU_PRESETS.keys()), default="fx3u", help="目标 CPU 预设 (默认 fx3u)")
    parser.add_argument(
        "--sim", choices=["sim2", "sim3"], default="sim2",
        help="仿真器版本：sim2=GX Simulator2(默认), sim3=GX Simulator3",
    )
    parser.add_argument("--station", type=int, default=1, help="mode=utl 时的逻辑站号 (默认 1)")
    parser.add_argument("--control-dir", default="", help="可选：手动指定 MX Component ACT\\Control 目录")
    parser.add_argument("--quiet", action="store_true", help="静默模式（不打印常规读写日志）")
    args = parser.parse_args(argv)

    cfg = MXConfig(
        mode=args.mode,
        unit_type=UNIT_SIMULATOR2 if args.sim == "sim2" else UNIT_SIMULATOR3,
        cpu_type=CPU_PRESETS[args.cpu],
        logical_station_number=args.station,
        control_dir=Path(args.control_dir) if args.control_dir else None,
    )
    gw = ModbusMXGateway(
        host=args.host,
        port=args.port,
        mx_config=cfg,
        verbose=not args.quiet,
    )
    gw.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
