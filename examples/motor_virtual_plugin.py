"""Example plugin: Forward/Reverse motor virtual telemetry engine (zero HMI macros required).

Maps computed animation frames and simulated RPM/current to Modbus `4x-9001..4x-9010`
(protocol addresses 9000..9009) without occupying PLC D0..D7999 registers:
  - 4x-9001 (9000): anim_idx   (0=idle, 1..4=CW forward, 5..8=CCW reverse, 9=overload)
  - 4x-9002 (9001): run_state  (0=idle, 1=forward, 2=reverse, 3=overload)
  - 4x-9003 (9002): cur_rpm    (0..1800 absolute RPM)
  - 4x-9004 (9003): signed_rpm (signed int16 RPM, +forward / -reverse)
  - 4x-9005 (9004): cur_amp    (simulated current x10, e.g. 74 -> 7.4 A)
  - 4x-9006 (9005): eff_freq   (effective frequency 5..60 Hz; defaults to 50 Hz if D0=0)
  - 4x-9007 (9006): fwd_cnt    (forward start count)
  - 4x-9008 (9007): rev_cnt    (reverse start count)
  - 4x-9009 (9008): run_sec    (accumulated runtime in seconds)
  - 4x-9010 (9009): clr_cmd    (write non-zero to reset counters)

Run directly:
    python examples/motor_virtual_plugin.py --port 5020
"""
from __future__ import annotations

import argparse
import time
from typing import Any

from gx2_weintek_bridge import ModbusMXGateway, MXConfig, VirtualDevicePlugin


class MotorVirtualPlugin(VirtualDevicePlugin):
    """Computes smooth motor animation and telemetry from PLC Y0 (FWD), Y1 (REV), X5 (OVL), D0 (Hz)."""

    BASE_PROTO = 9000
    REG_COUNT = 10

    def __init__(self) -> None:
        self.y_fwd = 0
        self.y_rev = 0
        self.x_ovl = 0
        self.d0_freq = 0
        self.anim_idx = 0
        self.run_state = 0
        self.prev_state = 0
        self.cur_rpm = 0.0
        self.cur_amp = 0.0
        self.fwd_cnt = 0
        self.rev_cnt = 0
        self.run_sec_acc = 0.0
        self._last_tick = time.perf_counter()
        self._anim_acc = 0.0
        self._last_io_sync = 0.0

    def handles_registers(self, start_proto: int, count: int) -> bool:
        return self.BASE_PROTO <= start_proto and (start_proto + count) <= self.BASE_PROTO + self.REG_COUNT

    def observe_bits(self, family: str, first_idx: int, bits: list[int]) -> None:
        now = time.perf_counter()
        if family == "Y":
            if first_idx <= 0 < first_idx + len(bits):
                self.y_fwd = int(bits[0 - first_idx])
                self._last_io_sync = now
            if first_idx <= 1 < first_idx + len(bits):
                self.y_rev = int(bits[1 - first_idx])
                self._last_io_sync = now
        elif family == "X":
            if first_idx <= 5 < first_idx + len(bits):
                self.x_ovl = int(bits[5 - first_idx])
                self._last_io_sync = now

    def observe_regs(self, first_d: int, values: list[int]) -> None:
        if first_d <= 0 < first_d + len(values):
            self.d0_freq = int(values[0 - first_d])

    def _sync_if_stale(self, bridge: Any, max_age: float = 0.25) -> None:
        now = time.perf_counter()
        if now - self._last_io_sync >= max_age:
            y_bits = bridge.read_bits_block("Y", 0, 2)
            x_bits = bridge.read_bits_block("X", 5, 1)
            d_vals = bridge.read_words("D0", 1, signed=False)
            self.y_fwd, self.y_rev = y_bits[0], y_bits[1]
            self.x_ovl = x_bits[0]
            self.d0_freq = d_vals[0]
            self._last_io_sync = now

    def tick(self) -> None:
        now = time.perf_counter()
        dt = max(0.0, min(now - self._last_tick, 1.0))
        self._last_tick = now

        eff_freq = self.d0_freq if 5 <= self.d0_freq <= 60 else 50
        if self.x_ovl:
            self.run_state = 3
            self.anim_idx = 9
            target_rpm, target_amp = 0.0, 128.0
        elif self.y_fwd:
            self.run_state = 1
            target_rpm, target_amp = float(eff_freq * 29), float(24 + eff_freq)
        elif self.y_rev:
            self.run_state = 2
            target_rpm, target_amp = float(eff_freq * 29), float(24 + eff_freq)
        else:
            self.run_state = 0
            self.anim_idx = 0
            target_rpm, target_amp = 0.0, 0.0

        if self.run_state == 1 and self.prev_state != 1:
            self.fwd_cnt = (self.fwd_cnt + 1) & 0xFFFF
        elif self.run_state == 2 and self.prev_state != 2:
            self.rev_cnt = (self.rev_cnt + 1) & 0xFFFF
        self.prev_state = self.run_state

        if self.run_state in (1, 2):
            self.run_sec_acc += dt
            step_interval = max(0.07, 0.16 * (50.0 / max(eff_freq, 10)))
            self._anim_acc += dt
            if self._anim_acc >= step_interval:
                self._anim_acc %= step_interval
                if self.run_state == 1:
                    self.anim_idx = 1 if not (1 <= self.anim_idx <= 4) else (self.anim_idx % 4) + 1
                else:
                    self.anim_idx = 5 if not (5 <= self.anim_idx <= 8) else 5 + ((self.anim_idx - 5 + 1) % 4)
            elif self.run_state == 1 and not (1 <= self.anim_idx <= 4):
                self.anim_idx = 1
            elif self.run_state == 2 and not (5 <= self.anim_idx <= 8):
                self.anim_idx = 5
        else:
            self._anim_acc = 0.0

        rpm_rate = 1100.0 if target_rpm > self.cur_rpm else 1400.0
        if self.cur_rpm < target_rpm:
            self.cur_rpm = min(target_rpm, self.cur_rpm + rpm_rate * dt)
        elif self.cur_rpm > target_rpm:
            self.cur_rpm = max(target_rpm, self.cur_rpm - rpm_rate * dt)

        amp_rate = 120.0
        if self.cur_amp < target_amp:
            self.cur_amp = min(target_amp, self.cur_amp + amp_rate * dt)
        elif self.cur_amp > target_amp:
            self.cur_amp = max(target_amp, self.cur_amp - amp_rate * dt)

    def read_registers(self, start_proto: int, count: int, bridge: Any) -> list[int]:
        self._sync_if_stale(bridge)
        self.tick()
        eff_freq = self.d0_freq if 5 <= self.d0_freq <= 60 else 50
        rpm_abs = int(round(self.cur_rpm))
        signed_rpm = (-rpm_abs if self.run_state == 2 else rpm_abs) & 0xFFFF
        snapshot = [
            self.anim_idx & 0xFFFF,
            self.run_state & 0xFFFF,
            rpm_abs & 0xFFFF,
            signed_rpm,
            int(round(self.cur_amp)) & 0xFFFF,
            eff_freq & 0xFFFF,
            self.fwd_cnt & 0xFFFF,
            self.rev_cnt & 0xFFFF,
            int(self.run_sec_acc) & 0xFFFF,
            0,
        ]
        return [
            snapshot[(start_proto + i) - self.BASE_PROTO]
            for i in range(count)
        ]

    def write_register(self, proto_addr: int, reg_val: int, bridge: Any) -> str | None:
        if proto_addr - self.BASE_PROTO == 9 and reg_val != 0:
            self.fwd_cnt = 0
            self.rev_cnt = 0
            self.run_sec_acc = 0.0
            return "MotorVirtualPlugin counters cleared"
        return None


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Start gateway with MotorVirtualPlugin enabled")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=5020)
    args = p.parse_args()
    gw = ModbusMXGateway(
        host=args.host,
        port=args.port,
        mx_config=MXConfig(),
        plugins=[MotorVirtualPlugin()],
    )
    gw.serve_forever()
