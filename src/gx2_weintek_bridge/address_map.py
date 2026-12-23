"""Modbus 0-based protocol address <-> Mitsubishi FX3U device address mapping.

Default mapping (Weintek 1-based HMI address -> Modbus 0-based -> Mitsubishi FX3U):
  - 0x-1     .. 0x-1000  (proto 0..999)     -> M0 .. M999     (decimal)
  - 0x-1001  .. 0x-1128  (proto 1000..1127) -> X0 .. X177     (octal, for simulation triggers)
  - 0x-2001  .. 0x-2128  (proto 2000..2127) -> Y0 .. Y177     (octal, for output monitoring)
  - 1x-1     .. 1x-128   (proto 0..127)     -> Y0 .. Y177     (octal, read-only discrete input)
  - 1x-1001  .. 1x-1128  (proto 1000..1127) -> X0 .. X177     (octal, read-only discrete input)
  - 4x-1     .. 4x-8000  (proto 0..7999)    -> D0 .. D7999    (16-bit holding registers)
  - 3x-1     .. 3x-8000  (proto 0..7999)    -> D0 .. D7999    (16-bit input registers)
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AddressMapConfig:
    """Configurable Modbus 0-based address ranges for FX series devices."""

    m_base: int = 0
    m_count: int = 1000
    x_base: int = 1000
    x_count: int = 128
    y_base: int = 2000
    y_count: int = 128
    d_base: int = 0
    d_count: int = 8000


DEFAULT_ADDRESS_MAP = AddressMapConfig()


def format_device_name(family: str, index: int) -> str:
    """Format (family, decimal_index) to Mitsubishi device string (X/Y use octal)."""
    fam = family.strip().upper()
    if fam in ("X", "Y"):
        return f"{fam}{index:o}"
    return f"{fam}{index}"


def map_coil_segment(
    proto_addr: int, cfg: AddressMapConfig = DEFAULT_ADDRESS_MAP
) -> tuple[str, int] | None:
    """Map Modbus 0-based coil (0x) address to (family, decimal_index)."""
    if cfg.m_base <= proto_addr < cfg.m_base + cfg.m_count:
        return ("M", proto_addr - cfg.m_base)
    if cfg.x_base <= proto_addr < cfg.x_base + cfg.x_count:
        return ("X", proto_addr - cfg.x_base)
    if cfg.y_base <= proto_addr < cfg.y_base + cfg.y_count:
        return ("Y", proto_addr - cfg.y_base)
    return None


def map_discrete_segment(
    proto_addr: int, cfg: AddressMapConfig = DEFAULT_ADDRESS_MAP
) -> tuple[str, int] | None:
    """Map Modbus 0-based discrete input (1x) address to (family, decimal_index)."""
    if 0 <= proto_addr < cfg.y_count:
        return ("Y", proto_addr)
    if cfg.x_base <= proto_addr < cfg.x_base + cfg.x_count:
        return ("X", proto_addr - cfg.x_base)
    return None


def map_coil_addr(
    proto_addr: int, cfg: AddressMapConfig = DEFAULT_ADDRESS_MAP
) -> str | None:
    """Map Modbus 0-based coil (0x) address to Mitsubishi device name."""
    seg = map_coil_segment(proto_addr, cfg)
    return format_device_name(*seg) if seg is not None else None


def map_discrete_addr(
    proto_addr: int, cfg: AddressMapConfig = DEFAULT_ADDRESS_MAP
) -> str | None:
    """Map Modbus 0-based discrete input (1x) address to Mitsubishi device name."""
    seg = map_discrete_segment(proto_addr, cfg)
    return format_device_name(*seg) if seg is not None else None


def map_reg_addr(
    proto_addr: int, cfg: AddressMapConfig = DEFAULT_ADDRESS_MAP
) -> str | None:
    """Map Modbus 0-based holding/input register (4x/3x) address to Mitsubishi D register."""
    if cfg.d_base <= proto_addr < cfg.d_base + cfg.d_count:
        return f"D{proto_addr - cfg.d_base}"
    return None
