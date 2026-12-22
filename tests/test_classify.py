"""列測項時的分類:會不會等人、是不是腳本、是不是只顯示說明文件(不用 ACQUA)。

    python -m pytest tests -q
"""
from acqua.backend_mock import MockBackend
from acqua.state import SharedState

CFG = {"manual_items": {"titles": ["Listed wizard"], "script_smd_types": [43],
                        "document_smd_types": [34]}}


def _backend(reasons=None):
    b = MockBackend(SharedState(), CFG)
    b.script_reasons = reasons or {}
    return b


def test_info_item_is_marked_as_a_document():
    # 2026-12-22 實機:SP2「Information and preparation」的 Info 測項回 Done、資料庫沒有結果
    b = _backend()
    info = {"row_id": 1, "title": "Info: MS Teams Information", "smd_type": 34}
    meas = {"row_id": 2, "title": "Send path - delay", "smd_type": 12}
    classify = b._classifier()
    assert classify(info) == "" and info["document"] is True
    assert classify(meas) == "" and meas["document"] is False
    b.state.smds = [info, meas]
    assert b.is_document(1) and not b.is_document(2) and not b.is_document(99)


def test_source_decides_before_the_title_list():
    classify = _backend({5: ("waits", "imports tkinter (opens a window)"),
                         6: ("may", "calls pick_device()")})._classifier()
    wav = {"row_id": 5, "title": "Automatic export", "smd_type": 43}
    load = {"row_id": 6, "title": "Load equipment delay values", "smd_type": 43}
    assert classify(wav) == "manual" and "tkinter" in wav["kind_reason"]
    assert classify(load) == "script" and "special cases" in load["kind_reason"]


def test_title_list_is_only_the_fallback():
    classify = _backend()._classifier()
    assert classify({"row_id": 7, "title": "Listed wizard", "smd_type": 43}) == "manual"
    assert classify({"row_id": 8, "title": "Other script", "smd_type": 43}) == "script"
