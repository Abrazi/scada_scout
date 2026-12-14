from src.protocols.iec61850 import adapter
from tests._iec_helpers import make_adapter

iec61850 = adapter.iec61850


class DummyCtx:
    def __init__(self, sbo_reference=None):
        self.sbo_reference = sbo_reference
        self.ctl_num = 0


def test_wait_for_ctlnum_polls_until_available(monkeypatch):
    ad = make_adapter()
    calls = {"n": 0}

    def fake_read(conn, ref, fc):
        calls["n"] += 1
        if calls["n"] < 3:
            return (None, 1)
        return (7, iec61850.IED_ERROR_OK)

    monkeypatch.setattr(iec61850, "IedConnection_readInt32Value", fake_read)
    monkeypatch.setattr(iec61850, "IedConnection_readObject", lambda *a, **k: None)

    ctx = DummyCtx(sbo_reference="IED/OBJ.Pos.SBOw")
    assert ad._wait_for_ctlnum(ctx, "IED/OBJ.Pos", timeout_ms=500) is True
    assert ctx.ctl_num == 7


def test_wait_for_ctlnum_times_out_without_side_effects(monkeypatch):
    ad = make_adapter()
    monkeypatch.setattr(iec61850, "IedConnection_readInt32Value", lambda *a, **k: (None, 1))
    monkeypatch.setattr(iec61850, "IedConnection_readObject", lambda *a, **k: None)
    sent = []
    monkeypatch.setattr(iec61850, "ControlObjectClient_create", lambda *a: sent.append("create"), raising=False)

    ctx = DummyCtx(sbo_reference="IED/OBJ.Pos.SBOw")
    assert ad._wait_for_ctlnum(ctx, "IED/OBJ.Pos", timeout_ms=150) is False
    assert ctx.ctl_num == 0
    assert sent == [], "no control client may be created while only reading ctlNum"
