"""acqua/setupcoord.py 與 acqua/testplans.py 的切換點。

    切換點怎麼存、怎麼對回這一輪的 row_id(對不上就往下移)
    只能放在資料夾邊界
    執行時:到切換點才換;失敗就停住等 Retry / Skip / Stop
    Skip 之後那一段每一筆都記「擺位未套用」

    python -m pytest tests -q
"""
import os
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from acqua.crane import MockCrane                                      # noqa: E402
from acqua.setupcoord import SetupCoordinator, switches_for_run       # noqa: E402
from acqua.state import SharedState                                    # noqa: E402
from acqua import testplans                                            # noqa: E402
from acqua.testplans import carry_switches, switches_of                 # noqa: E402

A = {"id": "s-a", "name": "A"}
B = {"id": "s-b", "name": "B"}


def items(*paths):
    return [{"row_id": 100 + i, "title": "t%d" % i, "path": p} for i, p in enumerate(paths)]


# ── 存檔 ───────────────────────────────────────────

def test_plan_switches_round_trip(tmp_path):
    store = testplans.TestPlans(str(tmp_path))
    d = store.save(title="p", items=items("f1", "f1", "f2"))
    d = store.set_switches(d["id"], [{"index": 0, "setup_id": "s-a", "setup_name": "A"},
                                     {"index": 2, "setup_id": "s-b", "setup_name": "B"}])
    assert [it.get("setup") for it in d["items"]] == [A, None, B]
    listed = next(p for p in store.list() if p["id"] == d["id"])
    assert listed["switches"] == [{"index": 0, **A}, {"index": 2, **B}]
    d = store.set_switches(d["id"], [])                       # 全拿掉
    assert switches_of(d["items"]) == []


def test_switch_index_must_be_in_the_plan(tmp_path):
    store = testplans.TestPlans(str(tmp_path))
    d = store.save(title="p", items=items("f1"))
    with pytest.raises(ValueError):
        store.set_switches(d["id"], [{"index": 5, "setup_id": "s-a"}])
    with pytest.raises(ValueError):
        store.set_switches(d["id"], [{"index": 0, "setup_id": ""}])


def test_resaving_a_plan_keeps_its_switches():
    old = items("f1", "f2")
    old[1]["setup"] = B
    new = [{k: v for k, v in it.items() if k != "setup"} for it in old]   # 主頁送來的沒有 setup
    assert [it.get("setup") for it in carry_switches(old, new)] == [None, B]


def test_old_plan_level_setup_is_dropped(tmp_path):
    store = testplans.TestPlans(str(tmp_path))
    d = store.save(title="p", items=items("f1"), setup={"setup_id": "local-1"})
    assert "setup" not in store.load(d["id"])


# ── 對回這一輪的 row_id ─────────────────────────────

def test_switches_follow_the_resolved_row_ids():
    its = items("f1", "f2", "f3")
    its[0]["setup"], its[2]["setup"] = A, B
    resolved = [{"row_id": 900 + i, "src": i} for i in range(3)]
    out, notes = switches_for_run(its, resolved)
    assert out == {900: A, 902: B} and notes == []


def test_a_switch_on_a_missing_item_moves_to_the_next_one():
    its = items("f1", "f2", "f3")
    its[1]["setup"] = B
    resolved = [{"row_id": 900, "src": 0}, {"row_id": 902, "src": 2}]   # 第 2 筆對不上
    out, notes = switches_for_run(its, resolved)
    assert out == {902: B}
    assert len(notes) == 1 and "moved to item 3" in notes[0]


def test_a_switch_with_nothing_after_it_is_reported():
    its = items("f1", "f2")
    its[1]["setup"] = B
    out, notes = switches_for_run(its, [{"row_id": 900, "src": 0}])
    assert out == {} and "it will not run" in notes[0]


# ── 執行時 ─────────────────────────────────────────

class FlakyCrane(MockCrane):
    """前 fails 次都被 MCC 拒絕,之後成功。"""

    def __init__(self, fails):
        super().__init__(seconds=0.01)
        self.fails = fails
        self.sent = []

    def _start(self, job):
        self.sent.append(job["setup_id"])
        if self.fails > 0:
            self.fails -= 1
            raise RuntimeError("Controller refused the setup (HTTP 409: not homed)")
        super()._start(job)


def coord(bridge):
    st = SharedState()
    c = SetupCoordinator(st, bridge=bridge, poll_seconds=0.01)
    return st, c


def run_items(c, row_ids):
    for rid in row_ids:
        if c.state.cancel_requested:
            break
        c.before_item({"row_id": rid, "title": "t%d" % rid})


def answer_when_held(st, c, action, limit=3.0):
    end = time.time() + limit
    while not st.snapshot()["setup_hold"]:
        assert time.time() < end, "never held"
        time.sleep(0.01)
    if action == "stop":
        st.set(cancel_requested=True)
    else:
        assert c.answer(action)


def test_only_switch_points_move_the_rig():
    bridge = FlakyCrane(0)
    st, c = coord(bridge)
    c.begin({1: A, 3: B})
    run_items(c, [1, 2, 3, 4])
    assert bridge.sent == ["s-a", "s-b"]
    assert st.snapshot()["setup_not_applied"] == []


def test_failed_switch_holds_then_retry_succeeds():
    bridge = FlakyCrane(1)
    st, c = coord(bridge)
    c.begin({1: A})
    t = threading.Thread(target=answer_when_held, args=(st, c, "retry"))
    t.start()
    run_items(c, [1, 2])
    t.join()
    assert bridge.sent == ["s-a", "s-a"]
    assert st.snapshot()["setup_hold"] is None
    assert st.snapshot()["setup_not_applied"] == []


def test_skip_flags_the_whole_segment_until_the_next_switch():
    bridge = FlakyCrane(1)
    st, c = coord(bridge)
    c.begin({1: A, 4: B})
    t = threading.Thread(target=answer_when_held, args=(st, c, "skip"))
    t.start()
    run_items(c, [1, 2, 3, 4, 5])
    t.join()
    flagged = [(w["row_id"], w["wanted"]) for w in st.snapshot()["setup_not_applied"]]
    assert flagged == [(1, "A"), (2, "A"), (3, "A")]      # B 成功了,4、5 沒事
    assert bridge.sent == ["s-a", "s-b"]


def test_stop_while_held_ends_without_flagging():
    bridge = FlakyCrane(5)
    st, c = coord(bridge)
    c.begin({1: A})
    t = threading.Thread(target=answer_when_held, args=(st, c, "stop"))
    t.start()
    run_items(c, [1, 2])
    t.join()
    assert st.snapshot()["setup_hold"] is None
    assert st.snapshot()["setup_not_applied"] == []
    assert bridge.sent == ["s-a"]


def test_answer_without_a_hold_is_refused():
    st, c = coord(FlakyCrane(0))
    assert c.answer("retry") is False
    with pytest.raises(ValueError):
        c.answer("whatever")


def test_job_error_reported_by_the_mcc_holds_too():
    class Failing(MockCrane):
        def _run(self, job):
            self._finish(job, "error", "pi-05 SZMA: Exceeded Max travel")

    st, c = coord(Failing())
    c.begin({1: A})
    t = threading.Thread(target=answer_when_held, args=(st, c, "skip"))
    t.start()
    run_items(c, [1])
    t.join()
    w = st.snapshot()["setup_not_applied"]
    assert len(w) == 1 and "Exceeded Max travel" in w[0]["reason"]


def test_begin_clears_the_previous_run():
    st, c = coord(FlakyCrane(0))
    st.set(setup_not_applied=[{"row_id": 1}])
    c.begin({})
    assert st.snapshot()["setup_not_applied"] == []


def test_preflight_asks_for_every_setup():
    class Picky(MockCrane):
        def check(self, setup_id):
            return (setup_id != "s-b", None if setup_id != "s-b" else "HTTP 409: not homed")

    st, c = coord(Picky())
    out = c.preflight([dict(A, used_by=["p1"]), dict(B, used_by=["p2"])])
    assert [(x["id"], x["ok"]) for x in out] == [("s-a", True), ("s-b", False)]
    assert out[1]["error"] == "HTTP 409: not homed" and out[1]["used_by"] == ["p2"]


def test_rows_without_a_source_index_do_not_shift_switches():
    """resolve_items 對不上的那筆沒有 src —— 不能被當成第 0 筆。"""
    its = items("f1", "f2")
    its[1]["setup"] = B
    out, notes = switches_for_run(its, [{"row_id": 900}, {"row_id": 901, "src": 1}])
    assert out == {901: B} and notes == []


def test_two_switches_before_anything_resolves_keep_only_the_later_one():
    its = items("f1", "f2", "f3")
    its[0]["setup"], its[1]["setup"] = A, B
    out, notes = switches_for_run(its, [{"row_id": 902, "src": 2}])
    assert out == {902: B}
    assert any("replaced by the next switch 'B'" in n for n in notes)


def test_waiting_for_an_answer_keeps_the_message_pump_running():
    """COM 事件靠訊息幫浦進來 —— 停在 Retry / Skip 等人的時候也不能斷。"""
    st, c = coord(FlakyCrane(1))
    c.begin({1: A})
    pumped = []

    def answer_later():                      # 等過幾輪 0.2 秒的等待才回答
        while not st.snapshot()["setup_hold"]:
            time.sleep(0.01)
        time.sleep(0.5)
        c.answer("retry")

    t = threading.Thread(target=answer_later)
    t.start()
    c.before_item({"row_id": 1, "title": "t1"}, idle=lambda: pumped.append(1))
    t.join()
    assert pumped and st.snapshot()["setup_not_applied"] == []


def test_waiting_without_a_pump_still_waits_for_the_answer():
    st, c = coord(FlakyCrane(1))
    c.begin({1: A})

    def answer_later():
        while not st.snapshot()["setup_hold"]:
            time.sleep(0.01)
        time.sleep(0.5)
        c.answer("retry")

    t = threading.Thread(target=answer_later)
    t.start()
    c.before_item({"row_id": 1, "title": "t1"})                # idle=None
    t.join()
    assert st.snapshot()["setup_not_applied"] == []
