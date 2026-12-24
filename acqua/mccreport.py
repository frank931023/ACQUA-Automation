# -*- coding: utf-8 -*-
"""MCC 送回來的回報 → 記進 logs/mcc_reports.md。

方向:MCC → ACQUA Automation(`POST /acqua/api/mcc/report`,規格見
docs/MCC_MOTION_API.md §5)。我們送作業時會附 `report_url`,MCC 走完
(或失敗、中止)就打這支。

**目前只記錄,不拿來判斷。** 換擺位有沒有到位,還是照輪詢
GET /api/motion/jobs/<id> 的結果(那條路已經跑通、有逾時)。回報先記下來,
兩邊對得起來之後,再決定要不要讓它取代輪詢(2026-12-23 使用者:
「送回來的 api 可以先寫入 md 紀錄就好」)。

一行一筆、Markdown 表格,打開就能看;最近 50 筆也留在記憶體給 ⚙ 設定頁顯示。
"""
from __future__ import annotations

from typing import Deque
import collections
import io
import json
import os
import threading
from datetime import datetime

from .errors import InvalidInput

STATES = ("queued", "running", "done", "error", "aborted")
_FIELDS = ("request_id", "job_id", "setup_id", "state", "error")
_MAX = {"request_id": 64, "job_id": 64, "setup_id": 64, "state": 16, "error": 300}
_HEADER = ("# MCC reports\n\n"
           "Every `POST /acqua/api/mcc/report` from the MCC (format: docs/MCC_MOTION_API.md). "
           "Logged only - whether a setup switch worked is still decided by polling.\n\n"
           "| received | from | request_id | job_id | setup_id | state | error | other fields |\n"
           "|---|---|---|---|---|---|---|---|\n")


def _cell(v) -> str:
    """表格的一格:不能有 | 和換行。"""
    return str(v if v is not None else "").replace("\\", "\\\\").replace("|", "\\|") \
        .replace("\r", " ").replace("\n", " ").strip()


def parse(body) -> dict:
    """驗證回報內容。不合格丟 ValueError(訊息回給 MCC)。"""
    if not isinstance(body, dict):
        raise InvalidInput("body must be a JSON object")
    state = str(body.get("state") or "").strip().lower()
    if state not in STATES:
        raise InvalidInput("state must be one of " + " / ".join(STATES))
    if not str(body.get("setup_id") or "").strip():
        raise InvalidInput("setup_id is required")
    out = {}
    for k in _FIELDS:
        v = body.get(k)
        out[k] = "" if v is None else str(v).strip()[:_MAX[k]]
    out["state"] = state
    extra = {k: v for k, v in body.items() if k not in _FIELDS}
    out["extra"] = json.dumps(extra, ensure_ascii=False)[:300] if extra else ""
    return out


class MccReports:
    def __init__(self, base_dir: str):
        self.path = os.path.join(base_dir, "logs", "mcc_reports.md")
        self._recent: Deque[dict] = collections.deque(maxlen=50)
        self._lock = threading.Lock()

    def record(self, body, source: str = "") -> dict:
        """驗證 → 加一行到 md → 回這一筆。不合格丟 ValueError,什麼都不寫。"""
        r = parse(body)
        r["received"] = datetime.now().isoformat(timespec="seconds")
        r["source"] = str(source or "")[:64]
        line = "| " + " | ".join(_cell(r[k]) for k in (
            "received", "source", "request_id", "job_id", "setup_id",
            "state", "error", "extra")) + " |\n"
        with self._lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            new = not os.path.exists(self.path)
            with io.open(self.path, "a", encoding="utf-8", newline="\n") as f:
                if new:
                    f.write(_HEADER)
                f.write(line)
            self._recent.append(r)
        return r

    def recent(self) -> list:
        """最近收到的(新的在前)。服務重開就清掉 —— 完整的在 md 檔裡。"""
        with self._lock:
            return list(reversed(self._recent))
