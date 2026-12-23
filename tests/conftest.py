"""共用的 fixture:整套服務(app.py 的路由 + 工作執行緒 + 模擬後端)起在暫存資料夾。

⚠️ 一定要在 import app 之前設 ACQUA_DATA_DIR —— 不然測試會寫到專案資料夾裡
   真的 prefs.json / plans/ / mcc_settings.json(以前就是因為這樣一直沒有 API 測試)。
   fixture 會檢查 app.DATA_DIR 真的是暫存資料夾,不是的話整個測試直接停下來。
"""
import json
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]

#: 模擬後端:不失敗、不等待 —— 結果可預期(acqua/backend_mock.py 的 "mock" 區塊)
FAST_MOCK = {"fail_rate": 0.0, "seconds_per_smd": [0.0, 0.0]}
GROUP, PROJECT = "Standards", "Speakerphone Certification"


def mock_config(**mock):
    with open(os.path.join(ROOT, "config.example.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["backend"] = "mock"
    cfg["mock"] = dict(FAST_MOCK, **mock)
    return cfg


@pytest.fixture(scope="session")
def appmod(tmp_path_factory):
    data = str(tmp_path_factory.mktemp("acqua-data"))
    os.environ["ACQUA_DATA_DIR"] = data
    import app as appmod                                   # noqa: E402 — 要在設好環境變數之後
    if os.path.normcase(appmod.DATA_DIR) != os.path.normcase(os.path.abspath(data)):
        pytest.exit("app.DATA_DIR is not the temp folder - refusing to touch real data", 2)
    worker = appmod.start_services(mock_config(), port=5999)
    assert worker.ready.wait(15), "mock worker did not start"
    yield appmod
    appmod.stop_services()


@pytest.fixture
def client(appmod):
    """每個測試開始前:沒有在跑、沒有殘留旗標、模擬參數回到「快、不失敗」。"""
    wait_idle(appmod)
    appmod.state.set(cancel_requested=False, paused=False)
    appmod.config["mock"] = dict(FAST_MOCK)
    return appmod.app.test_client()


def wait_idle(appmod, limit=20.0):
    end = time.time() + limit
    while appmod.state.snapshot().get("running") or appmod.worker.busy():
        assert time.time() < end, "run did not finish"
        time.sleep(0.02)


def call(client, method, url, body=None):
    """(狀態碼, JSON)。JSON 是 null 就回 None;不是 JSON 回 {}。"""
    r = client.open(url, method=method, json=body)
    return r.status_code, (r.get_json() if r.is_json else {})


def open_project(client):
    """連線 → 開專案 → 選 DUT → 載入測項。回 (state snapshot, 可以自動跑的測項)。"""
    for url, body in (("/acqua/api/connect", {"server": "MOCK", "database": "MOCK_Demo"}),
                      ("/acqua/api/open-project", {"group": GROUP, "project": PROJECT}),
                      ("/acqua/api/select-mo", {"title": "DUT_001"}),
                      ("/acqua/api/list-smds", {})):
        code, b = call(client, "POST", url, body)
        assert code == 200 and b.get("ok"), (url, code, b)
    s = b["state"]
    auto = [x for x in s["smds"] if not x.get("manual")]
    return s, auto
