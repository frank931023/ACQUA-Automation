"""執行緒安全的共用狀態。

COM 工作執行緒「寫」,Flask 的請求執行緒「讀」。
這是兩邊唯一的資料交會點 —— Flask 執行緒絕對不可以直接碰 COM 物件。
"""
import logging
from typing import Any, Deque, Dict, List
import threading
import time
from collections import deque


class SharedState:
    def __init__(self, max_events: int = 2000):
        self._lock = threading.RLock()
        self._seq = 0
        self._events: Deque[dict] = deque(maxlen=max_events)

        # 連線
        self.backend_kind = "unknown"
        self.acqua_ready = False
        self.connected = False
        self.server = None
        self.database = None
        self.databases: List[dict] = []            # [{name, is_acqua, online, smds, mmds, results}]

        # 階層
        self.project_groups: List[dict] = []       # [{"name": str, "projects": [str]}]
        self.open_group = None
        self.open_project = None
        self.measurement_object = None

        # 測項
        self.smds: List[dict] = []                 # [{"row_id": int, "title": str}]

        # ⭐ 混合模式:ACQUA 變數(條件執行的依據)
        self.variables: List[dict] = []            # [{"name","value","type","state","state_text"}]
        self.prediction = None         # 變數驅動的事前預測結果

        # 數值結果(走 SQL 讀回來的,含極限值)
        self.values: List[dict] = []               # [{smd, dut, status, values:[...]}]

        #: 執行紀錄(持久化)—— 由 app.py 在啟動時注入
        self.runlog: Any = None                # acqua.runlog.RunLog;服務啟動時接上

        # 執行狀態
        self.running = False
        self.cancel_requested = False
        self.current = None            # {"title": str, "index": int, "total": int}
        self.progress = None           # {"text": str, "value": int, "total": int}
        # 硬體連接設定 —— 跑之前要知道現在用的是哪一組
        self.hardware_settings: List[dict] = []    # [{"name","active","saved"}]
        self.hardware_active = None
        #: labCORE 麥克風供電的快取。由工作執行緒閒置時更新 ——
        #: 路由只讀這份,不排進佇列,量測進行中也要能讀。
        self.mic_power = None
        #: 這一批裡「指定了擺位但沒套用成功」的測項。
        #: 無人值守時沒人看得到執行中的警告,所以要讓它活到跑完的摘要
        #: (見 acqua_scripts/SETUP_AUTOMATION_PLAN.md 防線 ⑤)。
        self.setup_not_applied: List[dict] = []
        #: 換擺位失敗、序列停在某一筆前面等人按 Retry / Skip 時的內容。
        #: {"setup_id","setup_name","row_id","title","reason","since"};沒在等是 None
        self.setup_hold = None
        #: 機構橋接是哪一種:"mock"(沒接 MCC,假裝成功)/ "http"(真的 MCC)。
        #: 畫面要一直看得到 —— 「以為機構有動,其實是模擬的」是最貴的誤會。
        self.crane_kind = None
        # ACQUA 開了對話框在等人時,把內容與按鈕端到 UI
        self.blocking_window = None    # {"hwnd","cls","title","buttons","message"}
        self.paused = False            # 逐項模式:停在兩筆之間
        # 從條件式反推的精靈選項(取代 ACQUA 那個 Tcl/Tk 視窗)
        self.wizard_groups: List[dict] = []
        # 哪個精靈管哪些變數(從 config 來,對應是推的)
        self.wizard_scopes: Dict[str, list] = {}
        self.results: List[dict] = []              # [{"title","row_id","status","passed","retries","ts"}]
        # 目前上下文 (server|database|idProject)。前端拿它當快取 key ——
        # 值一變就把勾選、結果對照、精靈選項全部丟掉。見 acqua/context.py
        self.ctx = None

    # ── 事件串流(給 SSE 用)──────────────────────────
    def emit(self, kind: str, **payload):
        with self._lock:
            self._seq += 1
            self._events.append({"seq": self._seq, "kind": kind, "ts": time.time(), **payload})

    def events_since(self, seq: int):
        with self._lock:
            return [e for e in self._events if e["seq"] > seq]

    def log(self, text: str, level: str = "info"):
        self.emit("log", text=text, level=level)

    # ── 快照 ────────────────────────────────────────
    def snapshot(self) -> dict:
        with self._lock:
            passed = sum(1 for r in self.results if r["passed"])
            return {
                "backend": self.backend_kind,
                "acqua_ready": self.acqua_ready,
                "connected": self.connected,
                "server": self.server,
                "database": self.database,
                "databases": self.databases,
                "project_groups": self.project_groups,
                "open_group": self.open_group,
                "open_project": self.open_project,
                "measurement_object": self.measurement_object,
                "smds": self.smds,
                "variables": self.variables,
                "prediction": self.prediction,
                "values": self.values,
                "running": self.running,
                "cancel_requested": self.cancel_requested,
                "current": self.current,
                "progress": self.progress,
                "hardware_settings": self.hardware_settings,
                "hardware_active": self.hardware_active,
                "mic_power": self.mic_power,
                "setup_not_applied": self.setup_not_applied,
                "setup_hold": self.setup_hold,
                "crane_kind": self.crane_kind,
                "blocking_window": self.blocking_window,
                "paused": self.paused,
                "wizard_groups": self.wizard_groups,
                "wizard_scopes": self.wizard_scopes,
                "results": self.results,
                "ctx": self.ctx,
                "summary": {
                    "total": len(self.results),
                    "passed": passed,
                    "failed": len(self.results) - passed,
                    # 跑完只看摘要也要看得出有疑慮的筆數(計畫書防線 ⑤)
                    "setup_warn": sum(1 for r in self.results
                                      if r.get("setup_warn")),
                    # 量測當下硬體條件不對(供電 / USB)—— 一樣會 PASS,一樣要看得到
                    "hw_warn": sum(1 for r in self.results if r.get("hw_warn")),
                    # 量測中 ACQUA 跳出要人處理的視窗、沒人回答被收掉 —— 這一筆有問題
                    "window_warn": sum(1 for r in self.results if r.get("window_warn")),
                },
                "seq": self._seq,
            }

    # ── 供工作執行緒更新 ─────────────────────────────
    def set(self, **kw):
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)
        self.emit("state")

    def add_result(self, title, row_id, status, passed, retries=0,
                   code=None, path="", hw_warn="", window_warn="", source="event"):
        """記一筆結果。

        `code` 是數值狀態碼:ACQUA 的 0-8,或我們自己標的負數
        (見 acqua/constants.py 的 EMEResult)。只存名稱是不夠的 ——
        UI 要能按狀態碼分組統計,名稱字串沒辦法穩定對應。

        `setup_warn` 把「這一筆沒套用到指定擺位」焊進結果裡(計畫書防線 ⑤)。
        在這裡標是因為擺位是**送出前**判斷的 —— 結果記下來的時候,
        該筆的未套用紀錄一定已經存在。標進結果而不是讓畫面去 join,
        是為了讓它跟著 CSV、跟著 runs/current.json 一起活下來。

        `hw_warn` 同理:量測進行中取樣到的硬體條件問題(見 labcore.condition_issues)。
        `window_warn` 同理:量測中 ACQUA 跳出要人處理、沒人回答被收掉的視窗
        (見 winwatch「問人沒人回答」)。判定照 ACQUA 的記,但這一筆有問題。
        `source` 是判定從哪來:"event" = ACQUA 的結果事件,"sql" = 沒收到事件、
        從資料庫查到 ACQUA 確實存了一筆,"ours" = 我們自己標的負數碼。
        """
        with self._lock:
            warn = next((w["wanted"] for w in (self.setup_not_applied or [])
                         if w.get("row_id") == row_id), "")
            rec = {
                "title": title, "row_id": row_id, "status": status,
                "code": (int(code) if code is not None else None),
                "path": path or "",
                "setup_warn": warn,
                "hw_warn": hw_warn or "",
                "window_warn": window_warn or "",
                "source": source,
                "passed": bool(passed), "retries": retries, "ts": time.time(),
            }
            self.results.append(rec)
        self.emit("result", title=title, passed=bool(passed), status=status)
        return rec          # 呼叫端拿它去寫 runlog,不用再查一次擺位

    def clear_results(self):
        with self._lock:
            self.results = []
        self.emit("state")


# ── 日誌:全專案同一條路 ─────────────────────────────
#
# 給使用者看的訊息一律走 state.log(網頁的日誌 / 執行視窗、SSE)。
# 不拿 state 的模組(jsonfile、testplans…)用標準的 logging.getLogger(__name__),
# 這個 handler 把 acqua.* 的 WARNING 以上轉進 state.log —— 不會再有
# 「出錯了但只有主控台看得到、或根本沒人看到」的情況。
class StateLogHandler(logging.Handler):
    """logging → SharedState.log。"""

    def __init__(self, state: "SharedState"):
        super().__init__(level=logging.WARNING)
        self.state = state

    def emit(self, record):
        try:
            level = "error" if record.levelno >= logging.ERROR else "warn"
            self.state.log(record.getMessage(), level)
        except Exception:                                   # noqa: BLE001
            self.handleError(record)                        # logging 的標準處理:印到 stderr


def attach_logging(state: "SharedState") -> StateLogHandler:
    """把 acqua.* 的 logging 接到這個 state。重複呼叫只會有一個 handler。"""
    logger = logging.getLogger("acqua")
    for h in list(logger.handlers):
        if isinstance(h, StateLogHandler):
            logger.removeHandler(h)
    handler = StateLogHandler(state)
    logger.addHandler(handler)
    if logger.level == logging.NOTSET or logger.level > logging.WARNING:
        logger.setLevel(logging.WARNING)
    return handler
