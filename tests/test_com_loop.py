"""ComBackend 的逐項執行邏輯(_begin_batch / _measure_one / _send),COM 換成假物件。

⚠️ 這裡驗證的是**我們的流程邏輯**:ACQUA 忙就重送、沒收到事件就問資料庫、卡住就停、
   單筆出錯不拖垮整批、收尾一定執行。**不是 ACQUA 實機驗證** —— COM 介面本身的行為
   (事件會不會來、StartSingleMeasurement 的簽章)要用 tools/test_sop.py 對真機跑。
"""
import types

import pytest

from acqua.backend_com import ComBackend
from acqua.constants import EMEResult
from acqua.runlog import RunLog
from acqua.state import SharedState

SMDS = [{"row_id": r, "title": "item %d" % r, "path": "F / G"} for r in (11, 12, 13)]


class FakeProject:
    """StartSingleMeasurement 依腳本回應:每次呼叫從 script 拿一個動作。"""

    def __init__(self, script):
        self.script = list(script)
        self.sent = []

    def StartSingleMeasurement(self, rid, use_mmd, mo_title, comment):  # noqa: N802 — COM 名稱
        self.sent.append((rid, use_mmd, mo_title, comment))
        action = self.script.pop(0) if self.script else "ok"
        if isinstance(action, Exception):
            raise action


class Fake(ComBackend):
    """把會碰 COM / SQL / Win32 的地方換掉;流程本身是真的 ComBackend + backend_base。"""

    def __init__(self, tmp_path, project_script=(), events=None, db=None, stuck=()):
        state = SharedState()
        state.set(smds=[dict(s) for s in SMDS])
        state.runlog = RunLog(str(tmp_path))
        super().__init__(state, {"run": {"item_timeout_sec": 5, "result_comment": "default"}})
        self.project = FakeProject(project_script)
        self.mo = types.SimpleNamespace(Title="DUT_1")
        self.events = dict(events or {})        # row_id -> 結果事件的 EMEResult 碼
        self.db = dict(db or {})                # row_id -> 資料庫裡的新結果碼
        self.stuck = set(stuck)                 # 這些 row_id 等到逾時還在量
        self.watcher_stopped = False

    # ── 換掉的部分 ──
    def _assert_rows_in_project(self, row_ids):
        if 999 in row_ids:
            raise RuntimeError("row 999 is not in this project")

    def _start_watcher(self):
        backend = self

        class W:
            def stop(self):
                backend.watcher_stopped = True

            def snapshot(self):
                return []
        return W()

    def _settle(self, need=1.2, limit=30.0):
        pass

    def pump(self):
        pass

    def _db_watermark(self, rid):
        return 0

    def _db_result_after(self, rid, watermark):
        return self.db.get(rid)

    def _wait_item(self, title, timeout):
        rid = self._current_row_id
        if rid in self.events:
            self._on_single_finished(title, self.events[rid])
        return rid not in self.stuck

    def _still_measuring(self):
        return self._current_row_id in self.stuck

    def active_hardware_setting(self):
        return None


def codes(b):
    return [(r["row_id"], r["code"]) for r in b.state.snapshot()["results"]]


def test_event_results_are_recorded_and_the_batch_comment_reaches_acqua(tmp_path):
    b = Fake(tmp_path, events={11: EMEResult.MEAS_DONE_OK, 12: EMEResult.MEAS_DONE_NOT_OK,
                               13: EMEResult.MEAS_DONE_OK})
    b.run_smds([11, 12, 13], comment="night-1")
    assert codes(b) == [(11, 2), (12, 3), (13, 2)]
    assert [s[3] for s in b.project.sent] == ["night-1"] * 3
    assert b.state.snapshot()["summary"]["passed"] == 2
    assert b.watcher_stopped and b._per_item is False and b.state.running is False
    assert b.state.runlog.load()["state"] == "finished"


def test_default_comment_from_config(tmp_path):
    b = Fake(tmp_path, events={11: 2})
    b.run_smds([11])
    assert b.project.sent[0][3] == "default"


def test_busy_is_retried_then_sent(tmp_path, monkeypatch):
    b = Fake(tmp_path, project_script=[RuntimeError("Acqua is busy."), RuntimeError("busy"), "ok"],
             events={11: 2})
    b.run_smds([11])
    assert len(b.project.sent) == 3 and codes(b) == [(11, 2)]


def test_busy_forever_skips_only_that_item(tmp_path):
    b = Fake(tmp_path, project_script=[RuntimeError("busy")] * ComBackend._SEND_ATTEMPTS,
             events={12: 2})
    b.run_smds([11, 12])
    assert codes(b) == [(11, EMEResult.BUSY), (12, 2)]


def test_other_com_errors_are_recorded_and_the_batch_goes_on(tmp_path):
    b = Fake(tmp_path, project_script=[RuntimeError("Access violation")], events={12: 2})
    b.run_smds([11, 12])
    assert codes(b) == [(11, EMEResult.EXCEPTION), (12, 2)]
    assert len(b.project.sent) == 2                         # 不是 busy:不重送


def test_no_event_falls_back_to_the_database_then_to_no_result(tmp_path):
    b = Fake(tmp_path, db={11: EMEResult.MEAS_DONE_NOT_OK})
    b.run_smds([11, 12])
    got = dict(codes(b))
    assert got == {11: EMEResult.MEAS_DONE_NOT_OK, 12: EMEResult.NO_RESULT}
    sources = {r["row_id"]: r["source"] for r in b.state.snapshot()["results"]}
    assert sources == {11: "sql", 12: "ours"}
    assert not EMEResult.is_pass(EMEResult.NO_RESULT)       # 「沒結果」不能算通過


def test_stuck_measurement_stops_the_rest_and_marks_the_run_resumable(tmp_path):
    b = Fake(tmp_path, stuck={11})
    b.run_smds([11, 12, 13])
    assert [s[0] for s in b.project.sent] == [11]           # 後面的不送
    assert b.state.runlog.load()["state"] == "canceled"     # 可以接續跑
    assert b.state.running is False


def test_cancel_before_an_item_stops_without_sending(tmp_path):
    b = Fake(tmp_path, events={11: 2})
    b.before_item = lambda smd, idle=None: (smd["row_id"] == 12
                                            and b.state.set(cancel_requested=True))
    b.run_smds([11, 12, 13])
    assert [s[0] for s in b.project.sent] == [11]


def test_validation_happens_before_anything_changes(tmp_path):
    b = Fake(tmp_path)
    with pytest.raises(RuntimeError, match="999"):
        b.run_smds([11, 999])
    assert b.state.running is False and b.project.sent == [] and b.state.runlog.load() is None
    b.mo = None
    with pytest.raises(RuntimeError, match="measurement object"):
        b.run_smds([11])


def test_a_bug_in_the_loop_still_cleans_up(tmp_path, monkeypatch):
    b = Fake(tmp_path, events={11: 2})
    monkeypatch.setattr(b, "_measure_one", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        b.run_smds([11])
    assert b.state.running is False and b.watcher_stopped and b._per_item is False


def test_hardware_warning_is_welded_into_each_result_until_fixed(tmp_path):
    b = Fake(tmp_path, events={11: 2, 12: 2})
    b.list_hardware_settings = lambda: [{"name": "A"}, {"name": "B"}]
    b.set_hardware_setting = lambda name: None             # 切了但讀回來不對
    b.active_hardware_setting = lambda: "A"
    b.run_smds([11, 12], hardware={11: "B"})
    warns = [r["hw_warn"] for r in b.state.snapshot()["results"]]
    assert all("hardware setting not applied" in w for w in warns)


# ── 量測中有視窗沒人處理:這一筆標成有問題,整批繼續 ─────────────────
def _real_watcher_callbacks(b, monkeypatch, cfg_run=None):
    """跑真的 ComBackend._start_watcher,只把 WindowWatcher 換掉、抓下它拿到的參數。"""
    from acqua import winwatch
    got = {}

    class W:
        def __init__(self, **kw):
            got.update(kw)

        def start(self):
            return self

    monkeypatch.setattr(winwatch, "WindowWatcher", W)
    if cfg_run is not None:
        b.config["run"] = cfg_run
    ComBackend._start_watcher(b)
    return got


def test_grace_period_comes_from_config(tmp_path, monkeypatch):
    b = Fake(tmp_path)
    assert _real_watcher_callbacks(b, monkeypatch)["ask_grace"] == 15.0        # 預設
    assert _real_watcher_callbacks(b, monkeypatch, {"unanswered_window_sec": 5})["ask_grace"] == 5.0
    assert _real_watcher_callbacks(b, monkeypatch,
                                   {"unanswered_window_sec": None})["ask_grace"] is None


def _run_with_windows(tmp_path, monkeypatch, during_first):
    """跑兩筆;第一筆量測中呼叫 during_first(callbacks, backend) 模擬視窗事件。"""
    b = Fake(tmp_path, events={11: EMEResult.MEAS_DONE_OK, 12: EMEResult.MEAS_DONE_OK})
    cb = _real_watcher_callbacks(b, monkeypatch)
    plain_wait = Fake._wait_item

    def wait(self, title, timeout):
        if self._current_row_id == 11:
            during_first(cb, self)
        return plain_wait(self, title, timeout)

    monkeypatch.setattr(Fake, "_wait_item", wait)
    b.run_smds([11, 12])
    return b, {r["row_id"]: r for r in b.state.snapshot()["results"]}


WARN = {"hwnd": 7, "cls": "#32770", "title": "警告",
        "message": "Delay < 0,\n can't compensate delay."}


def test_a_window_that_asks_flags_the_item_even_if_someone_closes_it(tmp_path, monkeypatch):
    # 2026-12-23 實機第二輪:警告 23 秒就被人在 ACQUA 關掉 —— 這一筆照樣有問題
    def during(cb, _b):
        cb["on_change"]([dict(WARN)])                       # 跳出來
        cb["on_change"]([])                                 # 被別人關掉

    b, res = _run_with_windows(tmp_path, monkeypatch, during)
    assert res[11]["passed"] is True                        # 判定照 ACQUA 的記
    assert res[11]["window_warn"] == "[Warning] Delay < 0, can't compensate delay. (closed in ACQUA)"
    assert res[12]["window_warn"] == ""                     # 下一筆重新算
    assert b.state.snapshot()["summary"]["window_warn"] == 1
    assert len(b.project.sent) == 2                         # 整批繼續
    logs = [e["text"] for e in b.state.events_since(0) if e["kind"] == "log"]
    assert any("where ACQUA stopped to ask" in t for t in logs)
    assert b.state.runlog.load()["done"][0]["window_warn"].startswith("[Warning]")


def test_how_it_was_closed_is_recorded(tmp_path, monkeypatch):
    def during(cb, backend):
        cb["on_change"]([dict(WARN), {"hwnd": 8, "cls": "#32770", "title": "Diagram"}])
        cb["on_change"]([dict(WARN)])                       # 同一個再報一次:不重複記
        cb["on_give_up"](dict(WARN, pressed="确定"))
        backend._watcher = type("W", (), {"answer": lambda self, h, a: True})()
        backend.answer_blocking_window(8, "click:取消")
        cb["on_give_up"]({"hwnd": 9, "title": "错误", "message": "", "pressed": ""})

    _b, res = _run_with_windows(tmp_path, monkeypatch, during)
    assert res[11]["window_warn"] == (
        "[Warning] Delay < 0, can't compensate delay. (nobody answered, pressed 'OK' automatically); "
        "[Diagram] (answered on the web page: pressed 'Cancel'); "
        "[Error] (nobody answered, closed automatically)")


def test_web_answer_for_an_unknown_window_records_nothing(tmp_path, monkeypatch):
    def during(_cb, backend):
        backend._watcher = type("W", (), {"answer": lambda self, h, a: True})()
        backend.answer_blocking_window(55, "close")         # 這一筆沒記過的視窗
        backend._watcher = type("W", (), {"answer": lambda self, h, a: False})()
        backend.answer_blocking_window(56, "close")         # 回答失敗

    _b, res = _run_with_windows(tmp_path, monkeypatch, during)
    assert res[11]["window_warn"] == ""
