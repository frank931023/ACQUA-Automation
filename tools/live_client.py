# -*- coding: utf-8 -*-
"""實機測試(test_nonblocking / test_sop)共用:打本機服務的 API、挑測項。

測項一律從**目前開著的專案**挑,不寫死任何 row_id —— 不同資料庫的
row_id 必然重疊且指向別的東西(見 acqua/context.py)。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:5000"


def call(path, body=None, timeout=30, raw=False):
    """回 (http 狀態碼, 內容, 耗時秒)。連不上回 (0, 錯誤字串, 耗時)。"""
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers,
                                 method="POST" if body is not None else "GET")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            txt = r.read().decode("utf-8", "replace")
            return r.status, (txt if raw else json.loads(txt or "{}")), time.time() - t0
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(txt or "{}"), time.time() - t0
        except Exception:                                   # noqa: BLE001
            return e.code, txt, time.time() - t0
    except Exception as exc:                                # noqa: BLE001
        return 0, str(exc), time.time() - t0


def status():
    _, s, _ = call("/acqua/api/status")
    return s if isinstance(s, dict) else {}


def runnable(smd):
    """拿來驗流程的測項:可以無人值守(不是需人工的、不是腳本),而且真的會量
    (不是只顯示說明文件的 Info —— ACQUA 對它回 Done、不存結果,驗不到東西)。"""
    return (not smd.get("manual") and smd.get("kind") != "script"
            and not smd.get("document"))


def pick(smds, n, folder=""):
    """第一個(或路徑含 folder 的)資料夾裡,前 n 筆可以無人值守的測項。

    取同一個資料夾:資料夾裡常是「錄音 → 分析」接著跑,拆開挑會讓分析類
    拿不到資料。
    """
    first = next((x for x in smds if runnable(x)
                  and folder.lower() in (x.get("path") or "").lower()), None)
    if first is None:
        return []
    return [x for x in smds if x.get("path") == first["path"] and runnable(x)][:n]
