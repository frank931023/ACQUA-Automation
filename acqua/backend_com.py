"""真實的 ACQUA COM 後端。

## 實機驗證狀態(2026-08-10,ACOPT18 dongle 已插入)

已驗證可用:
  ✅ Dispatch / DispatchWithEvents(ACQUA 已在執行時會接上現有實例,0.02s)
  ✅ AppLoadFinished / SelectedProject / SelectedProjectLoaded
  ✅ ProjectGroups 走訪 —— 沒有群組的專案會出現在 ACQUA 合成的
     「(Unsorted Projects)」群組下,rProjectGroup 為 NULL 不影響列舉
  ✅ MeasurementEngine:Mfe4~Mfe11 / Labcore / TurnTable / HardwareConfig 都拿得到
  ✅ 變數讀寫:UsedVariables.Add() → 設 Name/Type/Value/State → Save() → 讀得回來
  ✅ RunScript("Python", code):可執行,且腳本例外會以 COM 錯誤傳回

後來實測過的(2026-08 ~ 2026-12-19):
  ✅ sqlcat.read_results() 的欄位對應 —— 數值、單位、上下限、通道都對得上 ACQUA 畫面
  ✅ OnFinishedMeasurements 的 ResultOverview 單筆模式一律是 None,沒有資料可拿
  ✅ 量測前的 TfrmDocViewer 要按 OK、量測後的 TfrmResultView 要關掉,結果事件
     才會來(見 winwatch.py 開頭)
  ❌ ByRef 輸出參數(UserReaction / Continue)送不到 ACQUA(見 _Events)

已知不可用:
  ❌ AcquaDBMask.Application.Connect() 一律回傳 False(四種參數組合都試過)
     → 列舉 SMD 與讀數值改走 SQL,見 acqua/sqlcat.py
  ❌ FindFirstSMD("") 回傳 0 個 —— 空字串不等於「全部」,且不回傳標題

前置需求:
  1. 32-bit Python + pywin32(HEAD 原廠已內建)
  2. ACQUA 已安裝且 ACOPT18 授權有效
  3. 資料庫裡有定義好的專案與 SMD

執行緒約束:本類別的所有方法只能在 AcquaWorker 那一條執行緒上呼叫。
"""
import threading
import time

from .backend_base import AcquaBackend
from .constants import (
    PROGID_ACQUA,
    EMEEventType,
    EMEResult,
    EVariableState,
    EVariableType,
)
from .errors import best_effort


def _english_action(action):
    """網頁回答的 action("click:确定" / "close")→ 給人看的英文(按鈕字換成英文)。"""
    from .winwatch import english
    a = str(action or "")
    if a.startswith("click:"):
        return "pressed %r" % english(a.split(":", 1)[1])
    return "closed" if a == "close" else a


class _Events:
    """COM 事件接收器。

    ⚠️ pywin32 的 DispatchWithEvents 不會呼叫 __init__,
       所以相依物件用「類別屬性注入」的方式傳進來。
       因為只有單一工作執行緒會用它,這樣做是安全的。
    """
    backend = None      # ← 由 ComBackend.initialize() 注入

    def _st(self):
        return self.backend.state

    def _tick(self):
        """任何事件進來都戳一下 —— 用來判斷 ACQUA 是不是沒回應了。"""
        self.backend._last_event_at = time.monotonic()

    # ── 純資訊 ──────────────────────────────────────
    def OnProgress(self, Description, ProgressCounter, TotalCount):
        self._tick()
        if ProgressCounter != -1 and TotalCount not in (-1, 0):
            self._st().set(progress={"text": Description,
                                     "value": int(ProgressCounter),
                                     "total": int(TotalCount)})
        else:
            self._st().set(progress=None)

    def OnEvent(self, Description, EventType):
        self._tick()
        level = {0: "info", 1: "warn", 2: "error"}.get(int(EventType), "info")
        tag = EMEEventType.NAMES.get(int(EventType), "?")
        self._st().log(f"<{tag}> {Description}", level)

    def OnBeginMeasurements(self, SelectedProject, MeasurementObject, NbrOfMeasurements):
        # ACQUA 已經算完這批要跑幾筆(依 ConditionalExecution 篩過)。
        # 這是唯一能拿到總數的地方。
        self.backend._batch_total = int(NbrOfMeasurements or 0)
        self.backend._batch_index = 0
        self._st().log(f"ACQUA: about to run {NbrOfMeasurements} measurement(s)")

    def OnBeginSingleMeasurement(self, SMDTitle, Progress, NbrOfMeasurements):
        # ⚠️ Progress 參數實測永遠回 1,不能用 —— 自己數。
        self._tick()
        b = self.backend
        b._meas_started = True

        # 逐項模式的進度由 run_smds 的迴圈自己維護 —— 這裡不能插手。
        # 實測:ACQUA 對單筆量測也會發 OnBeginSingleMeasurement(而且
        # NbrOfMeasurements 回 1),照著加會把 20 筆的進度打成 1/1。
        if b._per_item:
            return

        b._batch_index += 1
        if not b._batch_total:
            b._batch_total = int(NbrOfMeasurements or 0)
        self._st().set(current={"title": str(SMDTitle),
                                "index": b._batch_index,
                                "total": b._batch_total})
        self._st().log(f"[{b._batch_index}/{b._batch_total}] {SMDTitle}")

    # ── 決策點:ByRef 輸出用「回傳值」給回 ACQUA ────────
    def OnFinishedSingleMeasurement(self, SMDTitle, ResultStatus,
                                    Progress, NbrOfMeasurements, UserReaction):
        # ⚠️ 這裡**不能**用回傳值控制流程。
        #
        # 實測(2026-08-20,MS Teams SP2 Speakerphone / 1151 筆):
        #     回 REDO_THIS(2)  → 沒有任何一筆重跑
        #     回 CANCEL_ALL(3) → 照樣跑下一筆
        # pywin32 的 ByRef 回傳沒有送達 ACQUA。
        #
        # 舊註解宣稱「已驗證 DO_NEXT 生效」是假陽性 —— DO_NEXT 就是預設行為,
        # 回不回傳結果一樣,那個測試分辨不出任何事。
        #
        # 流程控制改由 acqua/winwatch.py 負責(關不關阻塞視窗)。
        self._tick()
        self.backend._on_single_finished(SMDTitle, ResultStatus)

    def OnFinishedMeasurements(self, SelectedProject, MeasurementObject,
                               NbrOfMeasurements, NbrOfMeasurementsFinished,
                               Canceled, ResultOverview):
        self._tick()
        self.backend._measuring_done = True
        # ⭐ ResultOverview 是 Variant,CHM 沒有說明結構。
        #    這是唯一可能一次拿到整批數值的地方 —— 階段 4 務必把它 dump 出來研究。
        self._st().log(f"ACQUA: finished {NbrOfMeasurementsFinished}/{NbrOfMeasurements}"
                       f"{' (cancelled)' if Canceled else ''}")
        try:
            self._st().log(f"  ResultOverview type={type(ResultOverview).__name__} "
                           f"value={ResultOverview!r}"[:500], "warn")
        except Exception:
            pass

    def OnCallbackEvent(self, EventDescription, Continue):
        # ACQUA 詢問使用者決策。回傳值同樣走 ByRef,
        # 依 2026-08-20 的實測**很可能也沒送達** —— 所以只當成情報記錄,
        # 真正會擋住流程的是視窗,由 winwatch 處理。
        self._tick()
        self._st().log(f"[CALLBACK] {EventDescription}", "warn")
        return True


class ComBackend(AcquaBackend):
    def __init__(self, state, config):
        super().__init__(state, config)
        self.app = None
        # 進度:Progress 參數不可信(永遠回 1),自己數。
        # run_smds 跑的時候由迴圈維護(_per_item = True);使用者直接在 ACQUA
        # 按開始時由 OnBegin… 事件維護,網頁一樣看得到跑到第幾筆。
        self._batch_total = 0
        self._batch_index = 0
        self._per_item = False
        self._watcher = None
        self.project = None            # IProjectSelected
        self.mo = None                 # IMObject
        self.sql = None                # SqlCatalog —— 列舉 SMD 與讀數值(實測後改走這條)
        self._pythoncom = None
        self._last_result = None       # (title, status)
        self._measuring_done = False
        self._meas_started = False
        self._last_event_at = 0.0      # 最後一次收到 ACQUA 事件的時間
        #: 這一筆量測進行中取樣到的硬體條件問題(labcore.condition_issues),
        #: 記結果時焊進去。每筆送出前清空。
        self._hw_issues = []
        # 這一筆量測中跳出、要人處理的視窗 {hwnd: {title, message, how}}。
        # 監看執行緒與 Flask 請求執行緒都會寫,所以有鎖(見 _note_window)
        self._window_issues = {}
        self._window_lock = threading.Lock()

    # ── 生命週期 ────────────────────────────────────
    def initialize(self):
        import struct

        import pythoncom
        import win32com.client

        self._pythoncom = pythoncom
        bits = struct.calcsize("P") * 8
        self.state.set(backend_kind="com")
        self.state.log(f"Python {bits}-bit; ACQUA is 32-bit")
        if bits != 32:
            self.state.log("⚠️ Use a 32-bit Python - the TypeLib is only registered for win32", "warn")

        # COM 事件需要 STA(單執行緒公寓)。這一步必須在本執行緒上做。
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)

        _Events.backend = self

        # 先看 ACQUA 在不在 —— 不在的話 COM 會自己去啟動,但那要等很久
        running = self._acqua_is_running()
        if running:
            self.state.log("ACQUA is already running - attaching to it")
        else:
            self.state.log("⚠️ ACQUA is not running. COM will try to start it, "
                           "which can take 1-3 minutes and may fail. "
                           "Better: open ACQUA first, then start this service.", "warn")

        self.state.log(f"Creating the COM object {PROGID_ACQUA} …")
        try:
            self.app = win32com.client.DispatchWithEvents(PROGID_ACQUA, _Events)
        except Exception as exc:                            # noqa: BLE001
            raise RuntimeError(self._explain_com_error(exc, "Could not create the COM object")) from exc

        self.state.log("Waiting for ACQUA to finish loading (AppLoadFinished) …")
        try:
            # ⚠️ Dispatch 成功 ≠ 物件可用。ACQUA 還在初始化時,
            #    讀任何屬性都會丟 RPC 錯誤 —— 這裡要容忍並重試。
            self._wait_until(lambda: self.app.AppLoadFinished,
                             timeout=300, what="AppLoadFinished",
                             tolerate_com_errors=True)
        except Exception as exc:                            # noqa: BLE001
            raise RuntimeError(self._explain_com_error(exc, "ACQUA did not become ready")) from exc

        self.state.set(acqua_ready=True)
        self.state.log("ACQUA is ready")

        try:
            self.state.log(f"ACQUA is on {self.app.SelectedSQLServerName} / "
                           f"{self.app.SelectedDatabaseName}")
        except Exception:                                   # noqa: BLE001
            pass

    def pump(self):
        if self._pythoncom is not None:
            self._pythoncom.PumpWaitingMessages()

    def shutdown(self):
        # 先把視窗監看器收掉 —— 不然它會繼續關 ACQUA 的對話框
        w = getattr(self, "_watcher", None)
        if w:
            with best_effort("stop the window watcher"):
                w.stop()
            self._watcher = None
        self.app = None
        self.project = None
        self.mo = None
        self.sql = None
        # ⚠️ 這裡**刻意不呼叫 CoUninitialize**。
        #
        # 它會拆掉整個 apartment,而不只是「放掉我們用的東西」。
        # 同一條規則在 sqlcat.py 也寫過 —— 那是踩過才知道的:
        # 拆完之後所有 COM 呼叫都變成「物件未連接到伺服器」。
        #
        # 更糟的是收工路徑(/api/shutdown、閒置自動退出)會在這之後
        # 0.4 秒就 os._exit,RPC 來不及把跟 ACQUA 之間的通道收乾淨,
        # 有機會把 ACQUA 那端的 COM 伺服器一起拖進壞狀態。
        #
        # 行程本來就要結束了,apartment 會跟著行程消失,不需要手動拆。
        self._pythoncom = None

    # ── 內部工具 ────────────────────────────────────
    @staticmethod
    def _acqua_is_running() -> bool:
        """ACQUA 的行程在不在。跟視窗監看器用同一份判斷(winwatch.acqua_pids)。"""
        from .winwatch import acqua_pids
        return bool(acqua_pids())

    @staticmethod
    def _explain_com_error(exc, prefix="") -> str:
        """把難懂的 COM 錯誤碼換成看得懂的說明。"""
        code = getattr(exc, "hresult", None) or getattr(exc, "args", [None])[0]
        try:
            code = int(code) & 0xFFFFFFFF
        except Exception:                                   # noqa: BLE001
            code = None
        table = {
            0x800706BA: ("RPC server unavailable",
                         "ACQUA is not running, or failed while starting."),
            0x800706BE: ("Remote procedure call failed",
                         "ACQUA is still initialising, or crashed."),
            0x80080005: ("Server execution failed",
                         "COM could not start ACQUA - usually the licence or the dongle."),
            0x80040154: ("Class not registered",
                         "ACQUA's COM is not registered, or this is a 64-bit Python (must be 32-bit)."),
            0x80070005: ("Access denied",
                         "Permissions - run as the same user as ACQUA (or both without admin rights)."),
        }
        name, hint = table.get(code, (str(exc), ""))
        msg = f"{prefix}:{name}"
        if hint:
            msg += f"\n  Likely cause: {hint}"
        msg += ("\n  Try: 1) open ACQUA by hand and wait until it has loaded"
                "  2) check the dongle and the ACOPT18 licence"
                "  3) run with --backend mock to rule out this program")
        return msg

    def _wait_until(self, predicate, timeout=120.0, interval=0.05, what="condition",
                    tolerate_com_errors=False):
        """等待期間必須持續打訊息幫浦,否則 COM 事件永遠不會送達。

        tolerate_com_errors=True 時,會忽略等待過程中的 COM 例外 ——
        ACQUA 啟動期間讀屬性會丟 RPC 錯誤,那是暫時的,重試就好。
        """
        deadline = time.monotonic() + timeout
        last_exc = None
        notified = False
        while True:
            try:
                if predicate():
                    return
                last_exc = None
            except Exception as exc:                        # noqa: BLE001
                if not tolerate_com_errors:
                    raise
                last_exc = exc
                if not notified:
                    self.state.log("ACQUA is not answering yet (starting) - retrying …", "warn")
                    notified = True
            self.pump()
            time.sleep(max(interval, 0.2) if last_exc is not None else interval)
            if time.monotonic() > deadline:
                if last_exc is not None:
                    raise last_exc
                raise TimeoutError(f"Timed out after {timeout} s: {what}")

    def _record(self, rid, title, code, source):
        """記一筆結果 —— state 與 runlog 都寫,所有結果都走這一支。

        以前「我們自己判定」的幾處只寫 state,所以 runs/current.json 漏掉 NoResult /
        Busy / Exception(2026-08-21 實測:219 筆結果只對上 191 筆紀錄)。

        source:"event" ACQUA 的結果事件 ・ "sql" 沒收到事件、但資料庫裡確實多了一筆
                ・ "ours" 我們自己標的負數碼(見 constants.EMEResult)
        """
        code = int(code)
        passed = EMEResult.is_pass(code)
        desc = EMEResult.describe(code)
        # 只顯示說明文件的測項不量訊號 —— 那段時間的供電 / USB 狀態跟它無關
        hw = "" if self.is_document(rid) else "; ".join(self._hw_issues)
        win = self._window_summary()
        rec = self.state.add_result(title, rid, desc, passed, code=code,
                                    path=self._path_of(rid), hw_warn=hw,
                                    window_warn=win, source=source)
        rl = self.state.runlog
        if rl:
            # 執行紀錄寫不進去 = 中斷後「接續跑」會少這一筆;量測本身不受影響
            with best_effort("write this item to the run log runs/current.json"):
                rl.record(rec)
        if code >= 0:
            self.state.log(f"    → {'PASS' if passed else 'FAIL'}({desc})"
                           + ("  [from the database]" if source == "sql" else ""),
                           "info" if passed else "error")
        if hw:
            self.state.log(f"    ⚠️ Hardware conditions were wrong - do not trust this result: {hw}", "warn")
        if win:
            self.state.log(f"    ⚠️ ACQUA stopped to ask during this item - it has a problem: {win}", "warn")
        return rec

    def _path_of(self, row_id):
        """這個測項在專案樹裡的位置。給結果報表鑽進去看是哪幾筆用的。"""
        for s in (self.state.smds or []):
            if s.get("row_id") == row_id:
                return s.get("path") or s.get("group") or ""
        return ""

    def _on_single_finished(self, title, status):
        """記下一筆結果(由 OnFinishedSingleMeasurement 事件呼叫)。

        有事件時**只在這裡**寫入 —— run_smds 的迴圈只補記拿不到事件的情況。
        漏掉這裡 summary 會一直是 0(2026-08-20 真機實測踩到過)。
        """
        title, status = str(title), int(status)
        self._last_result = (title, status)
        rid = getattr(self, "_current_row_id", None) or self._batch_index
        self._record(rid, title, status, "event")

    # ── 操作 ────────────────────────────────────────
    def connect(self, server, database, win_auth, username="", password=""):
        prev = self.state.database
        ok = bool(self.app.SelectDatabase(server, database, win_auth, username, password))
        if ok:
            self.state.set(connected=True,
                           server=str(self.app.SelectedSQLServerName),
                           database=str(self.app.SelectedDatabaseName))
            # SelectDatabase 一定會讓舊庫的專案物件失效,所以無條件作廢 ——
            # 不去判斷「有沒有換」,因為那個判斷本身就是先前 bug 的來源。
            self._reset_context(
                "database",
                ("database changed from %s to %s" % (prev, self.state.database)) if prev
                else ("connected to %s" % self.state.database))
            self._update_context()
            self.state.log(f"Connected to {self.state.server} / {self.state.database}")
        else:
            self.state.log("Could not connect to the database (SelectDatabase returned False)", "error")
        return ok

    def list_databases(self, server=""):
        from .sqlcat import list_databases as _ls
        srv = server or self.state.server or self.config.get("database", {}).get("server", "")
        if not srv:
            raise RuntimeError("No SQL Server given")
        dbs = _ls(srv)
        n = sum(1 for d in dbs if d["is_acqua"])
        self.state.set(databases=dbs)
        self.state.log(f"[SQL] {srv} has {len(dbs)} database(s), {n} of them ACQUA databases")
        return dbs

    def refresh_project_groups(self):
        groups = []
        pgs = self.app.ProjectGroups
        for i in range(pgs.Count):                 # ⚠️ Item() 索引從 0 開始
            pg = pgs.Item(i)
            projects = [pg.Projects.Item(j).Title for j in range(pg.Projects.Count)]
            groups.append({"name": str(pg.Title), "projects": [str(p) for p in projects]})
        self.state.set(project_groups=groups)
        return groups

    def _find_project(self, group, project):
        """在 ProjectGroups 裡找這個專案的 IProject。

        ⚠️ ProjectGroups 是活的 COM 集合 —— 連續開好幾個專案之後,
           用索引走訪會偶發抓不到(2026-08-24 全專案掃描時 Speakerphone
           就這樣消失過)。所以找不到時重讀一次再找。

        ⚠️ 標題比對要去頭尾空白 —— 實測群組標題有
           'MS Teams v5 Rev05 SP2 - Handset '(尾巴帶空格)這種。
        """
        want_g, want_p = str(group or "").strip(), str(project or "").strip()
        for attempt in (1, 2):
            pgs = self.app.ProjectGroups
            for i in range(pgs.Count):
                pg = pgs.Item(i)
                if str(pg.Title).strip() != want_g:
                    continue
                projects = pg.Projects
                for j in range(projects.Count):
                    pj = projects.Item(j)
                    if str(pj.Title).strip() == want_p:
                        return pj
            if attempt == 1:
                self.state.log("[project] not found at first - re-reading ProjectGroups", "warn")
                self.pump()
        return None

    def open_project(self, group, project):
        target = self._find_project(group, project)
        if target is None:
            raise RuntimeError(
                f"Project not found: {group} / {project} - "
                "press Reload to refresh the project list")

        # 開新專案前先作廢舊專案的一切(含 COM 的 MO 物件)
        self._reset_context("project", "switched project to %s" % project)
        try:
            target.SelectAsActive()                 # 這裡拿到的是 IProject,只能做這件事
        except Exception as exc:                    # noqa: BLE001
            msg = str(exc)
            if "cannot be modified" in msg or "is a standard" in msg:
                raise RuntimeError(
                    f"'{project}' is a template in the Standards group - ACQUA does not run templates. "
                    "Copy it to a real project in ACQUA and pick that one.") from exc
            raise

        # ⚠️ SelectAsActive 是非同步的。SelectedProjectLoaded 在「上一個專案
        #    還開著」時就已經是 True —— 只等它會讀到舊專案,而且完全不報錯。
        #    2026-08-24 實測:要求 Headset 拿到 Handset,API 還回 ok=True。
        #    所以要等到標題真的變成我們要的那一個。
        want = str(project or "").strip()

        def arrived():
            if not self.app.SelectedProjectLoaded:
                return False
            try:
                return str(self.app.SelectedProject.Title).strip() == want
            except Exception:                       # noqa: BLE001
                return False

        try:
            self._wait_until(arrived, timeout=300, what=f"switching the project to {want}")
        except Exception as exc:                    # noqa: BLE001
            got = ""
            try:
                got = str(self.app.SelectedProject.Title).strip()
            except Exception:                       # noqa: BLE001 — 只是補充說明,讀不到就不講
                pass
            raise RuntimeError(
                f"ACQUA did not switch to '{project}'"
                + (f" (still on '{got}')" if got else "")
                + " - check ACQUA for a dialog waiting for an answer") from exc

        self.project = self.app.SelectedProject     # ⭐ 現在才是 IProjectSelected
        self.state.set(open_group=group, open_project=str(self.project.Title))
        self._update_context()
        self.state.log(f"Project open: {group} / {self.project.Title}")

        # 沒有量測物件的專案跑不了,而且**程式建不出來**
        #(AddMeasurementObject 實測一律回 -1)。
        # 與其等使用者按下開始才失敗,現在就講。
        try:
            mos = self._catalog().list_mobjects(project_id=self._project_id())
            if not mos:
                self.state.log(
                    f"⚠️ '{self.project.Title}' has no measurement object - "
                    "create one in ACQUA first, nothing can run without it", "error")
        except Exception:                                   # noqa: BLE001
            pass        # 只是提醒,查不到就算了

    def select_measurement_object(self, title, create_if_missing=True):
        if self.project is None:
            raise RuntimeError("No project is open")
        # ⚠️ 實測(2026-08-10):專案底下一個 MO 都沒有時,
        #    存取 .MeasurementObjects 本身就會丟 "Index out of range",
        #    不是回傳空集合。所以整段都要包起來。
        mos, titles = None, []
        try:
            mos = self.project.MeasurementObjects
            titles = [str(mos.Item(i).Title) for i in range(mos.Count)]
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"Could not read the measurement objects (usually: there are none): {exc}", "warn")

        if title not in titles:
            if not create_if_missing:
                # 訊息要講「怎麼辦」而不是內部設定名 —— 而且 ACQUA 的
                # AddMeasurementObject 實測建不起來(見下方),所以唯一的
                # 出路就是去 ACQUA 裡建。
                raise RuntimeError(
                    f"This project has no measurement object '{title}'. "
                    + (f"It has: {', '.join(titles)}. " if titles else "")
                    + "Create it in ACQUA first, then pick it here.")
            if mos is None:
                mos = self.project.MeasurementObjects   # 讓它再丟一次,錯誤才看得到
            # ⚠️ TypeLib 說它回傳「新物件的索引」,-1 = 失敗。
            #    實測 2026-08-24:兩個資料庫、三種參數組合一律回 -1,
            #    而且資料庫裡完全沒有新資料。以前沒檢查回傳值,還印了
            #    「已新增量測物件」—— 那行 log 是假的,後面才在
            #    SelectActiveMeasurementObject 回 None 時才炸,很難查。
            idx = mos.AddMeasurementObject(title, "created by the automation")
            if idx is None or int(idx) < 0:
                raise RuntimeError(
                    f"ACQUA refused to add the measurement object '{title}' "
                    f"(AddMeasurementObject returned {idx}). "
                    "Create it in ACQUA first, then pick it here.")
            self.state.log(f"Added the measurement object {title} (index {idx})")

        # SelectActiveMeasurementObject 接受「索引或名稱」(Variant)
        self.mo = self.project.SelectActiveMeasurementObject(title)
        if self.mo is None:
            raise RuntimeError(f"Could not select the measurement object {title}")
        self.state.set(measurement_object=str(self.mo.Title))
        self.state.log(f"Measurement object: {self.mo.Title}")

    def write_metadata(self, props):
        if self.mo is None:
            raise RuntimeError("No measurement object selected")
        for k, v in props.items():
            if not v or k.startswith("_"):
                continue
            self.mo.UpdateProperty(str(k), str(v))   # 欄位不存在會自動建立
            self.state.log(f"  UpdateProperty({k!r}, {v!r})")

    def _project_data(self, refresh=False):
        """目前這個專案的樹 + 腳本原始碼(SQL),快取到上下文改變為止。

        列測項、DUT 屬性表單、開跑前檢查、預測都要同一份 —— 各讀各的會慢,
        也可能讀到不同版本。refresh=True(重新載入測項)時重讀。
        """
        from . import scriptwiz
        cat = self._catalog()
        key = (cat.server, cat.database, self._project_id(), self.state.open_project)
        if not refresh and getattr(self, "_pdata", None) and self._pdata["key"] == key:
            return self._pdata
        rows = cat._load_tree(project_title=self.state.open_project,
                              project_id=self._project_id())
        for r in rows:
            r["ConditionalExecution"] = (str(r["ConditionalExecution"])
                                         if r.get("ConditionalExecution") else "")
        try:
            scripts = scriptwiz.pick_sources(cat.smd_scripts(
                project_title=self.state.open_project, project_id=self._project_id()))
        except Exception as exc:                            # noqa: BLE001
            scripts = {}
            self.state.log(f"[scripts] could not read the script sources ({exc}) - using the lists in config", "warn")
        lib, files = {}, {}
        try:
            for z in cat.project_libraries(project_title=self.state.open_project,
                                           project_id=self._project_id()):
                files.update(scriptwiz.library_files(z.get("blob")))
            lib = scriptwiz.library_gui_names(files)
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"[scripts] could not read the project library (HSL) ({exc})", "warn")
        try:
            own_hw = cat.mmd_settings(self._project_id(), tree_rows=rows)
        except Exception as exc:                            # noqa: BLE001
            own_hw = {}
            self.state.log(f"[hardware] could not read the folders' own settings ({exc})", "warn")
        self._pdata = {"key": key, "rows": rows, "scripts": scripts,
                       "library": {"files": files, "gui": lib},
                       "reasons": {rid: scriptwiz.gui_check(x["source"], lib)
                                   for rid, x in scripts.items()},
                       "groups": None, "mmd_hardware": own_hw}
        self.script_reasons = self._pdata["reasons"]
        return self._pdata

    def acqua_own_hardware(self):
        """ACQUA 裡資料夾自己指定的硬體設定(SQL acqua.MMDSettings),見 sqlcat.mmd_settings。"""
        return dict(self._project_data().get("mmd_hardware") or {})

    def wizard_options(self):
        """這個專案的 DUT 屬性表單 —— 讀精靈腳本本身(見 acqua/scriptwiz.py)。

        讀得到表單的(run_universal_questionnaire_gui)照抄題目、選項、預設與
        灰掉規則;自己畫視窗的(BGN Wizard)才從條件式反推。
        """
        from .wizard import build_wizard
        d = self._project_data()
        if d["groups"] is None:
            d["groups"], d["scopes"] = build_wizard(
                d["rows"], d["scripts"], self.config.get("wizard_scopes") or {},
                d.get("library"))
        groups = d["groups"]
        self.state.set(wizard_groups=groups, wizard_scopes=d["scopes"])
        exact = [g for g in groups if g.get("exact")]
        self.state.log("[wizard] %d group(s) read from wizard scripts (%s), %d inferred from conditions" % (
            len(exact), ", ".join(sorted({g["wizard"] for g in exact})) or "none",
            len(groups) - len(exact)))
        return groups

    def precheck_run(self, row_ids):
        """見 backend_base.precheck_run。變數一律讀 ACQUA 現在的值,不是計畫的。"""
        from .condeval import run_check
        from .wizard import settable_names
        rows = self._project_data()["rows"]
        current = {v["name"]: v["value"] for v in self.list_variables()}
        return run_check(rows, row_ids, current, settable_names(self.wizard_options()))

    def _project_id(self):
        """目前作用中專案的 idProject。

        資料庫裡有同名專案(標準範本 vs 實際專案),只能靠 ID 分辨。
        COM 的 IProjectSelected.RowID 就是權威答案。
        """
        try:
            return int(self.project.RowID)
        except Exception:                                   # noqa: BLE001
            return None

    def _drop_context_objects(self, scope):
        """作廢上下文時(見 backend_base._reset_context)要丟掉的 COM 物件與快取。"""
        if scope == "database":
            self.project = None      # 舊庫的 COM 專案物件已無意義
            self.sql = None          # SQL 目錄綁在舊庫,絕不能留
        self.mo = None
        self._pdata = None           # 樹與腳本的快取綁在舊專案

    def resolve_items(self, items, expect_fingerprint=None, same_ctx=False):
        """把計畫裡存的測項對應到「目前這個專案」的 row_id。

        三種證據互相佐證,任何一項對不上都會浮出來:

          ① **row_id** —— 只有在同一個專案內才有意義(same_ctx)。
             跨庫的 idTreeItem 必然重疊且指向別的東西(見 acqua/context.py)。
             同專案時它是權威,但仍要反過來驗標題與路徑。

          ② **結構指紋** —— 存檔當時整棵樹的 (路徑+名稱) 雜湊。
             相同 = 樹沒動過 = 序號可信;不同 = 樹被改過,序號可能整組位移。

          ③ **(路徑, 名稱, 序號)** —— 跨庫時唯一能用的身分鍵。

        指紋對不上時**不假裝有把握**:照樣對應,但標成「要人確認」,
        由呼叫端在執行前問過使用者。少跑一項比跑錯一項難發現 ——
        但跑錯一項比少跑一項更危險,所以寧可多問一次。
        """
        from .sqlcat import fingerprint_of

        smds = self.state.smds or []
        if not smds:
            raise RuntimeError("No items are loaded - cannot match the plan")

        now_fp = fingerprint_of(smds)
        # ⚠️ 指紋只在「同一個專案」才有意義 —— 跨專案本來就是另一棵樹,
        #    拿來比一定不同,每次都警告就等於狼來了。
        if not same_ctx:
            tree_changed = None          # 不適用
        elif expect_fingerprint:
            tree_changed = (expect_fingerprint != now_fp)
        else:
            tree_changed = None          # 舊計畫沒存指紋,不知道

        by_rowid = {int(s["row_id"]): s for s in smds}
        by_exact, by_key, by_title = {}, {}, {}
        for s in smds:
            title = str(s.get("title") or "").strip()
            path = str(s.get("path") or "").strip()
            by_exact[(path, title, int(s.get("occ") or 0))] = s
            by_key.setdefault((path, title), []).append(s)
            by_title.setdefault(title, []).append(s)

        resolved, missing, ambiguous, conflicts = [], [], [], []
        corrected = []          # 序號位移但靠鄰居校正回來的
        for src, it in enumerate(items or []):
            title = str(it.get("title") or "").strip()
            path = str(it.get("path") or "").strip()
            occ = it.get("occ")
            want_type = it.get("smd_type")

            hit, how, sure = None, "", True

            # ① 同一個專案 → row_id 是權威。但要反過來驗:
            #    id 還在、指的卻是別的測項,代表樹被改過而且改得很兇。
            if same_ctx and it.get("row_id") is not None:
                cand = by_rowid.get(int(it["row_id"]))
                if cand is not None:
                    if str(cand.get("title") or "").strip() == title:
                        hit, how = cand, "row_id"
                    else:
                        conflicts.append({
                            "title": title, "path": path,
                            "row_id": it.get("row_id"),
                            "why": "in this project #%s is now '%s' - the project tree was edited"
                                   % (it.get("row_id"),
                                      str(cand.get("title") or "")[:40])})
                        continue

            # ②a 鄰居簽章:序號位移時自動校正回原本那一筆。
            #
            #     序號是位置,位置會因增刪或組內調換而位移;鄰居不會。
            #     所以在同名組裡找簽章對得上的那一筆 —— 有唯一解就直接換過去,
            #     使用者完全不必知道發生過什麼。
            #
            #     ⚠️ 簽章是**額外**的證據。分不出來時要退回序號那條路,
            #        不能把整筆丟掉 —— 那會比沒有簽章更糟。
            want_sig = it.get("sig")
            if hit is None and want_sig:
                group = by_key.get((path, title)) or []
                fixed = [s for s in group if s.get("sig") == want_sig]
                if len(fixed) == 1:
                    hit = fixed[0]
                    if occ is not None and int(fixed[0].get("occ") or 0) != int(occ):
                        how = ("path+name+neighbours (position %s→%s, corrected)"
                               % (occ, fixed[0].get("occ")))
                        corrected.append({
                            "title": title, "path": path,
                            "from_occ": occ, "to_occ": fixed[0].get("occ"),
                            "row_id": fixed[0].get("row_id")})
                    else:
                        how = "path+name+neighbours"
                        if not same_ctx:
                            how += " (cross-project structure match)"

            # ② 序號:跨專案時唯一能用的身分鍵。
            #
            #    同專案卻走到這裡 = row_id 不在了(測項被刪過)——
            #    **這時候指紋才有意義**:樹也變了的話,序號很可能整組位移,
            #    對到的不會是原本那一項。
            if hit is None and occ is not None:
                hit = by_exact.get((path, title, int(occ)))
                if hit is not None:
                    how = "path+name+position"
                    if same_ctx:
                        # 同專案但 row_id 不見了 —— 本來就該提高警覺
                        sure = False
                        how += (" (the saved row_id is gone and the tree changed)"
                                if tree_changed else " (the saved row_id is gone)")
                    else:
                        how += " (cross-project structure match)"

            # ③ 舊計畫沒存序號。這組只有一個就沒有歧義
            if hit is None:
                cands = by_key.get((path, title)) or []
                if len(cands) == 1:
                    hit, how = cands[0], "path+name"
                elif len(cands) > 1:
                    ambiguous.append({"title": title, "path": path,
                                      "count": len(cands),
                                      "why": "several items share this path and name, and the plan has no position saved"})
                    continue

            # ④ 路徑對不上(專案結構動過)—— 退回只比名稱
            if hit is None:
                cands = by_title.get(title) or []
                if len(cands) == 1:
                    hit, how, sure = cands[0], "name", False
                elif len(cands) > 1:
                    ambiguous.append({"title": title, "path": path,
                                      "count": len(cands),
                                      "why": "the path does not match and several items have this name"})
                    continue

            if hit is None:
                missing.append({"title": title, "path": path,
                                "row_id": it.get("row_id")})
                continue

            # 型別是獨立的一票。對不上就是找錯人了,寧可不跑。
            got_type = hit.get("smd_type")
            if (want_type is not None and got_type is not None
                    and int(want_type) >= 0 and int(got_type) != int(want_type)):
                conflicts.append({
                    "title": title, "path": path, "row_id": hit.get("row_id"),
                    "why": "type mismatch (the plan has %s, the match is %s)"
                           % (want_type, got_type)})
                continue

            resolved.append({"row_id": int(hit["row_id"]),
                             "title": hit.get("title", ""),
                             "path": hit.get("path", ""),
                             "matched_by": how,
                             "confident": sure,
                             # 在 plan items 裡的位置 —— 切換點靠它對回這一輪的 row_id
                             "src": src})

        unsure = [x for x in resolved if not x["confident"]]
        cross = sum(1 for x in resolved if "cross-project" in x["matched_by"])

        if corrected:
            self.state.log(
                "Corrected %d item(s): their position shifted, the neighbours found the original"
                % len(corrected))
            for c in corrected[:5]:
                self.state.log("    %s (position %s → %s)"
                               % (c["title"][:40], c["from_occ"], c["to_occ"]))

        if same_ctx and tree_changed:
            self.state.log(
                "⚠️ The project tree changed since this plan was saved - "
                "items were added, removed or moved", "warn")
        if unsure:
            self.state.log(
                "⚠️ %d item(s) matched only by position or name - "
                "positions follow the tree order and shift when the tree is edited" % len(unsure), "warn")
        if cross:
            self.state.log(
                "%d item(s) are cross-project structure matches (path+name+position) - "
                "not proof that it is the same record" % cross)

        self.state.log(
            "[plan] matched %d item(s): found %d (%d to check) · "
            "missing %d · ambiguous %d · conflicting %d"
            % (len(items or []), len(resolved), len(unsure),
               len(missing), len(ambiguous), len(conflicts)),
            "info" if not (missing or ambiguous or conflicts or unsure) else "warn")
        return {"resolved": resolved, "missing": missing,
                "ambiguous": ambiguous, "conflicts": conflicts,
                "corrected": corrected,
                "needs_review": len(unsure),
                "tree_changed": tree_changed,
                "fingerprint_now": now_fp,
                "fingerprint_expected": expect_fingerprint,
                "ctx": self.state.ctx}

    def check_rows(self, row_ids):
        """公開版的歸屬驗證,給 /api/run 在送出前同步呼叫。

        run_smds 裡面也有一份 —— 這不是重複,是兩個不同的目的:
        這裡是為了「早點把錯誤回給使用者」,那裡是「不管誰呼叫都擋得住」。
        """
        self._assert_rows_in_project(row_ids)
        return True

    def _assert_rows_in_project(self, row_ids):
        """最後一道閘:這批 row_id 真的屬於目前這個專案嗎?

        跨資料庫的 idTreeItem 必然重疊 —— 送錯不會報錯,只會安靜地跑到
        別的測項。就算前面每一層作廢都漏了,這裡會擋下來。
        """
        from .sqlcat import _SCHEMA
        want = [int(r) for r in row_ids]
        if not want:
            raise RuntimeError("No items given to run")
        pid = self._project_id()
        if pid is None:
            raise RuntimeError("Cannot read the open project's idProject - cannot check the items belong to it")
        rows = self._catalog().query(
            "SELECT idTreeItem FROM %s.TreeItems WHERE rProject = %d "
            "AND idTreeItem IN (%s)"
            % (_SCHEMA, int(pid), ",".join(str(x) for x in want)))
        have = {int(r["idTreeItem"]) for r in rows}
        bad = [x for x in want if x not in have]
        if bad:
            raise RuntimeError(
                "%d item(s) do not belong to the open project '%s' (%s). First ones: %s. "
                "Reload the items and run again."
                % (len(bad), self.state.open_project, self.state.database,
                   ", ".join(str(x) for x in bad[:5])))

    def _catalog(self):
        """取得 SQL 目錄(延遲連線,且會跟著目前的資料庫走)。

        ⚠️ 2026-08-21 實機抓到的坑:原本只判斷 `self.sql is None`,
           所以使用者在網頁上換了資料庫之後,目錄還連在舊的那一顆。
           症狀是「載入測項」看起來有成功、也真的回了 309 筆 ——
           但那 309 筆是舊庫 51_MS_Teams_Rev05_SP2 的 idProject=1
           (MS Teams Handset),而 ACQUA 當下開的是
           ACQUA_auto_v2026Aug 的 ZoomRooms(1477 筆)。

           兩個庫的 idTreeItem 各自從小編號開始、必然重疊,
           所以這些 row_id 送進 StartSingleMeasurement 不會報錯,
           只會安靜地跑到別的測項 —— 比直接失敗還糟。
        """
        from .sqlcat import SqlCatalog
        srv, db = self.state.server, self.state.database
        if self.sql is not None and (self.sql.server, self.sql.database) != (srv, db):
            self.state.log(f"[SQL] the database is now {db} - reconnecting the catalog", "warn")
            self.sql = None
        if self.sql is None:
            cat = SqlCatalog(self.state)
            if not cat.connect(srv, db):
                raise RuntimeError("Could not connect the SQL catalog")
            self.sql = cat
        return self.sql

    def list_smds(self, search=""):
        """列出專案內的 SMD(含標題與 MMD 階層)。

        ⭐ 實機驗證後改走 SQL,原因見 acqua/sqlcat.py 的說明:
           - AcquaDBMask.Connect() 一律回 False,連不上
           - Acqua3 的 FindFirstSMD 是「搜尋」不是「列舉」,
             FindFirstSMD("") 回傳 0 個,而且不給標題
           - 已驗證 SQL 的 idTreeItem == Acqua3 的 SMDRowID(20/20 完全一致)

        備援仍保留 FindFirstSMD —— 但只在 SQL 不可用且使用者有給搜尋字串時有意義。
        """
        if self.project is None:
            raise RuntimeError("No project is open")

        try:
            smds = self._catalog().list_smds(
                project_title=self.state.open_project, search=search,
                project_id=self._project_id())
            self._project_data(refresh=True)         # 腳本原始碼 → 會不會開視窗
            classify = self._classifier()
            for s in smds:
                s["kind"] = classify(s)
                s["manual"] = (s["kind"] == "manual")   # 舊欄位,前端還在用
            n_man = sum(1 for s in smds if s["kind"] == "manual")
            n_script = sum(1 for s in smds if s["kind"] == "script")
            if n_man or n_script:
                self.state.log(
                    f"Read the source of {len(self.script_reasons or {})} script item(s): "
                    f"{n_man} open a window and wait (not auto-ticked), {n_script} do not")
            self.state.log(f"[SQL] listed {len(smds)} SMD(s)")

            need = self._catalog().missing_reference_files(smds)
            if need:
                total = sum(len(x["smds"]) for x in need)
                self.state.log(
                    f"⚠️ {total} item(s) need external reference files ("
                    + ", ".join(x["ref_file"] for x in need[:4])
                    + (" …" if len(need) > 4 else "") + ")", "warn")
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"[SQL] listing failed, falling back to FindFirstSMD: {exc}", "warn")
            smds = self._list_smds_via_find(search)

        self.state.set(smds=smds)
        return smds

    def _list_smds_via_find(self, search=""):
        """備援:Acqua3 的搜尋式走訪。

        ⚠️ 實測限制:
           - `FindFirstSMD("")` 回傳 **0 個** —— 空字串不等於「全部」
           - 只回傳 RowID,**不回傳標題**
           所以這條路做不出勾選清單,只能在「已知關鍵字」時當退路。
        """
        if not search:
            self.state.log("The FindFirstSMD fallback needs a search text (an empty one returns nothing)", "error")
            return []

        smds, seen = [], set()
        row_id = self.project.FindFirstSMD(search)
        guard = 0
        while int(row_id) != -1:
            rid = int(row_id)
            if rid in seen:
                break                                # 防禦:避免 API 循環回繞
            seen.add(rid)
            smds.append({"row_id": rid, "title": f"SMD #{rid}", "group": "",
                         "path": "", "smd_type": -1,
                         "needs_ref": False, "ref_file": "", "conditional": False})
            row_id = self.project.FindNextSMD()
            guard += 1
            if guard > 5000:
                self.state.log("More than 5000 SMDs - stopped listing", "warn")
                break
        return smds

    def read_results(self, latest_only=True, smd_row_ids=None):
        """讀出量測的實際數值(含極限值)。走 SQL —— DBMask 連不上。"""
        rows = self._catalog().read_results(
            project_title=self.state.open_project, project_id=self._project_id(),
            mo_title=self.state.measurement_object,
            latest_only=latest_only, smd_row_ids=smd_row_ids)
        self.state.set(values=rows)
        n = sum(len(r["values"]) for r in rows)
        self.state.log(f"[SQL] read {len(rows)} result(s), {n} value(s)")
        return rows

    def create_report(self, output_path, selection_type, result_index=0,
                      settle_timeout=600):
        """產生 Word 報告。

        ⚠️ `CreateReportForMO` 不可靠的原因(實測):
           - 它會開 Word,而且**呼叫可能在檔案寫完之前就返回**
           - Word 視窗會搶焦點,有時還會跳對話框卡住
           - 沒有回傳值,失敗與成功都一樣安靜

        改法:
           1. 先把報告產生器設成隱藏,避免 Word 搶焦點
           2. 呼叫前先確認真的有結果可以出報告
           3. 呼叫後**輪詢檔案**,等它出現且大小不再變動才算完成
        """
        import os

        if self.project is None or self.mo is None:
            raise RuntimeError("No project open or no measurement object selected")

        # 先確認有結果 —— 沒有結果時 ACQUA 常常安靜地產出空檔或什麼都不做
        try:
            res = self._catalog().read_results(
                project_title=self.state.open_project, project_id=self._project_id(),
                mo_title=self.state.measurement_object, latest_only=True)
            if not res:
                raise RuntimeError(
                    f"The measurement object '{self.state.measurement_object}' has no results yet - "
                    "the report would be empty. Run the measurements first.")
            self.state.log(f"{len(res)} result(s) available for the report")
        except RuntimeError:
            raise
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"Skipped the result check ({exc})", "warn")

        out_dir = os.path.dirname(output_path)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        if os.path.exists(output_path):
            try:
                os.unlink(output_path)      # 先刪掉舊的,才能靠「檔案出現」判斷完成
            except OSError as exc:
                raise RuntimeError(
                    f"Cannot delete the old report - is it open in Word? {output_path}") from exc

        # 把報告產生器藏起來,避免 Word 跳到最前面搶走鍵盤
        try:
            rg = self.app.ReportGenerator
            rg.Visible = False
            self.state.log("Report generator set to hidden")
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"Could not hide the report generator ({exc}) - continuing", "warn")

        self.state.log(f"Writing the report … (selection_type={selection_type})")
        self.project.CreateReportForMO(self.mo.RowID, int(selection_type),
                                       output_path, int(result_index))

        # ⭐ 輪詢檔案:先等它出現,再等大小連續 3 次不變(代表寫完了)
        deadline = time.monotonic() + settle_timeout
        last_size, stable = -1, 0
        while time.monotonic() < deadline:
            self.pump()
            time.sleep(0.5)
            if not os.path.exists(output_path):
                continue
            size = os.path.getsize(output_path)
            if size > 0 and size == last_size:
                stable += 1
                if stable >= 3:
                    self.state.log(f"Report done: {output_path} ({size:,} bytes)")
                    return output_path
            else:
                stable = 0
            last_size = size

        if os.path.exists(output_path):
            self.state.log(f"⚠️ The report file exists but is still growing - it may not be finished: {output_path}",
                           "warn")
            return output_path
        raise TimeoutError(
            f"No report file after {settle_timeout} s. "
            "Check ACQUA / Word for a dialog waiting for an answer.")

    # ── ⭐ 混合模式:變數驅動 ────────────────────────
    def _variables(self):
        """取得 ACQUA 的變數集合(IVariables)。

        路徑:IProjectSelected.MeasurementEngine.UsedVariables

        ✅ 已驗證(2026-08-10):Add() → 設 Name/Type/Value/State → Save() → 讀得回來。
        變數實際存放位置:
           UsedVariables   → %TEMP%/AcquaTmp/UsedVars.ini
           ResultVariables → %TEMP%/AcquaTmp/ResultVars.ini
        ✅ 已驗證(2026-12-20,MS Teams SP3):ConditionalExecution 讀的是 UsedVariables,
           而且 StartSingleMeasurement 逐項送也會評估(見 condeval.run_check)。
        """
        if self.project is None:
            raise RuntimeError("No project is open")
        me = self.project.MeasurementEngine
        return me.UsedVariables

    def list_variables(self):
        out = []
        try:
            vs = self._variables()
            for i in range(vs.Count):
                v = vs.Item(i)
                st = int(getattr(v, "State", 0) or 0)
                out.append({
                    "name": str(v.Name),
                    "value": v.Value,
                    "type": int(getattr(v, "Type", 2) or 2),
                    "state": st,
                    "state_text": EVariableState.describe(st),
                    "comment": str(getattr(v, "Comment", "") or ""),
                })
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"Could not read the variables: {exc}", "error")
        self.state.set(variables=out)
        return out

    def set_variables(self, values: dict):
        """寫入 ACQUA 變數。存在就更新,不存在就新增。

        IVariables 沒有 AddNamed(name) —— 只有 Add()。流程是「Add() 拿到新物件 →
        設 .Name」,最後 Save()。✅ 2026-12-20 實測寫進去讀得回來(布林、字串都是)。
        平常不直接叫這支 —— 開跑前走 apply_dut_props(有規則、有讀回比對)。
        """
        if not values:
            return 0

        vs = self._variables()
        existing = {}
        for i in range(vs.Count):
            try:
                existing[str(vs.Item(i).Name)] = vs.Item(i)
            except Exception:                               # noqa: BLE001
                continue

        n = 0
        for name, value in values.items():
            if name.startswith("_"):
                continue
            try:
                v = existing.get(name)
                if v is None:
                    v = vs.Add()
                    v.Name = name
                v.Type = EVariableType.infer(value)
                v.Value = value
                v.State = EVariableState.USER_DEFINED
                v.Comment = "set by automation"
                n += 1
                self.state.log(f"  variable {name} = {value!r}")
            except Exception as exc:                        # noqa: BLE001
                self.state.log(f"  ✗ could not set the variable {name}: {exc}", "error")

        try:
            vs.Save()
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"Variables Save() failed: {exc}", "warn")

        self.state.log(f"Wrote {n} variable(s)")
        self.list_variables()
        return n

    def delete_variables(self, names):
        """刪掉這幾個 ACQUA 變數(IVariables.Delete(index) + Save)。

        官方精靈把灰掉的那一題的變數刪掉(HSL _save_choice_dict),我們照做。
        ✅ 2026-12-20 實測 Delete(i) + Save 有效(還原 Teams 的變數時用過)。
        """
        names = set(names or ())
        if not names:
            return 0
        vs = self._variables()
        n, i = 0, 0
        while i < vs.Count:
            try:
                name = str(vs.Item(i).Name)
            except Exception:                               # noqa: BLE001
                i += 1
                continue
            if name in names:
                vs.Delete(i)
                n += 1
                self.state.log(f"  deleted the variable {name}")
            else:
                i += 1
        try:
            vs.Save()
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"Variables Save() failed: {exc}", "warn")
        self.list_variables()
        return n

    def predict_run_set(self, variables=None):
        """照這組 DUT 屬性,哪些測項會跑 —— 純 SQL 計算,不碰 ACQUA。

        跟開跑前的檢查同一套規則(condeval.run_check):變數用「照官方精靈的
        規則寫進去之後會是什麼」(wizard.effective_vars),不是表單上的原樣。
        沒給 variables 就用 ACQUA 現在的變數。
        """
        from .condeval import run_check
        from .wizard import effective_vars, settable_names
        rows = self._project_data()["rows"]
        groups = self.wizard_options()
        if variables is None:
            eff = {v["name"]: v["value"] for v in self.state.variables}
        else:
            eff = effective_vars(variables, groups)
        smds = self.state.smds or []
        ids = [s["row_id"] for s in smds]
        chk = run_check(rows, ids, eff, settable_names(groups))
        gone = {x["row_id"]: x for x in chk["excluded"]}
        unsure = {t for ts in chk["missing_measured"].values() for t in ts}
        run_ids, manual_hits = [], []
        for s in smds:
            if s["row_id"] in gone:
                continue
            if s.get("kind") == "manual":
                manual_hits.append({"row_id": s["row_id"], "title": s["title"]})
            else:
                run_ids.append(s["row_id"])
        self.state.set(prediction={
            "will_run": len(run_ids),
            "run_ids": run_ids,
            "manual_excluded": manual_hits,
            "skipped": len(gone),
            "uncertain": len(unsure),
            "uncertain_items": [{"row_id": s["row_id"], "title": s["title"]}
                                for s in smds if s["title"] in unsure][:50],
            "total": len(smds),
            "sample_skipped": list(gone.values())[:40],
        })
        self.state.log(
            f"[prediction] {len(run_ids)}/{len(smds)} item(s) will run"
            + (f", {len(manual_hits)} excluded because they need a person" if manual_hits else "")
            + (f", {len(unsure)} depend on measured values and cannot be predicted" if unsure else ""))
        return {"will_run": run_ids, "skipped": list(gone.values()),
                "total_smds": len(smds)}

    def _wait_item(self, title, timeout):
        """等單筆量測真的結束。回傳 False = 等到逾時都沒結束(呼叫端要決定停不停)。

        ACQUA 對單筆量測的事件行為(2026-08-21 實測整理)
        ────────────────────────────────────────────────
            OnFinishedSingleMeasurement   有時發,有時不發
            OnFinishedMeasurements        **單筆也會發**,訊息像「完成 1/1」
                                          —— 這是最可靠的完成訊號
            OnBeginSingleMeasurement      有時完全不發(所以不能依賴 _meas_started)
            IsMeasuring                   會先翻回 False,但 ACQUA 內部還沒收尾完

        踩過的兩個坑
        ────────────
        ・依賴 _meas_started → 那筆沒發 Begin 事件時**永遠等不到**,卡死。
        ・只看 IsMeasuring + 短寬限 → 太早返回,下一筆送出時被丟
          "Acqua is busy.",而且一旦搶快就會一路忙到底
          (20 筆有 18 筆 Busy,耗時從 80 秒變成 246 秒)。

        所以:事件優先,IsMeasuring 只當「事件都沒來」時的保險絲,
        而且要求**連續**多次確認閒置,不是看一次就算。
        """
        SETTLE = 1.0        # 剛送出,先給 ACQUA 一點時間動起來
        IDLE_NEED = 5.0     # 事件沒來時,IsMeasuring 要連續閒置這麼久才敢算結束
        HW_EVERY = 3.0      # 量測中每隔多久看一次硬體條件(接線由 ACQUA 中途才切)

        t0 = time.monotonic()
        deadline = t0 + timeout
        idle_since = None
        hw_next = t0 + SETTLE

        while True:
            # ⓪ 量測條件:ACQUA 把這個 MMD 的接線切上去之後才看得準,所以
            #    整段量測中定期取樣,有一次不對就記下來(見 labcore.condition_issues)
            if time.monotonic() >= hw_next:
                hw_next = time.monotonic() + HW_EVERY
                self._sample_hw()

            # ① 最可靠:這一筆的結果事件
            if self._last_result is not None:
                break
            # ② 次可靠:ACQUA 自己說這批(單筆也算一批)結束了
            if self._measuring_done:
                break

            # ③ 保險絲:兩個事件都沒來,靠 IsMeasuring 連續閒置判斷
            busy = None
            try:
                busy = self.app.IsMeasuring
            except Exception:                                # noqa: BLE001
                pass                                         # COM 忙,下一圈再問

            if busy is False and time.monotonic() - t0 > SETTLE:
                if idle_since is None:
                    idle_since = time.monotonic()
                elif time.monotonic() - idle_since > IDLE_NEED:
                    break
            elif busy:
                idle_since = None

            self.pump()
            time.sleep(0.05)
            if time.monotonic() > deadline:
                self.state.log(f"    ✗ timed out after {timeout:.0f} s: {title}", "error")
                return False

        # 收尾:確定 ACQUA 真的閒了才讓呼叫端送下一筆。
        # 事件到了不代表它內部處理完 —— 這一步就是在防 "Acqua is busy."。
        self._settle()
        return True

    def _still_measuring(self):
        """ACQUA 還在量嗎?問不到就當作還在(寧可停下來,不要往忙碌的 ACQUA 一直送)。"""
        try:
            return bool(self.app.IsMeasuring)
        except Exception:                                   # noqa: BLE001
            return True

    def _sample_hw(self):
        """量測中取樣一次硬體條件,新的問題加進 _hw_issues。不丟例外。"""
        from . import labcore
        with best_effort("check the hardware conditions during the measurement (labCORE)"):
            for issue in labcore.condition_issues():
                if issue not in self._hw_issues:
                    self._hw_issues.append(issue)

    def _db_result_after(self, rid, watermark):
        """這一筆送出後,資料庫裡有沒有多一筆結果?有就回 EMEResult 碼,沒有回 None。

        watermark 是送出前最新那筆的 result_id(None = 送出前查不到,不做這個比對)。
        """
        if watermark is None:
            return None
        try:
            now = self._catalog().latest_result(rid, self.state.measurement_object,
                                                self._project_id())
        except Exception:                                   # noqa: BLE001
            return None
        return now["code"] if now["result_id"] > watermark else None

    def _db_watermark(self, rid):
        try:
            return self._catalog().latest_result(
                rid, self.state.measurement_object, self._project_id())["result_id"]
        except Exception:                                   # noqa: BLE001
            return None

    def leftover_windows(self):
        """ACQUA 現在開著、需要處理的視窗。開跑前的閘門用,見 winwatch.leftover_windows。

        只碰 Win32,不碰 COM —— 由 Flask 的請求執行緒直接呼叫。
        """
        from .winwatch import DEFAULT_RULES, leftover_windows
        return leftover_windows(self.config.get("blocking_windows") or DEFAULT_RULES)

    def _settle(self, need=1.2, limit=30.0):
        """等 ACQUA 真的閒下來(IsMeasuring 連續 need 秒為 False)。"""
        t0 = time.monotonic()
        idle_since = None
        while time.monotonic() - t0 < limit:
            try:
                busy = self.app.IsMeasuring
            except Exception:                                # noqa: BLE001
                busy = True                                  # 問不到就當它還在忙
            if busy:
                idle_since = None
            else:
                if idle_since is None:
                    idle_since = time.monotonic()
                elif time.monotonic() - idle_since >= need:
                    return True
            self.pump()
            time.sleep(0.05)
        return False

    # ── 逐項執行 ─────────────────────────────────────
    # 流程(中止、暫停、擺位、硬體設定、執行紀錄、收尾摘要)在 backend_base.run_smds,
    # 兩個後端共用。這裡只有 ACQUA 特有的三段:準備一批、量一筆、收尾。
    #
    # 為什麼逐項送(StartSingleMeasurement)而不用 StartMeasurements 整批交給 ACQUA:
    # 那條路沒辦法排除任何項目,互動精靈一定會跳出來等人(見 README)。
    def _begin_batch(self, row_ids, comment):
        if self.project is None or self.mo is None:
            raise RuntimeError("No project open or no measurement object selected")
        # ⭐ 最後一道閘 —— 理由見 acqua/context.py。
        #    寧可在這裡明白擋下,也不要讓它安靜地跑到別的專案的測項。
        self._assert_rows_in_project(row_ids)

        run_cfg = self.config.get("run", {})
        by_id = {s["row_id"]: s for s in self.state.smds}
        targets = [by_id.get(r, {"row_id": r, "title": f"SMD #{r}"}) for r in row_ids]
        self._per_item = True
        self._batch_total = len(targets)
        self._batch_index = 0
        return {
            "targets": targets,
            # 這一批的名字。傳進 StartSingleMeasurement 的 ResultComment,ACQUA 會存成
            # 每筆結果的 Description —— 也就是 ACQUA 裡看到的 run 名稱
            # (實測:同一批的每一筆都拿到同一個字串)。
            "comment": (str(comment).strip() if comment
                        else str(run_cfg.get("result_comment", ""))),
            "use_mmd": bool(run_cfg.get("use_mmd_settings", True)),
            "timeout": float(run_cfg.get("item_timeout_sec", 900)),
            "watcher": self._start_watcher(),
        }

    def _item_started(self, index, smd):
        self._batch_index = index + 1
        self._last_result = None
        self._measuring_done = False
        self._meas_started = False
        self._current_row_id = smd["row_id"]
        self._hw_issues = []
        with self._window_lock:
            self._window_issues = {}

    def _end_batch(self, batch):
        if batch.get("watcher"):
            batch["watcher"].stop()
        self._per_item = False

    #: ACQUA 回「busy」時最多送幾次(每次之間等它閒下來)
    _SEND_ATTEMPTS = 6

    def _measure_one(self, index, smd, batch):
        if self.hardware_issue():
            self._hw_issues.append(self.hardware_issue())
        total, timeout = len(batch["targets"]), batch["timeout"]
        # ⚠️ 單筆出錯**不能**拖垮整批。
        #    實測(2026-08-21):第 11 筆送出時 ACQUA 丟 "Acqua is busy.",
        #    例外一路往上炸,剩下的測項全部沒跑(送 12 只跑了 10)。
        try:
            # 送出前先確認 ACQUA 閒著 —— 被拒絕再重試代價高很多
            self._settle()
            # 送出前資料庫裡最新的那一筆 —— 沒收到結果事件時拿來比對
            watermark = self._db_watermark(smd["row_id"])
            if not self._send(smd, batch):
                self.state.log("    ✗ ACQUA stays busy - skipping this item", "error")
                self._record(smd["row_id"], smd["title"], EMEResult.BUSY, "ours")
                return False

            finished = self._wait_item(smd["title"], timeout)
            if self._last_result is None:
                self._record_without_event(smd, watermark)

            # 逾時而且 ACQUA 還卡在這一筆:後面的送進去只會一路 "busy",
            # 整晚變成一串假的 Busy 紀錄。停下來,把卡在哪講清楚。
            if not finished and self._still_measuring():
                waiting = [w["title"] for w in (self._watcher.snapshot()
                                                if self._watcher else [])]
                self.state.log(
                    f"■ ACQUA is still on '{smd['title']}' after {timeout:.0f} s"
                    + (f" (windows waiting: {', '.join(waiting)})" if waiting else "")
                    + f" - the remaining {total - index - 1} item(s) are not sent. Sort ACQUA out and run again",
                    "error")
                return True
        except Exception as exc:                    # noqa: BLE001 — 記成這一筆的錯誤,整批繼續
            self.state.log(f"    ✗ this item failed: {self._explain_com_error(exc)}", "error")
            self._record(smd["row_id"], smd["title"], EMEResult.EXCEPTION, "ours")
        return False

    def _send(self, smd, batch) -> bool:
        """StartSingleMeasurement。ACQUA 回 busy 就等它閒下來重送(有限次數)。
        送出成功回 True;一直 busy 回 False;其他錯誤往上丟(記成這一筆的錯誤)。"""
        for attempt in range(self._SEND_ATTEMPTS):
            try:
                # 簽章以 TypeLib 為準,比 CHM 多一個 ResultComment
                self.project.StartSingleMeasurement(
                    smd["row_id"], batch["use_mmd"], self.mo.Title, batch["comment"])
                return True
            except Exception as exc:                # noqa: BLE001 — 只吞 busy,其他照丟
                if "busy" not in str(exc).lower():
                    raise
                self.state.log(f"    ACQUA is busy - resending when it is free"
                               f" ({attempt + 1}/{self._SEND_ATTEMPTS})", "warn")
                self._settle(need=1.5, limit=20.0)
        return False

    def _record_without_event(self, smd, watermark):
        """沒收到結果事件。事件有時就是不發(見 _wait_item),所以先問資料庫:
        ACQUA 真的存了一筆新結果,就照它的判定記。"""
        code = self._db_result_after(smd["row_id"], watermark)
        if code is not None:
            self.state.log("    no result event, but the database has a new result for this item - using it", "warn")
            self._record(smd["row_id"], smd["title"], code, "sql")
            return
        # 真的沒有結果:被取消、純文件的 Info、或卡住。原因看上面 ACQUA 自己的訊息。
        # ⚠️ 不能算通過 —— 「沒有結果」是「不知道」
        # (以前記成 passed=True,2026-08-21 那批虛高 28 筆)。
        self.state.log("    → ACQUA reported no result and the database has none - this item was not measured", "warn")
        self._record(smd["row_id"], smd["title"], EMEResult.NO_RESULT, "ours")

    def _start_watcher(self):
        """啟動視窗監看器:跑的期間自動處理 ACQUA 跳出來的對話框,見 acqua/winwatch.py。"""
        try:
            from .winwatch import DEFAULT_RULES, WindowWatcher, english
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"Could not load the window watcher: {exc}", "warn")
            return None

        rules = self.config.get("blocking_windows") or DEFAULT_RULES

        def on_change(pending):
            # 要人處理的視窗一跳出來,這一筆就有問題 —— 不管最後是誰、怎麼收的
            for info in pending:
                self._note_window(info)
            # 可能同時有好幾個在等(殘留的錯誤對話框 + 這一筆的提示)。畫面一次
            # 給最早的那一個;回答掉或被別人關掉,下一個自動補上 —— 不會被蓋掉。
            first = pending[0] if pending else None
            self.state.set(blocking_window=None if first is None else {
                "hwnd": first["hwnd"], "cls": first["cls"],
                "title": english(first["title"]),
                # 按的是原文(label),畫面顯示英文(text)
                "buttons": [{"label": b, "text": english(b)} for b in first.get("buttons") or []],
                "message": first.get("message", ""), "waiting": len(pending),
                # 沒人回答幾秒後自己收、按哪顆 —— 畫面倒數,免得「叫我處理、它又自己關」
                "closes_in": first.get("grace"),
                "dismiss_with": english(first.get("dismiss_with") or "") or "close",
            })

        def on_give_up(info):
            self._note_window(info, how=(
                f"nobody answered, pressed {english(info['pressed'])!r} automatically"
                if info.get("pressed") else "nobody answered, closed automatically"))

        def on_notice(info):
            # 只有一顆按鈕、已經按掉了。ⓘ 通知(例如腳本的「Saved Delays」)不算問題
            if info.get("icon") == "info":
                return
            self._note_window(info, how=f"only one button, pressed {english(info['pressed'])!r}")

        grace = self.config.get("run", {}).get("unanswered_window_sec", 15)
        w = WindowWatcher(rules=rules, log=self.state.log, on_change=on_change,
                          ask_grace=None if grace is None else float(grace),
                          on_give_up=on_give_up, on_notice=on_notice)
        self._watcher = w
        return w.start()

    def answer_blocking_window(self, hwnd, action):
        """UI 回覆某個擋住流程的視窗要怎麼處理。

        ⚠️ 這個方法會被 **Flask 的請求執行緒**直接呼叫(不走命令佇列),
           因為 run_smds 正阻塞著工作執行緒。所以這裡
           **只能碰 Win32 與有鎖的資料結構,絕對不能碰 COM 物件**。
        """
        w = getattr(self, "_watcher", None)
        if not w:
            self.state.log("No window watcher is running - cannot answer", "warn")
            return False
        ok = w.answer(int(hwnd), action)        # 畫面由 on_change 更新
        if ok:
            self._note_window({"hwnd": int(hwnd)}, how=f"answered on the web page: {_english_action(action)}")
        return ok

    def _note_window(self, info, how=None):
        """把一個要人處理的視窗記到**目前這一筆**上。

        只碰 dict 與鎖 —— 從監看執行緒(on_change / on_give_up)與 Flask 請求執行緒
        (answer_blocking_window)呼叫,不能碰 COM。how 是最後怎麼收的;
        沒有更新就是在 ACQUA 那邊被關掉(人按的,或 ACQUA 自己收的)。
        """
        hwnd = int(info.get("hwnd") or 0)
        with self._window_lock:
            entry = self._window_issues.get(hwnd)
            if entry is None:
                if not info.get("title"):
                    return                          # 不是這一筆記過的視窗
                from .winwatch import english
                entry = self._window_issues[hwnd] = {
                    "title": english(info["title"]),
                    "message": " ".join((info.get("message") or "").split())[:160],
                    "how": "closed in ACQUA"}
            if how:
                entry["how"] = how

    def _window_summary(self):
        """這一筆的 window_warn 字串;沒有要人處理的視窗回 ""。"""
        with self._window_lock:
            items = list(self._window_issues.values())
        return "; ".join(f"[{e['title']}] {e['message']}".strip() + f" ({e['how']})"
                         for e in items)

    def active_hardware_setting(self):
        """目前選用的硬體設定名稱。跑之前記進 log,事後才查得到用了什麼。"""
        try:
            return str(self.project.MeasurementEngine.HardwareConfig
                       .Settings.ActiveSetting)
        except Exception:                                   # noqa: BLE001
            return None

    # ── 麥克風供電 ──────────────────────────────────
    # 走 MfeControlLib,不是 Acqua3 —— 詳見 acqua/labcore.py 開頭。
    # 已經在工作執行緒上(CoInitialize 過),可以直接呼叫。
    def mic_power(self):
        from . import labcore
        return labcore.read_state()

    def set_mic_power(self, pair):
        from . import labcore
        st = labcore.set_pair(pair)
        self.state.log("Microphone power: %s (%s)"
                       % (labcore.PAIR_LABELS.get(pair, pair),
                          "applied" if st.get("applied") else "NOT applied"),
                       "info" if st.get("applied") else "warn")
        return st

    def list_hardware_settings(self):
        """列出所有硬體設定,標出目前選用的那組。"""
        try:
            S = self.project.MeasurementEngine.HardwareConfig.Settings
            active = str(S.ActiveSetting)
            out = []
            for i in range(S.Count):
                try:
                    nm = str(S.Names(i))
                except Exception:                           # noqa: BLE001
                    continue
                item = {"name": nm, "active": nm == active}
                try:
                    item["saved"] = str(S.SaveDates(i))[:19]
                except Exception:                           # noqa: BLE001
                    pass
                out.append(item)
            self.state.set(hardware_settings=out, hardware_active=active)
            return out
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"Could not read the hardware settings: {exc}", "warn")
            return []

    def set_hardware_setting(self, name):
        """切換硬體設定。ISettings.ActiveSetting 可寫,已實測。"""
        S = self.project.MeasurementEngine.HardwareConfig.Settings
        S.ActiveSetting = str(name)
        self.state.log(f"Hardware setting switched to {name}")
        return self.list_hardware_settings()


