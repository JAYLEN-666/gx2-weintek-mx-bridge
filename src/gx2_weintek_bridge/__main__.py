"""Package entry point for `python -m gx2_weintek_bridge`."""
from __future__ import annotations

from .modbus_gateway import main

if __name__ == "__main__":
    raise SystemExit(main())
