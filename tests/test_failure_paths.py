"""失敗路徑與邊界:每一條「出錯時該怎麼辦」的分支都有一個測試講清楚它的行為。

覆蓋率報告裡沒跑到的行,幾乎都是這種分支 —— 平常不會走,出事那一晚才走。
所以這裡不是為了數字補測試,而是把每一條失敗策略(ARCHITECTURE.md、SOP.md 寫的)
釘成可以重跑的規格:

    後端共用規則   上下文作廢、DUT 屬性讀回比對、硬體設定、擺位鉤子、收尾摘要
    模擬後端       跟真機一致的地方(連線、開專案、MO、變數、條件執行、供電)
    工作執行緒     幫浦出錯、供電快取出錯、收工時還在量、殘留視窗查不到
    MCC 連線       錯誤 body 不是 JSON、逾時、連線被重設、health 404 / 500
    小模組         jsonfile、env、mccsettings、runlog、state、testplans、constants、
                   condeval、hwplan、context

都不碰設備、不碰真的資料(tmp_path)。
"""
import logging
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import GROUP, PROJECT, mock_config

from acqua import condeval, context, env, hwplan, jsonfile, testplans
from acqua.backend_mock import MockBackend
from acqua.constants import EVariableType
from acqua.crane import CraneBridge, HttpCrane
from acqua.errors import ExternalError, InvalidInput, NotFound
from acqua.mccsettings import parse_host
from acqua.runlog import RunLog
from acqua.state import SharedState, StateLogHandler, attach_logging
from acqua.worker import AcquaWorker, make_worker


def logs(state, level=None):
    return [e["text"] for e in state.events_since(0)
            if e["kind"] == "log" and (level is None or e["level"] == level)]


def mock_backend(**mock):
    state = SharedState()
    return state, MockBackend(state, mock_config(**mock))


def opened(**mock):
    """連線 → 開專案 → 選 DUT → 載入測項,直接打後端(不經過工作執行緒)。"""
    state, b = mock_backend(**mock)
    assert b.connect("MOCK", "MOCK_Demo", True)
    b.open_project(GROUP, PROJECT)
    b.select_measurement_object("DUT_001")
    b.list_smds()
    return state, b


# ── 後端共用:上下文作廢(兩個後端同一支 _reset_context)──────────────

def test_switching_project_clears_everything_tied_to_the_old_one():
    """以前模擬後端只清 MO 與測項,舊專案的結果 / 變數 / 預測會留著 —— 真機不會。"""
    state, b = opened()
    state.add_result("t", 1000, "Passed", True)
    state.set(variables=[{"name": "x"}], prediction={"will_run": []}, values=[{"v": 1}])
    other = "Echo & Noise"
    b.open_project(GROUP, other)
    s = state.snapshot()
    for field in context.PROJECT_SCOPED:
        if field in s:
            assert not s[field], field
    assert s["open_project"] == other and s["ctx"]
    assert any("[context] switched project to" in t for t in logs(state, "warn"))


def test_switching_database_also_drops_the_project():
    state, b = opened()
    b.refresh_project_groups()
    assert b.connect("MOCK", "MOCK_Empty", True)
    s = state.snapshot()
    assert s["open_project"] is None and s["project_groups"] == [] and s["smds"] == []
    assert any("database changed from MOCK_Demo to MOCK_Empty" in t for t in logs(state))


# ── 模擬後端:跟真機一致的失敗 ─────────────────────────────

def test_mock_refuses_an_empty_database_name():
    state, b = mock_backend()
    assert b.connect("MOCK", "", True) is False
    assert not state.snapshot()["connected"]
    assert "The database name is empty" in logs(state, "error")


def test_mock_refuses_an_unknown_project_and_listing_without_one():
    state, b = mock_backend()
    b.connect("MOCK", "MOCK_Demo", True)
    with pytest.raises(RuntimeError, match="Project not found"):
        b.open_project(GROUP, "No Such Project")
    with pytest.raises(RuntimeError, match="No project is open"):
        b.list_smds()


def test_mock_measurement_object_create_or_refuse():
    state, b = opened()
    with pytest.raises(RuntimeError, match="Measurement object not found"):
        b.select_measurement_object("DUT_NEW", create_if_missing=False)
    b.select_measurement_object("DUT_NEW", create_if_missing=True)
    assert state.snapshot()["measurement_object"] == "DUT_NEW"
    assert "Added the measurement object DUT_NEW" in logs(state)


def test_mock_metadata_writes_only_filled_fields():
    state, b = opened()
    b.write_metadata({"Operator": "QA", "Empty": ""})
    out = logs(state)
    assert "  UpdateProperty('Operator', 'QA')" in out
    assert not any("Empty" in t for t in out)


def test_mock_search_filters_the_item_list():
    _, b = opened()
    hits = b.list_smds(search="bluetooth")
    assert hits and all("bluetooth" in s["title"].lower() for s in hits)


def test_mock_variables_skip_private_names_and_delete_only_existing():
    _, b = opened()
    assert b.set_variables({"_internal": 1, "A": 1, "B": 2}) == 2
    assert b.delete_variables(["A", "not-there"]) == 1
    assert [v["name"] for v in b.list_variables()] == ["B"]


def test_mock_read_results_filters_by_row_id():
    state, b = opened()
    state.add_result("one", 1000, "Passed", True)
    state.add_result("two", 1001, "Failed", False)
    got = b.read_results(smd_row_ids=[1001])
    assert [r["smd_row_id"] for r in got] == [1001]
    assert got[0]["values"][0]["value"] < got[0]["values"][0]["lower_limit"]


@pytest.mark.parametrize("variables, word", [
    ({"DUT_speakerphone_type": "Personal"}, "shared"),
    ({"DUT_speakerphone_type": "Shared"}, "personal"),
    ({"DUT_premium_reqs": False}, "premium"),
    ({"DUT_connection_type": "USB"}, "bluetooth"),
])
def test_mock_conditional_execution_rules(variables, word):
    _, b = opened()
    b.set_variables(variables)
    kept, skipped = b._conditional_filter()
    assert skipped and all(word in s["title"].lower() for s, _ in skipped)
    assert not any(word in s["title"].lower() for s in kept)


def test_mock_prediction_applies_the_given_dut_answers():
    _, b = opened()
    r = b.predict_run_set({"DUT_connection_type": "USB"})
    assert b._vars["DUT_connection_type"] == "USB"
    assert r["will_run"] and not any("bluetooth" in x["title"].lower() for x in r["will_run"])


def test_mock_mic_power_rejects_an_unknown_pair():
    _, b = mock_backend()
    with pytest.raises(ValueError, match="unknown channel pair"):
        b.set_mic_power("5-6")


def test_mock_wizard_without_the_script_copy_still_answers(monkeypatch):
    _, b = opened()
    real = os.path.exists
    monkeypatch.setattr(os.path, "exists",
                        lambda p: False if p.endswith("gui_1_dut_meas_wizard.py") else real(p))
    assert isinstance(b.wizard_options(), list)


# ── 後端共用:DUT 屬性讀回比對 ─────────────────────────────

def test_dut_props_still_written_when_the_wizard_form_cannot_be_read(monkeypatch):
    state, b = opened()

    def broken():
        raise RuntimeError("SQL down")

    monkeypatch.setattr(b, "wizard_options", broken)
    r = b.apply_dut_props({"DUT_x": "1"})
    assert r["written"]["DUT_x"] == "1"
    assert any("could not read the wizard forms (SQL down)" in t for t in logs(state, "warn"))


def test_dut_props_that_do_not_stick_refuse_the_run(monkeypatch):
    _, b = opened()
    monkeypatch.setattr(b, "wizard_options", lambda: [])
    monkeypatch.setattr(b, "set_variables", lambda values: 0)       # ACQUA 沒寫進去
    with pytest.raises(RuntimeError, match="did not stick.*DUT_x wanted '1', read back None"):
        b.apply_dut_props({"DUT_x": "1"})


# ── 後端共用:硬體設定、擺位鉤子、收尾摘要 ─────────────────────

def test_hardware_already_right_is_not_switched_again(monkeypatch):
    state, b = opened()
    now = b.active_hardware_setting()
    calls = []
    monkeypatch.setattr(b, "set_hardware_setting", lambda n: calls.append(n))
    b._hw_switches = {1000: now}
    b.apply_hardware({"row_id": 1000})
    assert calls == [] and b.hardware_issue() == ""
    assert "    hardware setting read back: %s" % now in logs(state)


def test_hardware_that_cannot_be_restored_is_only_a_warning(monkeypatch):
    state, b = opened()

    def refuse(name):
        raise RuntimeError("locked")

    monkeypatch.setattr(b, "set_hardware_setting", refuse)
    b._hw_original = "Some Other Setting"
    b.finish_hardware()                                               # 不丟例外
    assert any("Could not restore the hardware setting 'Some Other Setting': locked" in t for t in logs(state, "warn"))


def test_a_crashing_setup_hook_never_stops_the_batch():
    state, b = opened()

    def hook(smd, idle=None):
        raise RuntimeError("bridge exploded")

    b.before_item = hook
    b.run_before_item({"row_id": 1000})
    assert any("setup handling failed (continuing): bridge exploded" in t for t in logs(state, "warn"))


@pytest.mark.parametrize("n", [3, 25])
def test_end_of_run_summaries_list_every_doubtful_item(n):
    state, b = opened()
    state.set(setup_not_applied=[{"row_id": 1000 + i, "title": "t%d" % i,
                                  "wanted": "A", "reason": "r"} for i in range(n)])
    for i in range(n):
        state.add_result("t%d" % i, 1000 + i, "Passed", True, hw_warn="no power",
                         window_warn="[Warning] Delay < 0")
    assert b.log_setup_warnings() == n and b.log_hw_warnings() == n
    assert b.log_window_warnings() == n
    more = [t for t in logs(state, "warn") if "… and" in t and "more" in t]
    assert len(more) == (3 if n > 20 else 0)
    assert any("window_warning" in t for t in more) == (n > 20)
    assert state.snapshot()["summary"]["window_warn"] == n


def test_script_item_that_opens_no_window_is_a_normal_item():
    _, b = opened()
    b.script_reasons = {1000: ("", "plain calculation")}
    smd = {"row_id": 1000, "title": "x", "smd_type": -1}
    assert b._classifier()(smd) == ""


def test_backend_without_a_window_watcher_answers_nothing():
    _, b = mock_backend()
    assert b.answer_blocking_window(123, "OK") is False and b.leftover_windows() == []


# ── 工作執行緒 ─────────────────────────────────────────

def test_worker_before_start_has_no_backend_to_ask():
    w = AcquaWorker(MockBackend, SharedState(), mock_config())
    assert w.answer_blocking(1, "OK") is False and w.leftover_windows() == []


def test_worker_reports_a_window_check_that_itself_failed():
    state = SharedState()
    w = make_worker(mock_config(), state)
    w.start()
    try:
        assert w.ready.wait(10)

        def broken():
            raise OSError("EnumWindows failed")

        w.backend.leftover_windows = broken
        assert w.leftover_windows() == []
        assert any("Could not check ACQUA for leftover windows" in t for t in logs(state, "warn"))
    finally:
        w.stop()
        w.join(5)


def wait_for(pred, limit=5.0):
    end = time.time() + limit
    while not pred():
        assert time.time() < end, "condition never became true"
        time.sleep(0.02)


def test_worker_survives_pump_and_mic_power_errors_and_warns_if_stopped_mid_run():
    state = SharedState()
    w = make_worker(mock_config(), state)
    w.start()
    assert w.ready.wait(10)

    def bad_pump():
        raise RuntimeError("RPC server unavailable")

    def bad_mic():
        raise RuntimeError("labCORE gone")

    w.backend.pump = bad_pump
    w.backend.mic_power = bad_mic
    w._mic_cache_at = -1e9
    wait_for(lambda: w.last_pump_error and (state.snapshot().get("mic_power") or {}).get("error"))
    assert "RPC server unavailable" in w.last_pump_error
    assert state.snapshot()["mic_power"] == {"available": False, "error": "labCORE gone"}
    assert w.is_alive()                                     # 出錯照樣活著

    state.set(running=True)
    w.stop()
    w.join(5)
    assert any("still running when the worker thread ended" in t for t in logs(state, "error"))


def test_make_worker_builds_the_com_backend_lazily():
    w = make_worker(dict(mock_config(), backend="COM"), SharedState())
    from acqua.backend_com import ComBackend
    assert w._backend_factory is ComBackend and not w.is_alive()   # 沒啟動就不碰 ACQUA


# ── MCC 連線的失敗 ─────────────────────────────────────

class _Handler(BaseHTTPRequestHandler):
    behaviour = {}

    def log_message(self, *a):
        pass

    def _do(self):
        kind = self.behaviour.get(self.path, "404")
        if kind == "slow":
            time.sleep(1.0)
        if kind == "reset":
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        code, body = {"html500": (500, b"<html>boom</html>"),
                      "json500": (500, b'{"error": "motor fault"}'),
                      "ok": (200, b"{}"),
                      "slow": (200, b"{}")}.get(kind, (404, b""))
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _do


@pytest.fixture
def http():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def test_mcc_error_body_that_is_not_json_still_gives_the_status(http):
    srv, url = http
    _Handler.behaviour = {"/api/health": "html500"}
    assert HttpCrane(url)._call("GET", "/api/health") == (500, {})


def test_mcc_timeout_and_reset_become_external_errors(http):
    srv, url = http
    _Handler.behaviour = {"/slow": "slow", "/reset": "reset"}
    c = HttpCrane(url)
    with pytest.raises(ExternalError, match="timed out"):
        c._call("GET", "/slow", timeout=0.2)
    with pytest.raises(ExternalError, match="Connection to the controller failed"):
        c._call("GET", "/reset")


def test_mcc_health_404_means_wrong_service_and_500_gives_the_reason(http):
    srv, url = http
    c = HttpCrane(url)
    _Handler.behaviour = {}
    ok, why = c.ping()
    assert not ok and "is it the MCC" in why
    _Handler.behaviour = {"/api/health": "json500"}
    ok, why = c.ping()
    assert not ok and "motor fault" in why


def test_switching_to_nothing_is_refused_before_contacting_the_mcc():
    class Never(CraneBridge):
        def _start(self, job):
            raise AssertionError("must not send")

    with pytest.raises(InvalidInput, match="setup_id is required"):
        Never().submit("  ")


# ── 小模組 ───────────────────────────────────────────

def test_jsonfile_failed_replace_cleans_up_and_keeps_the_original(tmp_path, monkeypatch):
    p = str(tmp_path / "a.json")
    jsonfile.write_atomic(p, {"v": 1})

    def lost(src, dst):
        os.unlink(src)                       # 暫存檔已經不在了(例如防毒搶先拿走)
        raise OSError("disk gone")

    monkeypatch.setattr(jsonfile, "_replace", lost)
    with pytest.raises(OSError, match="disk gone"):
        jsonfile.write_atomic(p, {"v": 2})
    assert jsonfile.read(p) == {"v": 1}
    assert [f.name for f in tmp_path.iterdir()] == ["a.json"]


def test_jsonfile_lock_released_on_the_last_try_still_saves(tmp_path, monkeypatch):
    p = str(tmp_path / "a.json")
    real, calls = os.replace, []

    def locked_until_last(src, dst):
        calls.append(1)
        if len(calls) < jsonfile.REPLACE_RETRIES:
            raise PermissionError("locked by OneDrive")
        real(src, dst)

    monkeypatch.setattr(jsonfile, "REPLACE_WAIT", 0)
    monkeypatch.setattr(jsonfile.os, "replace", locked_until_last)
    jsonfile.write_atomic(p, {"v": 3})
    assert len(calls) == jsonfile.REPLACE_RETRIES and jsonfile.read(p) == {"v": 3}


def test_env_port_that_is_not_a_number_is_kept_as_typed():
    assert env._cast("ACQUA_WEB_PORT", "50o0") == "50o0"
    assert env._cast("ACQUA_WEB_PORT", "5001") == 5001


def test_mcc_address_without_a_host_is_refused():
    with pytest.raises(InvalidInput, match="Enter the MCC address"):
        parse_host("http://:5001")


def test_runlog_finish_without_a_run_does_nothing(tmp_path):
    rl = RunLog(str(tmp_path))
    rl.finish()
    rl.record({"row_id": 1})
    assert rl.load() is None
    assert [f for f in tmp_path.rglob("*") if f.is_file()] == []       # 沒有寫出任何檔


def test_log_handler_failure_goes_to_logging_not_up_the_stack(monkeypatch):
    class Broken(SharedState):
        def log(self, text, level="info"):
            raise RuntimeError("state gone")

    h = StateLogHandler(Broken())
    seen = []
    monkeypatch.setattr(h, "handleError", lambda record: seen.append(record))
    h.emit(logging.LogRecord("acqua.x", logging.WARNING, __file__, 1, "msg", None, None))
    assert len(seen) == 1


def test_attach_logging_replaces_only_its_own_handler():
    logger = logging.getLogger("acqua")
    other = logging.NullHandler()
    logger.addHandler(other)
    try:
        attach_logging(SharedState())
        attach_logging(SharedState())
        mine = [h for h in logger.handlers if isinstance(h, StateLogHandler)]
        assert len(mine) == 1 and other in logger.handlers
    finally:
        logger.removeHandler(other)


def test_plans_store_ignores_stray_files_and_missing_plans(tmp_path):
    tp = testplans.TestPlans(str(tmp_path))
    d = tp.save(title="p", items=[{"row_id": 1, "title": "a", "path": "f"}],
                note="kept", unset=None)
    assert d["note"] == "kept" and "unset" not in d
    (tmp_path / "plans" / "README.txt").write_text("not a plan", encoding="utf-8")
    assert [p["id"] for p in tp.list()] == [d["id"]]
    with pytest.raises(NotFound):
        tp.set_switches("nope", [])
    with pytest.raises(NotFound):
        tp.set_hardware("nope", {})
    assert tp.delete("nope") is False
    assert tp.delete(d["id"]) is True and tp.list() == []


@pytest.mark.parametrize("value, kind", [
    (True, EVariableType.BOOLEAN), (3, EVariableType.INTEGER),
    (2.5, EVariableType.DOUBLE), ("x", EVariableType.STRING),
])
def test_variable_type_inference(value, kind):
    assert EVariableType.infer(value) == kind


def test_condition_without_a_variable_name_is_ignored():
    xml = ("<ConditionalExecution><Condition><Relation>1</Relation></Condition>"
           "</ConditionalExecution>")
    assert condeval.parse(xml) is None


def test_run_check_skips_unknown_rows_and_disabled_conditions():
    """停用的條件式(ACQUA 裡打勾停用)不擋;不在樹裡的 row_id 不算。
    同一個條件式沒停用時,DUT 屬性沒設到的變數就會讓它被排除 —— 證明真的是 Disabled 讓它放行。"""
    cond = ("<Condition><Variable>V</Variable><Relation>0</Relation>"
            "<Value>1</Value></Condition>")
    on = "<ConditionalExecution>%s</ConditionalExecution>" % cond
    off = "<ConditionalExecution><Disabled>True</Disabled>%s</ConditionalExecution>" % cond

    def rows(xml):
        return [{"idTreeItem": 5, "LeftNode": 1, "RightNode": 2, "ItemType": "IType_SMD",
                 "Title": "a", "ConditionalExecution": xml}]

    assert condeval.parse(off)["disabled"] is True
    assert condeval.run_check(rows(off), [5, 999], {}, settable={"V"})["excluded"] == []
    on_check = condeval.run_check(rows(on), [5, 999], {}, settable={"V"})
    assert [x["row_id"] for x in on_check["excluded"]] == [5]


def test_hardware_plan_reports_each_acqua_override_once():
    mapping = {"P / F": "HW-A"}
    targets = [{"row_id": 1, "path": "P / F / x"}, {"row_id": 2, "path": "P / F / x"}]
    switches, ignored = hwplan.switch_points(targets, mapping, acqua_own={"P / F / x": "HW-B"})
    assert switches == {} and len(ignored) == 1


def test_context_lists_used_by_the_invariant_checker():
    assert context.check_coverage(["smds", "no_such_field"]) == ["no_such_field"]
    cleared = context.clear_values(["smds", "current"])
    assert cleared["smds"] == [] and "current" in cleared


def test_worker_passes_window_answers_straight_to_the_backend():
    """不排佇列(量測中佇列是塞住的)—— 直接交給後端。模擬後端沒有視窗可回。"""
    state = SharedState()
    w = make_worker(mock_config(), state)
    w.start()
    try:
        assert w.ready.wait(10)
        assert w.answer_blocking(123, "OK") is False
    finally:
        w.stop()
        w.join(5)


def test_plan_list_skips_a_file_that_is_not_a_plan(tmp_path):
    tp = testplans.TestPlans(str(tmp_path))
    d = tp.save(title="ok", items=[])
    (tmp_path / "plans" / "list.json").write_text("[1, 2]", encoding="utf-8")
    assert [p["id"] for p in tp.list()] == [d["id"]]
