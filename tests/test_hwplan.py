"""硬體設定以 MMD(資料夾)為單位:誰用哪組、什麼時候切、切不到怎麼辦(不用 ACQUA)。

    python -m pytest tests -q

規則見 acqua/hwplan.py。COM 那一段(切換、讀回、接線真的跟著變)2026-12-22 在
SP2 實機驗過;這裡驗的是「哪幾筆前面要切」與跑的流程。
"""
import pytest

from acqua import backend_mock, hwplan
from acqua.backend_mock import MockBackend
from acqua.state import SharedState


def _s(rid, path):
    return {"row_id": rid, "path": path, "title": "t%d" % rid}


ROOT, PREP, RR = "P", "P / Prep", "P / RR"
TARGETS = [_s(1, PREP), _s(2, PREP), _s(3, RR), _s(4, RR + " / Echo"), _s(5, "P / Other")]


def test_nearest_folder_wins_and_subfolders_inherit():
    m = {RR: "USB", ROOT: "Chamber"}
    assert hwplan.wanted_for(RR + " / Echo", m) == "USB"          # 子資料夾繼承
    assert hwplan.wanted_for(PREP, m) == "Chamber"                # 繼承最上層
    assert hwplan.wanted_for("Q / X", m) is None                  # 別的樹:不動


def test_switch_only_when_the_folder_needs_a_different_setting():
    sw, ignored = hwplan.switch_points(TARGETS, {PREP: "A", RR: "B"})
    # 1 進 Prep 切 A;2 同一組不切;3 進 RR 切 B;4 繼承 B 不切;5 沒指定 → 不動(沿用 B)
    assert sw == {1: "A", 3: "B"} and ignored == []


def test_back_to_an_earlier_setting_is_another_switch():
    sw, _ = hwplan.switch_points([_s(1, PREP), _s(3, RR), _s(2, PREP)], {PREP: "A", RR: "B"})
    assert sw == {1: "A", 3: "B", 2: "A"}


def test_folder_with_its_own_setting_in_acqua_is_not_switched():
    # ACQUA 跑時 UseMMDSettings=True,資料夾自己的設定贏 —— 我們切了也沒用,只講清楚
    sw, ignored = hwplan.switch_points(TARGETS, {RR: "B"}, acqua_own={RR: "Own"})
    assert sw == {}
    assert ignored == [{"path": RR, "wanted": "B", "acqua": "Own"}]


def test_unknown_names_and_bad_input():
    assert hwplan.unknown_names({PREP: "A", RR: "Nope"}, ["A", "B"]) == ["Nope"]
    assert hwplan.clean({" P / Prep ": " A ", RR: ""}) == {PREP: "A"}
    with pytest.raises(ValueError):
        hwplan.clean(["not", "a", "dict"])


# ── 跑的流程(模擬後端走的是跟真機同一支 apply_hardware)────────
@pytest.fixture
def mock(monkeypatch):
    monkeypatch.setattr(backend_mock, "_MOCK_SECONDS_PER_SMD", (0.0, 0.0))
    b = MockBackend(SharedState(), {})
    b.state.smds = [dict(x) for x in TARGETS]
    b._hw_active = "Start"
    b._MOCK_HW = ["Start", "A", "B"]
    return b


def test_run_switches_per_folder_and_restores_at_the_end(mock):
    seen = []
    mock.before_item = lambda smd, idle=None: seen.append(mock.active_hardware_setting())
    orig_apply = mock.apply_hardware

    def spy(smd):
        orig_apply(smd)
        seen[-1] = (smd["row_id"], mock.active_hardware_setting())
    mock.apply_hardware = spy
    sw, _ = hwplan.switch_points(TARGETS, {PREP: "A", RR: "B"})
    mock.run_smds([1, 2, 3, 4, 5], hardware=sw)
    assert seen == [(1, "A"), (2, "A"), (3, "B"), (4, "B"), (5, "B")]
    assert mock.active_hardware_setting() == "Start"               # 跑完切回開跑前那一組
    assert not any(r["hw_warn"] for r in mock.state.results)


def test_switch_that_does_not_take_flags_every_result_until_the_next_good_switch(mock):
    real = mock.set_hardware_setting
    mock.set_hardware_setting = lambda name: None if name == "A" else real(name)   # A 切不過去
    sw, _ = hwplan.switch_points(TARGETS, {PREP: "A", RR: "B"})
    mock.run_smds([1, 2, 3], hardware=sw)
    warn = {r["row_id"]: r["hw_warn"] for r in mock.state.results}
    assert "not applied" in warn[1] and "not applied" in warn[2]               # 照跑,但標成不可信
    assert warn[3] == ""                                           # 切到 B 之後恢復正常
