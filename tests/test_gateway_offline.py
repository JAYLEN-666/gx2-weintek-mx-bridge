"""Offline unit & loopback TCP tests for gx2-weintek-mx-bridge (runs without GX2 / MX Component)."""
from __future__ import annotations

import socket
import struct
import threading
import unittest

from gx2_weintek_bridge.address_map import (
    format_device_name,
    map_coil_addr,
    map_discrete_addr,
    map_reg_addr,
)
from gx2_weintek_bridge.modbus_gateway import ModbusMXGateway, VirtualDevicePlugin
from gx2_weintek_bridge.mx_bridge import MXBridgeError, format_mx_error


class FakeMXBridge:
    """In-memory mock of MXPLCBridge for deterministic offline testing."""

    def __init__(self) -> None:
        self.connected = False
        self.bits: dict[str, int] = {}
        self.words: dict[str, int] = {}
        self.block_read_calls: list[tuple[str, int, int]] = []

    def connect(self) -> int:
        self.connected = True
        return 0

    def disconnect(self) -> None:
        self.connected = False

    def get_cpu_type(self) -> tuple[str, int]:
        return ("FX3UC-MOCK", 0x00F3)

    def read_bit(self, addr: str) -> int:
        return int(self.bits.get(addr.upper(), 0))

    def write_bit(self, addr: str, val: int | bool) -> None:
        self.bits[addr.upper()] = 1 if val else 0

    def read_bits_block(self, family: str, start_index: int, count: int) -> list[int]:
        self.block_read_calls.append((family, start_index, count))
        return [self.read_bit(format_device_name(family, start_index + i)) for i in range(count)]

    def read_words(self, start_addr: str, count: int, *, signed: bool = True) -> list[int]:
        prefix = start_addr[0].upper()
        base = int(start_addr[1:])
        out: list[int] = []
        for i in range(count):
            raw = self.words.get(f"{prefix}{base + i}", 0) & 0xFFFF
            out.append(raw - 65536 if (signed and raw >= 32768) else raw)
        return out

    def write_word(self, addr: str, val: int) -> None:
        self.words[addr.upper()] = int(val) & 0xFFFF

    def write_words(self, start_addr: str, values: list[int]) -> None:
        prefix = start_addr[0].upper()
        base = int(start_addr[1:])
        for i, v in enumerate(values):
            self.words[f"{prefix}{base + i}"] = int(v) & 0xFFFF


class DummyPlugin(VirtualDevicePlugin):
    """Simple test plugin occupying 4x-9501..9502 (proto 9500..9501)."""

    def __init__(self) -> None:
        self.regs = [123, 456]

    def handles_registers(self, start_proto: int, count: int) -> bool:
        return start_proto == 9500 and count <= 2

    def read_registers(self, start_proto: int, count: int, bridge) -> list[int]:
        return self.regs[:count]

    def write_register(self, proto_addr: int, reg_val: int, bridge) -> str | None:
        self.regs[proto_addr - 9500] = reg_val
        return f"dummy[{proto_addr - 9500}]={reg_val}"


class TestAddressMap(unittest.TestCase):
    def test_octal_xy_and_decimal_m(self) -> None:
        self.assertEqual(map_coil_addr(0), "M0")
        self.assertEqual(map_coil_addr(999), "M999")
        self.assertEqual(map_coil_addr(1000), "X0")
        self.assertEqual(map_coil_addr(1007), "X7")
        self.assertEqual(map_coil_addr(1008), "X10")   # octal!
        self.assertEqual(map_coil_addr(2000), "Y0")
        self.assertEqual(map_coil_addr(2014), "Y16")   # decimal 14 -> octal 16
        self.assertIsNone(map_coil_addr(9999))

    def test_discrete_and_registers(self) -> None:
        self.assertEqual(map_discrete_addr(8), "Y10")
        self.assertEqual(map_discrete_addr(1008), "X10")
        self.assertEqual(map_reg_addr(0), "D0")
        self.assertEqual(map_reg_addr(12), "D12")
        self.assertIsNone(map_reg_addr(8000))

    def test_error_formatting(self) -> None:
        self.assertIn("0x01809001", format_mx_error(0x01809001))
        err = MXBridgeError("Open", 0x01809001)
        self.assertEqual(err.rc, 0x01809001)


class TestModbusGatewayPDU(unittest.TestCase):
    def setUp(self) -> None:
        self.mock = FakeMXBridge()
        self.plugin = DummyPlugin()
        self.gw = ModbusMXGateway(
            host="127.0.0.1",
            port=0,
            bridge=self.mock,
            plugins=[self.plugin],
            verbose=False,
        )

    def test_fc05_and_fc01_block_read(self) -> None:
        # Write M0=1, M2=1, X10(proto 1008)=1
        self.assertEqual(self.gw.handle_pdu(struct.pack(">BHH", 5, 0, 0xFF00)), struct.pack(">BHH", 5, 0, 0xFF00))
        self.assertEqual(self.gw.handle_pdu(struct.pack(">BHH", 5, 2, 0xFF00)), struct.pack(">BHH", 5, 2, 0xFF00))
        self.assertEqual(self.gw.handle_pdu(struct.pack(">BHH", 5, 1008, 0xFF00)), struct.pack(">BHH", 5, 1008, 0xFF00))
        self.assertEqual(self.mock.bits["M0"], 1)
        self.assertEqual(self.mock.bits["X10"], 1)

        # Read 16 bits from M0 -> single coalesced block call
        resp = self.gw.handle_pdu(struct.pack(">BHH", 1, 0, 16))
        fc, nbytes = struct.unpack(">BB", resp[:2])
        self.assertEqual(fc, 1)
        self.assertEqual(nbytes, 2)
        self.assertEqual(resp[2], 0b00000101)  # M0 and M2 set
        self.assertEqual(self.mock.block_read_calls[-1], ("M", 0, 16))

    def test_fc06_fc16_fc03_float32(self) -> None:
        # Write single register D0 = 50
        self.gw.handle_pdu(struct.pack(">BHH", 6, 0, 50))
        self.assertEqual(self.mock.words["D0"], 50)

        # Write IEEE-754 float32 1.02 (low-word first, Mitsubishi FX3U / Weintek format) into D12..D13
        raw = struct.pack("<f", 1.02)
        lo_word, hi_word = struct.unpack("<HH", raw)
        req16 = struct.pack(">BHHBHH", 16, 12, 2, 4, lo_word, hi_word)
        resp16 = self.gw.handle_pdu(req16)
        self.assertEqual(resp16, struct.pack(">BHH", 16, 12, 2))

        # Read back via FC03
        resp03 = self.gw.handle_pdu(struct.pack(">BHH", 3, 12, 2))
        fc, byte_cnt, r_lo, r_hi = struct.unpack(">BBHH", resp03)
        self.assertEqual((fc, byte_cnt), (3, 4))
        val = struct.unpack("<f", struct.pack("<HH", r_lo, r_hi))[0]
        self.assertAlmostEqual(val, 1.02, places=5)

    def test_fc15_write_multiple_coils(self) -> None:
        # Write Y0=1, Y1=0, Y2=1 (proto 2000..2002)
        req = struct.pack(">BHHBB", 15, 2000, 3, 1, 0b00000101)
        resp = self.gw.handle_pdu(req)
        self.assertEqual(resp, struct.pack(">BHH", 15, 2000, 3))
        self.assertEqual((self.mock.bits["Y0"], self.mock.bits["Y1"], self.mock.bits["Y2"]), (1, 0, 1))

    def test_virtual_plugin_isolation(self) -> None:
        resp = self.gw.handle_pdu(struct.pack(">BHH", 3, 9500, 2))
        self.assertEqual(struct.unpack(">BBHH", resp), (3, 4, 123, 456))
        self.gw.handle_pdu(struct.pack(">BHH", 6, 9500, 777))
        self.assertEqual(self.plugin.regs[0], 777)
        self.assertNotIn("D9500", self.mock.words)

    def test_tcp_loopback_roundtrip_and_pipelining(self) -> None:
        host, port = self.gw.start_listening()
        stop_evt = threading.Event()

        def _serve() -> None:
            while not stop_evt.is_set():
                self.gw.poll_once(timeout=0.02)

        t = threading.Thread(target=_serve, daemon=True)
        t.start()
        try:
            with socket.create_connection((host, port), timeout=2.0) as cli:
                # Send two back-to-back MBAP frames in one TCP write (sticky packet test)
                pdu1 = struct.pack(">BHH", 6, 5, 1234)
                pdu2 = struct.pack(">BHH", 3, 5, 1)
                frame1 = struct.pack(">HHHB", 1, 0, len(pdu1) + 1, 1) + pdu1
                frame2 = struct.pack(">HHHB", 2, 0, len(pdu2) + 1, 1) + pdu2
                cli.sendall(frame1 + frame2)

                buf = b""
                while len(buf) < 12 + 11:
                    chunk = cli.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                self.assertEqual(len(buf), 23)
                # Second frame carries readback value 1234
                tid2, pid2, len2, uid2, fc2, bc2, val2 = struct.unpack(">HHHBBBH", buf[12:23])
                self.assertEqual((tid2, pid2, len2, uid2, fc2, bc2, val2), (2, 0, 5, 1, 3, 2, 1234))
        finally:
            stop_evt.set()
            t.join(timeout=2.0)
            self.gw.stop()


if __name__ == "__main__":
    unittest.main()
