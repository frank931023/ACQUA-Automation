# -*- coding: utf-8 -*-
"""機構橋接 —— 「換到擺位 X」交給天車控制中心(MCC)。

這一層只做四件事
────────────────
    submit(setup_id)   叫 MCC 換到那個擺位(帶 request_id 與 report_url)
    busy() / job()     輪詢進度,直到 done / error / aborted
    check(setup_id)    開跑前問一次「這個擺位現在走得了嗎」,什麼都不動
    ping()             ⚙ 設定頁的「Test connection」

**這邊完全不碰位置。** 擺位名稱在 ⚙ 設定頁(acqua/mccsettings.py),名稱就是
setup_id;那個名稱對到哪些軸、怎麼走、先動哪根、會不會撞、有沒有歸位,
全部由 MCC 判斷 —— 它才知道每根軸在哪。MCC 做不到就回錯誤,我們照錯誤處理
(暫停等人、或開跑前擋下)。

約定見 docs/MCC_MOTION_API.md。

兩個實作
────────
    MockCrane   ⚙ 設定頁沒填 MCC 位址時用。**不發任何 HTTP**:把「本來會送
                的請求」印在 log 裡,停幾秒假裝在走,然後回 done。
    HttpCrane   真的打 MCC。
"""
from __future__ import annotations

import json
import socket
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .errors import Conflict, ExternalError, InvalidInput


def local_address_toward(host: str, port: int = 80) -> str:
    """這台電腦「往 host 那邊」用的是哪個 IP —— MCC 回報時要打的位址。

    UDP connect 不會真的送封包,只是讓作業系統挑好路由與來源位址。
    挑不出來(沒網路、host 不合法)回空字串。
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, int(port or 80)))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


class CraneBridge:
    """共用的部分:作業狀態。一次只有一個作業。"""

    kind = "unknown"

    def __init__(self, log=None, report_url=None):
        self._lock = threading.RLock()
        self._job = None
        self._log = log or (lambda text, level="info": None)
        #: () -> str。MCC 走完要回報的網址;空字串 = 不附(見 docs §5)
        self._report_url = report_url or (lambda: "")

    # ── 子類要實作 ──────────────────────────────────
    def _start(self, job: dict):
        """送出去。失敗就丟 RuntimeError(作業不會被記下來)。"""
        raise NotImplementedError

    def _refresh(self):
        """需要的話更新作業狀態。"""

    def check(self, setup_id: str) -> tuple:
        """(ok, 錯誤訊息)。什麼都不動。"""
        raise NotImplementedError

    def ping(self) -> tuple:
        """(ok, 說明)。只問 MCC 在不在,什麼都不動。"""
        raise NotImplementedError

    def payload(self, job: dict) -> dict:
        """POST /api/motion/jobs 的 body。setup_id 就是 ⚙ 設定頁的擺位名稱。"""
        body = {"setup_id": job["setup_id"], "request_id": job["id"]}
        url = self._report_url()
        if url:
            body["report_url"] = url
        return body

    # ── 對外 ────────────────────────────────────────
    def submit(self, setup_id: str, label: str = "") -> dict:
        """換到 setup_id。已經有作業在跑、或 MCC 拒絕時丟 RuntimeError。"""
        setup_id = str(setup_id or "").strip()
        if not setup_id:
            raise InvalidInput("setup_id is required")
        with self._lock:
            if self._job and self._job["state"] == "running":
                raise Conflict("A setup change is already in progress")
        job = {"id": "%x" % int(time.time() * 1000), "setup_id": setup_id,
               "label": label or setup_id, "state": "running",
               "started": time.time(), "finished": None, "error": None}
        self._start(job)                    # 送不出去就在這裡丟例外
        with self._lock:
            self._job = job
            return dict(job)

    def busy(self) -> bool:
        self._refresh()
        with self._lock:
            return bool(self._job and self._job["state"] == "running")

    def job(self):
        """最近一個作業(跑完也留著當紀錄)。"""
        self._refresh()
        with self._lock:
            return dict(self._job) if self._job else None

    def close(self):
        pass

    def _finish(self, job, state, error=None):
        with self._lock:
            job["state"] = state
            job["error"] = error
            job["finished"] = time.time()


# ══════════════════════════════════════════════════════════
#  沒接 MCC:假裝送出、假裝成功
# ══════════════════════════════════════════════════════════

class MockCrane(CraneBridge):
    """不發 HTTP。log 裡印出本來會送什麼,停 seconds 秒後回 done。

    ⚠️ 用這個跑出來的數據,機構其實沒動過 —— 所以 kind 是 "mock",
       畫面會一直標示「機構為模擬」。
    """

    kind = "mock"

    def __init__(self, log=None, seconds: float = 3.0, report_url=None):
        super().__init__(log, report_url)
        self.seconds = float(seconds)

    def _start(self, job):
        self._log("    [mock MCC] POST /api/motion/jobs %s  (not sent — no MCC address in ⚙ Settings)"
                  % json.dumps(self.payload(job), ensure_ascii=False))
        threading.Thread(target=self._run, args=(job,), daemon=True,
                         name="crane-mock").start()

    def _run(self, job):
        time.sleep(max(self.seconds, 0.0))
        self._log("    [mock MCC] GET /api/motion/jobs/<id> -> done  (pretended)")
        self._finish(job, "done")

    def check(self, setup_id):
        return True, None

    def ping(self):
        return False, "No MCC address set - setup switches are simulated"


# ══════════════════════════════════════════════════════════
#  天車控制中心(MCC)
# ══════════════════════════════════════════════════════════

class HttpCrane(CraneBridge):
    """把擺位 id 交給 MCC,輪詢到結束。

        POST /api/motion/jobs   {setup_id, request_id, report_url?} -> 202 {job_id}
        GET  /api/motion/jobs/<id>                -> {job: {state, error, ...}}
        POST /api/motion/check  {setup_id}        -> 200,或作業會收到的同一個拒絕
        GET  /api/health                          -> 200(⚙ 設定頁的 Test connection)
    """

    kind = "http"

    #: 作業進行中,多久問一次 MCC
    poll_seconds = 1.0

    def __init__(self, base_url: str, token: str = "", log=None, report_url=None):
        super().__init__(log, report_url)
        self.base = base_url.rstrip("/")
        self.token = (token or "").strip()
        self._remote_id = None
        self._polled_at = 0.0

    # ── HTTP ────────────────────────────────────────
    #
    # 用 stdlib 的 urllib 而不是 requests:整個專案只有這裡要發 HTTP,
    # 為幾支呼叫多釘一個套件不值得(理由同 acqua/env.py 不用 python-dotenv)。
    def _call(self, method: str, path: str, payload=None, timeout: float = 10):
        """回 (status_code, 解析好的 JSON)。4xx/5xx 不丟例外 —— MCC 會在
        錯誤回應的 body 裡講原因,那比狀態碼有用得多。連不上才丟例外。"""
        req = Request(self.base + path, method=method)
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with urlopen(req, data=data, timeout=timeout) as r:
                return r.status, json.loads((r.read() or b"{}").decode("utf-8"))
        except HTTPError as exc:
            raw = exc.read() or b"{}"
            try:
                return exc.code, json.loads(raw.decode("utf-8"))
            except ValueError:
                return exc.code, {}
        except URLError as exc:
            raise ExternalError("Cannot reach the controller: %s" % (exc.reason,)) from exc
        except socket.timeout as exc:
            raise ExternalError("Controller timed out") from exc
        except OSError as exc:               # e.g. connection reset by the controller (Windows)
            raise ExternalError("Connection to the controller failed: %s" % exc) from exc

    @staticmethod
    def _reason(code, body):
        return "HTTP %d: %s" % (code, (body or {}).get("error") or "no reason given")

    # ── 送出 / 追蹤 ─────────────────────────────────
    def _start(self, job):
        code, body = self._call("POST", "/api/motion/jobs", self.payload(job))
        job_id = (body or {}).get("job_id")
        if code >= 400 or not job_id:
            raise ExternalError("Controller refused the setup (%s)" % self._reason(code, body))
        with self._lock:
            self._remote_id = str(job_id)
            self._polled_at = 0.0
        job["remote_id"] = str(job_id)

    def _refresh(self):
        with self._lock:
            job, rid = self._job, self._remote_id
            if not job or job["state"] != "running" or not rid:
                return
            if time.time() - self._polled_at < self.poll_seconds:
                return
            self._polled_at = time.time()
        try:
            code, body = self._call("GET", "/api/motion/jobs/" + rid)
        except RuntimeError as exc:
            # 暫時連不上不算失敗 —— 機構可能還在走。擺位協調有自己的總逾時。
            with self._lock:
                job["poll_error"] = str(exc)[:120]
            return
        if code == 404:
            self._finish(job, "error", "The controller no longer knows job %s" % rid)
            return
        remote = (body or {}).get("job") or {}
        state = str(remote.get("state") or "")
        with self._lock:
            job.pop("poll_error", None)
            job["remote_state"] = state
        if state == "done":
            self._finish(job, "done")
        elif state in ("error", "aborted"):
            self._finish(job, state, str(remote.get("error") or state)[:300])

    # ── 開跑前 ──────────────────────────────────────
    def check(self, setup_id):
        try:
            code, body = self._call("POST", "/api/motion/check", {"setup_id": setup_id})
        except RuntimeError as exc:
            return False, str(exc)
        if code == 200:
            return True, None
        return False, self._reason(code, body)

    def ping(self):
        try:
            code, body = self._call("GET", "/api/health", timeout=5)
        except RuntimeError as exc:
            return False, str(exc)
        if code == 200:
            return True, "MCC answered (HTTP 200)"
        if code == 404:
            return False, "Something answered at this address but has no /api/health - is it the MCC?"
        return False, self._reason(code, body)


def make_crane(base_url: str = "", token: str = "", log=None, report_url=None) -> CraneBridge:
    """位址有設就交給 MCC,沒設就用模擬。位址與 token 來自 ⚙ 設定頁(mcc_settings.json)。

    預設是模擬,而不是「試著連、連不到再退回」—— 連不到的時候要吵,
    不要安靜地變成假的。要接真機就明確設定位址。
    """
    url = (base_url or "").strip()
    if not url:
        return MockCrane(log, report_url=report_url)
    return HttpCrane(url, token, log, report_url=report_url)
