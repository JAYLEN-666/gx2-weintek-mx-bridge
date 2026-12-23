"""GX Works2 (MX Component V5) <-> Weintek HMI (Modbus TCP/IP) real-time bridge."""
from __future__ import annotations

from .address_map import (
    AddressMapConfig,
    map_coil_addr,
    map_coil_segment,
    map_discrete_addr,
    map_discrete_segment,
    map_reg_addr,
)
from .modbus_gateway import ModbusMXGateway, VirtualDevicePlugin
from .mx_bridge import (
    CPU_FX3UCCPU,
    CPU_FX5UCPU,
    MXBridgeError,
    MXConfig,
    MXPLCBridge,
    PROTOCOL_SERIAL,
    PROTOCOL_SHAREDMEMORY,
    PROTOCOL_TCPIP,
    PROTOCOL_USB,
    UNIT_FXCPU,
    UNIT_FXETHER_DIRECT,
    UNIT_SIMULATOR,
    UNIT_SIMULATOR2,
    UNIT_SIMULATOR3,
    discover_mx_control_dir,
    format_mx_error,
)

__all__ = [
    "AddressMapConfig",
    "CPU_FX3UCCPU",
    "CPU_FX5UCPU",
    "MXBridgeError",
    "MXConfig",
    "MXPLCBridge",
    "ModbusMXGateway",
    "PROTOCOL_SERIAL",
    "PROTOCOL_SHAREDMEMORY",
    "PROTOCOL_TCPIP",
    "PROTOCOL_USB",
    "UNIT_FXCPU",
    "UNIT_FXETHER_DIRECT",
    "UNIT_SIMULATOR",
    "UNIT_SIMULATOR2",
    "UNIT_SIMULATOR3",
    "VirtualDevicePlugin",
    "discover_mx_control_dir",
    "format_mx_error",
    "map_coil_addr",
    "map_coil_segment",
    "map_discrete_addr",
    "map_discrete_segment",
    "map_reg_addr",
]

__version__ = "1.0.0"
