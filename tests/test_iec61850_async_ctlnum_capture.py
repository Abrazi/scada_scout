"""SELECT must not issue extra async selects or call server-only APIs.

History: these tests used to expect ctlNum to be "captured" after SELECT via
ControlObjectClient_select(WithValue)Async + ControlAction_getCtlNum(). In
libiec61850, ControlAction_getCtlNum() is a *server* API and the client
callback's second argument is the user parameter pointer (NULL), so that path
dereferenced NULL and also sent an unrequested SELECT to the IED. ctlNum is
client-assigned (IEC 61850-7-2) and managed by ControlObjectClient.
"""
import pytest

from src.protocols.iec61850 import adapter
from tests._iec_helpers import DummySignal, make_adapter, stub_control_client

iec61850 = adapter.iec61850


@pytest.fixture
def forbidden_async(monkeypatch):
    calls = []

    def _forbid(name):
        def f(*a, **k):
            calls.append(name)
            raise AssertionError(f"{name} must not be called during SELECT")
        return f

    for name in ("ControlObjectClient_selectAsync", "ControlObjectClient_selectWithValueAsync",
                 "ControlAction_getCtlNum"):
        monkeypatch.setattr(iec61850, name, _forbid(name), raising=False)
    return calls


@pytest.mark.parametrize("initial", [None, 1728])
def test_select_never_issues_async_select_for_ctlnum(monkeypatch, forbidden_async, initial):
    ad = make_adapter()
    stub_control_client(monkeypatch, iec61850)
    # ctlNum read-back unsupported by this "IED"
    monkeypatch.setattr(iec61850, "IedConnection_readInt32Value", lambda conn, ref, fc: (None, 1))
    monkeypatch.setattr(iec61850, "IedConnection_readObject", lambda conn, ref, fc: None)

    sig = DummySignal("IED/OBJ.Pos.stVal")
    key = ad._get_control_object_reference(sig.address)
    ctx = ad.init_control_context(sig.address) if hasattr(ad, "init_control_context") else None
    if ctx is not None:
        ctx.ctl_num = initial

    assert ad.select(sig, value=None, params=None) is True
    assert forbidden_async == []
    assert key in ad.controls


def test_wait_for_ctlnum_without_readback_returns_false(monkeypatch, forbidden_async):
    ad = make_adapter()
    monkeypatch.setattr(iec61850, "IedConnection_readInt32Value", lambda conn, ref, fc: (None, 1))
    monkeypatch.setattr(iec61850, "IedConnection_readObject", lambda conn, ref, fc: None)

    class Ctx:
        sbo_reference = "IED/OBJ.Pos.SBOw"
        ctl_num = 5

    ctx = Ctx()
    assert ad._wait_for_ctlnum(ctx, "IED/OBJ.Pos", timeout_ms=100) is False
    assert ctx.ctl_num == 5
    assert forbidden_async == []
