"""整套服務的 API 測試:app.py 的路由 → 工作執行緒 → 模擬後端,資料存在暫存資料夾。

這裡驗證的是「服務本身的流程」(驗證、狀態轉換、錯誤回應、檔案存取)。
**不代表 ACQUA 實機驗證** —— 那要用 tools/test_sop.py 對真的 ACQUA 跑。

    python -m pytest tests/test_api.py -q
"""
import os
import time

import pytest
from conftest import GROUP, PROJECT, call, open_project, wait_idle


def run_and_wait(appmod, client, body):
    code, b = call(client, "POST", "/acqua/api/run", body)
    assert code == 200 and b["ok"], b
    wait_idle(appmod)
    return appmod.state.snapshot()


# ── 頁面與基本 ──────────────────────────────────────

@pytest.mark.parametrize("url", ["/", "/acqua/", "/acqua/plans", "/acqua/settings"])
def test_pages_render(client, url):
    assert client.get(url).status_code == 200


def test_status_and_health_answer_without_the_queue(client):
    code, s = call(client, "GET", "/acqua/api/status")
    assert code == 200 and s["backend"] == "mock" and s["acqua_ready"] is True
    code, h = call(client, "GET", "/acqua/api/health")
    assert code == 200


def test_unknown_route_is_a_plain_404(client):
    assert client.get("/acqua/api/no-such-thing").status_code == 404


def test_unexpected_error_returns_json_with_a_reference_in_the_log(appmod, client, monkeypatch):
    # Arrange:讓一支路由在中間炸掉
    def boom():
        raise ZeroDivisionError("kaboom")
    monkeypatch.setattr(appmod.plans, "list", boom)
    seq = appmod.state.snapshot()["seq"]
    # Act
    code, b = call(client, "GET", "/acqua/api/plans")
    # Assert:JSON(不是 HTML 錯誤頁),編號對得到日誌
    assert code == 500 and b["ok"] is False and b["ref"] in b["error"]
    logs = [e["text"] for e in appmod.state.events_since(seq) if e["kind"] == "log"]
    assert any(b["ref"] in t and "ZeroDivisionError" in t for t in logs)


def test_known_errors_map_to_their_status(appmod, client, monkeypatch):
    from acqua.errors import Conflict, NotFound
    monkeypatch.setattr(appmod.plans, "list", lambda: (_ for _ in ()).throw(Conflict("busy now")))
    assert call(client, "GET", "/acqua/api/plans") == (409, {"ok": False, "error": "busy now"})
    monkeypatch.setattr(appmod.plans, "list", lambda: (_ for _ in ()).throw(NotFound("gone")))
    assert call(client, "GET", "/acqua/api/plans") == (404, {"ok": False, "error": "gone"})


def test_data_goes_to_the_temp_folder_not_the_project(appmod):
    assert os.path.normcase(appmod.DATA_DIR) != os.path.normcase(appmod.BASE_DIR)
    assert appmod.plans.dir.startswith(appmod.DATA_DIR)
    assert appmod.mcc_settings.path.startswith(appmod.DATA_DIR)


# ── 完整流程:開專案 → 存計畫 → 跑 → 紀錄 / CSV ─────────────

def test_full_flow_plan_run_records_and_csv(appmod, client):
    s, auto = open_project(client)
    picked = auto[:3]
    assert len(picked) == 3
    # 存成計畫
    items = [{"row_id": x["row_id"], "title": x["title"], "path": x["path"]} for x in picked]
    code, b = call(client, "POST", "/acqua/api/plans", {"title": "e2e", "items": items})
    assert code == 200 and b["plan"]["count"] == 3
    pid = b["plan"]["id"]
    assert os.path.exists(os.path.join(appmod.DATA_DIR, "plans", pid + ".json"))
    # 擺位名稱加進清單,切換點放在第二筆
    call(client, "POST", "/acqua/api/settings/setups", {"name": "RR_2m3"})
    hw_names = call(client, "GET", "/acqua/api/hardware-overview")[1]["result"]["available"]
    # 跑
    snap = run_and_wait(appmod, client, {
        "row_ids": [x["row_id"] for x in picked], "ctx": s["ctx"], "comment": "e2e-run",
        "switches": [{"row_id": picked[1]["row_id"], "setup_id": "rr_2M3"}],
        "hardware": {picked[0]["path"]: hw_names[2]}})
    # 結果:三筆都 PASS(fail_rate 0)、沒有擺位 / 硬體警告
    assert [r["row_id"] for r in snap["results"]] == [x["row_id"] for x in picked]
    assert all(r["passed"] and not r["hw_warn"] and not r["setup_warn"] for r in snap["results"])
    assert snap["running"] is False and snap["setup_not_applied"] == []
    # 執行紀錄寫完、不算未完成
    rec = appmod.state.runlog.load()
    assert rec["state"] == "finished" and rec["comment"] == "e2e-run" and len(rec["done"]) == 3
    assert call(client, "GET", "/acqua/api/last-run")[1] is None
    # CSV
    csv = client.get("/acqua/api/results.csv").get_data(as_text=True)
    assert all(x["title"] in csv for x in picked)
    # 硬體設定切回開跑前那一組
    assert call(client, "GET", "/acqua/api/hardware-overview")[1]["result"]["active"] == hw_names[0]


# ── 開跑前的拒絕:什麼都不能動 ────────────────────────────

def _run(client, **body):
    return call(client, "POST", "/acqua/api/run", body)


def test_run_refusals(appmod, client):
    s, auto = open_project(client)
    rid = auto[0]["row_id"]
    assert _run(client, row_ids=[])[0] == 400
    assert _run(client, row_ids=[rid], ctx="other|db|1")[0] == 409
    code, b = _run(client, row_ids=[rid], ctx=s["ctx"],
                   switches=[{"row_id": rid, "setup_id": "Not_In_List"}])
    assert code == 409 and "Not_In_List" in b["error"]
    code, b = _run(client, row_ids=[rid], ctx=s["ctx"], hardware={auto[0]["path"]: "No such hw"})
    assert code == 409 and "No such hw" in b["error"]
    assert _run(client, row_ids=[rid], ctx=s["ctx"], hardware=["not", "a", "dict"])[0] == 400
    assert _run(client, row_ids=[rid], ctx=s["ctx"], variables="nope")[0] == 400
    assert appmod.state.snapshot()["running"] is False


def test_refused_run_does_not_write_dut_properties_first(appmod, client):
    """回歸:以前硬體設定名稱不對,是在 DUT 屬性寫進 ACQUA 之後才拒絕。"""
    s, auto = open_project(client)
    before = {v["name"]: v["value"] for v in
              call(client, "GET", "/acqua/api/variables")[1]["result"]}
    code, _ = _run(client, row_ids=[auto[0]["row_id"]], ctx=s["ctx"],
                   variables={"DUT_marker_for_test": "written"},
                   hardware={auto[0]["path"]: "No such hw"})
    after = {v["name"]: v["value"] for v in
             call(client, "GET", "/acqua/api/variables")[1]["result"]}
    assert code == 409 and "DUT_marker_for_test" not in after and after == before


def test_second_run_while_running_is_refused(appmod, client):
    s, auto = open_project(client)
    appmod.config["mock"]["seconds_per_smd"] = [1.0, 1.0]   # /api/run 自己會等 1.5 秒
    assert _run(client, row_ids=[x["row_id"] for x in auto[:3]], ctx=s["ctx"])[0] == 200
    assert appmod.state.snapshot()["running"] is True
    code, b = _run(client, row_ids=[auto[0]["row_id"]], ctx=s["ctx"])
    assert code == 409 and "already in progress" in b["error"]
    call(client, "POST", "/acqua/api/cancel")


# ── 中止 / 暫停 / 復原 ────────────────────────────────

def test_cancel_stops_before_the_next_item_and_leaves_a_resumable_record(appmod, client):
    s, auto = open_project(client)
    appmod.config["mock"]["seconds_per_smd"] = [0.6, 0.6]   # 5 筆共 3 秒,遠超過 /api/run 的 1.5 秒
    ids = [x["row_id"] for x in auto[:5]]
    assert _run(client, row_ids=ids, ctx=s["ctx"], comment="to-cancel")[0] == 200
    end = time.time() + 10
    while not appmod.state.snapshot()["results"]:
        assert time.time() < end
        time.sleep(0.02)
    call(client, "POST", "/acqua/api/cancel")
    wait_idle(appmod)
    snap = appmod.state.snapshot()
    assert 1 <= len(snap["results"]) < 5 and snap["running"] is False
    assert appmod.state.runlog.load()["state"] == "canceled"
    left = call(client, "GET", "/acqua/api/last-run")[1]
    assert left["remaining_count"] == 5 - len(snap["results"])
    assert call(client, "POST", "/acqua/api/last-run/dismiss")[0] == 200
    assert call(client, "GET", "/acqua/api/last-run")[1] is None


def test_pause_holds_between_items_and_resume_continues(appmod, client):
    s, auto = open_project(client)
    appmod.config["mock"]["seconds_per_smd"] = [1.0, 1.0]   # /api/run 回來時還在第 2 筆
    assert _run(client, row_ids=[x["row_id"] for x in auto[:3]], ctx=s["ctx"])[0] == 200
    call(client, "POST", "/acqua/api/pause")
    end = time.time() + 5                                     # 等在途的那一筆跑完
    while len(appmod.state.snapshot()["results"]) < 2:
        assert time.time() < end
        time.sleep(0.02)
    time.sleep(1.2)                                           # 比一筆的時間還久
    assert len(appmod.state.snapshot()["results"]) == 2       # 暫停中沒有送下一筆
    assert appmod.state.snapshot()["running"] is True
    call(client, "POST", "/acqua/api/resume")
    wait_idle(appmod)
    assert len(appmod.state.snapshot()["results"]) == 3


def test_a_crash_inside_a_measurement_does_not_leave_running_stuck(appmod, client, monkeypatch):
    """回歸:mock 的迴圈以前沒有 finally,中途出例外 running 會卡在 True。"""
    s, auto = open_project(client)

    def broken(*a, **kw):
        raise RuntimeError("simulated crash")
    monkeypatch.setattr(appmod.worker.backend, "_measure_one", broken)
    assert _run(client, row_ids=[auto[0]["row_id"]], ctx=s["ctx"])[0] in (200, 400)
    wait_idle(appmod)
    assert appmod.state.snapshot()["running"] is False
    monkeypatch.undo()
    assert run_and_wait(appmod, client, {"row_ids": [auto[0]["row_id"]],
                                         "ctx": s["ctx"]})["results"]


def test_clear_run_resets_flags(appmod, client):
    appmod.state.set(cancel_requested=True, paused=True)
    code, b = call(client, "POST", "/acqua/api/clear-run")
    assert code == 200 and b["state"]["paused"] is False and b["state"]["cancel_requested"] is False


# ── 計畫 API ──────────────────────────────────────

def _plan(client, n=3):
    s, auto = open_project(client)
    items = [{"row_id": x["row_id"], "title": x["title"], "path": x["path"]} for x in auto[:n]]
    return call(client, "POST", "/acqua/api/plans", {"title": "p", "items": items})[1]["plan"]


def test_plan_crud_and_not_found(client):
    p = _plan(client)
    assert call(client, "GET", "/acqua/api/plans/" + p["id"])[1]["plan"]["count"] == 3
    assert call(client, "GET", "/acqua/api/plans/does-not-exist")[0] == 404
    assert call(client, "POST", "/acqua/api/plans", {"title": "empty", "items": []})[0] == 400
    assert call(client, "DELETE", "/acqua/api/plans/" + p["id"])[1]["ok"] is True
    assert call(client, "GET", "/acqua/api/plans/" + p["id"])[0] == 404


def test_rename_keeps_hardware_and_switches(client):
    """回歸保護:改名走 plans.save,不能把硬體設定與切換點洗掉。"""
    p = _plan(client)
    call(client, "POST", "/acqua/api/plans/%s/switches" % p["id"],
         {"switches": [{"index": 1, "setup_id": "RR_2m3"}]})
    call(client, "POST", "/acqua/api/plans/%s/hardware" % p["id"],
         {"hardware": {"Speakerphone Certification / General": "Teams_chamber_v5"}})
    before = call(client, "GET", "/acqua/api/plans/" + p["id"])[1]["plan"]
    b = call(client, "POST", "/acqua/api/plans/" + p["id"],
             {"title": "  renamed ", "description": " overnight check "})[1]
    assert any(x["id"] == p["id"] and x["title"] == "renamed" for x in b["plans"])   # 清單跟著變
    d = call(client, "GET", "/acqua/api/plans/" + p["id"])[1]["plan"]
    assert d["title"] == "renamed" and d["description"] == "overnight check"
    assert d["hardware"] and d["items"][1]["setup"]["id"] == "RR_2m3"
    assert d["variables"] == before["variables"] and d["source"] == before["source"]
    assert d["created"] == before["created"]
    # 只改說明:名稱不動
    call(client, "POST", "/acqua/api/plans/" + p["id"], {"description": ""})
    d = call(client, "GET", "/acqua/api/plans/" + p["id"])[1]["plan"]
    assert d["title"] == "renamed" and d["description"] == ""


@pytest.mark.parametrize("switches,why", [
    ([{"index": "x", "setup_id": "A"}], "index must be a number"),
    ([{"index": None, "setup_id": "A"}], "index must be a number"),   # 以前是 500(TypeError)
    ([{"index": 99, "setup_id": "A"}], "outside the plan"),
    ([{"index": 0, "setup_id": ""}], "setup_id is required"),
    ([{"index": 0, "setup_id": "has space"}], "No spaces"),
    (["not-an-object"], "must be an object"),
    ({"index": 0}, "must be a list"),
])
def test_switch_validation_is_a_400_with_a_reason(client, switches, why):
    p = _plan(client)
    code, b = call(client, "POST", "/acqua/api/plans/%s/switches" % p["id"], {"switches": switches})
    assert code == 400 and why in b["error"]


def test_hardware_mapping_must_be_an_object(client):
    p = _plan(client)
    assert call(client, "POST", "/acqua/api/plans/%s/hardware" % p["id"],
                {"hardware": ["x"]})[0] == 400


# ── ⚙ 設定 / MCC ─────────────────────────────────────

def test_settings_round_trip_and_validation(appmod, client):
    assert call(client, "POST", "/acqua/api/settings/mcc", {"host": "https://x"})[0] == 400
    code, v = call(client, "POST", "/acqua/api/settings/mcc", {"host": "", "port": 5001})
    assert code == 200 and v["kind"] == "mock"
    assert call(client, "POST", "/acqua/api/settings/setups", {"name": "AR 1m5"})[0] == 400
    assert call(client, "POST", "/acqua/api/settings/setups", {"name": "AR_1m5"})[0] == 200
    assert call(client, "POST", "/acqua/api/settings/setups", {"name": "ar_1M5"})[0] == 400
    assert call(client, "POST", "/acqua/api/settings/setups/AR_1m5", {"note": "n"})[1]["ok"]
    assert call(client, "DELETE", "/acqua/api/settings/setups/AR_1m5")[0] == 200
    assert call(client, "DELETE", "/acqua/api/settings/setups/AR_1m5")[0] == 404
    assert call(client, "POST", "/acqua/api/settings/setups/Nope", {"note": "n"})[0] == 404


def test_settings_cannot_change_mcc_during_a_run(appmod, client):
    appmod.state.set(running=True)
    try:
        assert call(client, "POST", "/acqua/api/settings/mcc", {"host": "1.2.3.4"})[0] == 409
    finally:
        appmod.state.set(running=False)


def test_mcc_report_is_recorded_and_token_is_enforced(appmod, client):
    ok = {"setup_id": "RR_2m3", "state": "done", "job_id": "j-1"}
    assert call(client, "POST", "/acqua/api/mcc/report", {"state": "nope"})[0] == 400
    assert call(client, "POST", "/acqua/api/mcc/report", ok)[0] == 200
    with open(appmod.mcc_reports.path, encoding="utf-8") as f:
        assert "| RR_2m3 | done |" in f.read()
    appmod.mcc_settings.set_mcc("", 5001, "secret")
    try:
        assert call(client, "POST", "/acqua/api/mcc/report", ok)[0] == 401
        r = client.post("/acqua/api/mcc/report", json=ok,
                        headers={"Authorization": "Bearer secret"})
        assert r.status_code == 200
    finally:
        appmod.mcc_settings.set_mcc("", 5001, "")


def test_preflight_refuses_names_not_in_the_list(appmod, client):
    p = _plan(client)
    call(client, "POST", "/acqua/api/plans/%s/switches" % p["id"],
         {"switches": [{"index": 0, "setup_id": "Ghost_1"}]})
    code, b = call(client, "POST", "/acqua/api/setup-preflight", {"plan_ids": [p["id"]]})
    assert code == 200 and b["ok"] is False and "Not in the setup list" in b["setups"][0]["error"]
    call(client, "POST", "/acqua/api/settings/setups", {"name": "Ghost_1"})
    b = call(client, "POST", "/acqua/api/setup-preflight", {"plan_ids": [p["id"]]})[1]
    assert b["ok"] is True                                     # mock 橋接:在清單裡就過


# ── 其他會被前端用到的 API ─────────────────────────────

def test_predict_mic_power_and_hardware_switch(client):
    open_project(client)
    assert call(client, "POST", "/acqua/api/predict", {"variables": {}})[1]["ok"]
    assert call(client, "POST", "/acqua/api/mic-power", {"pair": "9-9"})[0] >= 400
    assert call(client, "POST", "/acqua/api/hardware", {})[0] == 400
    code, b = call(client, "POST", "/acqua/api/hardware", {"name": "Teams_chamber_v5"})
    assert code == 200 and b["ok"]


def test_open_project_remembers_it_in_prefs_inside_the_data_dir(appmod, client):
    open_project(client)
    s = appmod.state.snapshot()
    got = appmod.prefs.recall(s["server"], s["database"])
    assert got["group"] == GROUP and got["project"] == PROJECT and got["mo"] == "DUT_001"
    assert appmod.prefs.path.startswith(appmod.DATA_DIR)
