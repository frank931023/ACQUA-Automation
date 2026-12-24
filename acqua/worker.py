"""COM 工作執行緒。

⭐ 這是整個架構的核心,原因是 COM 與 Flask 的執行緒模型互相衝突:

  - COM 事件需要 STA(單執行緒公寓)+ 持續運轉的訊息幫浦
  - Flask 每個 HTTP 請求跑在不同的執行緒上
  - COM 物件不能隨意跨執行緒使用(要 marshaling)

解法:讓「一條」專屬執行緒獨佔 COM 物件,Flask 只能透過命令佇列跟它溝通。

    瀏覽器 ──HTTP──> Flask(多執行緒)
                        │  submit(命令)
                        ↓
                  [ 命令佇列 Queue ]
                        │
                        ↓
             ⭐ AcquaWorker(單一 STA 執行緒)
                - CoInitializeEx(APARTMENTTHREADED)
                - 獨佔 AcquaApplication 物件
                - 閒置時跑訊息幫浦
                - 唯一碰 COM 的地方
                        │
                        ↓
                  [ SharedState(有鎖)]
                        │
              Flask 讀取 ←┘
"""
import queue
import threading
import time
import traceback
from typing import Any, Callable, Optional

from .errors import best_effort
from .state import SharedState


class Command:
    """一個待執行的命令,附帶可等待的結果。"""

    def __init__(self, name: str, kwargs: dict):
        self.name = name
        self.kwargs = kwargs
        self.done = threading.Event()
        self.result: Any = None
        self.error: Optional[BaseException] = None

    def wait(self, timeout=None):
        if not self.done.wait(timeout):
            raise TimeoutError(f"command timed out: {self.name}")
        if self.error:
            raise self.error
        return self.result


class AcquaWorker(threading.Thread):
    def __init__(self, backend_factory, state: SharedState, config: dict, before_item=None):
        super().__init__(name="acqua-com-worker", daemon=True)
        #: 每一筆送出前的鉤子(擺位),見 AcquaBackend.before_item。backend 建好就掛上,
        #: 在 ready 之前 —— 以前是另一條執行緒等 ready 之後才掛,中間有空窗。
        self._before_item = before_item
        self._q: "queue.Queue[Command]" = queue.Queue()
        self._backend_factory = backend_factory
        self._config = config
        self.state = state
        self.backend: Any = None             # AcquaBackend;run() 一開始才建
        # ⚠️ 不能叫 _stop ——  threading.Thread 自己有一個內部方法叫
        #    _stop(),被屬性蓋掉之後 is_alive() 會在「執行緒已結束」
        #    那一刻丟 TypeError: 'Event' object is not callable。
        #    也就是剛好在最需要知道它死了的時候爆掉。
        self._stop_event = threading.Event()
        self.ready = threading.Event()
        self.init_error: Optional[BaseException] = None
        #: 正在執行的命令名稱(閒置時為 None)。
        #: 用來分辨「state.running 是真的在跑」還是「上一輪死掉留下的旗標」。
        self._running_cmd = None
        #: COM 心跳。閒置迴圈每次打訊息幫浦都會更新 ——
        #: 幫浦丟例外就代表 COM 那端斷了。/api/health 只讀這個,
        #: 不主動去碰 COM(量測跑起來時佇列是塞住的)。
        self.last_pump_ok = 0.0
        self.last_pump_error = None
        #: 麥克風供電快取上次更新的時間(見 _refresh_mic_cache)
        self._mic_cache_at = 0.0

    # ── 給 Flask 執行緒呼叫 ──────────────────────────
    def submit(self, _name: str, **kwargs) -> Command:
        """把命令排進佇列。非阻塞 —— 呼叫端要不要 .wait() 自己決定。

        參數名加底線前綴:指令的 kwargs 裡本來就可能有 name
        (例如 set_hardware(name=...)),同名會撞成 TypeError。
        """
        cmd = Command(_name, kwargs)
        self._q.put(cmd)
        return cmd

    def busy(self) -> bool:
        """工作執行緒現在真的在執行命令嗎?

        state.running 是 backend 自己設的旗標 —— 行程被砍或例外沒收乾淨時
        會留下 True。要判斷「殘留」還是「真的在跑」得看這裡。
        """
        return self._running_cmd is not None

    def running_command(self):
        return self._running_cmd

    def request_cancel(self):
        """中止不走佇列 —— 因為 run 正在阻塞工作執行緒,佇列排不進去。

        直接設旗標,由 backend.run_smds 的迴圈自己檢查。
        這是**真的中止** —— 排隊的是 Python 的 for 迴圈,
        不送下一筆就結束了。在途的那一筆會跑完(強行打斷會留半筆資料)。
        對 bool 做跨執行緒讀寫在 CPython 是安全的。
        """
        self.state.set(cancel_requested=True, paused=False)
        self.state.log("■ Stop requested - the current item finishes, nothing else is sent", "warn")

    def request_pause(self):
        """暫停。停在兩筆之間,在途的那一筆會跑完。"""
        self.state.set(paused=True)
        self.state.log("⏸ Paused", "warn")

    def request_resume(self):
        """從暫停恢復。跟 request_cancel 一樣不走佇列。

        run_smds 的迴圈在兩筆之間等 paused 變回 False,清掉旗標就接著跑。
        """
        self.state.set(cancel_requested=False, paused=False)
        self.state.log("▶ Resumed", "info")

    def answer_blocking(self, hwnd, action):
        """回答 ACQUA 的阻塞對話框。**不走佇列**。

        原因跟 request_cancel 一樣:run_smds 正在阻塞這條執行緒,
        排進佇列的命令要等這一批跑完才會被處理 —— 但阻塞視窗偏偏只在
        量測進行中才出現,排隊等於永遠不會被回答。

        安全性:只碰 Win32 訊息與 winwatch 內部有鎖的 dict,不碰 COM,
        所以不需要在 STA 執行緒上執行。
        """
        if self.backend is None:
            return False
        return self.backend.answer_blocking_window(hwnd, action)

    def leftover_windows(self):
        """ACQUA 現在開著、需要處理的視窗。**不走佇列**,理由同 answer_blocking ——
        只碰 Win32,不碰 COM。開跑前的閘門用。"""
        if self.backend is None:
            return []
        try:
            return self.backend.leftover_windows()
        except Exception as exc:                            # noqa: BLE001
            # 查不到 ≠ 乾淨。不擋開跑(查視窗本身壞掉不該讓整晚都跑不了),
            # 但一定要講出來 —— 以前這裡安靜地回 [],閘門等於沒有
            self.state.log(f"⚠️ Could not check ACQUA for leftover windows - this batch skipped that check: {exc}", "warn")
            return []

    def stop(self):
        self._stop_event.set()

    # ── 麥克風供電的快取 ────────────────────────────
    #
    # ⚠️ 為什麼要快取,不讓路由直接去問:
    #    工作執行緒是單執行緒,所有 COM 命令排同一個佇列。量測一跑起來
    #    佇列就塞住,任何「要排進佇列才能回答」的 API 都會卡到量測結束。
    #    實測 /api/mic-power 走佇列時,量測中會卡滿 20 秒才逾時 ——
    #    那會讓整個網頁看起來像當掉,也就破壞了「按下執行可以走人」。
    #
    #    所以改成:閒置時由這條執行緒自己更新快取,路由只讀快取,
    #    永遠不會被擋住。量測進行中供電不會變(ACQUA 不碰它,而寫入
    #    在量測中本來就被擋),所以快取不會騙人。
    _MIC_CACHE_EVERY = 5.0

    def _refresh_mic_cache(self):
        now = time.monotonic()
        if now - self._mic_cache_at < self._MIC_CACHE_EVERY:
            return
        self._mic_cache_at = now
        try:
            self.state.set(mic_power=self.backend.mic_power())
        except Exception as exc:                            # noqa: BLE001
            self.state.set(mic_power={"available": False,
                                      "error": str(exc)[:160]})

    # ── 工作執行緒本體 ──────────────────────────────
    def run(self):
        try:
            self.backend = self._backend_factory(self.state, self._config)
            self.backend.before_item = self._before_item
            self.backend.initialize()
            self.ready.set()
        except Exception as exc:                       # noqa: BLE001
            self.init_error = exc
            self.state.log(f"Backend initialisation failed: {exc}", "error")
            self.state.log(traceback.format_exc(), "error")
            self.ready.set()
            return

        while not self._stop_event.is_set():
            try:
                cmd = self._q.get(timeout=0.05)
            except queue.Empty:
                # 沒事做的時候打訊息幫浦 —— COM 事件靠這個進來。
                # 順便當心跳:打得動就代表 COM 那端還活著。
                try:
                    self.backend.pump()
                    self.last_pump_ok = time.monotonic()
                    self.last_pump_error = None
                except Exception as exc:               # noqa: BLE001
                    self.last_pump_error = str(exc)[:200]
                    self.state.log(f"Message pump error: {exc}", "error")
                self._refresh_mic_cache()
                continue

            self._running_cmd = cmd.name
            try:
                self._dispatch(cmd)
            finally:
                self._running_cmd = None
                # 命令跑完也算心跳 —— 剛剛才碰過 COM,顯然是活的。
                # 只靠閒置迴圈更新的話,長命令期間會被誤判成死掉。
                self.last_pump_ok = time.monotonic()

        # 收工時如果還在跑,講清楚 —— 事件接收端一死,ACQUA 會卡在
        # IsMeasuring=True 回不來(2026-08-17 實測過)。
        if self.state.running:
            self.state.log(
                "⚠️ A measurement was still running when the worker thread ended - "
                "ACQUA may be left with IsMeasuring=True. "
                "Check ACQUA and cancel it there.", "error")
        with best_effort("shut the backend down"):
            self.backend.shutdown()

    def _dispatch(self, cmd: Command):
        handlers = {
            "connect": lambda **kw: self.backend.connect(**kw),
            "list_databases": lambda **kw: self.backend.list_databases(**kw),
            "refresh_groups": lambda **kw: self.backend.refresh_project_groups(),
            "open_project": lambda **kw: self.backend.open_project(**kw),
            "select_mo": lambda **kw: self.backend.select_measurement_object(**kw),
            "write_metadata": lambda **kw: self.backend.write_metadata(**kw),
            "list_smds": lambda **kw: self.backend.list_smds(**kw),
            "create_report": lambda **kw: self.backend.create_report(**kw),
            # ⭐ 混合模式
            "list_variables": lambda **kw: self.backend.list_variables(),
            "set_variables": lambda **kw: self.backend.set_variables(**kw),
            # 計畫的 DUT 屬性 → ACQUA 變數(寫完讀回比對,對不上丟例外)
            "apply_dut_props": lambda **kw: self.backend.apply_dut_props(**kw),
            # 開跑前:這批送出去會不會被 ACQUA 的條件擋下(會開對話框停住)
            "precheck_run": lambda **kw: self.backend.precheck_run(**kw),
            # 開跑前的歸屬驗證(同步呼叫,錯誤要能回到 HTTP)
            "check_rows": lambda **kw: self.backend.check_rows(**kw),
            # 計畫裡的測項 → 目前這個專案的 row_id(跨庫時靠路徑+名稱)
            "resolve_items": lambda **kw: self.backend.resolve_items(**kw),
            "run_smds": lambda **kw: self.backend.run_smds(**kw),
            "answer_blocking": lambda **kw: self.backend.answer_blocking_window(**kw),
            "wizard_options": lambda **kw: self.backend.wizard_options(),
            "list_hardware": lambda **kw: self.backend.list_hardware_settings(),
            "set_hardware": lambda **kw: self.backend.set_hardware_setting(**kw),
            # 以 MMD 為單位的硬體設定:有哪些可選、ACQUA 裡哪些資料夾自己指定了
            "hardware_overview": lambda **kw: self.backend.hardware_overview(),
            "mic_power": lambda **kw: self.backend.mic_power(),
            "set_mic_power": lambda **kw: self.backend.set_mic_power(**kw),
            "predict_run_set": lambda **kw: self.backend.predict_run_set(**kw),
            "read_results": lambda **kw: self.backend.read_results(**kw),
        }
        handler = handlers.get(cmd.name)
        try:
            if handler is None:
                raise ValueError(f"unknown command: {cmd.name}")
            cmd.result = handler(**cmd.kwargs)
        except Exception as exc:                       # noqa: BLE001
            cmd.error = exc
            self.state.log(f"command {cmd.name} failed: {exc}", "error")
            self.state.log(traceback.format_exc(), "error")
        finally:
            cmd.done.set()


def make_worker(config: dict, state: SharedState, before_item=None) -> AcquaWorker:
    kind = str(config.get("backend", "mock")).lower()
    factory: Callable[..., Any]
    if kind == "com":
        from .backend_com import ComBackend
        factory = ComBackend
    elif kind == "mock":
        from .backend_mock import MockBackend
        factory = MockBackend
    else:
        raise ValueError(f"config.backend must be 'mock' or 'com', got {kind!r}")
    return AcquaWorker(factory, state, config, before_item=before_item)
