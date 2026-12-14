"""ctlNum read-back from the SBOw structure (FC=CO) when the scalar read fails."""
from src.protocols.iec61850 import adapter
from tests._iec_helpers import make_adapter

iec61850 = adapter.iec61850


def test_read_ctlnum_from_sbo_structure(monkeypatch):
    ad = make_adapter()
    fcs = []
    fake_mms = object()
    monkeypatch.setattr(iec61850, "IedConnection_readInt32Value", lambda conn, ref, fc: (None, 1))

    def read_obj(conn, ref, fc):
        fcs.append((ref, fc))
        return fake_mms

    monkeypatch.setattr(iec61850, "IedConnection_readObject", read_obj)
    monkeypatch.setattr(iec61850, "MmsValue_getElement", lambda m, idx: ("elem" if idx == 3 else None))
    monkeypatch.setattr(iec61850, "MmsValue_toInt32", lambda e: 99)
    monkeypatch.setattr(iec61850, "MmsValue_delete", lambda m: None)

    class Ctx:
        sbo_reference = "IED/OBJ.Pos.SBOw"
        ctl_num = 0

    ctx = Ctx()
    assert ad._wait_for_ctlnum(ctx, "IED/OBJ.Pos", timeout_ms=200) is True
    assert ctx.ctl_num == 99
    # SBOw is a control (FC=CO) attribute, not status (ST)
    assert fcs[0] == ("IED/OBJ.Pos.SBOw", iec61850.IEC61850_FC_CO)
