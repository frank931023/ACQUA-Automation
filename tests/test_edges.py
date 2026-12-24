"""邊界與異常:條件式的數值比較、換擺位的逾時 / 中止 / MCC 回報失敗、硬體設定出錯、
工作執行緒的旁路命令,以及幾條「通用規則」的性質測試(固定亂數種子 → 可重現)。

性質測試沒有用 hypothesis(不為測試多釘一個套件):用固定種子產生大量輸入,
驗的是「對任何輸入都該成立」的規則,而不是某幾個例子。
"""
import random
import string
import threading
import time

import pytest

from acqua import condeval, hwplan, jsonfile
from acqua.crane import MockCrane
from acqua.mccsettings import NAME_RE, name_problem
from acqua.setupcoord import SetupCoordinator
from acqua.state import SharedState


def cond(var, rel, val=""):
    return {"var": var, "rel": rel, "val": val}


# ── 條件式 ─────────────────────────────────────────

@pytest.mark.parametrize("rel,cur,val,want", [
    ("2", 5, "5", True), ("2", 4.9, "5", False),        # >=
    ("3", 5, "5", True), ("3", 6, "5", False),          # <=
    ("4", 4, "5", True), ("4", 5, "5", False),          # <
    ("5", 6, "5", True), ("5", 5, "5", False),          # >
    ("0", "Shared", "Shared", True), ("0", " Shared ", "Shared", True), ("0", "x", "Shared", False),
    ("1", "x", "Shared", True), ("1", "Shared", "Shared", False),
])
def test_conditions_that_can_be_decided(rel, cur, val, want):
    assert condeval.eval_condition(cond("v", rel, val), {"v": cur}) == (want, True)


@pytest.mark.parametrize("rel,variables", [
    ("2", {}),                     # 量測值還沒產生
    ("4", {"v": "not a number"}),
    ("9", {"v": 1}),               # 沒看過的 Relation
])
def test_undecidable_conditions_run_the_item_but_say_so(rel, variables):
    assert condeval.eval_condition(cond("v", rel, "5"), variables) == (True, False)


@pytest.mark.parametrize("cur,want", [
    (True, True), ("TRUE", True), ("1", True), ("yes", True), (False, False),
    ("0", False), ("off", False), ("", False), (None, False)])
def test_is_true_reads_ini_style_values(cur, want):
    assert condeval.eval_condition(cond("v", condeval.REL_IS_TRUE), {"v": cur})[0] is want


def _xml(conds, match="0", action="1", disabled=False):
    body = "".join("<Condition><Variable>%s</Variable><Relation>%s</Relation><Value>%s</Value>"
                   "</Condition>" % (c["var"], c["rel"], c["val"]) for c in conds)
    return ("<Conditions>%s</Conditions><Action>%s</Action><MatchConditions>%s</MatchConditions>"
            "<Disabled>%s</Disabled>" % (body, action, match, "true" if disabled else "false"))


def test_and_or_and_action_combine_as_measured_on_acqua():
    two = [cond("a", condeval.REL_IS_TRUE), cond("b", condeval.REL_IS_TRUE)]
    only_a = {"a": True}
    # Action 1 = 條件成立就跳過
    assert condeval.eval_node(_xml(two, match="0"), only_a)[0] is True     # AND 不成立 → 跑
    assert condeval.eval_node(_xml(two, match="1"), only_a)[0] is False    # OR 成立 → 跳過
    assert condeval.eval_node(_xml(two, match="1", action="0"), only_a)[0] is True
    assert condeval.eval_node(_xml(two, disabled=True), only_a)[:2] == (False, True)
    assert condeval.eval_node("", {}) == (True, True, "")
    assert condeval.parse("<Conditions></Conditions>") is None


# ── 換擺位:逾時、按 Stop、MCC 回報失敗 / 中止 ─────────────────

class SlowCrane(MockCrane):
    def __init__(self, seconds, end_state="done", error=None):
        super().__init__(seconds=seconds)
        self.end_state, self.error = end_state, error

    def _run(self, job):
        time.sleep(self.seconds)
        self._finish(job, self.end_state, self.error)


def _coord(bridge, timeout=5.0):
    st = SharedState()
    return st, SetupCoordinator(st, bridge=bridge, move_timeout=timeout, poll_seconds=0.01)


def _hold_reason(st, c, smd, limit=3.0):
    t = threading.Thread(target=c.before_item, args=(smd,))
    t.start()
    end = time.time() + limit
    while not st.snapshot()["setup_hold"]:
        assert time.time() < end, "never held"
        time.sleep(0.01)
    reason = st.snapshot()["setup_hold"]["reason"]
    assert c.answer("skip")
    t.join(timeout=3)
    return reason


@pytest.mark.parametrize("crane,timeout,why", [
    (SlowCrane(1.0), 0.1, "not finished"),
    (SlowCrane(0.01, "error", "pi-05 offline"), 5, "the MCC reported an error: pi-05 offline"),
    (SlowCrane(0.01, "aborted", "manual stop"), 5, "aborted the job: manual stop"),
])
def test_a_failed_move_holds_the_sequence_with_the_reason(crane, timeout, why):
    st, c = _coord(crane, timeout)
    c.begin({1: {"id": "A", "name": "A"}})
    assert why in _hold_reason(st, c, {"row_id": 1, "title": "t"})
    assert st.snapshot()["setup_not_applied"][0]["wanted"] == "A"


def test_stop_while_the_rig_is_moving_does_not_send_the_item():
    st, c = _coord(SlowCrane(2.0))
    c.begin({1: {"id": "A", "name": "A"}})
    t = threading.Thread(target=c.before_item, args=({"row_id": 1, "title": "t"},))
    t.start()
    time.sleep(0.1)
    st.set(cancel_requested=True)
    t.join(timeout=3)
    assert not t.is_alive() and st.snapshot()["setup_hold"] is None


def test_no_bridge_and_a_crashing_bridge_are_recorded_not_raised():
    st, c = _coord(None)
    c.begin({1: {"id": "A", "name": "A"}})
    assert "no MCC bridge" in _hold_reason(st, c, {"row_id": 1, "title": "t"})

    class Exploding(MockCrane):
        def busy(self):
            raise RuntimeError("socket died")
    st2, c2 = _coord(Exploding(seconds=0))
    c2.begin({1: {"id": "A", "name": "A"}})
    c2.before_item({"row_id": 1, "title": "t"})         # 不能丟出去
    assert "setup handling failed" in st2.snapshot()["setup_not_applied"][0]["reason"]


def test_preflight_without_a_bridge_says_so():
    st, c = _coord(None)
    assert c.preflight([{"id": "A", "name": "A"}])[0]["error"] == "Crane bridge is not initialised"


# ── 硬體設定出錯的路徑(backend_base,跟後端無關)────────────

def _mock_backend():
    from acqua.backend_mock import MockBackend
    st = SharedState()
    return MockBackend(st, {"mock": {"seconds_per_smd": [0, 0], "fail_rate": 0}})


def test_hardware_switch_that_raises_is_flagged_and_restoring_failure_is_logged():
    b = _mock_backend()

    def boom(name):
        raise RuntimeError("COM gone")
    b.set_hardware_setting = boom
    b.begin_hardware({1: "Teams_chamber_v5"})
    b.apply_hardware({"row_id": 1})
    assert "not applied" in b.hardware_issue()
    b._hw_original = "something else"                    # 切回時也會出錯
    b.finish_hardware()
    texts = [e["text"] for e in b.state.events_since(0) if e["kind"] == "log"]
    assert any("Could not restore" in t for t in texts) and b.hardware_issue() == ""


def test_long_warning_lists_are_summarised():
    b = _mock_backend()
    b.state.set(setup_not_applied=[{"row_id": i, "title": "t", "wanted": "A", "reason": "r"}
                                   for i in range(25)])
    assert b.log_setup_warnings() == 25
    texts = [e["text"] for e in b.state.events_since(0) if e["kind"] == "log"]
    assert any("and 5 more" in t for t in texts)


# ── 工作執行緒的旁路命令(量測中也要能用)──────────────────

def test_side_channel_commands_without_a_backend():
    from acqua.worker import AcquaWorker
    w = AcquaWorker(lambda s, c: None, SharedState(), {})
    assert w.answer_blocking(1, "click:OK") is False and w.leftover_windows() == []
    w.request_pause()
    assert w.state.paused is True
    w.request_resume()
    assert w.state.paused is False and w.state.cancel_requested is False


def test_leftover_window_check_failure_is_not_silent():
    from acqua.worker import AcquaWorker
    w = AcquaWorker(lambda s, c: None, SharedState(), {})

    class B:
        def leftover_windows(self):
            raise OSError("EnumWindows failed")
    w.backend = B()
    assert w.leftover_windows() == []
    assert any("Could not check ACQUA for leftover windows" in e["text"] for e in w.state.events_since(0))


# ── 性質測試(固定種子)──────────────────────────────

RNG = random.Random(20261223)
ALPHABET = string.ascii_letters + string.digits + "_- ./\\\"'!@#中Ｒ\t"


@pytest.mark.parametrize("seed", range(5))
def test_name_rule_property(seed):
    """名稱合規則 ⇔ 只有允許的字元、長度 1–32、字母或數字開頭。對任何字串都成立。"""
    rng = random.Random(seed)
    allowed = set(string.ascii_letters + string.digits + "_-")
    for _ in range(400):
        s = "".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, 36)))
        expect = (1 <= len(s) <= 32 and set(s) <= allowed and s[0] not in "_-")
        assert (name_problem(s) == "") is expect, repr(s)
        assert bool(NAME_RE.match(s)) is expect


@pytest.mark.parametrize("seed", range(5))
def test_hardware_switch_points_property(seed):
    """對任何資料夾樹與指定:每個切換點都是「要的跟上一個不一樣」,而且沒有漏切。"""
    rng = random.Random(seed)
    folders = ["A", "A / x", "A / y", "B", "B / z", "C"]
    targets = [{"row_id": i, "path": rng.choice(folders)} for i in range(60)]
    mapping = {f: rng.choice(["H1", "H2", "H3"]) for f in rng.sample(folders, 3)}
    switches, _ = hwplan.switch_points(targets, mapping)
    current = None
    for t in targets:
        want = hwplan.wanted_for(t["path"], mapping)
        if want is not None and want != current:
            assert switches.get(t["row_id"]) == want     # 需要切的地方一定切
            current = want
        else:
            assert t["row_id"] not in switches            # 不需要切的地方一定不切


def _random_json(rng, depth=0):
    kind = rng.randint(0, 5 if depth < 3 else 3)
    if kind == 0:
        return rng.randint(-10**6, 10**6)
    if kind == 1:
        return "".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, 12)))
    if kind == 2:
        return rng.choice([True, False, None])
    if kind == 3:
        return rng.random()
    if kind == 4:
        return [_random_json(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    return {"k%d" % i: _random_json(rng, depth + 1) for i in range(rng.randint(0, 4))}


def test_jsonfile_round_trip_property(tmp_path):
    p = str(tmp_path / "x.json")
    for _ in range(150):
        data = _random_json(RNG)
        jsonfile.write_atomic(p, data)
        assert jsonfile.read(p) == data
