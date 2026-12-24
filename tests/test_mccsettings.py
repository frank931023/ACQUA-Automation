"""acqua/mccsettings.py(⚙ 設定頁)與 acqua/mccreport.py(MCC 回報記進 md)。

都只碰 tmp_path,不碰真的 mcc_settings.json / logs/。

    python -m pytest tests -q
"""
import io
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from acqua.mccreport import MccReports, parse                     # noqa: E402
from acqua.mccsettings import MccSettings, name_problem, parse_host  # noqa: E402


# ── 擺位名稱規則 ────────────────────────────────────

@pytest.mark.parametrize("name", ["RR_2m3", "AR-1m5", "mock-A", "S1", "a" * 32, "3m_far"])
def test_names_that_are_allowed(name):
    assert name_problem(name) == ""


@pytest.mark.parametrize("name,why", [
    ("", "Enter a name"), ("   ", "Enter a name"),
    ("RR 2m3", "No spaces"), (" RR_2m3", "No spaces"), ("RR_2m3 ", "No spaces"),
    ("RR/2m3", "Not allowed"), ("RR.2m3", "Not allowed"), ("RR_2m3!", "Not allowed"),
    ("_RR", "Not allowed"), ("-RR", "Not allowed"), ("a" * 33, "Not allowed"),
    ("ＲＲ_2m3", "Not allowed"), ("迴響室", "Not allowed"), ('RR"2', "Not allowed"),
])
def test_names_that_are_refused(name, why):
    assert why in name_problem(name)


def test_add_find_is_case_insensitive_and_no_duplicates(tmp_path):
    m = MccSettings(str(tmp_path))
    m.add_setup("RR_2m3", "reverberant 2.3 m")
    with pytest.raises(ValueError, match="already"):
        m.add_setup("rr_2M3")
    with pytest.raises(ValueError, match="No spaces"):
        m.add_setup("RR 3m5")
    assert m.find("rr_2m3")["name"] == "RR_2m3"
    assert m.find("RR_3m5") is None
    m.set_note("rr_2m3", "new note")
    assert m.setups() == [{"name": "RR_2m3", "note": "new note"}]
    assert m.remove_setup("RR_2M3") and m.setups() == []
    assert not m.remove_setup("RR_2m3")


def test_a_hand_edited_bad_name_is_dropped_on_load(tmp_path):
    with io.open(os.path.join(str(tmp_path), "mcc_settings.json"), "w", encoding="utf-8") as f:
        f.write('{"setups": [{"name": "ok_1"}, {"name": "bad name"}, "junk"]}')
    assert [s["name"] for s in MccSettings(str(tmp_path)).setups()] == ["ok_1"]


# ── MCC 位址 ────────────────────────────────────────

@pytest.mark.parametrize("text,port,want", [
    ("192.168.1.50", None, ("192.168.1.50", 5001)),
    ("192.168.1.50", "5099", ("192.168.1.50", 5099)),
    ("192.168.1.50:5002", None, ("192.168.1.50", 5002)),
    ("http://192.168.1.50:5003/", None, ("192.168.1.50", 5003)),
    ("mcc-pc.local", 80, ("mcc-pc.local", 80)),
    ("", None, ("", 5001)),
])
def test_parse_host(text, port, want):
    assert parse_host(text, port) == want


@pytest.mark.parametrize("text,port", [
    ("https://192.168.1.50", None), ("192.168.1.50/api", None), ("192.168.1.50", "abc"),
    ("192.168.1.50", 70000), ("bad host!", None), ("192.168.1.50:99999", None),
])
def test_parse_host_refuses(text, port):
    with pytest.raises(ValueError):
        parse_host(text, port)


def test_set_mcc_token_none_keeps_empty_clears(tmp_path):
    m = MccSettings(str(tmp_path))
    assert m.base_url() == ""                         # 沒填 = 模擬
    m.set_mcc("10.0.0.9", 5001, "abc")
    assert m.base_url() == "http://10.0.0.9:5001" and m.token() == "abc"
    m.set_mcc("10.0.0.8", 5002)                       # token 沒給 = 不動
    assert m.base_url() == "http://10.0.0.8:5002" and m.token() == "abc"
    m.set_mcc("10.0.0.8", 5002, "")                   # "" = 清掉
    assert m.token() == ""
    with pytest.raises(ValueError):
        m.set_mcc("10.0.0.8", 5002, "has space")


# ── MCC 回報 → md ──────────────────────────────────

def test_report_is_validated():
    with pytest.raises(ValueError, match="object"):
        parse(["done"])
    with pytest.raises(ValueError, match="state"):
        parse({"setup_id": "RR_2m3", "state": "finished"})
    with pytest.raises(ValueError, match="setup_id"):
        parse({"state": "done"})
    r = parse({"setup_id": "RR_2m3", "state": "DONE", "job_id": "j-1", "eta": 3})
    assert r["state"] == "done" and r["error"] == "" and '"eta": 3' in r["extra"]


def test_report_goes_into_the_md_table(tmp_path):
    rep = MccReports(str(tmp_path))
    rep.record({"setup_id": "RR_2m3", "state": "done", "job_id": "j-1", "request_id": "r1"},
               source="10.0.0.9")
    rep.record({"setup_id": "RR_3m5", "state": "error", "error": "pi-05 | offline\nretry"})
    with pytest.raises(ValueError):
        rep.record({"state": "nope"})                 # 不合格:什麼都不寫
    text = io.open(rep.path, encoding="utf-8").read()
    lines = [x for x in text.splitlines() if x.startswith("| 20")]
    assert text.startswith("# MCC reports") and len(lines) == 2
    assert "| 10.0.0.9 | r1 | j-1 | RR_2m3 | done |" in lines[0]
    assert "pi-05 \\| offline retry" in lines[1]       # | 與換行不會弄壞表格
    assert [r["setup_id"] for r in rep.recent()] == ["RR_3m5", "RR_2m3"]
