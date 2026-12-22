# -*- coding: utf-8 -*-
"""假的天車控制中心(MCC)—— 照 docs/MCC_MOTION_API.md 回應,不碰任何硬體。

用途
────
    MCC 那邊還沒照新約定實作之前,用它把 ACQUA Automation 這邊整條路跑通;
    tests/test_crane.py 也用它(在同一個行程裡起一個)。
    作業走完會照 body 裡的 report_url 回報(docs §5),跟真的 MCC 該做的一樣。

用法
────
    python tools/fake_mcc.py                     預設 port 5001,每個作業 3 秒走完
    python tools/fake_mcc.py --port 5099 --seconds 1 --token abc
    python tools/fake_mcc.py --fail "pi-05 SZMA,3350: Exceeded Max travel"
    python tools/fake_mcc.py --not-ready "Some axes are not homed: hat.rot (pi-05 RH)"

    然後在 ⚙ 設定頁填 MCC 位址 127.0.0.1、port 5001,
    擺位清單加 AR_1m5 / RR_2m3 / RR_3m5(假 MCC 只認得這三個)。

只用標準函式庫,跟服務本身沒有相依。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

#: 假 MCC 認得的擺位名稱(= setup_id,照 ⚙ 設定頁的命名規則)。大小寫不分。
DEFAULT_SETUPS = ["AR_1m5", "RR_2m3", "RR_3m5"]


class FakeMCC:
    """行為可調的假 MCC。測試直接改屬性:

        seconds      作業從送出到 done 要幾秒
        token        有值就要求 Authorization: Bearer <token>
        setups       認得的擺位名稱 [str]
        refuse       (狀態碼, 訊息):下一個作業直接拒絕(用一次就清掉)
        not_ready    (狀態碼, 訊息):**每一個**作業與檢查都拒絕(例如有軸沒歸位)
        fail_with    作業最後以 error 結束,error = 這個字串
        received     收到的每一個 POST /api/motion/jobs body
        checked      收到的每一個 POST /api/motion/check body
        reported     作業結束時打 report_url 的結果 [(url, body, 狀態碼或錯誤)]
    """

    def __init__(self, port=0, seconds=3.0, token="", setups=None):
        self.seconds = float(seconds)
        self.token = token or ""
        self.setups = list(setups if setups is not None else DEFAULT_SETUPS)
        self.refuse = None
        self.not_ready = None
        self.fail_with = None
        self.received = []
        self.checked = []
        self.reported = []
        self.jobs = {}
        self._lock = threading.Lock()
        self._seq = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.port = self.server.server_address[1]

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.port

    # ── 作業 ────────────────────────────────────────
    def _state_of(self, job):
        """依經過時間算出狀態 —— 不用背景執行緒,查的時候才算。"""
        if job["state"] in ("done", "error", "aborted"):
            return job
        if time.time() - job["created"] >= job["seconds"]:
            if job["fail_with"]:
                job.update(state="error", error=job["fail_with"])
            else:
                job.update(state="done")
        else:
            job["state"] = "running"
        return job

    def _running(self):
        return any(self._state_of(j)["state"] in ("queued", "running")
                   for j in self.jobs.values())

    def _setup(self, body):
        """(擺位, None) 或 (None, (狀態碼, body))。跟作業共用同一套檢查。"""
        if "setup_id" not in body:
            return None, (400, {"status": "error", "error": "setup_id is required"})
        sid = str(body.get("setup_id") or "").strip()
        hit = next((s for s in self.setups if s.lower() == sid.lower()), None)
        if hit is None:
            return None, (404, {"status": "error",
                                "error": "No setup %r on this control center" % sid})
        if self.not_ready:
            code, msg = self.not_ready
            return None, (code, {"status": "error", "error": msg})
        return hit, None

    def _create(self, body):
        if self.refuse:
            code, msg = self.refuse
            self.refuse = None
            return code, {"status": "error", "error": msg}
        setup, problem = self._setup(body)
        if problem:
            return problem
        with self._lock:
            if self._running():
                return 409, {"status": "error", "error": "another motion job is running"}
            self._seq += 1
            jid = "j-%d" % self._seq
            self.jobs[jid] = {"job_id": jid, "label": setup, "setup_id": setup,
                              "state": "queued", "error": None,
                              "created": time.time(), "seconds": self.seconds,
                              "fail_with": self.fail_with}
        if body.get("report_url"):
            t = threading.Timer(self.seconds + 0.05, self._report,
                                (jid, str(body["report_url"]), body.get("request_id")))
            t.daemon = True
            t.start()
        return 202, {"status": "success", "job_id": jid}

    def _report(self, jid, url, request_id):
        """作業結束 → POST report_url(docs §5)。失敗只記下來,不重試。"""
        with self._lock:
            job = self.jobs.get(jid)
            if job is None:
                return
            job = self._state_of(job)
            body = {"request_id": request_id, "job_id": jid, "setup_id": job["setup_id"],
                    "state": job["state"], "error": job["error"]}
        req = Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                      headers={"Content-Type": "application/json"})
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with urlopen(req, timeout=5) as r:
                result = r.status
        except HTTPError as exc:
            result = exc.code
        except (URLError, OSError) as exc:
            result = str(exc)
        self.reported.append((url, body, result))

    def _check(self, body):
        setup, problem = self._setup(body)
        if problem:
            return problem
        with self._lock:
            if self._running():
                return 409, {"status": "error", "error": "another motion job is running"}
        return 200, {"status": "success", "check": True, "label": setup,
                     "moves": 3, "unchanged": 0, "eta_seconds": self.seconds}

    def _get(self, jid):
        with self._lock:
            job = self.jobs.get(jid)
            if job is None:
                return 404, {"status": "error", "error": "no such job"}
            job = self._state_of(job)
            view = {k: job[k] for k in ("job_id", "label", "state", "error")}
        return 200, {"status": "success", "job": view}

    # ── HTTP ────────────────────────────────────────
    def _handler(self):
        mcc = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):     # 安靜一點
                if mcc is not None and getattr(mcc, "verbose", False):
                    sys.stderr.write("[fake-mcc] " + fmt % args + "\n")

            def _send(self, code, body):
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _authorized(self):
                if not mcc.token:
                    return True
                return self.headers.get("Authorization") == "Bearer " + mcc.token

            def do_GET(self):
                if self.path == "/api/health":
                    return self._send(200, {"status": "success", "fake": True,
                                            "token_required": bool(mcc.token)})
                if not self._authorized():
                    return self._send(401, {"status": "error", "error": "bad token"})
                m = re.match(r"^/api/motion/jobs/([^/]+)$", self.path)
                if m:
                    return self._send(*mcc._get(m.group(1)))
                self._send(404, {"status": "error", "error": "not found"})

            def do_POST(self):
                # Read the body first, even when refusing: on Windows, answering before the
                # body is read resets the connection and the client never sees the 401.
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                if not self._authorized():
                    return self._send(401, {"status": "error", "error": "bad token"})
                if self.path not in ("/api/motion/jobs", "/api/motion/check"):
                    return self._send(404, {"status": "error", "error": "not found"})
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    return self._send(400, {"status": "error", "error": "body is not JSON"})
                if not isinstance(body, dict):
                    return self._send(400, {"status": "error", "error": "body must be an object"})
                if self.path == "/api/motion/check":
                    mcc.checked.append(body)
                    reply = mcc._check(body)
                else:
                    mcc.received.append(body)
                    reply = mcc._create(body)
                if mcc.verbose:
                    sys.stderr.write("[fake-mcc] POST %s %s -> %d\n"
                                     % (self.path, json.dumps(body), reply[0]))
                self._send(*reply)

        return H

    verbose = False

    def start(self):
        threading.Thread(target=self.server.serve_forever, daemon=True,
                         name="fake-mcc").start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=5001)
    ap.add_argument("--seconds", type=float, default=3.0, help="每個作業幾秒走完")
    ap.add_argument("--token", default="", help="要求的 API token(留空 = 不檢查)")
    ap.add_argument("--fail", default="", help="每個作業都以這個 error 結束")
    ap.add_argument("--not-ready", default="",
                    help="每個作業與檢查都回 409 + 這個訊息(模擬有軸沒歸位)")
    args = ap.parse_args()
    sys.stderr.reconfigure(encoding="utf-8")

    mcc = FakeMCC(args.port, args.seconds, args.token)
    mcc.fail_with = args.fail or None
    mcc.not_ready = (409, args.not_ready) if args.not_ready else None
    mcc.verbose = True
    print("fake MCC on %s (each job takes %.1fs%s%s%s) - Ctrl+C to stop"
          % (mcc.url, mcc.seconds, ", token required" if args.token else "",
             ", every job fails" if args.fail else "",
             ", nothing is ready" if args.not_ready else ""))
    print("setups: " + ", ".join(mcc.setups))
    try:
        mcc.server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
