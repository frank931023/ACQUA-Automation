# -*- coding: utf-8 -*-
"""錯誤的分類與共通處理 —— 全專案同一套。

例外階層
────────
每一類都繼承自 Python 內建的對應例外(ValueError / RuntimeError),所以既有的
`except ValueError` / `except RuntimeError` 照樣抓得到 —— 新舊程式可以並存,不用一次改完。

    AcquaError(RuntimeError)                 所有「我們知道是什麼問題」的錯誤
    ├─ InvalidInput(AcquaError, ValueError)  使用者 / 呼叫端給的東西不合規則   → HTTP 400
    ├─ NotFound(AcquaError, KeyError)        要的東西不存在(計畫、擺位…)       → HTTP 404
    ├─ Conflict(AcquaError)                  現在的狀態不允許(正在跑、上下文不符)→ HTTP 409
    └─ ExternalError(AcquaError)             外部系統出錯(ACQUA COM、SQL、MCC、labCORE)→ HTTP 502

app.py 對 AcquaError 有統一的 errorhandler:回 {"ok": false, "error": 訊息} 加上 http_status。
其他沒預期的例外也有 handler:回 JSON 500 並帶一個錯誤編號,同一個編號連同 traceback
記進日誌 —— 網頁看到的編號對得到日誌裡的那一筆(以前回的是 Flask 的 HTML 500 頁,
前端只會說「Response was not valid JSON」)。

「盡力而為」的呼叫
──────────────────
有些失敗本來就不該擋住流程(收尾時關視窗監看器、寫一筆輔助紀錄…)。以前寫成
`except Exception: pass`,失敗了沒有任何痕跡。一律改用 best_effort():失敗照樣不擋流程,
但一定留一筆紀錄。
"""
from __future__ import annotations

import contextlib
import logging
from typing import Optional

log = logging.getLogger(__name__)


class AcquaError(RuntimeError):
    """已知類型的錯誤。http_status 給 web 層用。"""
    http_status = 500


class InvalidInput(AcquaError, ValueError):
    http_status = 400


class NotFound(AcquaError, KeyError):
    http_status = 404

    def __str__(self):                      # KeyError 的 str() 會多一對引號
        return str(self.args[0]) if self.args else ""


class Conflict(AcquaError):
    http_status = 409


class ExternalError(AcquaError):
    http_status = 502


@contextlib.contextmanager
def best_effort(what: str, logger: Optional[logging.Logger] = None,
                level: int = logging.WARNING):
    """失敗不擋流程,但一定記一筆。只吞 Exception(不吞 KeyboardInterrupt / SystemExit)。

        with best_effort("關閉視窗監看器"):
            watcher.stop()
    """
    try:
        yield
    except Exception as exc:                                # noqa: BLE001 — 這支的目的就是這個
        (logger or log).log(level, "could not %s (carrying on): %s: %s",
                            what, type(exc).__name__, exc)
