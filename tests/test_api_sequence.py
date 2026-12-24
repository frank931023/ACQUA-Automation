"""序列頁的流程(跟 templates/plans.html 送的請求一樣)與其他前端會用到的 API。

    每一步:/api/setup-preflight → /api/plans/<id>/prepare → /api/run → 等跑完

不代表 ACQUA 實機驗證(見 test_api.py 開頭)。
"""
import os
import subprocess
import sys
import time

import pytest
from conftest import ROOT, call, open_project, wait_idle


def make_plan(client, n=4, title="seq"):
    s, auto = open_project(client)
    items = [{"row_id": x["row_id"], "title": x["title"], "path": x["path"]} for x in auto[:n]]
    plan = call(client, "POST", "/acqua/api/plans", {"title": title, "items": items})[1]["plan"]
    return s, plan


def run_step(appmod, client, plan_id, **prep):
    """序列頁的一步。回 (prepare 的回應, 跑完的 state)。"""
    code, pf = call(client, "POST", "/acqua/api/setup-preflight", {"plan_ids": [plan_id]})
    assert code == 200 and pf["ok"], pf
    code, p = call(client, "POST", "/acqua/api/plans/%s/prepare" % plan_id, prep)
    assert code == 200 and p["ok"], p
    plan = p["plan"]
    code, b = call(client, "POST", "/acqua/api/run", {
        "row_ids": p["row_ids"], "ctx": p["ctx"], "comment": "seq-" + plan["title"],
        "switches": p["switches"], "variables": plan.get("variables") or {},
        "hardware": plan.get("hardware") or {}})
    assert code == 200 and b["ok"], b
    wait_idle(appmod)
    return p, appmod.state.snapshot()


def test_sequence_step_with_a_setup_switch(appmod, client):
    s, plan = make_plan(client)
    call(client, "POST", "/acqua/api/settings/setups", {"name": "Seq_A"})
    call(client, "POST", "/acqua/api/plans/%s/switches" % plan["id"],
         {"switches": [{"index": 2, "setup_id": "Seq_A"}]})
    seq = appmod.state.snapshot()["seq"]
    p, snap = run_step(appmod, client, plan["id"])
    assert len(p["row_ids"]) == 4 and p["switches"][0]["setup_id"] == "Seq_A"
    assert len(snap["results"]) == 4 and snap["setup_not_applied"] == []
    texts = [e["text"] for e in appmod.state.events_since(seq) if e["kind"] == "log"]
    # 沒填 MCC 位址 = 模擬:log 講出本來會送什麼,而且是在第 3 筆之前
    sent = next(i for i, t in enumerate(texts) if "POST /api/motion/jobs" in t and "Seq_A" in t)
    third = next(i for i, t in enumerate(texts) if t.startswith("[3/4]"))
    assert sent > third - 1 and any("in position" in t for t in texts[sent:])


def test_prepare_switches_back_to_the_plans_database(appmod, client):
    s, plan = make_plan(client, title="from-demo")
    # 換到別的資料庫
    call(client, "POST", "/acqua/api/connect", {"server": "MOCK", "database": "MOCK_Empty"})
    assert appmod.state.snapshot()["database"] == "MOCK_Empty"
    code, p = call(client, "POST", "/acqua/api/plans/%s/prepare" % plan["id"], {})
    assert code == 200 and p["ok"] and appmod.state.snapshot()["database"] == "MOCK_Demo"
    assert [st["name"] for st in p["steps"]][0].startswith("Switch to")


def test_prepare_with_another_dut_and_mic_power(appmod, client):
    s, plan = make_plan(client)
    call(client, "POST", "/acqua/api/select-mo", {"title": "DUT_001"})
    code, p = call(client, "POST", "/acqua/api/plans/%s/prepare" % plan["id"],
                   {"mic_power": "3-4"})
    assert code == 200 and p["ok"]
    mic = [st for st in p["steps"] if "Microphone power" in st["name"]]
    assert mic and mic[0]["ok"]
    assert appmod.worker.backend.mic_power()["pair"] == "3-4"   # GET 讀快取,每 5 秒才更新


def test_prepare_refusals(appmod, client):
    s, plan = make_plan(client)
    assert call(client, "POST", "/acqua/api/plans/nope/prepare", {})[0] == 404
    appmod.state.set(running=True)
    try:
        assert call(client, "POST", "/acqua/api/plans/%s/prepare" % plan["id"], {})[0] == 409
    finally:
        appmod.state.set(running=False)
    code, p = call(client, "POST", "/acqua/api/plans/%s/prepare" % plan["id"],
                   {"measurement_object": "No_Such_DUT"})
    assert code == 400 and p["ok"] is False                   # 那一步失敗,講是哪一步


def test_plan_dut_report_in_mock_mode(client):
    s, plan = make_plan(client)
    code, d = call(client, "GET", "/acqua/api/plans/%s/dut" % plan["id"])
    assert code == 200 and d["ok"] and "groups" in d
    assert call(client, "GET", "/acqua/api/plans/nope/dut")[0] == 404


# ── 報告:產生 → 另存 → 已存在要確認 ──────────────────────

def test_report_generate_and_save_as(appmod, client, tmp_path):
    open_project(client)
    code, r = call(client, "POST", "/acqua/api/report", {"filename": "r1.doc"})
    assert code == 200 and r["ok"] and r["size"] > 0 and r["suggest_name"].endswith(".doc")
    src = r["result"]
    dest = str(tmp_path / "out")
    body = {"src": src, "directory": dest, "filename": "final"}
    code, b = call(client, "POST", "/acqua/api/report/save", body)
    assert code == 200 and b["ok"] and os.path.exists(os.path.join(dest, "final.doc"))
    assert not os.path.exists(src)                           # 暫存檔搬走了
    assert appmod.prefs.report_dir() == dest                 # 下次預設存這裡
    # 同名再存一次:要先問
    src2 = call(client, "POST", "/acqua/api/report", {"filename": "r1b.doc"})[1]["result"]
    body2 = dict(body, src=src2)
    code, b = call(client, "POST", "/acqua/api/report/save", body2)
    assert code == 409 and b["exists"] is True and os.path.exists(src2)
    assert call(client, "POST", "/acqua/api/report/save", dict(body2, overwrite=True))[1]["ok"]


@pytest.mark.parametrize("body,why", [
    ({"src": "C:/Windows/win.ini", "directory": "x", "filename": "y"}, "Cannot find"),
    ({"directory": "x", "filename": "y"}, "Cannot find"),
])
def test_report_save_refuses_files_outside_the_stage_folder(client, body, why):
    code, b = call(client, "POST", "/acqua/api/report/save", body)
    assert code == 400 and why in b["error"]


def test_report_save_refuses_a_path_in_the_file_name(appmod, client, tmp_path):
    open_project(client)
    src = call(client, "POST", "/acqua/api/report", {"filename": "r2.doc"})[1]["result"]
    code, b = call(client, "POST", "/acqua/api/report/save",
                   {"src": src, "directory": str(tmp_path), "filename": "..\\evil.doc"})
    assert code == 400 and "path separator" in b["error"]
    code, b = call(client, "POST", "/acqua/api/report/save", {"src": src, "directory": ""})
    assert code == 400


def test_report_reveal_missing_file(client):
    assert call(client, "POST", "/acqua/api/report/reveal", {"path": "Z:/nope/x.doc"})[0] == 400


# ── 接回上次的專案 ────────────────────────────────────

def test_restore_reopens_the_last_project_of_this_database(appmod, client):
    open_project(client)                                     # 記進 prefs
    call(client, "POST", "/acqua/api/connect", {"server": "MOCK", "database": "MOCK_Demo"})
    call(client, "POST", "/acqua/api/refresh-groups")
    code, b = call(client, "POST", "/acqua/api/restore")
    assert code == 200 and b["restored"] is True
    assert b["state"]["measurement_object"] == "DUT_001" and b["state"]["smds"]


def test_restore_on_a_database_never_used(appmod, client):
    call(client, "POST", "/acqua/api/connect", {"server": "MOCK", "database": "Fresh_DB"})
    code, b = call(client, "POST", "/acqua/api/restore")
    assert code == 200 and b["restored"] is False and "not been used" in b["note"]


# ── 其他 ────────────────────────────────────────────

def test_small_endpoints(appmod, client):
    open_project(client)
    assert call(client, "GET", "/acqua/api/status-codes")[1]
    code, ev = call(client, "GET", "/acqua/api/events?since=0")
    assert code == 200 and ev["events"] and ev["seq"] >= ev["events"][-1]["seq"]
    assert call(client, "POST", "/acqua/api/databases", {"server": "MOCK"})[1]["ok"]
    assert call(client, "GET", "/acqua/api/wizard-options")[1]["ok"]
    assert call(client, "POST", "/acqua/api/variables", {})[0] == 400
    assert call(client, "POST", "/acqua/api/variables", {"values": {"DUT_x": "1"}})[1]["ok"]
    assert call(client, "POST", "/acqua/api/values", {})[1]["ok"]
    assert call(client, "GET", "/acqua/api/blocking")[1]["blocking"] is None
    assert call(client, "POST", "/acqua/api/blocking", {})[0] == 400
    code, b = call(client, "POST", "/acqua/api/setup-hold", {"action": "retry"})
    assert code == 409                                         # 沒有在等
    assert call(client, "POST", "/acqua/api/setup-hold", {"action": "dance"})[0] == 400
    assert call(client, "GET", "/acqua/api/mic-power")[1]
    assert call(client, "GET", "/acqua/api/hardware")[1]["ok"]


# ── 系統啟動 → 使用 → 關閉(真的起一個服務行程)────────────────

def test_service_process_starts_serves_and_shuts_down(tmp_path):
    """E2E:`python app.py --backend mock` 起得來、回應得了、/api/shutdown 會讓它結束。"""
    import json
    from urllib.request import Request, urlopen
    port = 5987
    env = dict(os.environ, ACQUA_DATA_DIR=str(tmp_path), ACQUA_IDLE_EXIT="0",
               PYTHONIOENCODING="utf-8")
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "app.py"), "--backend", "mock",
                          "--port", str(port)], cwd=ROOT, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        base = "http://127.0.0.1:%d/acqua" % port
        end = time.time() + 30
        while True:
            try:
                with urlopen(base + "/api/health", timeout=2) as r:
                    health = json.loads(r.read())
                break
            except OSError:
                assert p.poll() is None, p.stdout.read().decode("utf-8", "replace")
                assert time.time() < end, "service did not come up"
                time.sleep(0.3)
        assert health.get("mock") is True
        with urlopen(Request(base + "/api/shutdown", data=b"{}", method="POST",
                             headers={"Content-Type": "application/json"}), timeout=5):
            pass
        assert p.wait(timeout=20) == 0
        assert not os.path.exists(os.path.join(ROOT, "prefs.json.tmp"))
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
