"""ACQUA 測試自動化 —— Flask Web 介面。

啟動:
    python app.py                # 用 config.json(沒有的話用 config.example.json)
    python app.py --backend mock # 強制模擬模式

[!] Flask 執行緒與 COM 執行緒是分開的。這個檔案裡的任何程式碼
   都不可以直接碰 COM 物件 —— 一律透過 worker.submit() 下命令。
"""
import argparse
import csv
import functools
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from typing import Any, Dict

from flask import (Blueprint, Flask, Response, jsonify, render_template,
                   request)
from werkzeug.exceptions import HTTPException

from acqua.labcore import PAIR_LABELS as MIC_PAIR_LABELS
from acqua import env as env_settings
from acqua.crane import local_address_toward, make_crane
from acqua.errors import AcquaError, best_effort
from acqua.context import project_id_of
from acqua.mccreport import MccReports
from acqua.mccsettings import NAME_RULE, MccSettings, parse_host
from acqua.prefs import Prefs
from acqua.runlog import RunLog
from acqua.setupcoord import SetupCoordinator, switches_for_run
from acqua.state import SharedState, attach_logging
from acqua.testplans import TestPlans, carry_switches, source_of, switches_of
from acqua.worker import make_worker

# 主控台預設是 cp950,印到非 CJK 符號會丟 UnicodeEncodeError 把程式打掛。
# 這裡強制 stdout/stderr 走 UTF-8,印不出來的字元退化成 ? 而不是例外。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")   # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass        # 被導向成不是文字主控台的東西(沒有 reconfigure)—— 那就沒有編碼問題

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
#: 執行期資料放哪:計畫(plans/)、prefs.json、mcc_settings.json、runs/、logs/、reports/。
#: 預設就是專案資料夾。ACQUA_DATA_DIR 可以指到別處 —— 自動測試用暫存資料夾,
#: 才不會蓋掉正式的資料(以前 API 測試會覆寫真的 prefs.json,所以一直沒有 API 測試)。
DATA_DIR = os.path.abspath(os.environ.get("ACQUA_DATA_DIR") or BASE_DIR)

app = Flask(__name__)
state = SharedState()
worker = None
config: dict = {}
# 測試計畫存在本地 plans/ 資料夾,不寫回 ACQUA 資料庫
plans = TestPlans(DATA_DIR)
prefs = Prefs(DATA_DIR)
# ⚙ 設定頁:MCC 位址與擺位名稱清單(名稱 = 送給 MCC 的 setup_id)。
# 擺位實際對到哪些軸、怎麼走,只有 MCC 知道 —— 見 acqua/setupcoord.py。
mcc_settings = MccSettings(DATA_DIR)
#: MCC 送回來的回報(先只記進 logs/mcc_reports.md,見 acqua/mccreport.py)
mcc_reports = MccReports(DATA_DIR)
#: 機構橋接。由 start_services() 建起來(import 時就連線會讓 `python -c "import app"`
#: 也去打網路);⚙ 設定頁改了 MCC 位址就重建(_rebuild_bridge)。
bridge = None
#: 這個服務自己的 port —— 組 MCC 回報網址用。start_services() 讀完設定才知道。
_web: Dict[str, Any] = {"port": 5000, "host": "127.0.0.1"}
#: 擺位協調:Plan 的切換點 -> 叫 MCC 換擺位。橋接與逾時在 start_services() 接上。
setup_coord = SetupCoordinator(state)

#: 最後一次收到請求的時間。閒置退出用 —— 見 _idle_watchdog。
_last_seen = [time.monotonic()]


@app.before_request
def _mark_seen():
    _last_seen[0] = time.monotonic()


# ACQUA 測試自動化整組掛在 /acqua 底下 —— 頁面與 API 都是。
# 好處:網址一看就知道屬於哪個子系統,以後要再加別的模組也不會打架。
acqua_bp = Blueprint("acqua", __name__, url_prefix="/acqua")


# ── 錯誤:全部路由同一套(分類見 acqua/errors.py)───────────
@app.errorhandler(AcquaError)
def _known_error(exc):
    """已知類型的錯誤 → {ok: false, error} + 它自己的狀態碼(400 / 404 / 409 / 502)。"""
    return jsonify(ok=False, error=str(exc)), exc.http_status


@app.errorhandler(Exception)
def _unexpected_error(exc):
    """沒預期的例外 → JSON 500 帶錯誤編號;同一個編號與 traceback 記進日誌。

    以前回的是 Flask 的 HTML 錯誤頁,前端只會顯示「Response was not valid JSON」,
    日誌裡也沒有對得起來的線索。404 / 405 這類 HTTP 錯誤照 Flask 原本的處理。
    """
    if isinstance(exc, HTTPException):
        return exc
    ref = uuid.uuid4().hex[:8]
    state.log("✗ Unexpected error [%s] %s %s: %s: %s" % (
        ref, request.method, request.path, type(exc).__name__, exc), "error")
    state.log(traceback.format_exc(), "error")
    return jsonify(ok=False, ref=ref,
                   error="Internal error [%s]: %s - see the log" % (ref, exc)), 500


# ── 設定 ────────────────────────────────────────────
class StepRunner:
    """依序執行一串 worker 命令,並記下每一步的成敗。

    用途:把 ACQUA 帶到某個位置(換庫 → 開專案 → 選 MO → 載入測項)。
    這種流程的重點不是「成功了沒」,而是**卡在哪一步、為什麼** ——
    所以每一步都留下 {name, ok, detail},直接回給前端逐條顯示。
    """

    def __init__(self, worker, log_prefix=""):
        self._worker = worker
        self._prefix = log_prefix
        self.steps = []

    def run(self, name, command, timeout=300, **kwargs):
        """送一個 worker 命令並等它完成。回傳成功與否,不丟例外。"""
        try:
            self._worker.submit(command, **kwargs).wait(timeout=timeout)
            self.steps.append({"name": name, "ok": True})
            return True
        except Exception as exc:                            # noqa: BLE001
            self.steps.append({"name": name, "ok": False,
                               "detail": str(exc)[:200]})
            if self._prefix:
                state.log(f"{self._prefix} {name} failed: {exc}", "warn")
            return False

    def note(self, name, detail=""):
        """記一個不需要送命令的步驟(例如「對應測項 3/3」)。"""
        self.steps.append({"name": name, "ok": True, "detail": detail})

    def fail(self, name, detail):
        self.steps.append({"name": name, "ok": False, "detail": str(detail)[:200]})

    @property
    def done(self):
        return [s["name"] for s in self.steps if s["ok"]]

    def bail(self, **extra):
        """中途失敗時的統一回應。"""
        return jsonify(ok=False, steps=self.steps,
                       state=state.snapshot(), **extra), 400


def _worker_problem():
    """工作執行緒能不能用。不能 → (JSON 回應, 狀態碼);能 → None。

    碰到工作執行緒的路由一律走這一支(_cmd 與 @_needs_worker)。以前每支路由各寫
    一份 `if worker is None`,/api/cancel 漏了 —— 服務還在啟動時按 Stop 會回 500。
    """
    if worker is None or not worker.ready.is_set():
        return jsonify(ok=False, error="Worker thread is not ready"), 503
    if worker.init_error:
        return jsonify(ok=False, error=f"Backend initialisation failed: {worker.init_error}"), 500
    return None


def _needs_worker(fn):
    """路由裝飾器:工作執行緒不能用就直接回 _worker_problem() 的結果。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return _worker_problem() or fn(*args, **kwargs)
    return wrapper


def _cmd(_cmd_name, timeout=600, **kwargs):
    """下命令並等待結果,統一轉成 JSON 回應。

    第一個參數刻意加底線前綴 —— 指令的 kwargs 裡本來就可能有 name
    (例如切換硬體設定),同名會撞成 TypeError。
    """
    problem = _worker_problem()
    if problem:
        return problem
    try:
        result = worker.submit(_cmd_name, **kwargs).wait(timeout=timeout)
        return jsonify(ok=True, result=result, state=state.snapshot())
    except Exception as exc:                            # noqa: BLE001
        return jsonify(ok=False, error=str(exc), state=state.snapshot()), 400


# ── 首頁 ────────────────────────────────────────────
@app.route("/")
def home():
    """入口頁 —— 四張卡,分別進到各個子系統。"""
    return render_template("home.html")


# ── ACQUA 測試自動化(全部在 /acqua 底下)──────────────
@acqua_bp.route("/")
def index():
    return render_template("index.html", config=config)


# ── 擺位 ─────────────────────────────────────────
#
# 這邊只有擺位**名稱**(⚙ 設定頁),不看位置 —— 名稱對到哪些軸由 MCC 決定:
#   /api/setups            放切換點時的下拉選單(⚙ 設定頁的清單)
#   /api/setup-preflight   按下 Run 時,序列用到的每個擺位:在清單裡嗎?再問 MCC 一次
#   /api/setup-hold        換擺位失敗、序列停住時,網頁按 Retry / Skip
def _no_bridge():
    """bridge 是 main() 建的(位址要等 config 讀完才知道)。

    有人用 `flask run` 之類的方式跳過 main() 起服務時,這幾支都會爆
    AttributeError: 'NoneType' —— 那看起來像程式壞了,其實是沒照
    app.py 的入口起。回一個講得清楚的 503,照 _cmd() 檢查 worker 的做法。
    """
    return jsonify(ok=False,
                   error="Crane bridge is not initialised - start the service "
                         "with `python app.py` (not `flask run`)"), 503


@acqua_bp.route("/api/setups")
def api_setups():
    """[*] ⚙ 設定頁的擺位名稱清單 —— 放切換點時的下拉選單只列這些。

    id 跟 name 一樣(名稱就是送給 MCC 的 setup_id)。不排 COM 佇列 ——
    量測正在跑的時候也要能編輯下一個 Plan。
    """
    return jsonify(ok=True, kind=bridge.kind if bridge else None,
                   setups=[{"id": x["name"], "name": x["name"], "note": x["note"]}
                           for x in mcc_settings.setups()])


def _report_url() -> str:
    """MCC 走完要打的回報網址:這台電腦「往 MCC 那邊」的 IP + 本服務的 port。"""
    m = mcc_settings.load()["mcc"]
    if not m["host"]:
        return ""
    ip = local_address_toward(m["host"], m["port"])
    return "http://%s:%d/acqua/api/mcc/report" % (ip, _web["port"]) if ip else ""


def _rebuild_bridge():
    """照 ⚙ 設定頁現在的 MCC 位址建橋接(空的 = 模擬)。啟動時與存設定後呼叫。"""
    global bridge
    bridge = make_crane(mcc_settings.base_url(), mcc_settings.token(),
                        log=state.log, report_url=_report_url)
    setup_coord.bridge = bridge
    state.set(crane_kind=bridge.kind)
    return bridge


@acqua_bp.route("/api/setup-preflight", methods=["POST"])
def api_setup_preflight():
    """[*] 開跑前:序列裡每個 Plan 用到的每個擺位,都叫 MCC 檢查一次(什麼都不動)。

    {plan_ids: [...]} -> {ok, kind, setups: [{id, name, used_by, ok, error}]}

    為什麼每個擺位都問:MCC 會看整個房間(裝置在不在線、有沒有歸位、
    行程、順序會不會撞)。跑到第三個小時才在第 5 個切換點被擋下來,
    人早就走了 —— 所以按下 Run 的那一刻就全部問完,有一個不行就不開跑。

    連不到 MCC 也算不行。mock 模式一律通過(畫面會標示機構為模擬)。
    """
    if bridge is None:
        return _no_bridge()
    body = request.get_json(silent=True) or {}
    wanted, order = {}, []
    for pid in body.get("plan_ids") or []:
        plan = plans.load(str(pid))
        if plan is None:
            continue
        for it in plan.get("items") or []:
            sw = it.get("setup") if isinstance(it, dict) else None
            if not (isinstance(sw, dict) and sw.get("id")):
                continue
            sid = str(sw["id"])
            if sid not in wanted:
                wanted[sid] = {"id": sid, "name": sw.get("name") or sid, "used_by": []}
                order.append(sid)
            title = plan.get("title") or pid
            if title not in wanted[sid]["used_by"]:
                wanted[sid]["used_by"].append(title)
    # 先看 ⚙ 設定頁的清單:不在清單裡的(被刪掉、或舊計畫的 mock-a…)不用問 MCC 就不行
    local_bad, ask = [], []
    for k in order:
        hit = mcc_settings.find(k)
        if hit is None:
            local_bad.append(dict(wanted[k], ok=False,
                                  error="Not in the setup list - add it in ⚙ Settings, "
                                        "or pick another setup in the plan"))
        else:
            ask.append(dict(wanted[k], id=hit["name"], name=hit["name"]))
    results = local_bad + setup_coord.preflight(ask)
    ok = all(r["ok"] for r in results)
    if results:
        state.log("Pre-run setup check: %d setup(s), %s" % (
            len(results), "all OK" if ok else
            "%d not OK" % sum(1 for r in results if not r["ok"])),
            "info" if ok else "warn")
    return jsonify(ok=ok, kind=bridge.kind, setups=results)


@acqua_bp.route("/api/setup-hold", methods=["POST"])
def api_setup_hold():
    """[*] 換擺位失敗、序列停在某一筆前面時的回覆:{action: "retry" | "skip"}。

    要中止就照常打 /api/cancel。**不排 COM 佇列** —— 工作執行緒正停在那裡等這個回覆。
    """
    body = request.get_json(silent=True) or {}
    action = str(body.get("action") or "").strip().lower()
    try:
        ok = setup_coord.answer(action)
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    if not ok:
        return jsonify(ok=False, error="Nothing is waiting for a setup answer"), 409
    state.log("    → " + ("Retry: sending it again" if action == "retry"
                           else "Skip: this segment is measured at the current position"))
    return jsonify(ok=True)


# ── ⚙ 設定頁:MCC 位址、擺位名稱、MCC 回報 ─────────────
@acqua_bp.route("/settings")
def settings_page():
    """[*] ⚙ 設定頁。"""
    return render_template("settings.html")


def _settings_view():
    """設定頁要的一切。token 不回傳,只講有沒有設。"""
    d = mcc_settings.load()
    used = {}                                   # 小寫名稱 → {id: 計畫裡的寫法, used_by: [計畫]}
    for p in plans.list():
        full = plans.load(p["id"]) or {}
        for it in full.get("items") or []:
            sw = it.get("setup") if isinstance(it, dict) else None
            if isinstance(sw, dict) and sw.get("id"):
                # 舊計畫存的 id 可能是 mock-a、name 是 mock-A —— 名稱才是使用者看到的寫法
                shown = str(sw.get("name") or sw["id"])
                u = used.setdefault(str(sw["id"]).lower(), {"id": shown, "used_by": []})
                if full.get("title") not in u["used_by"]:
                    u["used_by"].append(full.get("title"))
    known = {x["name"].lower() for x in d["setups"]}
    return {"mcc": {"host": d["mcc"]["host"], "port": d["mcc"]["port"],
                    "has_token": bool(d["mcc"]["token"])},
            "kind": bridge.kind if bridge else None,
            "setups": [dict(x, used_by=(used.get(x["name"].lower()) or {}).get("used_by", []))
                       for x in d["setups"]],
            # 計畫裡用到、清單裡卻沒有的(舊計畫的 mock-a、被刪掉的)
            "orphans": sorted((u for k, u in used.items() if k not in known),
                              key=lambda x: x["id"].lower()),
            "name_rule": NAME_RULE,
            "report_url": _report_url(),
            "listens_local_only": _web["host"] in ("127.0.0.1", "localhost", "::1"),
            "reports": mcc_reports.recent()[:20],
            "reports_file": os.path.relpath(mcc_reports.path, DATA_DIR)}


@acqua_bp.route("/api/settings")
def api_settings():
    return jsonify(ok=True, **_settings_view())


@acqua_bp.route("/api/settings/mcc", methods=["POST"])
def api_settings_mcc():
    """[*] 存 MCC 位址:{host, port, token?}。token 不給 = 不動;"" = 清掉。立刻生效。"""
    if state.snapshot().get("running"):
        return jsonify(ok=False, error="A run is in progress - change the MCC address after it ends"), 409
    body = request.get_json(silent=True) or {}
    try:
        m = mcc_settings.set_mcc(body.get("host"), body.get("port"), body.get("token"))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    _rebuild_bridge()
    state.log("⚙ MCC address: %s" % ("http://%s:%d" % (m["host"], m["port"]) if m["host"]
                                 else "(empty - setup switches are simulated)"))
    return jsonify(ok=True, **_settings_view())


@acqua_bp.route("/api/settings/mcc/test", methods=["POST"])
def api_settings_mcc_test():
    """[*] Test connection:GET <MCC>/api/health。什麼都不動、什麼都不存。

    body 有 host → 測「欄位裡打的」位址(還沒按 Save 也能先測;token 沒打就用存著的);
    body 沒有 host → 測已存的位址(現在換擺位真正會用的那個)。
    """
    body = request.get_json(silent=True) or {}
    if "host" not in body:
        ok, detail = bridge.ping() if bridge else (False, "Crane bridge is not initialised")
        return jsonify(ok=True, reachable=ok, detail=detail, kind=bridge.kind if bridge else None)
    try:
        host, port = parse_host(body.get("host"), body.get("port"))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    if not host:
        return jsonify(ok=True, reachable=False, kind="mock",
                       detail="No address entered - type the MCC's IP address first")
    probe = make_crane("http://%s:%d" % (host, port),
                       str(body.get("token") or "").strip() or mcc_settings.token())
    ok, detail = probe.ping()
    return jsonify(ok=True, reachable=ok, detail="http://%s:%d - %s" % (host, port, detail),
                   kind=probe.kind)


@acqua_bp.route("/api/settings/setups", methods=["POST"])
def api_settings_setups_add():
    """[*] 加一個擺位名稱:{name, note?}。名稱規則見 acqua/mccsettings.py。"""
    body = request.get_json(silent=True) or {}
    try:
        x = mcc_settings.add_setup(str(body.get("name") or ""), body.get("note") or "")
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    state.log("⚙ Setup added: %s" % x["name"])
    return jsonify(ok=True, **_settings_view())


@acqua_bp.route("/api/settings/setups/<name>", methods=["POST", "DELETE"])
def api_settings_setup_one(name):
    """[*] POST {note} 改備註;DELETE 從清單拿掉(用到它的計畫開跑前會被擋下)。"""
    if request.method == "DELETE":
        if not mcc_settings.remove_setup(name):
            return jsonify(ok=False, error="Not in the list"), 404
        state.log("⚙ Setup removed: %s" % name)
    else:
        try:
            mcc_settings.set_note(name, (request.get_json(silent=True) or {}).get("note"))
        except KeyError:
            return jsonify(ok=False, error="Not in the list"), 404
    return jsonify(ok=True, **_settings_view())


@acqua_bp.route("/api/mcc/report", methods=["POST"])
def api_mcc_report():
    """MCC → 這裡:作業的結果回報(docs/MCC_MOTION_API.md §5)。

    **目前只記進 logs/mcc_reports.md**,換擺位成不成功仍以輪詢為準。
    ⚙ 設定頁有設 token 時,MCC 要帶同一個 `Authorization: Bearer <token>`。
    """
    token = mcc_settings.token()
    if token and request.headers.get("Authorization") != "Bearer " + token:
        return jsonify(status="error", error="bad token"), 401
    try:
        r = mcc_reports.record(request.get_json(silent=True), source=request.remote_addr)
    except ValueError as exc:
        return jsonify(status="error", error=str(exc)), 400
    state.log("    [MCC report] %s → %s%s" % (r["setup_id"], r["state"],
                                          (": " + r["error"]) if r["error"] else ""),
              "warn" if r["state"] in ("error", "aborted") else "info")
    return jsonify(status="success", recorded=True)


# ── 狀態與事件串流 ───────────────────────────────────
@acqua_bp.route("/plans")
def plans_page():
    """[*] 測試計畫頁 —— 勾選幾個已建立的計畫,依序執行。

    刻意跟 /acqua 分開:那一頁是「挑測項馬上跑」,這一頁是
    「把存好的幾批排成佇列」。兩件事的節奏差很多,混在一頁會互相干擾。
    """
    return render_template("plans.html")


@acqua_bp.route("/api/status")
def api_status():
    return jsonify(state.snapshot())


@acqua_bp.route("/api/events")
def api_events():
    """[*] 非串流版的事件查詢 —— 給輪詢用。

    SSE 只是加速用的;真正保證畫面會更新的是前端每 2 秒打這支。
    這樣 SSE 斷線、被 proxy 擋掉、瀏覽器限制連線數的時候都不會瞎掉。
    """
    since = int(request.args.get("since", 0))
    evs = state.events_since(since)
    return jsonify(events=evs, seq=(evs[-1]["seq"] if evs else since))


@acqua_bp.route("/api/stream")
def api_stream():
    """Server-Sent Events —— 低延遲推播。

    [!] 曾經的 bug:原本在 generate() 裡面讀 request.args。
       產生器是「回傳 Response 之後」才被迭代的,那時 Flask 的 request context
       已經銷毀,會丟 RuntimeError: Working outside of request context,
       整條 SSE 回 500 → 前端完全收不到更新。
       修法:在 view function 裡先把值讀出來,用閉包帶進產生器。
    """
    since = int(request.args.get("since", 0))       # ← context 還在時先讀

    def generate(last):
        idle = 0
        while True:
            events = state.events_since(last)
            if events:
                last = events[-1]["seq"]
                for ev in events:
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                idle = 0
            else:
                idle += 1
                if idle >= 20:                          # 約 10 秒送一次 keepalive
                    yield ": keepalive\n\n"
                    idle = 0
            time.sleep(0.5)

    return Response(generate(since), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ── 操作 ────────────────────────────────────────────
@acqua_bp.route("/api/connect", methods=["POST"])
def api_connect():
    body = request.get_json(silent=True) or {}
    db = config.get("database", {})
    return _cmd("connect", timeout=300,
                server=body.get("server") or db.get("server", ""),
                database=body.get("database") or db.get("name", ""),
                win_auth=bool(body.get("win_auth", db.get("use_windows_auth", True))),
                username=body.get("username") or db.get("username", ""),
                password=body.get("password") or db.get("password", ""))


@acqua_bp.route("/api/databases", methods=["POST"])
def api_databases():
    """列出 SQL Server 上的資料庫,讓 UI 做成下拉選單。"""
    body = request.get_json(silent=True) or {}
    return _cmd("list_databases", timeout=120,
                server=body.get("server") or config.get("database", {}).get("server", ""))


@acqua_bp.route("/api/restore", methods=["POST"])
@_needs_worker
def api_restore():
    """換庫之後把上次在這個資料庫用的專案 / 量測物件 / 測項接回來。

    換資料庫會把繫於舊上下文的東西全部作廢(見 acqua/context.py)—— 那是
    對的,但作廢不該讓使用者每次重點四遍。所以記住「這個庫上次用什麼」,
    連上就接回去。

    接回去的每一步都重新驗證:專案不在了、MO 不見了就跳過那一步並說明,
    絕不硬套 —— 記的是標題(意圖),不是 row_id。
    """
    s = state.snapshot()
    want = prefs.recall(s.get("server"), s.get("database"))
    r = StepRunner(worker, "[restore]")

    if not want.get("project"):
        return jsonify(ok=True, restored=False,
                       note="This database has not been used yet — pick a project once and it will be remembered",
                       steps=r.steps, state=state.snapshot())

    # 專案還在不在?不在就不要嘗試,直接說清楚
    groups = {g["name"]: set(g["projects"]) for g in (s.get("project_groups") or [])}
    grp, proj = want.get("group"), want["project"]
    if proj not in groups.get(grp, set()):
        hit = next((g for g, ps in groups.items() if proj in ps), None)
        if hit is None:
            return jsonify(ok=True, restored=False,
                           note=f"The last project \"{proj}\" is no longer in this database",
                           steps=r.steps, state=state.snapshot())
        grp = hit                                # 群組換了名字,專案還在

    if not r.run(f"Open project {proj}", "open_project", group=grp, project=proj):
        return jsonify(ok=True, restored=False, steps=r.steps,
                       state=state.snapshot())

    if want.get("mo"):
        r.run(f"Select DUT {want['mo']}", "select_mo",
              timeout=120, title=want["mo"], create_if_missing=False)
    r.run("Load items", "list_smds", timeout=180, search="")

    state.log("[restore] " + (", ".join(r.done) if r.done else "nothing to restore"))
    return jsonify(ok=True, restored=bool(r.done), steps=r.steps,
                   state=state.snapshot())


@acqua_bp.route("/api/refresh-groups", methods=["POST"])
def api_refresh_groups():
    return _cmd("refresh_groups", timeout=120)


@acqua_bp.route("/api/open-project", methods=["POST"])
def api_open_project():
    body = request.get_json(silent=True) or {}
    group, project = body.get("group", ""), body.get("project", "")
    resp = _cmd("open_project", timeout=300, group=group, project=project)
    if not isinstance(resp, tuple):          # tuple = 失敗(response, status)
        s = state.snapshot()
        prefs.remember(s.get("server"), s.get("database"),
                       group=group, project=project)
    return resp


@acqua_bp.route("/api/select-mo", methods=["POST"])
def api_select_mo():
    body = request.get_json(silent=True) or {}
    target = config.get("target", {})
    title = body.get("title") or target.get("measurement_object", "")
    if not title:
        return jsonify(ok=False, error="Select a measurement object first"), 400
    # 前端給的名稱一律來自下拉選單(既有的),所以不嘗試建立 ——
    # ACQUA 的 AddMeasurementObject 實測回 -1 不動作,詳見 backend_com。
    resp = _cmd("select_mo", timeout=120, title=title, create_if_missing=False)

    # 只有選定成功才寫 metadata(_cmd 失敗時回傳的是 (response, status_code) 的 tuple)
    if isinstance(resp, tuple):
        return resp

    meta = {k: v for k, v in (config.get("metadata") or {}).items()
            if not k.startswith("_") and v}
    meta.update(body.get("metadata") or {})
    if meta:
        # metadata 寫入失敗不該擋住主流程(worker 也會記下命令失敗的細節)
        with best_effort("write the DUT metadata"):
            worker.submit("write_metadata", props=meta).wait(timeout=60)

    s = state.snapshot()
    prefs.remember(s.get("server"), s.get("database"), mo=title)
    return resp


@acqua_bp.route("/api/list-smds", methods=["POST"])
def api_list_smds():
    body = request.get_json(silent=True) or {}
    return _cmd("list_smds", timeout=180, search=body.get("search", ""))


@acqua_bp.route("/api/variables", methods=["GET"])
def api_variables_get():
    return _cmd("list_variables", timeout=120)


@acqua_bp.route("/api/variables", methods=["POST"])
def api_variables_set():
    """[*] 現在就把 DUT 屬性寫進 ACQUA(不跑任何測項)。

    平常不需要按 —— /api/run 開跑前會自動寫。這支留給「只想更新 ACQUA
    裡的變數,之後在 ACQUA 自己操作」的情況。
    """
    body = request.get_json(silent=True) or {}
    values = body.get("values") or {}
    if not values:
        return jsonify(ok=False, error="No variables given"), 400
    # 跟開跑前走同一條路:同樣的規則、同樣讀回比對
    return _cmd("apply_dut_props", timeout=180, values=values)


@acqua_bp.route("/api/last-run")
def api_last_run():
    """[*] 上次有沒有跑到一半?頁面載入時會問這個。

    回傳 null 代表沒有未完成的執行。
    """
    if state.runlog is None:
        return jsonify(None)
    return jsonify(state.runlog.unfinished())


@acqua_bp.route("/api/last-run/dismiss", methods=["POST"])
def api_last_run_dismiss():
    """使用者選擇不續跑 —— 把紀錄清掉,下次不要再問。"""
    if state.runlog:
        state.runlog.clear()
    return jsonify(ok=True)


@acqua_bp.route("/api/predict", methods=["POST"])
def api_predict():
    """[*] 事前預覽:這組變數會跑哪些測項?完全不啟動量測。"""
    body = request.get_json(silent=True) or {}
    return _cmd("predict_run_set", timeout=180,
                variables=body.get("variables") or {})


def _unknown_setups(switches) -> list:
    """送來的切換點裡,不在 ⚙ 設定頁清單上的擺位名稱(排序、去重)。"""
    out = set()
    for sw in switches or []:
        if isinstance(sw, dict) and sw.get("setup_id") and not mcc_settings.find(sw["setup_id"]):
            out.add(str(sw.get("setup_name") or sw["setup_id"]))
    return sorted(out)


@acqua_bp.route("/api/run", methods=["POST"])
@_needs_worker
def api_run():
    """[*] 唯一的執行入口:逐項送出勾選的測項。

    為什麼只有這一種
    ────────────────
    另一條路(StartMeasurements 整批)**沒辦法排除任何項目** —— ACQUA
    自己決定跑什麼,所以「DUT & Measurement Wizard」這類互動精靈一定會
    跳出來等人操作,使用者就得守在旁邊。

    逐項模式可以事前排除那些項目,才有辦法「按下開始就走人」。
    附帶好處:中止是真的能停(不送下一筆就結束了)。
    """
    body = request.get_json(silent=True) or {}

    if state.running:
        return jsonify(ok=False, error="A run is already in progress"), 409

    row_ids = [int(r) for r in (body.get("row_ids") or [])]
    if not row_ids:
        return jsonify(ok=False, error="Nothing selected"), 400

    # ⭐ 呼叫端要聲明「我是在哪個上下文挑的」,不一致就拒絕。
    #
    #    為什麼不能只靠「這些 id 存在於目前專案」:實測 2026-08-21,
    #    51_MS_Teams_Rev05_SP2 的 2443 是 Info 類測項,
    #    ACQUA_auto_v2026Aug 的 2443 是 3QUEST 分析 —— 兩邊都存在,
    #    存在性檢查完全擋不住,但跑起來是完全不同的東西。
    #    ctx 比對是唯一能抓到這種重疊的方法。
    want_ctx = body.get("ctx")
    cur_ctx = state.snapshot().get("ctx")
    if want_ctx and cur_ctx and want_ctx != cur_ctx:
        return jsonify(
            ok=False,
            error=("These items were picked in another project/database (%s), "
                   "now it is %s. Reload the items and tick them again." % (want_ctx, cur_ctx))), 409

    # ⚠️ 前置條件要在這裡擋掉。
    #    worker.submit 是射後不理 —— 不先檢查的話,run_smds 就算第一行
    #    就丟「尚未選定量測物件」,這支 API 還是會回 ok,前端就永遠停在
    #    「ACQUA 準備中…」,錯誤只進 log 沒人看到。
    s = state.snapshot()
    if not s.get("open_project"):
        return jsonify(ok=False, error="No project open"), 400
    if not s.get("measurement_object"):
        return jsonify(ok=False,
                       error="No measurement object selected"), 400

    # ⭐ 歸屬驗證要同步做完再送 —— 這批 row_id 真的屬於目前這個專案嗎?
    #    跨資料庫的 idTreeItem 必然重疊,送錯不會報錯,只會安靜地跑到
    #    別的測項。詳見 acqua/context.py。
    try:
        worker.submit("check_rows", row_ids=row_ids).wait(timeout=60)
    except Exception as exc:                                # noqa: BLE001
        return jsonify(ok=False, error=str(exc)), 409

    # ⭐ ACQUA 要是乾淨的才開跑:開著一個錯誤對話框(實測有 'Access violation')
    #    或上一輪留下的提示 / 精靈,代表 ACQUA 的狀態可疑,帶著它跑出來的結果
    #    不能信。序列的每一步也走這裡,所以兩個計畫之間殘留的視窗一樣擋得住。
    left = worker.leftover_windows()
    if left:
        return jsonify(
            ok=False, leftover_windows=left,
            error="ACQUA has a window open that needs attention - deal with it in "
                  "ACQUA first: " + "; ".join(
                      "[%s] %s" % (w["cls"], w["title"])
                      + (" - %s" % w["message"][:120] if w.get("message") else "")
                      for w in left)), 409

    # ⭐ 會拒絕開跑的檢查**全部在動到任何東西之前**做完(擺位名稱、硬體設定名稱)。
    #    以前硬體設定名稱不對是在 DUT 屬性已經寫進 ACQUA、擺位協調已經重設之後
    #    才回 409 —— 拒絕了卻留下改過的狀態。
    unknown = _unknown_setups(body.get("switches"))
    if unknown:
        return jsonify(ok=False, error="Setup(s) not in the ⚙ Settings list: %s - nothing was run."
                       % ", ".join(unknown)), 409
    from acqua import hwplan
    try:
        hw_map = hwplan.clean(body.get("hardware"))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    hw_overview = None
    if hw_map:
        try:
            hw_overview = worker.submit("hardware_overview").wait(timeout=60)
        except Exception as exc:                            # noqa: BLE001
            return jsonify(ok=False, error="Could not read ACQUA's hardware "
                                           "settings - nothing was run: %s" % exc), 409
        bad = hwplan.unknown_names(hw_map, hw_overview.get("available"))
        if bad:
            return jsonify(ok=False, error=(
                "This plan uses hardware setting(s) ACQUA does not have: %s - "
                "nothing was run. Fix them in the plan editor." % ", ".join(bad))), 409
    variables = body.get("variables") or {}
    if not isinstance(variables, dict):
        return jsonify(ok=False, error="variables must be an object"), 400

    # ⭐ DUT 屬性(精靈的答案)先寫進 ACQUA,讀回來比對過才開跑。
    #    精靈測項被排除了,不寫的話 ACQUA 用的是上一台受測物留下的值,
    #    而且不會報錯。單次執行與序列的每一步都走這裡。
    #    沒給 = 不動 ACQUA 的變數(舊計畫沒存 DUT 屬性)。
    if variables:
        try:
            worker.submit("apply_dut_props", values=variables).wait(timeout=180)
        except Exception as exc:                            # noqa: BLE001
            return jsonify(ok=False, error="DUT properties could not be written "
                                           "to ACQUA - nothing was run: %s" % exc), 409
    else:
        state.log("DUT properties: none given for this batch - ACQUA keeps its current values")

    # ⭐ 照 ACQUA **現在**的變數檢查這一批(實測:逐項送也會評估條件,
    #    擋下來時開對話框停住 —— 見 acqua/condeval.py 的 run_check):
    #      要用的 DUT 屬性沒設     → 不送,講清楚缺哪個(= 對話框按「跳过该测试」)
    #      條件說這一筆不跑        → 不送(送了 ACQUA 也只會開錯誤對話框)
    #      要用的量測值還沒產生    → 只警告(同一批前面的測項可能會產生)
    #    以前缺 DUT 屬性是整批拒絕開跑 —— 序列跑到半夜第三步才被拒,前兩步白跑。
    try:
        chk = worker.submit("precheck_run", row_ids=row_ids).wait(timeout=180)
    except Exception as exc:                                # noqa: BLE001
        return jsonify(ok=False, error="Pre-run check failed: %s" % exc), 409
    for v, titles in sorted((chk.get("missing_settable") or {}).items()):
        state.log("⚠️ DUT property %s is not set - %d item(s) that need it are not sent (e.g. %s)"
                  % (v, len(titles), titles[0]), "warn")
    for v, titles in sorted((chk.get("missing_measured") or {}).items()):
        state.log("⚠️ %d item(s) have conditions on the measured value %s, which ACQUA does not have yet - "
                  "if no earlier item in this batch produces it, ACQUA will stop with a dialog (e.g. %s)"
                  % (len(titles), v, titles[0]), "warn")
    asked = list(row_ids)                    # 排除之前的順序 —— 切換點要靠它往下移
    excluded = chk.get("excluded") or []
    if excluded:
        gone = {x["row_id"] for x in excluded}
        row_ids = [r for r in row_ids if r not in gone]
        state.log("%d item(s) not sent (ACQUA's conditions would skip them, or a DUT property they need is missing):"
                  % len(excluded), "warn")
        for x in excluded:
            state.log("    %s %s - %s" % (x.get("number") or "", x["title"], x["why"]), "warn")
        if not row_ids:
            return jsonify(ok=False, excluded=excluded, error=(
                "None of these items is for this DUT - ACQUA's conditions exclude all "
                "of them with the current DUT properties.")), 409

    # 這一批的名稱 —— 會變成每筆結果在 ACQUA 裡的 Description
    # (實測:同一批的每一筆都拿到同一個字串,見 backend_com.run_smds)
    comment = str(body.get("comment") or "").strip()[:250]

    state.set(blocking_window=None)
    # 擺位:Plan 的切換點(/api/plans/<id>/prepare 已經對回這一輪的 row_id)。
    # 順序照送來的,不重排 —— 切換點是人放的,重排就對不上了。
    # 掛著切換點的那一筆被條件排除時,切換點移到下一筆真的會送的 ——
    # 丟掉的話,後面整段會在錯的擺位量。
    switches = {}
    keep = set(row_ids)
    for sw in body.get("switches") or []:
        try:
            rid = int(sw.get("row_id"))
        except (TypeError, ValueError):
            continue
        if rid not in asked or not sw.get("setup_id"):
            continue
        nxt = next((r for r in asked[asked.index(rid):] if r in keep), None)
        if nxt is None:
            state.log("⚠️ Every item after the setup switch '%s' is excluded by conditions - no switch" % (
                sw.get("setup_name") or sw["setup_id"]), "warn")
            continue
        name = mcc_settings.find(sw["setup_id"])["name"]       # 上面驗過一定在清單裡
        switches[nxt] = {"id": name, "name": name}             # 照清單的寫法送給 MCC
    setup_coord.begin(switches)

    # 硬體設定(以 MMD 為單位,見 acqua/hwplan.py):跨進要換的資料夾就切。
    #   計畫指定了 ACQUA 裡沒有的名稱 → 整批不開跑(這是設定錯,過夜跑下去全部白量)
    #   資料夾在 ACQUA 裡自己指定了 → ACQUA 用它自己的,我們不切,講清楚
    hw_switches = {}
    if hw_map:
        by_id = {s["row_id"]: s for s in (state.smds or [])}
        hw_switches, ignored = hwplan.switch_points(
            [by_id[r] for r in row_ids if r in by_id], hw_map, hw_overview.get("acqua_own"))
        for x in ignored:
            state.log("⚠️ Folder '%s' has its own hardware setting '%s' in ACQUA and ACQUA uses it - "
                      "the plan's '%s' does not apply" % (x["path"], x["acqua"], x["wanted"]), "warn")

    cmd = worker.submit("run_smds", row_ids=row_ids, comment=comment,
                        hardware=hw_switches)

    # 給它一下下,萬一一送出就失敗,直接把錯誤回給前端而不是讓它空等
    try:
        cmd.wait(timeout=1.5)
    except TimeoutError:
        pass                                                # 還在跑 = 正常
    except Exception as exc:                                # noqa: BLE001
        return jsonify(ok=False, error=str(exc)), 400

    return jsonify(ok=True, queued=len(row_ids), excluded=excluded)


@acqua_bp.route("/api/health")
def api_health():
    """開頁前的就緒檢查。**不排進工作佇列。**

    量測跑起來時佇列是塞住的,而那正是最需要知道「服務還活著嗎」的時候。
    所以只讀已經記錄下來的狀態,不主動去碰 COM。

    三個層層遞進的訊號:
        licence_service  Sentinel LDK 在不在(dongle 拔掉時它還是在,
                         所以只是必要條件)
        acqua_process    ACQUA 開著沒
        com              **決定性的一項** —— 真的碰得到 ACQUA。
                         授權或 dongle 有問題時 COM 一定失敗。

    每一項都附「怎麼修」,因為看到這個畫面的人通常正卡住。
    """
    import subprocess
    import time as _t

    checks = []

    def add(key, ok, detail, fix=""):
        checks.append({"key": key, "ok": bool(ok), "detail": detail, "fix": fix})

    # ⚠️ `ready` 是啟動時設一次的閂鎖 —— 執行緒死了它照樣是 True。
    #    活性要看 is_alive()。
    alive_thread = bool(worker and worker.is_alive())
    ready = bool(worker and worker.ready.is_set())
    init_err = str(worker.init_error)[:160] if (worker and worker.init_error) else ""
    busy_cmd = worker.running_command() if worker else None
    add("worker", alive_thread and ready and not init_err,
        ("running: %s" % busy_cmd) if busy_cmd
        else ("idle" if (alive_thread and ready) else "thread not alive"),
        init_err or ("The worker thread died - restart the service."
                     if not alive_thread else ""))

    snap = state.snapshot()
    if snap.get("backend") != "com":
        add("acqua", True, "mock backend — ACQUA not needed")
        return jsonify(ok=all(c["ok"] for c in checks), mock=True,
                       checks=checks, state=snap)

    def probe(cmd, needle, timeout=8):
        try:
            # check=False:非 0 結束碼也照讀輸出(找不到服務時 sc 會回非 0)
            out = subprocess.run(cmd, capture_output=True, text=True,
                                 timeout=timeout, check=False).stdout
            return needle in out
        except Exception:                                   # noqa: BLE001
            return None                                     # 查不到,不當作失敗

    svc = probe(["sc", "query", "hasplms"], "RUNNING", 6)
    add("licence_service", svc is not False,
        {True: "running", False: "not running"}.get(svc, "unknown"),
        "Start the Sentinel LDK License Manager service (hasplms)."
        if svc is False else "")

    proc = probe(["tasklist", "/FI", "IMAGENAME eq Acqua6.exe"], "Acqua6.exe")
    add("acqua_process", proc is not False,
        {True: "running", False: "not running"}.get(proc, "unknown"),
        "Start ACQUA first — this service attaches to it, it does not launch it."
        if proc is False else "")

    beat = worker.last_pump_ok if worker else 0.0
    age = (_t.monotonic() - beat) if beat else None
    err = (worker.last_pump_error if worker else "worker missing")
    # 忙著執行命令時走不到閒置迴圈,心跳當然不會更新 —— 那不是死掉。
    # 開專案可以跑 300 秒,一批量測好幾分鐘,用時間判斷一定誤報。
    alive = bool(busy_cmd) or bool(
        beat and age is not None and age < 30 and not err)
    add("com", alive,
        ("busy: %s" % busy_cmd) if busy_cmd
        else (("heartbeat %.1fs ago" % age) if age is not None else "no heartbeat"),
        (err or "Cannot reach ACQUA over COM. Check that ACQUA is open and the "
                "ACOPT18 licence dongle is plugged in.") if not alive else "")

    return jsonify(ok=all(c["ok"] for c in checks), mock=False,
                   checks=checks, state=snap)


@acqua_bp.route("/api/shutdown", methods=["POST"])
def api_shutdown():
    """把服務關掉並釋放 port。

    環境有問題時(ACQUA 沒開、dongle 沒插)最自然的動作就是收工去修,
    而不是留一個半死不活的行程佔著 port。

    有測試在跑就拒絕 —— 那是唯一不該被隨手關掉的情況。
    """
    body = request.get_json(silent=True) or {}
    if (state.running or (worker and worker.busy())) and not body.get("force"):
        return jsonify(ok=False, running=True,
                       error="A test is running - stop it first"), 409

    state.log("Shutdown requested from the web UI", "warn")

    def bye():
        import time as _tt
        _tt.sleep(0.4)          # 讓這個回應先送出去
        with best_effort("shut down (stop the worker thread)"):
            stop_services()
        os._exit(0)

    threading.Thread(target=bye, daemon=True).start()
    return jsonify(ok=True)


@acqua_bp.route("/api/status-codes")
def api_status_codes():
    """狀態碼字典 —— 讓前端不用自己抄一份 0-8 的對應表。

    負數是我們自己標的(ACQUA 沒發結果事件時),見 acqua/constants.py。
    """
    from acqua.constants import EMEResult
    names = EMEResult.all_names()
    return jsonify(ok=True, codes=[
        {"code": c, "name": names[c],
         "ours": EMEResult.is_ours(c),
         # unknown = 「沒有回報」,不是「判定失敗」。它算在未通過那一側,
         # 但要讓 UI 能分開講,否則會被當成受測物不合格。
         "unknown": c in EMEResult.UNKNOWN,
         "passing": (not EMEResult.is_ours(c)) and c in EMEResult.PASSING}
        for c in sorted(names)])


@acqua_bp.route("/api/clear-run", methods=["POST"])
def api_clear_run():
    """清掉這個服務裡殘留的執行紀錄與狀態。

    為什麼需要:同一台機器可能有好幾個 port 各跑過一輪,或上一輪跑到一半
    行程就掛了 —— 於是 running 一直是 True,新的一批送不出去,畫面上還
    掛著別人的進度。這支就是把「我們這邊的殘留」歸零。

    ⚠️ 不會動 ACQUA 資料庫裡的量測結果 —— 那是破壞性操作,要刪請在
       ACQUA 裡自己刪。這裡只清本服務的狀態與 runs/current.json。
    """
    body = request.get_json(silent=True) or {}
    busy = bool(worker is not None and worker.busy())
    if state.running and busy and not body.get("force"):
        return jsonify(ok=False, running=True,
                       error="A run really is in progress — stop it first"), 409

    stale = state.running and not busy
    state.clear_results()
    state.set(running=False, cancel_requested=False, paused=False,
              current=None, progress=None, blocking_window=None)
    if state.runlog:
        with best_effort("mark the run log as cancelled"):
            state.runlog.finish(canceled=True)
    state.log("Cleared this service's run state"
              + (" (it said running, but the worker thread was idle)" if stale else ""), "warn")
    return jsonify(ok=True, was_stale=stale, state=state.snapshot())


@acqua_bp.route("/api/cancel", methods=["POST"])
@_needs_worker
def api_cancel():
    """[*] 中止。真的中止 —— run_smds 的迴圈不送下一筆就停了,在途的那一筆會跑完。"""
    worker.request_cancel()
    return jsonify(ok=True)


@acqua_bp.route("/api/pause", methods=["POST"])
@_needs_worker
def api_pause():
    """[*] 暫停(可恢復)。停在兩筆之間,在途的那一筆會跑完。"""
    worker.request_pause()
    return jsonify(ok=True)


@acqua_bp.route("/api/resume", methods=["POST"])
@_needs_worker
def api_resume():
    """[*] 從暫停接回去繼續跑。

    暫停 = 停掉視窗監看器,量測停在對話框前面;
    繼續 = 監看器開回來,那些對話框又會被處理,量測自然往下走。
    """
    worker.request_resume()
    return jsonify(ok=True)


@acqua_bp.route("/api/blocking", methods=["GET", "POST"])
def api_blocking():
    """[*] ACQUA 開了對話框在等人時,用這支查詢與回覆。

    GET  → 目前擋著的視窗(含訊息與按鈕文字)
    POST → {hwnd, action}  action = "close" 或 "click:<按鈕文字>"
    """
    if request.method == "GET":
        return jsonify(ok=True, blocking=state.snapshot().get("blocking_window"))
    body = request.get_json(silent=True) or {}
    hwnd, action = body.get("hwnd"), body.get("action")
    if not hwnd or not action:
        return jsonify(ok=False, error="hwnd and action are required"), 400

    # ⚠️ 不能走 _cmd()/命令佇列 —— run_smds 正阻塞著工作執行緒,
    #    排進去的命令要等整批跑完才會被處理。而阻塞視窗只在量測進行中
    #    才出現,排隊等於永遠不會被回答。
    problem = _worker_problem()
    if problem:
        return problem
    try:
        ok = worker.answer_blocking(hwnd, action)
    except Exception as exc:                                # noqa: BLE001
        return jsonify(ok=False, error=str(exc)), 400
    return jsonify(ok=bool(ok), state=state.snapshot())


@acqua_bp.route("/api/wizard-options")
def api_wizard_options():
    """[*] 精靈選項 —— 會問問題的腳本測項,題目直接從資料庫裡的原始碼讀
    (acqua/scriptwiz.parse_wizard);讀不到題目的才從條件式反推。見 acqua/wizard.build_wizard。
    """
    return _cmd("wizard_options", timeout=180)


@acqua_bp.route("/api/plans", methods=["GET", "POST"])
def api_plans():
    """[*] 測試計畫(一批要跑的測項 + 當時的 DUT 設定)。

    GET  → 清單(最新的在前)
    POST → 新增/更新。給 id 就是更新,沒給就新增。
    """
    if request.method == "GET":
        return jsonify(ok=True, plans=plans.list())

    body = request.get_json(silent=True) or {}
    items = body.get("items") or []
    if not items:
        return jsonify(ok=False, error="No items — cannot save a plan"), 400
    s = state.snapshot()
    # 更新既有的計畫時,把詳細頁放好的切換點帶過來 —— 主頁送來的 items 沒有它
    old = plans.load(body["id"]) if body.get("id") else None
    if old:
        items = carry_switches(old.get("items"), items)
    # source = 「這批測項是在哪裡挑的」。跨庫執行時要靠它知道切去哪,
    # 也要靠 ctx 判斷能不能直接用 row_id(見 acqua/context.py)。
    d = plans.save(
        plan_id=body.get("id"),
        title=body.get("title", ""),
        description=body.get("description", ""),
        items=items,
        variables=body.get("variables") or {},
        source=source_of(s),
        manual_excluded=body.get("manual_excluded") or [],
    )
    state.log(f"Saved the plan '{d['title']}' ({d['count']} items)")
    return jsonify(ok=True, plan=d, plans=plans.list())


@acqua_bp.route("/api/plans/<plan_id>", methods=["GET", "DELETE", "POST"])
def api_plan_one(plan_id):
    if request.method == "DELETE":
        ok = plans.delete(plan_id)
        return jsonify(ok=ok, plans=plans.list())

    d = plans.load(plan_id)
    if d is None:
        return jsonify(ok=False, error="Plan not found"), 404

    if request.method == "POST":
        # 只改「描述性」欄位 —— 測項與 source 不在這裡動,
        # 那些要重新挑一次才有意義(換了專案的 row_id 不能沿用)。
        body = request.get_json(silent=True) or {}
        d = plans.save(
            plan_id=plan_id,
            title=body.get("title", d.get("title", "")),
            description=body.get("description", d.get("description", "")),
            items=d.get("items") or [],
            variables=d.get("variables") or {},
            source=d.get("source") or {},
        )
        return jsonify(ok=True, plan=d, plans=plans.list())

    return jsonify(ok=True, plan=d)


@acqua_bp.route("/api/plans/<plan_id>/switches", methods=["POST"])
def api_plan_switches(plan_id):
    """[*] 整份換掉這個計畫的切換點:{switches: [{index, setup_id, setup_name}]}。

    index = 這個擺位從 plan items 的第幾筆開始(0 起算)。任何一筆前面都可以放
    (2026-12-21 使用者要求針對特定 SMD 放;以前限定資料夾邊界,拿掉了)。
    """
    plan = plans.load(plan_id)
    if plan is None:
        return jsonify(ok=False, error="Plan not found"), 404
    body = request.get_json(silent=True) or {}
    try:                                    # 格式與名稱規則都在 set_switches 檢查
        d = plans.set_switches(plan_id, body.get("switches") or [])
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    state.log("Setup switches of the plan '%s': %s" % (
        d.get("title"), ", ".join("item %d → %s" % (x["index"] + 1, x["name"])
                                  for x in switches_of(d.get("items"))) or "(none)"))
    return jsonify(ok=True, plan=d, plans=plans.list())


@acqua_bp.route("/api/plans/<plan_id>/hardware", methods=["POST"])
def api_plan_hardware(plan_id):
    """[*] 整份換掉這個計畫的「資料夾 → 硬體設定」:{hardware: {路徑: 名稱}}。"""
    from acqua.hwplan import clean
    if plans.load(plan_id) is None:
        return jsonify(ok=False, error="Plan not found"), 404
    body = request.get_json(silent=True) or {}
    try:
        d = plans.set_hardware(plan_id, clean(body.get("hardware")))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    state.log("Hardware settings of the plan '%s': %s" % (
        d.get("title"), ", ".join("%s → %s" % (p.split(" / ")[-1], n)
                                  for p, n in (d.get("hardware") or {}).items()) or "(no switch)"))
    return jsonify(ok=True, plan=d, plans=plans.list())


@acqua_bp.route("/api/hardware-overview")
def api_hardware_overview():
    """[*] 以 MMD 為單位選硬體設定用:{available, active, acqua_own}。"""
    return _cmd("hardware_overview", timeout=60)


@acqua_bp.route("/api/plans/<plan_id>/dut")
def api_plan_dut(plan_id):
    """[*] 計畫的 DUT 屬性對這份計畫的影響 → {groups, scopes, variables, not_for_dut, defaults, numbers}。

    計畫編輯器用來標「這台 DUT 不會跑」與 SMD 編號。DUT 屬性本身在存計畫時
    就決定了(測試頁),編輯器不改。

    走 SQL 讀計畫來源專案的樹,**不碰 COM** —— 編計畫時 ACQUA 可能開著
    別的專案,或者序列正在跑。開跑時 /api/run 才真的寫進 ACQUA。
    """
    plan = plans.load(plan_id)
    if plan is None:
        return jsonify(ok=False, error="Plan not found"), 404

    variables = plan.get("variables") or {}
    if state.snapshot().get("backend") == "mock":
        problem = _worker_problem()
        if problem:
            return problem
        groups = worker.submit("wizard_options").wait(timeout=30)
        return jsonify(ok=True, groups=groups, scopes=state.snapshot().get("wizard_scopes"),
                       variables=variables, not_for_dut=[], defaults=[], numbers={},
                       plans=plans.list())

    src = plan.get("source") or {}
    server = (src.get("server") or state.snapshot().get("server")
              or config.get("database", {}).get("server", ""))
    if not (server and src.get("database")):
        return jsonify(ok=True, groups=[], scopes={}, variables=variables,
                       not_for_dut=[], defaults=[], numbers={}, plans=plans.list(),
                       note="This plan has no source database (legacy format)")
    from acqua.scriptwiz import library_files, library_gui_names, pick_sources
    from acqua.sqlcat import SqlCatalog
    from acqua.wizard import plan_dut_report
    cat = SqlCatalog(state)
    if not cat.connect(server, src["database"]):
        return jsonify(ok=False, error=f"Cannot reach {server} / {src['database']}"), 400
    try:
        pid = project_id_of(src.get("ctx"))
        rows = cat.tree(project_title=src.get("project"), project_id=pid)
        scripts = pick_sources(cat.smd_scripts(project_title=src.get("project"),
                                               project_id=pid))
        files: dict = {}
        # 讀不到函式庫只少了「自己畫視窗的腳本寫了什麼」,表單其餘照常(跟後端一致)
        with best_effort("read the project library (HSL)"):
            for z in cat.project_libraries(project_title=src.get("project"), project_id=pid):
                files.update(library_files(z.get("blob")))
        rep = plan_dut_report(rows, plan.get("items") or [], variables, scripts,
                              config.get("wizard_scopes") or {},
                              {"files": files, "gui": library_gui_names(files)})
    except Exception as exc:                                # noqa: BLE001
        return jsonify(ok=False, error=str(exc)[:200]), 400
    return jsonify(ok=True, variables=variables, plans=plans.list(), **rep)


@acqua_bp.route("/api/mos")
def api_mos():
    """目前開著的專案底下有哪些量測物件(DUT)。

    走 SQL 而不是 COM:這只是填一個下拉選單,不該為它排進工作佇列 ——
    量測正在跑的時候佇列是塞住的,那時候使用者更需要看得到清單。
    """
    s = state.snapshot()
    if not (s.get("server") and s.get("database")):
        return jsonify(ok=True, mos=[], note="Not connected")

    pid = project_id_of(s.get("ctx"))
    if pid is None and not s.get("open_project"):
        return jsonify(ok=True, mos=[], note="No project open")

    from acqua.sqlcat import SqlCatalog
    cat = SqlCatalog(state)
    if not cat.connect(s["server"], s["database"]):
        return jsonify(ok=False, error="SQL connection failed"), 400
    try:
        mos = cat.list_mobjects(project_id=pid,
                                project_title=s.get("open_project"))
    except Exception as exc:                                # noqa: BLE001
        return jsonify(ok=False, error=str(exc)[:160]), 400
    return jsonify(ok=True, mos=mos, current=s.get("measurement_object") or "")


@acqua_bp.route("/api/plans/<plan_id>/mos")
def api_plan_mos(plan_id):
    """這個計畫的來源專案底下有哪些量測物件(DUT)可以選。

    走 SQL 直接查,不碰 COM —— 使用者是在「還沒切過去」的時候要選的,
    為了填一個下拉選單就把 ACQUA 切走太粗暴,而且序列可能正在跑。

    ⚠️ 不提供「輸入新名稱自動建立」:實測 AddMeasurementObject 一律回傳
       -1 且不寫任何資料(見 acqua/sqlcat.py 上方說明)。新 DUT 要在
       ACQUA 裡建。
    """
    plan = plans.load(plan_id)
    if plan is None:
        return jsonify(ok=False, error="Plan not found"), 404
    src = plan.get("source") or {}
    # 舊計畫沒記 server(那時候只存了 database)—— 退回目前連的那台。
    # 實務上只有一台 SQL Server,真正決定內容的是 database。
    server = (src.get("server") or state.snapshot().get("server")
              or config.get("database", {}).get("server", ""))
    database = src.get("database")
    if not (server and database):
        return jsonify(ok=True, mos=[], note="This plan has no source database (legacy format)")

    pid = project_id_of(src.get("ctx"))

    from acqua.sqlcat import SqlCatalog
    cat = SqlCatalog(state)
    if not cat.connect(server, database):
        return jsonify(ok=False, error=f"Cannot reach {server} / {database}"), 400
    try:
        mos = cat.list_mobjects(project_id=pid, project_title=src.get("project"))
    except Exception as exc:                                # noqa: BLE001
        return jsonify(ok=False, error=str(exc)[:160]), 400
    return jsonify(ok=True, mos=mos, default=src.get("measurement_object") or "")


@acqua_bp.route("/api/plans/<plan_id>/prepare", methods=["POST"])
@_needs_worker
def api_plan_prepare(plan_id):
    """把 ACQUA 切到這個計畫需要的位置,並算出它對應到哪些 row_id。

    為什麼要有這一步
    ────────────────
    使用者的流程是「跑一串 → 移動治具 → 再跑一串」,而這幾串可能來自
    **不同的資料庫**。所以執行序列的每一步都要先把 ACQUA 帶到對的地方:

        換資料庫 → 開專案 → 選量測物件 → 載入測項 → 對應計畫內容

    最後一步不能省:計畫存的 row_id 只在它被建立的那個專案有意義,
    跨庫的 idTreeItem 必然重疊且指到別的測項(見 acqua/context.py)。
    所以改用「路徑 + 名稱」重新對應,對不上的明白回報,不猜。

    每一步都會回報成功與否,呼叫端可以直接顯示給人看。
    """
    plan = plans.load(plan_id)
    if plan is None:
        return jsonify(ok=False, error="Plan not found"), 404
    if state.running:
        return jsonify(ok=False, error="A run is already in progress"), 409

    src = plan.get("source") or {}
    r = StepRunner(worker)

    # 這一步要把結果寫進哪個 DUT。跨庫/跨機跑同一批時,每台受測物的名稱
    # 本來就不同,所以允許呼叫端覆寫。
    body = request.get_json(silent=True) or {}
    mo_override = str(body.get("measurement_object") or "").strip()

    # ⚠️ 要比對 (server, database) 而不是只比資料庫名 ——
    #    不同機器上很可能有同名的資料庫,只比名字就會以為「不用切」,
    #    然後在錯的機器上跑完一整批。
    cfg = config.get("database", {})
    now = state.snapshot()
    db = src.get("database")
    srv = src.get("server") or cfg.get("server", "")
    if db and (srv, db) != (now.get("server"), now.get("database")):
        where = db if srv == now.get("server") else f"{srv} / {db}"
        if not r.run(f"Switch to {where}", "connect",
                     server=srv, database=db,
                     win_auth=bool(cfg.get("use_windows_auth", True)),
                     username=cfg.get("username", ""),
                     password=cfg.get("password", "")):
            return r.bail()
        r.run("Read the project list", "refresh_groups", timeout=120)

    proj = src.get("project")
    if proj and proj != state.snapshot().get("open_project"):
        if not r.run(f"Open project {proj}", "open_project",
                     group=src.get("group") or "", project=proj):
            return r.bail()

    # 選單裡的名稱都是這個專案已經有的,所以不需要(也沒辦法)建立 ——
    # AddMeasurementObject 實測回 -1 不動作,詳見 /api/plans/<id>/mos。
    mo = mo_override or src.get("measurement_object")
    if mo and mo != state.snapshot().get("measurement_object"):
        if not r.run(f"Select DUT {mo}", "select_mo", timeout=120,
                     title=mo, create_if_missing=False):
            return r.bail()

    if not r.run("Load items", "list_smds", search=""):
        return r.bail()

    # 麥克風供電。ACQUA 會自己切接線,但不碰供電 —— 接線跳到沒供電的
    # 通道上時量測照樣 PASS,數據卻是錯的。所以這一步要我們自己做,
    # 而且要在跑之前。沒指定就不動,維持現況。
    mic_pair = str(body.get("mic_power") or "").strip()
    if mic_pair:
        r.run("Microphone power %s" % MIC_PAIR_LABELS.get(mic_pair, mic_pair),
              "set_mic_power", timeout=60, pair=mic_pair)

    try:
        # 交叉驗證要用的兩個線索:
        #   指紋 —— 專案樹在存檔之後動過沒有(序號可不可信)
        #   same_ctx —— 同一個專案的話 row_id 才是權威
        rep = worker.submit(
            "resolve_items", items=plan.get("items") or [],
            expect_fingerprint=(src.get("tree_fingerprint") or ""),
            same_ctx=(bool(src.get("ctx"))
                      and src.get("ctx") == state.snapshot().get("ctx"))
        ).wait(timeout=180)
    except Exception as exc:                                # noqa: BLE001
        r.fail("Match items", exc)
        return r.bail()

    detail = "%d / %d" % (len(rep["resolved"]), len(plan.get("items") or []))
    if rep.get("tree_changed"):
        detail += " · ⚠️ the project tree changed"
    elif rep.get("needs_review"):
        detail += " · %d to check" % rep["needs_review"]
    r.note("Match items", detail)

    # 切換點對回這一輪的 row_id。掛著切換點的那一筆對不上時,往下移到
    # 下一筆對得上的(不然後面整段會在錯的位置量),並講出來。
    by_row, notes = switches_for_run(plan.get("items") or [], rep["resolved"])
    switches = [{"row_id": rid, "setup_id": v["id"], "setup_name": v["name"]}
                for rid, v in by_row.items()]
    if switches or notes:
        r.note("Setup switches", "%d" % len(switches)
               + ("" if not notes else " · ⚠️ " + "; ".join(notes)))
    for n in notes:
        state.log("⚠️ " + n, "warn")
    return jsonify(ok=True, steps=r.steps, plan=plan, resolution=rep,
                   switches=switches, switch_notes=notes,
                   row_ids=[x["row_id"] for x in rep["resolved"]],
                   ctx=state.snapshot().get("ctx"), state=state.snapshot())


@acqua_bp.route("/api/mic-power", methods=["GET", "POST"])
def api_mic_power():
    """[*] 麥克風極化電壓走哪一組通道。

    GET  → 現況(含接線實際用到哪幾個通道,以及兩者對不對得上)
    POST → {pair: "1-2" | "3-4"}  切換

    為什麼要有這個:ACQUA 量測時會自動切**接線**,但**不碰供電**。
    接線跳到沒供電的通道上時,量測照樣回報 PASS,數據卻是錯的 ——
    實測 2026-09-21 確認過。那一塊沒有別人管,只能我們管。
    """
    if request.method == "GET":
        # ⚠️ **不排進工作佇列。** 量測跑起來佇列就塞住,走佇列的話這支會
        #    卡到量測結束(實測卡滿 20 秒逾時)—— 那會讓整個網頁看起來
        #    像當掉。改讀工作執行緒閒置時更新的快取,見 worker 的
        #    _refresh_mic_cache。量測中供電不會變,所以快取不會騙人。
        snap = state.snapshot()
        return jsonify(ok=True, result=snap.get("mic_power") or
                       {"available": False, "pair": None, "routed": []})

    body = request.get_json(silent=True) or {}
    pair = str(body.get("pair") or "").strip()
    if pair not in ("1-2", "3-4"):
        return jsonify(ok=False,
                       error="pair must be '1-2' or '3-4'"), 400
    # 量測中不給改 —— 改了會讓這一批的前後半段用不同的供電狀態,
    # 而且要排隊等到結束,等於卡住。快速擋下比默默等好。
    if state.running or (worker and worker.busy()):
        return jsonify(ok=False, running=True,
                       error="A test is running - stop it first"), 409
    return _cmd("set_mic_power", timeout=60, pair=pair)


@acqua_bp.route("/api/hardware", methods=["GET", "POST"])
def api_hardware():
    """[*] 硬體連接設定。

    GET  → 全部設定,標出目前選用的
    POST → {name}  切換

    跑之前把目前設定記進 log,事後才查得到那批數據是用什麼跑的。
    """
    if request.method == "GET":
        return _cmd("list_hardware", timeout=60)
    body = request.get_json(silent=True) or {}
    name = body.get("name")
    if not name:
        return jsonify(ok=False, error="name is required"), 400
    return _cmd("set_hardware", timeout=60, name=name)


def _report_stage_dir() -> str:
    """報告的暫存資料夾。ACQUA 一律先產到這裡,再由使用者決定存去哪。"""
    d = os.path.join(DATA_DIR, (config.get("report") or {}).get("output_dir", "reports"))
    os.makedirs(d, exist_ok=True)
    return os.path.abspath(d)


def _suggest_report_name(snap, ext=".doc") -> str:
    """建議檔名:專案_量測物件_日期時間。檔名安全字元以外一律換成底線。"""
    parts = [snap.get("open_project") or "report",
             snap.get("measurement_object") or "",
             time.strftime("%Y%m%d_%H%M")]
    stem = "_".join(p for p in parts if p)
    # Windows 不允許的檔名字元一律換成底線(chr(92) 是反斜線,
    # 直接寫在字串裡容易在各層跳脫中被吃掉)
    bad = chr(92) + '<>:"/|?*'
    stem = "".join("_" if c in bad else c for c in stem)
    return stem[:120] + ext


@acqua_bp.route("/api/report", methods=["POST"])
def api_report():
    """產生報告到暫存資料夾,並回傳「建議檔名 + 上次存放位置」。

    產生完不直接落在最終位置 —— 因為 ACQUA 的 CreateReportForMO 要先有
    確定的路徑才能輪詢判斷寫完沒(見 backend_com.create_report)。
    所以流程是:先產到 reports/,再由前端跳出另存視窗決定去哪。
    """
    body = request.get_json(silent=True) or {}
    rep = config.get("report", {})
    stage = _report_stage_dir()
    name = body.get("filename") or f"report_{time.strftime('%Y%m%d_%H%M%S')}.doc"
    resp = _cmd("create_report", timeout=900,
                output_path=os.path.join(stage, name),
                selection_type=int(body.get("selection_type", rep.get("selection_type", 3))),
                result_index=int(body.get("result_index", 0)))
    if isinstance(resp, tuple):                 # tuple = 失敗
        return resp

    d = resp.get_json() or {}
    path = d.get("result") or ""
    snap = state.snapshot()
    return jsonify(
        ok=True, result=path, state=d.get("state"),
        size=(os.path.getsize(path) if path and os.path.exists(path) else 0),
        suggest_name=_suggest_report_name(snap, os.path.splitext(path)[1] or ".doc"),
        suggest_dir=prefs.report_dir() or stage)


@acqua_bp.route("/api/report/save", methods=["POST"])
def api_report_save():
    """把剛產生的報告另存到使用者指定的位置。

    ⚠️ 來源限定在 reports/ 底下 —— 這支 API 會把檔案寫到任意路徑,
       來源不設限就等於開放「複製本機任意檔案到任意位置」。
    """
    body = request.get_json(silent=True) or {}
    src = os.path.abspath(body.get("src") or "")
    stage = _report_stage_dir()
    if not (src.startswith(stage + os.sep) and os.path.isfile(src)):
        return jsonify(ok=False, error="Cannot find the generated report — generate it again"), 400

    directory = (body.get("directory") or "").strip()
    filename = (body.get("filename") or "").strip()
    if not directory or not filename:
        return jsonify(ok=False, error="File name and folder are required"), 400
    if os.path.basename(filename) != filename:
        return jsonify(ok=False, error="The file name cannot contain a path separator"), 400
    if not os.path.splitext(filename)[1]:
        filename += os.path.splitext(src)[1] or ".doc"

    dst = os.path.join(os.path.abspath(directory), filename)
    if os.path.exists(dst) and not body.get("overwrite"):
        return jsonify(ok=False, exists=True, path=dst,
                       error=f"\"{filename}\" already exists — overwrite?"), 409
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)      # 先複製再刪 —— 中途失敗暫存檔還在
        os.unlink(src)
    except Exception as exc:                                # noqa: BLE001
        return jsonify(ok=False, error=f"Save failed: {exc}"), 400

    prefs.set_report_dir(os.path.dirname(dst))
    state.log(f"Report saved to {dst}")
    return jsonify(ok=True, path=dst, size=os.path.getsize(dst),
                   setup_note=_write_setup_warning_note(dst))


def _write_setup_warning_note(report_path):
    """報告旁邊補一張「擺位未套用」清單,沒有疑慮就不產生。回檔名或 None。

    ⚠️ 計畫書防線 ⑤ 要求「Word 報告同樣帶這個標記」。報告是 ACQUA 自己
       用 CreateReportForMO 產的,我們改不了它的內容 —— 唯一能做到
       「交出去看得出問題」的方式,是讓警告跟著檔案一起走。
       所以寫成同名的 .擺位警告.txt,放在報告隔壁。
    """
    rows = state.snapshot().get("setup_not_applied") or []
    if not rows:
        return None
    note = os.path.splitext(report_path)[0] + ".setup-warnings.txt"
    lines = [
        "⚠️ %d item(s) in this report did not get the setup they asked for." % len(rows),
        "Those results were measured wherever the rig happened to be - the data may be wrong.",
        "",
        "Report: %s" % os.path.basename(report_path),
        "Written: %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
        "",
        "row_id\twanted setup\treason\titem",
    ]
    lines += ["%s\t%s\t%s\t%s" % (w.get("row_id"), w.get("wanted", ""),
                                 w.get("reason", ""), w.get("title", ""))
              for w in rows]
    try:
        with open(note, "w", encoding="utf-8-sig") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError as exc:
        state.log("Could not write the setup warning list: %s" % exc, "warn")
        return None
    state.log("⚠️ A setup warning list was written next to the report: %s" % os.path.basename(note), "warn")
    return os.path.basename(note)


@acqua_bp.route("/api/report/reveal", methods=["POST"])
def api_report_reveal():
    """在檔案總管裡選取這個檔案。伺服器就跑在使用者自己的機器上。"""
    path = os.path.abspath((request.get_json(silent=True) or {}).get("path") or "")
    if not os.path.exists(path):
        return jsonify(ok=False, error="File does not exist"), 400
    try:
        subprocess.Popen(["explorer", "/select,", path])
    except Exception as exc:                                # noqa: BLE001
        return jsonify(ok=False, error=str(exc)), 400
    return jsonify(ok=True)


@acqua_bp.route("/api/values", methods=["POST"])
def api_values():
    """讀出量測的實際數值(含極限值)。走 SQL —— Acqua3 介面拿不到數字。"""
    body = request.get_json(silent=True) or {}
    return _cmd("read_results", timeout=300,
                latest_only=bool(body.get("latest_only", True)),
                smd_row_ids=body.get("row_ids"))


@acqua_bp.route("/api/results.csv")
def api_results_csv():
    snap = state.snapshot()
    buf = io.StringIO()
    w = csv.writer(buf)
    # setup_not_applied 這一欄是計畫書防線 ⑤ —— 匯出去的檔案也要看得出
    # 哪幾筆可能是在錯誤的位置量到的,不然只有網頁上看得到就等於沒警告。
    w.writerow(["timestamp", "smd_title", "row_id", "status", "result",
                "retries", "setup_not_applied", "hardware_warning", "window_warning",
                "result_source"])
    for r in snap["results"]:
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])),
                    r["title"], r["row_id"], r["status"],
                    "PASS" if r["passed"] else "FAIL", r["retries"],
                    r.get("setup_warn") or "", r.get("hw_warn") or "",
                    r.get("window_warn") or "", r.get("source") or ""])
    return Response(
        "﻿" + buf.getvalue(),          # BOM,讓 Excel 正確辨識 UTF-8
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="acqua_results_{time.strftime("%Y%m%d_%H%M%S")}.csv"'})


# ── 進入點 ──────────────────────────────────────────
def _open_browser_when_ready(url, port, timeout=90):
    """等到 port 真的在聽了才開瀏覽器。

    直接開的話會撞上「還在初始化 COM」那幾秒 —— 使用者看到的是
    連線被拒絕的錯誤頁,然後要自己重新整理。
    """
    def wait():
        import socket
        import webbrowser
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            s = socket.socket()
            s.settimeout(0.5)
            ok = s.connect_ex(("127.0.0.1", port)) == 0
            s.close()
            if ok:
                webbrowser.open(url)
                return
            time.sleep(0.5)

    threading.Thread(target=wait, name="open-browser", daemon=True).start()


def _idle_watchdog(seconds, port):
    """沒人用又沒在跑,就收工把 port 讓出來。

    「沒在跑」有兩個條件都要看:
        state.running    後端自己的旗標
        worker.busy()    工作執行緒真的在執行命令嗎
    只看旗標的話,上一輪沒收乾淨留下的 True 會讓它永遠不退出。
    """
    def loop():
        while True:
            time.sleep(5)
            idle = time.monotonic() - _last_seen[0]
            if idle < seconds:
                continue
            if state.running or (worker and worker.busy()):
                continue        # 有測試在跑 —— 關頁不該讓它停
            print(f"\nIdle for {int(idle)}s with nothing running - shutting down, "
                  f"port {port} released.\nRun again when you need it.")
            stop_services()
            # werkzeug 的開發伺服器沒有乾淨的關閉入口,而該收的
            # (COM、SQL 連線)stop_services() 已經處理過了。
            os._exit(0)

    th = threading.Thread(target=loop, name="idle-watchdog", daemon=True)
    th.start()


# 所有路由都定義完了才註冊 —— Flask 不讓已註冊的 blueprint 再加路由。
# 放在模組層級(以前在 main() 裡):`import app` 之後 /acqua 的路由就在,測試才測得到。
app.register_blueprint(acqua_bp)


def start_services(cfg: dict, port=None):
    """啟動服務需要的一切:機構橋接、執行紀錄、COM 工作執行緒(含擺位鉤子)。不開 HTTP。

    main() 與自動測試共用這一支 —— 測試起的就是正式的那一套,只是 backend 換成 mock。
    回傳工作執行緒;呼叫端自己決定要不要等 worker.ready。
    """
    global worker, config
    config = cfg
    attach_logging(state)                   # acqua.* 的 warning 進網頁日誌
    web = cfg.get("web", {})
    _web["port"] = int(port or web.get("port", 5000))
    _web["host"] = web.get("host", "127.0.0.1")
    _rebuild_bridge()
    setup_coord.move_timeout = float((cfg.get("setup_controller") or {})
                                     .get("move_timeout_sec", 900))
    state.runlog = RunLog(DATA_DIR)
    # 擺位鉤子:每一筆測項送出前,需要的話先把機構移到位。由這一端注入而不是讓
    # backend 自己做 —— 機構橋接活在 Flask 這一端,backend 只該管 ACQUA。
    worker = make_worker(cfg, state, before_item=setup_coord.before_item)
    worker.start()
    return worker


def stop_services(timeout: float = 8.0) -> None:
    """收工:停工作執行緒(它會收掉 COM / SQL)、關機構橋接。可以重複呼叫。"""
    if worker is not None:
        worker.stop()
        if worker.is_alive():
            worker.join(timeout=timeout)
    if bridge is not None:
        bridge.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--backend", choices=["mock", "com"])
    ap.add_argument("--port", type=int)
    ap.add_argument("--idle-exit", type=int, default=None, metavar="SEC",
                    help="exit after this many idle seconds with nothing running (0 = never)")
    ap.add_argument("--open", action="store_true",
                    help="open the browser once the server is up")
    args = ap.parse_args()

    cfg = env_settings.load_config(BASE_DIR, args.config)
    for line in (cfg.get("_env_overrides") or []):
        print("[.env] %s" % line)
    if args.backend:
        cfg["backend"] = args.backend

    print(f"config : {cfg.get('_loaded_from')}")
    print(f"backend: {cfg.get('backend')}")
    if cfg.get("backend") == "mock":
        print("         (mock - does not talk to a real ACQUA)")
    if DATA_DIR != BASE_DIR:
        print(f"data   : {DATA_DIR}")

    start_services(cfg, port=args.port)
    # 機構橋接:⚙ 設定頁的 MCC 位址空的就用模擬(假裝送出、假裝成功)。刻意印出來 ——
    # 「我以為機構有動,其實是模擬的」是這類系統最貴的誤會。
    print("crane  : %s" % (mcc_settings.base_url() if bridge.kind == "http"
                           else "mock (setup switches are pretended, nothing is sent - "
                                "set the MCC address in Settings to use the MCC)"))
    pending = state.runlog.unfinished()
    if pending:
        print(f"[!] Unfinished run found: "
              f"{pending['done_count']}/{pending['total']} done, "
              f"{pending['remaining_count']} left")

    if not worker.ready.wait(timeout=320):
        print("[!] Worker start-up timed out - the web UI still starts so you can read the log")
    elif worker.init_error:
        print(f"[!] Backend initialisation failed: {worker.init_error}")

    port, host = _web["port"], _web["host"]

    # 先確認 port 沒被占用 —— 開兩個 app.py 會各自建 COM 連線去搶同一個 ACQUA
    import socket
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(1.0)
    busy = probe.connect_ex(("127.0.0.1", port)) == 0
    probe.close()
    if busy:
        stop_services()
        raise SystemExit(
            f"\n[x] Port {port} is already in use.\n"
            f"  A second copy would fight the first one over the same ACQUA.\n"
            f"  Stop the old one, or pass --port to use another port.\n"
            f"  Find it with:  Get-NetTCPConnection -LocalPort {port} -State Listen\n")

    print(f"\nOpen  http://{host}:{port}")
    print(f"   Test run    http://{host}:{port}/acqua")
    print(f"   Sequence    http://{host}:{port}/acqua/plans\n")

    if args.open:
        _open_browser_when_ready(f"http://{host}:{port}/acqua/", port)

    idle = args.idle_exit
    if idle is None:
        idle = int(os.environ.get("ACQUA_IDLE_EXIT", "0") or 0)
    if idle > 0:
        print(f"Quits by itself after {idle}s idle, unless a test is running.")
        _idle_watchdog(idle, port)

    # use_reloader=False —— 重載器會 fork 出第二個行程,COM 執行緒會被開兩份
    # load_dotenv=False —— .env 由 acqua/env.py 讀(含型別轉換與優先順序),不要 Flask 再讀一次
    app.run(host=host, port=port, threaded=True, use_reloader=False, debug=False,
            load_dotenv=False)


if __name__ == "__main__":
    sys.exit(main())
