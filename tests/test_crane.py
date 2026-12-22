"""acqua/crane.py:送 setup_id(= ⚙ 設定頁的擺位名稱)給 MCC、輪詢到結束、開跑前的檢查。

HttpCrane 對著 tools/fake_mcc.py(同一個行程裡起一個,真的走 HTTP);
MockCrane 不發任何 HTTP。

    python -m pytest tests -q
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]

from acqua.crane import HttpCrane, MockCrane, local_address_toward, make_crane  # noqa: E402
from fake_mcc import FakeMCC                                            # noqa: E402

SID = "RR_2m3"                           # fake_mcc 認得的擺位之一


def wait_idle(c, limit=5.0):
    end = time.time() + limit
    while c.busy():
        assert time.time() < end, "crane never finished"
        time.sleep(0.02)


@pytest.fixture
def mcc():
    m = FakeMCC(seconds=0.2).start()
    yield m
    m.stop()


def crane(mcc, token="", report_url=None):
    c = HttpCrane(mcc.url, token, report_url=report_url)
    c.poll_seconds = 0.02
    return c


# ── 送出:setup_id + request_id(+ report_url)─────────

def test_job_body_is_setup_id_and_request_id(mcc):
    c = crane(mcc)
    job = c.submit(SID, label="RR 2.3m")
    assert mcc.received == [{"setup_id": SID, "request_id": job["id"]}]


def test_report_url_is_sent_when_known(mcc):
    c = crane(mcc, report_url=lambda: "http://10.0.0.5:5000/acqua/api/mcc/report")
    c.submit(SID)
    assert mcc.received[-1]["report_url"] == "http://10.0.0.5:5000/acqua/api/mcc/report"


def test_fake_mcc_reports_the_end_of_the_job(mcc):
    """假 MCC 照 docs §5 回報:走完打 report_url,帶回 request_id。"""
    got = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = "http://127.0.0.1:%d/acqua/api/mcc/report" % srv.server_address[1]
        c = crane(mcc, report_url=lambda: url)
        job = c.submit(SID)
        end = time.time() + 5
        while not got and time.time() < end:
            time.sleep(0.02)
        assert got and got[0]["request_id"] == job["id"] and got[0]["state"] == "done"
        assert got[0]["setup_id"] == SID and got[0]["job_id"] == "j-1"
    finally:
        srv.shutdown()
        srv.server_close()


def test_polls_until_done(mcc):
    c = crane(mcc)
    c.submit(SID)
    assert c.busy()
    wait_idle(c)
    job = c.job()
    assert job["state"] == "done" and job["error"] is None and job["remote_id"] == "j-1"


def test_job_error_is_reported(mcc):
    mcc.fail_with = "pi-05 SZMA,3350: Exceeded Max travel"
    c = crane(mcc)
    c.submit(SID)
    wait_idle(c)
    assert c.job()["state"] == "error" and "Exceeded Max travel" in c.job()["error"]


@pytest.mark.parametrize("refuse", [(409, "Some axes are not homed: hat.rot"),
                                    (503, "pi-05 is offline")])
def test_refusal_raises_with_the_mcc_reason_and_keeps_no_job(mcc, refuse):
    mcc.refuse = refuse
    c = crane(mcc)
    with pytest.raises(RuntimeError, match=refuse[1]):
        c.submit(SID)
    assert c.job() is None and not c.busy()


def test_unknown_setup_is_refused(mcc):
    with pytest.raises(RuntimeError, match="No setup 'gone'"):
        crane(mcc).submit("gone")


def test_one_job_at_a_time(mcc):
    c = crane(mcc)
    c.submit(SID)
    with pytest.raises(RuntimeError, match="already in progress"):
        c.submit(SID)


def test_job_vanished_is_an_error(mcc):
    c = crane(mcc)
    c.submit(SID)
    mcc.jobs.clear()                     # MCC 重開過
    wait_idle(c)
    assert c.job()["state"] == "error" and "no longer knows" in c.job()["error"]


def test_poll_failure_is_not_a_failure(mcc):
    c = crane(mcc)
    c.submit(SID)
    c.base = "http://127.0.0.1:1"        # 暫時連不上
    time.sleep(0.05)
    assert c.busy() and "Cannot reach" in c.job()["poll_error"]


def test_unreachable_mcc_raises():
    c = HttpCrane("http://127.0.0.1:1")
    with pytest.raises(RuntimeError, match="Cannot reach"):
        c.submit(SID)


def test_token(mcc):
    mcc.token = "abc"
    with pytest.raises(RuntimeError, match="401"):
        crane(mcc).submit(SID)
    crane(mcc, token="abc").submit(SID)
    assert mcc.received[-1]["setup_id"] == SID


# ── 開跑前的檢查與擺位清單 ──────────────────────────

def test_check_passes_and_sends_nothing_to_move(mcc):
    assert crane(mcc).check(SID) == (True, None)
    assert mcc.checked == [{"setup_id": SID}] and mcc.received == []


def test_check_reports_why_not(mcc):
    mcc.not_ready = (409, "Some axes are not homed: hat.rot (pi-05 RH)")
    ok, err = crane(mcc).check(SID)
    assert not ok and "409" in err and "not homed" in err
    ok, err = crane(mcc).check("gone")
    assert not ok and "404" in err


def test_check_when_mcc_is_unreachable():
    ok, err = HttpCrane("http://127.0.0.1:1").check(SID)
    assert not ok and "Cannot reach" in err


def test_ping(mcc):
    ok, detail = crane(mcc).ping()
    assert ok and "200" in detail
    ok, detail = HttpCrane("http://127.0.0.1:1").ping()
    assert not ok and "Cannot reach" in detail
    assert MockCrane().ping()[0] is False


def test_local_address_toward():
    assert local_address_toward("127.0.0.1", 5001) == "127.0.0.1"
    assert local_address_toward("", 5001) == ""


# ── 沒接 MCC ───────────────────────────────────────

def test_mock_pretends_and_logs_what_it_would_send():
    lines = []
    c = MockCrane(log=lambda t, level="info": lines.append(t), seconds=0.05)
    c.submit("mock-a", label="mock-A")
    assert c.busy()
    wait_idle(c)
    assert c.job()["state"] == "done"
    assert any('POST /api/motion/jobs {"setup_id": "mock-a", "request_id": ' in t for t in lines)
    assert c.check("anything") == (True, None)


def test_make_crane_picks_mock_without_an_address():
    assert make_crane("").kind == "mock"
    assert make_crane("  ").kind == "mock"
    assert make_crane("http://127.0.0.1:5001").kind == "http"
