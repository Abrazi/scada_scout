"""pymodbus API compatibility.

pymodbus renamed the unit-identifier keyword of every client request method
from ``slave=`` (3.x up to and including 3.9.x, verified against the
3.9.2 wheel) to ``device_id=`` (verified against 3.16.3). ``requirements.txt``
allows ``pymodbus>=3.5.0``, so calling with a hard-coded ``device_id=`` raises
``TypeError`` on older installs and every read silently fails.

Use :func:`unit_kw` to build the right keyword for the installed version.
"""
from __future__ import annotations

import functools
import inspect
from typing import Any, Callable, Dict


@functools.lru_cache(maxsize=None)
def _unit_kw_name(func: Callable) -> str:
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return "device_id"
    if "device_id" in params:
        return "device_id"
    if "slave" in params:
        return "slave"
    if "unit" in params:  # pymodbus 2.x
        return "unit"
    return "device_id"


def unit_kw(method: Callable, unit_id: int) -> Dict[str, Any]:
    """Return ``{<keyword>: unit_id}`` for a bound pymodbus client method."""
    func = getattr(method, "__func__", method)
    return {_unit_kw_name(func): int(unit_id)}
