"""Shared fakes for IEC 61850 adapter unit tests (no native calls)."""
from src.protocols.iec61850 import adapter


class DummyConn:
    pass


class DummySignal:
    def __init__(self, address, name="stVal", signal_type=None):
        self.address = address
        self.name = name
        self.signal_type = signal_type


class _NullLock:
    def __enter__(self):
        return None

    def __exit__(self, *a):
        return False


def make_adapter():
    ad = adapter.IEC61850Adapter.__new__(adapter.IEC61850Adapter)
    ad.connection = DummyConn()
    ad.connected = True
    ad._lock = _NullLock()
    ad.event_logger = None
    ad.controls = {}
    return ad


def stub_control_client(monkeypatch, iec, ctl_model=2):
    """Replace every ControlObjectClient_* call select() may make with no-ops."""
    client = object()
    monkeypatch.setattr(iec, "ControlObjectClient_create", lambda obj_ref, conn: client, raising=False)
    monkeypatch.setattr(iec, "ControlObjectClient_getControlModel", lambda c: ctl_model, raising=False)
    monkeypatch.setattr(iec, "ControlObjectClient_select", lambda c: True, raising=False)
    monkeypatch.setattr(iec, "ControlObjectClient_selectWithValue", lambda c, v: True, raising=False)
    monkeypatch.setattr(iec, "ControlObjectClient_destroy", lambda c: None, raising=False)
    for name in ("ControlObjectClient_setOriginator", "ControlObjectClient_setTestMode",
                 "ControlObjectClient_setSynchroCheck", "ControlObjectClient_setInterlockCheck"):
        monkeypatch.setattr(iec, name, lambda *a, **k: None, raising=False)
    return client
