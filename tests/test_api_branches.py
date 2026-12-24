"""網頁層(app.py)的每一條分支:開跑前的排除與切換點搬移、每一種拒絕、SQL 路由、
健康檢查、SSE、關機、進入點 main()。

外部的東西(SQL Server、ACQUA 的視窗、檔案總管、瀏覽器、行程結束)都換成假的 ——
這裡驗的是「路由拿到這種回應時怎麼處理」。真的 SQL / 健康檢查 / SSE 有另外對真機打過
(見 TESTING.md §6),不能拿這裡的通過當成實機驗證。
"""
import os
import socket
import threading
import time
import types

import pytest
from conftest import GROUP, PROJECT, call, open_project, wait_idle


def logs_since(appmod, seq):
    return [e["text"] for e in appmod.state.events_since(seq) if e["kind"] == "log"]


def run(client, **body):
    return call(client, "POST", "/acqua/api/run", body)


@pytest.fixture
def setup_name(client):
    call(client, "POST", "/acqua/api/settings/setups", {"name": "Br_A"})
    yield "Br_A"
    call(client, "DELETE", "/acqua/api/settings/setups/Br_A")


# ── /api/run:條件排除、切換點往下移 ─────────────────────────────

def test_excluded_items_are_not_sent_and_the_switch_moves_to_the_next_one(
        appmod, client, monkeypatch, setup_name):
    s, auto = open_project(client)
    ids = [x["row_id"] for x in auto[:4]]
    monkeypatch.setattr(appmod.worker.backend, "precheck_run", lambda row_ids: {
        "excluded": [{"row_id": ids[0], "number": 1, "title": auto[0]["title"], "why": "not for DUT"}],
        "missing_settable": {"DUT_a": ["x"]}, "missing_measured": {"Lvl_b": ["y"]}})
    seq = appmod.state.snapshot()["seq"]
    code, b = run(client, row_ids=ids, ctx=s["ctx"], switches=[
        {"row_id": ids[0], "setup_id": "br_a"},          # 掛在被排除的那筆 → 移到下一筆
        {"row_id": "junk", "setup_id": "Br_A"},          # row_id 不是數字 → 略過
        {"row_id": 424242, "setup_id": "Br_A"},          # 不在這一批 → 略過
        {"row_id": ids[2]}])                             # 沒有擺位 → 略過
    assert code == 200 and b["queued"] == 3 and len(b["excluded"]) == 1
    wait_idle(appmod)
    out = logs_since(appmod, seq)
    assert any("DUT property DUT_a is not set" in t for t in out)
    assert any("conditions on the measured value Lvl_b" in t for t in out)
    assert any("1 item(s) not sent" in t for t in out)
    assert any("Setup: 1 switch(es) in this batch (Br_A)" in t for t in out)   # 照清單的寫法


def test_switch_with_every_following_item_excluded_is_dropped_with_a_warning(
        appmod, client, monkeypatch, setup_name):
    s, auto = open_project(client)
    ids = [x["row_id"] for x in auto[:2]]
    monkeypatch.setattr(appmod.worker.backend, "precheck_run", lambda row_ids: {
        "excluded": [{"row_id": ids[1], "title": "t", "why": "w"}]})
    seq = appmod.state.snapshot()["seq"]
    code, _ = run(client, row_ids=ids, ctx=s["ctx"],
                  switches=[{"row_id": ids[1], "setup_id": "Br_A", "setup_name": "Br_A"}])
    assert code == 200
    wait_idle(appmod)
    assert any("Every item after the setup switch 'Br_A' is excluded" in t for t in logs_since(appmod, seq))


def test_nothing_left_after_exclusion_refuses_the_run(appmod, client, monkeypatch):
    s, auto = open_project(client)
    rid = auto[0]["row_id"]
    monkeypatch.setattr(appmod.worker.backend, "precheck_run", lambda row_ids: {
        "excluded": [{"row_id": rid, "title": "t", "why": "w"}]})
    code, b = run(client, row_ids=[rid], ctx=s["ctx"])
    assert code == 409 and "None of these items is for this DUT" in b["error"]
    assert appmod.state.snapshot()["running"] is False


# ── /api/run:每一種拒絕(都發生在開跑之前)──────────────────────

def _boom(msg):
    def f(*a, **k):
        raise RuntimeError(msg)
    return f


@pytest.mark.parametrize("method, value, code, words", [
    ("check_rows", _boom("row 1 is in another project"), 409, "another project"),
    ("leftover_windows", lambda: [{"cls": "#32770", "title": "警告", "message": "Delay < 0"}],
     409, "Delay < 0"),
    ("hardware_overview", _boom("COM gone"), 409, "Could not read ACQUA's hardware"),
    ("apply_dut_props", _boom("did not stick"), 409, "DUT properties could not be written"),
    ("precheck_run", _boom("SQL down"), 409, "Pre-run check failed"),
    ("run_smds", _boom("ACQUA said no"), 400, "ACQUA said no"),
])
def test_run_refusal_paths(appmod, client, monkeypatch, method, value, code, words):
    s, auto = open_project(client)
    monkeypatch.setattr(appmod.worker.backend, method, value)
    hw = {auto[0]["path"]: appmod.worker.backend.active_hardware_setting()} \
        if method == "hardware_overview" else None
    got, b = run(client, row_ids=[auto[0]["row_id"]], ctx=s["ctx"], hardware=hw,
                 variables={"DUT_x": "1"} if method == "apply_dut_props" else None)
    assert got == code and words in b["error"]
    wait_idle(appmod)


def test_run_needs_a_project_and_a_dut(appmod, client):
    s, auto = open_project(client)
    rid = auto[0]["row_id"]
    appmod.state.set(measurement_object=None)
    assert run(client, row_ids=[rid])[1]["error"] == "No measurement object selected"
    appmod.state.set(open_project=None)
    assert run(client, row_ids=[rid])[1]["error"] == "No project open"


def test_folder_that_acqua_sets_itself_is_reported_not_switched(appmod, client, monkeypatch):
    s, auto = open_project(client)
    be = appmod.worker.backend
    name = be.active_hardware_setting()
    monkeypatch.setattr(be, "hardware_overview", lambda: {
        "available": [name], "acqua_own": {auto[0]["path"]: "ACQUA's own"}})
    seq = appmod.state.snapshot()["seq"]
    code, _ = run(client, row_ids=[auto[0]["row_id"]], ctx=s["ctx"],
                  hardware={auto[0]["path"]: name})
    assert code == 200
    wait_idle(appmod)
    assert any("has its own hardware setting 'ACQUA's own'" in t for t in logs_since(appmod, seq))


# ── 工作執行緒不在 / 壞掉 ──────────────────────────────────────

class _NotReady:
    ready = threading.Event()
    init_error = None


class _Broken:
    def __init__(self):
        self.ready = threading.Event()
        self.ready.set()
        self.init_error = RuntimeError("Dispatch failed")


def test_commands_explain_a_missing_or_broken_worker(appmod, client, monkeypatch):
    monkeypatch.setattr(appmod, "worker", _NotReady())
    assert call(client, "POST", "/acqua/api/refresh-groups")[0] == 503
    monkeypatch.setattr(appmod, "worker", _Broken())
    code, b = call(client, "POST", "/acqua/api/refresh-groups")
    assert code == 500 and "Dispatch failed" in b["error"]
    monkeypatch.setattr(appmod, "worker", None)
    # 回歸:/api/cancel 以前漏了這個檢查,服務還在啟動時按 Stop 會回 500
    for method, url in (("POST", "/acqua/api/blocking"), ("POST", "/acqua/api/cancel"),
                        ("POST", "/acqua/api/pause"), ("POST", "/acqua/api/resume"),
                        ("POST", "/acqua/api/run"), ("POST", "/acqua/api/restore"),
                        ("POST", "/acqua/api/plans/x/prepare")):
        body = {"hwnd": 1, "action": "OK"} if url.endswith("blocking") else {}
        assert call(client, method, url, body)[0] == 503, url


def test_a_failing_command_is_a_400_with_the_state(appmod, client, monkeypatch):
    monkeypatch.setattr(appmod.worker.backend, "refresh_project_groups", _boom("COM busy"))
    code, b = call(client, "POST", "/acqua/api/refresh-groups")
    assert code == 400 and b["error"] == "COM busy" and "state" in b


def test_blocking_window_answer_goes_to_the_backend(appmod, client, monkeypatch):
    code, b = call(client, "POST", "/acqua/api/blocking", {"hwnd": 1, "action": "OK"})
    assert code == 200 and b["ok"] is False                     # 模擬後端沒有視窗
    monkeypatch.setattr(appmod.worker.backend, "answer_blocking_window", _boom("gone"))
    assert call(client, "POST", "/acqua/api/blocking", {"hwnd": 1, "action": "OK"})[0] == 400


# ── SQL 路由(SqlCatalog 換成假的)──────────────────────────────

class FakeCatalog:
    reachable, error, libs_fail = True, None, False
    calls: list = []

    def __init__(self, state):
        pass

    def connect(self, server, database):
        FakeCatalog.calls.append((server, database))
        return FakeCatalog.reachable

    def _maybe_fail(self):
        if FakeCatalog.error:
            raise RuntimeError(FakeCatalog.error)

    def list_mobjects(self, project_id=None, project_title=None):
        self._maybe_fail()
        return ["DUT_001", "DUT_002"]

    def tree(self, project_title=None, project_id=None):
        self._maybe_fail()
        return [{"idTreeItem": 1000, "LeftNode": 1, "RightNode": 2, "ItemType": "IType_SMD",
                 "Title": "x", "ConditionalExecution": "", "Number": 1}]

    def smd_scripts(self, project_title=None, project_id=None):
        return []

    def project_libraries(self, project_title=None, project_id=None):
        if FakeCatalog.libs_fail:
            raise RuntimeError("HSL unreadable")
        return []


@pytest.fixture
def fake_sql(monkeypatch):
    import acqua.sqlcat
    FakeCatalog.reachable, FakeCatalog.error, FakeCatalog.calls = True, None, []
    FakeCatalog.libs_fail = False
    monkeypatch.setattr(acqua.sqlcat, "SqlCatalog", FakeCatalog)
    return FakeCatalog


def test_current_project_mos(appmod, client, fake_sql):
    open_project(client)
    code, b = call(client, "GET", "/acqua/api/mos")
    assert code == 200 and b["mos"] == ["DUT_001", "DUT_002"] and b["current"] == "DUT_001"
    fake_sql.error = "timeout"
    assert call(client, "GET", "/acqua/api/mos") == (400, {"ok": False, "error": "timeout"})
    fake_sql.reachable = False
    assert call(client, "GET", "/acqua/api/mos")[1]["error"] == "SQL connection failed"
    appmod.state.set(open_project=None, ctx=None)
    assert call(client, "GET", "/acqua/api/mos")[1]["note"] == "No project open"
    appmod.state.set(server=None)
    assert call(client, "GET", "/acqua/api/mos")[1]["note"] == "Not connected"


def _plan(client):
    s, auto = open_project(client)
    items = [{"row_id": x["row_id"], "title": x["title"], "path": x["path"]} for x in auto[:2]]
    p = call(client, "POST", "/acqua/api/plans", {"title": "sql", "items": items})[1]["plan"]
    return s, p


def test_plan_mos_from_the_plans_own_database(appmod, client, fake_sql):
    s, p = _plan(client)
    url = "/acqua/api/plans/%s/mos" % p["id"]
    code, b = call(client, "GET", url)
    assert code == 200 and b["mos"] and b["default"] == "DUT_001"
    assert fake_sql.calls[-1] == ("MOCK", "MOCK_Demo")
    fake_sql.error = "deadlock"
    assert call(client, "GET", url)[1]["error"] == "deadlock"
    fake_sql.reachable = False
    assert "Cannot reach" in call(client, "GET", url)[1]["error"]
    assert call(client, "GET", "/acqua/api/plans/nope/mos")[0] == 404
    appmod.plans.save(plan_id=p["id"], title="legacy", items=p["items"], source={})
    assert "legacy format" in call(client, "GET", url)[1]["note"]


def test_plan_dut_report_reads_the_tree_over_sql_on_the_real_backend(appmod, client, fake_sql):
    s, p = _plan(client)
    url = "/acqua/api/plans/%s/dut" % p["id"]
    appmod.state.set(backend_kind="com")                       # 走真機的那一支
    try:
        code, b = call(client, "GET", url)
        assert code == 200 and b["ok"] and b["groups"] == [] and "plans" in b
        fake_sql.libs_fail = True                              # 讀不到 HSL:表單照常
        assert call(client, "GET", url)[0] == 200
        fake_sql.libs_fail = False
        fake_sql.error = "bad tree"
        assert call(client, "GET", url) == (400, {"ok": False, "error": "bad tree"})
        fake_sql.reachable = False
        assert "Cannot reach" in call(client, "GET", url)[1]["error"]
        appmod.plans.save(plan_id=p["id"], title="legacy", items=p["items"], source={})
        appmod.state.set(server=None)
        b = call(client, "GET", url)[1]
        assert b["ok"] and b["groups"] == []
    finally:
        appmod.state.set(backend_kind="mock")


# ── 接回上次的專案 ─────────────────────────────────────────

def _remember(appmod, **kw):
    s = appmod.state.snapshot()
    appmod.prefs.remember(s["server"], s["database"], **kw)


def test_restore_follows_a_renamed_group_and_explains_a_missing_project(appmod, client, monkeypatch):
    open_project(client)
    call(client, "POST", "/acqua/api/refresh-groups")
    _remember(appmod, group="Old group name", project=PROJECT, mo="DUT_001")
    b = call(client, "POST", "/acqua/api/restore")[1]
    assert b["restored"] and b["state"]["open_group"] == GROUP
    _remember(appmod, group=GROUP, project="Deleted project")
    b = call(client, "POST", "/acqua/api/restore")[1]
    assert not b["restored"] and "no longer in this database" in b["note"]
    _remember(appmod, group=GROUP, project=PROJECT)
    monkeypatch.setattr(appmod.worker.backend, "open_project", _boom("locked"))
    b = call(client, "POST", "/acqua/api/restore")[1]
    assert not b["restored"] and b["steps"][-1]["ok"] is False


# ── 選 DUT、供電、擺位回覆、設定、執行紀錄 ───────────────────────────

def test_select_mo_needs_a_title_writes_metadata_and_passes_failures_on(appmod, client, monkeypatch):
    open_project(client)
    monkeypatch.setitem(appmod.config, "target", {})
    assert call(client, "POST", "/acqua/api/select-mo", {})[0] == 400
    assert call(client, "POST", "/acqua/api/select-mo", {"title": "Nope"})[0] == 400
    seq = appmod.state.snapshot()["seq"]
    monkeypatch.setitem(appmod.config, "metadata", {"Operator": "QA", "_note": "x", "Empty": ""})
    assert call(client, "POST", "/acqua/api/select-mo", {"title": "DUT_001"})[1]["ok"]
    assert "  UpdateProperty('Operator', 'QA')" in logs_since(appmod, seq)


def test_mic_power_can_be_set_only_when_nothing_runs(appmod, client):
    assert call(client, "POST", "/acqua/api/mic-power", {"pair": "3-4"})[1]["ok"]
    appmod.state.set(running=True)
    try:
        assert call(client, "POST", "/acqua/api/mic-power", {"pair": "1-2"})[0] == 409
    finally:
        appmod.state.set(running=False)


def test_setup_hold_answer_is_logged(appmod, client):
    appmod.state.set(setup_hold={"setup_id": "A"})
    try:
        seq = appmod.state.snapshot()["seq"]
        assert call(client, "POST", "/acqua/api/setup-hold", {"action": "skip"})[1]["ok"]
        assert any(t.startswith("    → ") for t in logs_since(appmod, seq))
    finally:
        appmod.state.set(setup_hold=None)


def test_report_url_and_test_connection_use_the_saved_address(appmod, client):
    assert call(client, "POST", "/acqua/api/settings/mcc", {"host": "127.0.0.1", "port": 9})[1]["ok"]
    try:
        assert appmod._report_url() == "http://127.0.0.1:%d/acqua/api/mcc/report" % appmod._web["port"]
        b = call(client, "POST", "/acqua/api/settings/mcc/test")[1]
        assert b["ok"] and b["reachable"] is False and b["kind"] == "http"
        assert call(client, "GET", "/acqua/api/settings")[1]["mcc"]["host"] == "127.0.0.1"
    finally:
        call(client, "POST", "/acqua/api/settings/mcc", {"host": ""})
    assert appmod._report_url() == ""


def test_test_connection_tries_the_typed_address_without_saving_it(appmod, client, monkeypatch):
    from acqua import crane
    seen = []
    monkeypatch.setattr(crane.HttpCrane, "ping",
                        lambda self: (seen.append((self.base, self.token)) or (True, "MCC answered")))
    before = call(client, "GET", "/acqua/api/settings")[1]["mcc"]
    b = call(client, "POST", "/acqua/api/settings/mcc/test",
             {"host": "192.168.1.50", "port": "5001", "token": "typed"})[1]
    assert b["reachable"] and b["kind"] == "http" and "192.168.1.50:5001" in b["detail"]
    assert seen == [("http://192.168.1.50:5001", "typed")]
    # 沒打 token → 用存著的;打的位址沒被存
    call(client, "POST", "/acqua/api/settings/mcc/test", {"host": "10.0.0.2"})
    assert seen[-1] == ("http://10.0.0.2:5001", appmod.mcc_settings.token())
    assert call(client, "GET", "/acqua/api/settings")[1]["mcc"] == before
    # 空的、不合法的
    b = call(client, "POST", "/acqua/api/settings/mcc/test", {"host": ""})[1]
    assert b["reachable"] is False and b["kind"] == "mock"
    assert call(client, "POST", "/acqua/api/settings/mcc/test", {"host": "a b"})[0] == 400


def test_routes_without_a_bridge_or_run_log(appmod, client, monkeypatch):
    monkeypatch.setattr(appmod, "bridge", None)
    assert call(client, "POST", "/acqua/api/setup-preflight", {"plan_ids": []})[0] == 503
    assert call(client, "POST", "/acqua/api/settings/mcc/test")[1]["reachable"] is False
    monkeypatch.setattr(appmod.state, "runlog", None)
    assert call(client, "GET", "/acqua/api/last-run") == (200, None)


def test_preflight_counts_each_setup_once_and_skips_junk(appmod, client, setup_name):
    s, p = _plan(client)
    items = [dict(it, setup={"id": "Br_A"}) for it in p["items"]] + [
        {"row_id": 1, "title": "junk", "path": "x", "setup": "not-a-dict"}]
    appmod.plans.save(plan_id=p["id"], title=p["title"], items=items, source=p["source"])
    code, b = call(client, "POST", "/acqua/api/setup-preflight",
                   {"plan_ids": [p["id"], p["id"], "missing"]})
    assert code == 200 and [x["used_by"] for x in b["setups"]] == [[p["title"]]]


# ── 報告附件、檔案總管 ─────────────────────────────────────────

def test_setup_warning_note_next_to_the_report(appmod, tmp_path, monkeypatch):
    report = str(tmp_path / "r.doc")
    appmod.state.set(setup_not_applied=[])
    assert appmod._write_setup_warning_note(report) is None
    appmod.state.set(setup_not_applied=[{"row_id": 1, "wanted": "A", "reason": "MCC down",
                                         "title": "t"}])
    try:
        name = appmod._write_setup_warning_note(report)
        text = (tmp_path / name).read_text(encoding="utf-8-sig")
        assert "1 item(s) in this report did not get the setup" in text and "MCC down" in text
        assert appmod._write_setup_warning_note(str(tmp_path / "no-dir" / "r.doc")) is None
    finally:
        appmod.state.set(setup_not_applied=[])


def test_reveal_opens_explorer_on_an_existing_file(appmod, client, tmp_path, monkeypatch):
    f = tmp_path / "r.doc"
    f.write_text("x")
    opened = []
    monkeypatch.setattr(appmod.subprocess, "Popen", lambda args: opened.append(args))
    assert call(client, "POST", "/acqua/api/report/reveal", {"path": str(f)})[1]["ok"]
    assert opened == [["explorer", "/select,", str(f)]]
    monkeypatch.setattr(appmod.subprocess, "Popen", _boom("no explorer"))
    assert call(client, "POST", "/acqua/api/report/reveal", {"path": str(f)})[0] == 400


# ── 健康檢查(真機那一支)、SSE ──────────────────────────────────

def test_health_on_the_real_backend_reports_each_check(appmod, client, monkeypatch):
    outputs = {"sc": "STATE : 4 RUNNING", "tasklist": "INFO: No tasks are running"}

    def fake_run(cmd, **kw):
        if cmd[0] == "tasklist" and outputs.get("raise"):
            raise OSError("no tasklist")
        return types.SimpleNamespace(stdout=outputs[cmd[0]])

    monkeypatch.setattr(appmod.subprocess, "run", fake_run)
    appmod.state.set(backend_kind="com")
    try:
        b = call(client, "GET", "/acqua/api/health")[1]
        got = {c["key"]: c["ok"] for c in b["checks"]}
        assert got["licence_service"] is True and got["acqua_process"] is False
        assert b["ok"] is False and b["mock"] is False
        outputs["raise"] = True                                  # 查不到 ≠ 失敗
        got = {c["key"]: c["ok"] for c in call(client, "GET", "/acqua/api/health")[1]["checks"]}
        assert got["acqua_process"] is True
    finally:
        appmod.state.set(backend_kind="mock")


def test_event_stream_sends_events_then_keepalives(appmod, client, monkeypatch):
    monkeypatch.setattr(appmod, "time", types.SimpleNamespace(
        sleep=lambda s: None, time=time.time, monotonic=time.monotonic, strftime=time.strftime))
    since = appmod.state.snapshot()["seq"]
    appmod.state.log("stream test")
    r = client.get("/acqua/api/stream?since=%d" % since, buffered=False)
    assert r.mimetype == "text/event-stream"
    chunks = iter(r.response)
    assert '"text": "stream test"' in next(chunks).decode("utf-8")
    assert next(chunks).decode("utf-8") == ": keepalive\n\n"      # 之後沒事 → 心跳
    assert next(chunks).decode("utf-8") == ": keepalive\n\n"      # 而且一直送
    r.close()


# ── 關機、閒置自動結束、開瀏覽器、進入點 ───────────────────────────

def test_shutdown_refuses_while_running_and_exits_when_forced(appmod, client, monkeypatch):
    exited = threading.Event()
    monkeypatch.setattr(appmod, "stop_services", lambda: None)
    monkeypatch.setattr(appmod.os, "_exit", lambda code: exited.set())
    appmod.state.set(running=True)
    try:
        assert call(client, "POST", "/acqua/api/shutdown", {})[0] == 409
        assert call(client, "POST", "/acqua/api/shutdown", {"force": True})[1]["ok"]
        assert exited.wait(5)
    finally:
        appmod.state.set(running=False)


def test_idle_watchdog_waits_for_idle_and_no_run_then_exits(appmod, monkeypatch):
    steps = []
    exited = threading.Event()

    def fake_sleep(s):
        n = len(steps)
        steps.append(n)
        if n == 0:
            appmod._last_seen[0] = time.monotonic()               # 剛有人用 → 不退
        elif n == 1:
            appmod._last_seen[0] = time.monotonic() - 999
            appmod.state.set(running=True)                        # 在跑 → 不退
        else:
            appmod.state.set(running=False)

    def fake_exit(code):
        exited.set()
        # 真的 os._exit 不會回來 —— 假的也不回來:那條執行緒停在這裡,
        # 不然它會繼續迴圈,測試行程閒置一分鐘後就被真的 os._exit 關掉
        threading.Event().wait()

    monkeypatch.setattr(appmod, "time", types.SimpleNamespace(
        sleep=fake_sleep, monotonic=time.monotonic, time=time.time, strftime=time.strftime))
    monkeypatch.setattr(appmod, "stop_services", lambda: None)
    monkeypatch.setattr(appmod.os, "_exit", fake_exit)
    try:
        appmod._idle_watchdog(60, 5999)
        assert exited.wait(5) and len(steps) >= 3
    finally:
        appmod.state.set(running=False)
        appmod._last_seen[0] = time.monotonic()


def test_browser_opens_only_once_the_port_answers(appmod, monkeypatch):
    import webbrowser
    opened = threading.Event()
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.set())
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    try:
        appmod._open_browser_when_ready("http://x/", port, timeout=5)
        time.sleep(0.7)
        assert not opened.is_set()                                # 還沒在聽
        srv.listen(1)
        assert opened.wait(5)
    finally:
        srv.close()


def test_stop_services_is_safe_without_anything_running(appmod, monkeypatch):
    monkeypatch.setattr(appmod, "worker", None)
    monkeypatch.setattr(appmod, "bridge", None)
    appmod.stop_services()


def _main(appmod, monkeypatch, *argv):
    calls = {}
    monkeypatch.setattr("sys.argv", ["app.py", "--backend", "mock", *argv])
    monkeypatch.setattr(appmod, "start_services", lambda cfg, port=None: calls.update(
        start=(cfg["backend"], port)) or appmod.worker)
    monkeypatch.setattr(appmod, "stop_services", lambda: calls.update(stopped=True))
    monkeypatch.setattr(appmod, "_open_browser_when_ready", lambda url, port: calls.update(open=url))
    monkeypatch.setattr(appmod, "_idle_watchdog", lambda s, port: calls.update(idle=s))
    monkeypatch.setattr(appmod.app, "run", lambda **kw: calls.update(run=kw))
    return calls


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_main_starts_everything_and_serves(appmod, monkeypatch, capsys):
    port = _free_port()
    monkeypatch.setitem(appmod._web, "port", port)
    calls = _main(appmod, monkeypatch, "--port", str(port), "--open", "--idle-exit", "30")
    appmod.main()
    out = capsys.readouterr().out
    assert calls["start"] == ("mock", port) and calls["idle"] == 30
    assert calls["open"].endswith("/acqua/") and calls["run"]["port"] == port
    assert "backend: mock" in out and "data   :" in out


def test_main_refuses_a_port_that_is_already_taken(appmod, monkeypatch):
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    port = busy.getsockname()[1]
    try:
        monkeypatch.setitem(appmod._web, "port", port)
        calls = _main(appmod, monkeypatch, "--port", str(port))
        monkeypatch.setenv("ACQUA_IDLE_EXIT", "0")
        with pytest.raises(SystemExit):
            appmod.main()
        assert calls.get("stopped") and "run" not in calls
    finally:
        busy.close()


# ── 序列的 prepare:每一步失敗都停在那一步,並講出卡在哪 ───────────────

def _prepare(client, plan_id, **body):
    return call(client, "POST", "/acqua/api/plans/%s/prepare" % plan_id, body)


@pytest.mark.parametrize("method, step", [
    ("connect", "Switch to MOCK_Demo"),
    ("open_project", "Open project " + PROJECT),
    ("list_smds", "Load items"),
    ("resolve_items", "Match items"),
])
def test_prepare_stops_at_the_failing_step(appmod, client, monkeypatch, method, step):
    s, p = _plan(client)
    call(client, "POST", "/acqua/api/connect", {"server": "MOCK", "database": "MOCK_Empty"})
    if method != "connect":
        call(client, "POST", "/acqua/api/connect", {"server": "MOCK", "database": "MOCK_Demo"})
        call(client, "POST", "/acqua/api/refresh-groups")
        if method != "open_project":
            call(client, "POST", "/acqua/api/open-project", {"group": GROUP, "project": PROJECT})
    monkeypatch.setattr(appmod.worker.backend, method, _boom("step broke"))
    code, b = _prepare(client, p["id"])
    assert b["ok"] is False and b["steps"][-1] == {"name": step, "ok": False, "detail": "step broke"}


def test_prepare_with_an_unknown_dut_stops_before_loading(appmod, client):
    s, p = _plan(client)
    code, b = _prepare(client, p["id"], measurement_object="No such DUT")
    assert b["ok"] is False and b["steps"][-1]["name"] == "Select DUT No such DUT"


@pytest.mark.parametrize("flag, words", [
    ({"tree_changed": True}, "the project tree changed"), ({"needs_review": 2}, "2 to check")])
def test_prepare_says_when_the_tree_changed_or_items_need_review(appmod, client, monkeypatch,
                                                                 flag, words):
    s, p = _plan(client)
    be = appmod.worker.backend
    real = be.resolve_items
    monkeypatch.setattr(be, "resolve_items", lambda **kw: dict(real(**kw), **flag))
    b = _prepare(client, p["id"])[1]
    assert any(words in (st.get("detail") or "") for st in b["steps"])


def test_prepare_logs_a_switch_that_had_to_move(appmod, client, monkeypatch, setup_name):
    s, p = _plan(client)
    items = [dict(p["items"][0], setup={"id": "Br_A", "name": "Br_A"}), p["items"][1]]
    appmod.plans.save(plan_id=p["id"], title=p["title"], items=items, source=p["source"])
    be = appmod.worker.backend
    real = be.resolve_items
    monkeypatch.setattr(be, "resolve_items", lambda **kw: dict(
        real(**kw), resolved=[x for x in real(**kw)["resolved"] if x.get("src") != 0]))
    seq = appmod.state.snapshot()["seq"]
    b = _prepare(client, p["id"])[1]
    assert b["ok"] and b["switch_notes"]
    assert any(t.startswith("⚠️ ") and "Br_A" in t for t in logs_since(appmod, seq))


# ── 計畫、執行紀錄、報告的其他分支 ──────────────────────────────

def test_resaving_a_plan_keeps_its_switches_and_missing_plans_are_404(appmod, client, setup_name):
    s, p = _plan(client)
    call(client, "POST", "/acqua/api/plans/%s/switches" % p["id"],
         {"switches": [{"index": 1, "setup_id": "Br_A"}]})
    b = call(client, "POST", "/acqua/api/plans", {"id": p["id"], "title": "renamed",
                                                  "items": p["items"]})[1]
    assert b["plan"]["items"][1]["setup"]["id"] == "Br_A"
    assert call(client, "POST", "/acqua/api/plans/nope/switches", {"switches": []})[0] == 404
    assert call(client, "POST", "/acqua/api/plans/nope/hardware", {"hardware": {}})[0] == 404


def test_clear_run_refuses_while_the_worker_is_really_busy(appmod, client, monkeypatch):
    monkeypatch.setattr(appmod.worker, "busy", lambda: True)
    appmod.state.set(running=True)
    try:
        code, b = call(client, "POST", "/acqua/api/clear-run", {})
        assert code == 409 and b["running"] is True
    finally:
        appmod.state.set(running=False)


def test_report_generation_and_save_failures_are_reported(appmod, client, monkeypatch, tmp_path):
    open_project(client)
    src = call(client, "POST", "/acqua/api/report", {"filename": "f1.doc"})[1]["result"]
    monkeypatch.setattr(appmod.shutil, "copy2", _boom("disk full"))
    code, b = call(client, "POST", "/acqua/api/report/save",
                   {"src": src, "directory": str(tmp_path), "filename": "x.doc"})
    assert code == 400 and "disk full" in b["error"] and os.path.exists(src)   # 暫存檔還在
    monkeypatch.setattr(appmod.worker.backend, "create_report", _boom("Word not installed"))
    assert call(client, "POST", "/acqua/api/report", {})[1]["error"] == "Word not installed"


# ── 剩下的行程層級分支 ──────────────────────────────────────────

def test_browser_is_not_opened_if_the_port_never_answers(appmod, monkeypatch):
    import webbrowser
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))
    port = _free_port()
    before = {t.name for t in threading.enumerate() if t.name == "open-browser" and t.is_alive()}
    appmod._open_browser_when_ready("http://x/", port, timeout=0.6)
    time.sleep(1.5)
    alive = [t for t in threading.enumerate() if t.name == "open-browser" and t.is_alive()]
    assert opened == [] and len(alive) <= len(before)


def test_stop_services_waits_only_for_a_live_worker(appmod, monkeypatch):
    stopped = []
    fake = types.SimpleNamespace(stop=lambda: stopped.append(1), is_alive=lambda: False,
                                 join=lambda timeout=None: stopped.append("joined"))
    monkeypatch.setattr(appmod, "worker", fake)
    monkeypatch.setattr(appmod, "bridge", None)
    appmod.stop_services()
    assert stopped == [1]


@pytest.mark.parametrize("worker_state, words", [
    ("timeout", "Worker start-up timed out"),
    ("init_error", "Backend initialisation failed: no dongle"),
])
def test_main_tells_why_the_backend_is_not_ready(appmod, monkeypatch, capsys, worker_state, words):
    port = _free_port()
    monkeypatch.setitem(appmod._web, "port", port)
    fake = types.SimpleNamespace(
        ready=types.SimpleNamespace(wait=lambda timeout=None: worker_state != "timeout"),
        init_error=RuntimeError("no dongle") if worker_state == "init_error" else None)
    calls = _main(appmod, monkeypatch, "--port", str(port))
    monkeypatch.setattr(appmod, "worker", fake)
    monkeypatch.setattr(appmod.state.runlog, "unfinished",
                        lambda: {"done_count": 2, "total": 5, "remaining_count": 3})
    monkeypatch.setenv("ACQUA_IDLE_EXIT", "45")
    appmod.main()
    out = capsys.readouterr().out
    assert words in out and "Unfinished run found: 2/5 done, 3 left" in out
    assert calls["idle"] == 45


def test_setup_dropdown_lists_the_settings_names(appmod, client, setup_name):
    call(client, "POST", "/acqua/api/settings/setups/Br_A", {"note": "2.3 m"})
    b = call(client, "GET", "/acqua/api/setups")[1]
    assert {"id": "Br_A", "name": "Br_A", "note": "2.3 m"} in b["setups"] and b["kind"] == "mock"


def test_preflight_with_no_switches_logs_nothing(appmod, client):
    s, p = _plan(client)
    seq = appmod.state.snapshot()["seq"]
    b = call(client, "POST", "/acqua/api/setup-preflight", {"plan_ids": [p["id"]]})[1]
    assert b["ok"] and b["setups"] == []
    assert not any("Pre-run setup check" in t for t in logs_since(appmod, seq))


def test_routes_that_tolerate_a_missing_run_log(appmod, client, monkeypatch):
    monkeypatch.setattr(appmod.state, "runlog", None)
    assert call(client, "POST", "/acqua/api/last-run/dismiss")[1]["ok"]
    assert call(client, "POST", "/acqua/api/clear-run", {})[1]["ok"]


def test_restore_without_a_remembered_dut_and_failed_open_is_not_remembered(appmod, client,
                                                                          monkeypatch):
    open_project(client)
    call(client, "POST", "/acqua/api/refresh-groups")
    real_recall = appmod.prefs.recall
    monkeypatch.setattr(appmod.prefs, "recall",
                        lambda srv, db: {"group": GROUP, "project": PROJECT})   # 沒記 DUT
    b = call(client, "POST", "/acqua/api/restore")[1]
    monkeypatch.setattr(appmod.prefs, "recall", real_recall)
    assert b["restored"] and [st["name"] for st in b["steps"]][-1] == "Load items"
    s = appmod.state.snapshot()
    before = appmod.prefs.recall(s["server"], s["database"])
    assert call(client, "POST", "/acqua/api/open-project",
                {"group": GROUP, "project": "Nope"})[0] == 400
    assert appmod.prefs.recall(s["server"], s["database"]) == before


def test_plan_dut_in_mock_mode_needs_the_worker(appmod, client, monkeypatch):
    s, p = _plan(client)
    monkeypatch.setattr(appmod, "worker", _NotReady())
    assert call(client, "GET", "/acqua/api/plans/%s/dut" % p["id"])[0] == 503


def test_main_with_the_configured_backend_and_no_idle_exit(appmod, monkeypatch, capsys):
    port = _free_port()
    monkeypatch.setitem(appmod._web, "port", port)
    calls = _main(appmod, monkeypatch, "--port", str(port))
    monkeypatch.setattr("sys.argv", ["app.py", "--port", str(port)])    # 不指定 --backend
    monkeypatch.setenv("ACQUA_IDLE_EXIT", "")
    monkeypatch.setattr(appmod.env_settings, "load_config",
                        lambda base, path=None: {"backend": "com", "_loaded_from": "x.json"})
    appmod.main()
    out = capsys.readouterr().out
    assert calls["start"] == ("com", port) and "idle" not in calls and "(mock" not in out
