"""Regression tests for the protocol hardening in the native-core PR.

These tests use fakes only: no libiec61850, no network, no Qt.
"""
import threading
import time
import types

import pytest

from src.models.device_models import DeviceConfig, DeviceType, ModbusDataType, Signal
from src.protocols.modbus.compat import unit_kw


# ---------------------------------------------------------------- pymodbus compat

class _Result:
    def __init__(self, registers):
        self.registers = registers
        self.bits = []

    def isError(self):
        return False


class _ClientSlaveKw:
    """pymodbus <= 3.9 style signature."""

    def __init__(self):
        self.calls = []

    def read_holding_registers(self, address, *, count=1, slave=1, no_response_expected=False):
        self.calls.append(("hr", address, count, slave))
        return _Result([0x42F6, 0xE979][:count])


class _ClientDeviceIdKw:
    """pymodbus >= 3.10 style signature."""

    def __init__(self):
        self.calls = []

    def read_holding_registers(self, address, *, count=1, device_id=1, no_response_expected=False):
        self.calls.append(("hr", address, count, device_id))
        return _Result([0x42F6, 0xE979][:count])


@pytest.mark.parametrize("cls,kw", [(_ClientSlaveKw, "slave"), (_ClientDeviceIdKw, "device_id")])
def test_unit_kw_matches_installed_signature(cls, kw):
    c = cls()
    assert unit_kw(c.read_holding_registers, 17) == {kw: 17}


@pytest.mark.parametrize("cls", [_ClientSlaveKw, _ClientDeviceIdKw])
def test_modbus_adapter_reads_with_either_pymodbus_api(cls):
    from src.protocols.modbus.adapter import ModbusTCPAdapter

    cfg = DeviceConfig(name="m", ip_address="127.0.0.1", port=502, device_type=DeviceType.MODBUS_TCP, modbus_unit_id=5)
    a = ModbusTCPAdapter(cfg)
    a.client = cls()
    a.connected = True
    sig = Signal(name="p", address="5:3:0", modbus_data_type=ModbusDataType.FLOAT32)
    a.read_signal(sig)
    assert sig.error == ""
    assert sig.value == pytest.approx(123.456, abs=1e-3)
    assert a.client.calls == [("hr", 0, 2, 5)]


# ---------------------------------------------------------------- IEC 61850 writes

def _iec_adapter(monkeypatch):
    from src.protocols.iec61850 import adapter as mod

    cfg = DeviceConfig(name="ied", ip_address="127.0.0.1", port=102)
    a = mod.IEC61850Adapter(cfg)
    a.connected = True
    a.connection = object()
    writes = []
    fake = types.SimpleNamespace(
        IEC61850_FC_SP=2, IEC61850_FC_CF=4, IEC61850_FC_SE=7, IED_ERROR_OK=0,
        IedConnection_writeObject=lambda conn, ref, fc, val: writes.append((ref, fc)) or 0,
        MmsValue_delete=lambda v: None,
    )
    monkeypatch.setattr(mod, "iec61850", fake)
    monkeypatch.setattr(a, "_create_mms_value", lambda value, signal: object())
    return a, writes


def test_iec61850_write_uses_signal_fc(monkeypatch):
    a, writes = _iec_adapter(monkeypatch)
    assert a.write_signal(Signal(name="setMag", address="LD0/PTOC1.StrVal.setMag.f", fc="SP"), 1.5)
    assert writes == [("LD0/PTOC1.StrVal.setMag.f", 2)]


def test_iec61850_write_refuses_unknown_or_readonly_fc(monkeypatch):
    a, writes = _iec_adapter(monkeypatch)
    assert not a.write_signal(Signal(name="x", address="LD0/MMXU1.TotW.mag.f", fc=""), 1.0)
    assert not a.write_signal(Signal(name="x", address="LD0/MMXU1.TotW.mag.f", fc="MX"), 1.0)
    assert not a.write_signal(Signal(name="x", address="LD0/XCBR1.Pos.stVal", fc="ST"), 1)
    assert writes == []


def test_iec61850_control_write_goes_through_control_service(monkeypatch):
    a, writes = _iec_adapter(monkeypatch)
    calls = []
    monkeypatch.setattr(a, "send_command", lambda s, v, params=None: calls.append((s.address, v)) or True)
    monkeypatch.setattr(a, "operate", lambda *x, **k: pytest.fail("operate must not be called directly"))
    assert a.write_signal(Signal(name="ctl", address="LD0/CSWI1.Pos.Oper.ctlVal", fc="CO"), True)
    assert calls == [("LD0/CSWI1.Pos.Oper.ctlVal", True)]
    assert writes == []


def test_iec61850_ping_failure_does_not_abort(monkeypatch):
    """ICMP-filtered IEDs must still get an MMS association attempt."""
    from src.protocols.iec61850 import adapter as mod

    a = mod.IEC61850Adapter(DeviceConfig(name="ied", ip_address="192.0.2.1", port=102))
    monkeypatch.setattr(a, "_ping_device", lambda: False)
    monkeypatch.setattr(a, "_check_port", lambda: False)
    reached = []

    class _Stop(Exception):
        pass

    def _lib_check():
        reached.append(True)
        raise _Stop()

    monkeypatch.setattr(mod.iec61850, "is_library_loaded", _lib_check)
    with pytest.raises(_Stop):
        a.connect()
    assert reached, "connect() returned before attempting the MMS association"


# ---------------------------------------------------------------- IEC 104 placeholder

def test_iec104_factory_imports_and_labels_simulation():
    from src.protocols.iec104.client import IEC104Client

    c = IEC104Client(DeviceConfig(name="rtu", ip_address="127.0.0.1", port=2404, device_type=DeviceType.IEC104_RTU))
    root = c.discover()
    assert "SIMULATED" in root.name
    assert all("SIMULATED" in s.description for s in c._signals)


def test_device_manager_iec104_import_path_exists():
    """The factory imported a non-existent module (iec104.mock_client)."""
    import importlib.util
    import pathlib
    import re

    src = (pathlib.Path(__file__).parents[1] / "src/core/device_manager_core.py").read_text(encoding="utf-8")
    for mod in re.findall(r"from (src\.protocols\.iec104\.\w+) import", src):
        assert importlib.util.find_spec(mod) is not None, mod


# ---------------------------------------------------------------- PLC cycle timing

def test_plc_sleep_until_is_responsive_and_accurate():
    from src.core.plc_runtime_engine import PLCRuntimeEngine

    stop = threading.Event()
    t0 = time.perf_counter()
    PLCRuntimeEngine._sleep_until(t0 + 0.03, stop)
    assert time.perf_counter() - t0 >= 0.03
    stop.set()
    t1 = time.perf_counter()
    PLCRuntimeEngine._sleep_until(t1 + 5.0, stop)
    assert time.perf_counter() - t1 < 0.2
