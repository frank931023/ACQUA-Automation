"""後端介面定義。

兩個實作:
  backend_mock.py — 模擬,不需要 ACQUA。用來開發 Web UI 與流程邏輯。
  backend_com.py  — 真實連接 ACQUA COM。

所有方法都只會在 COM 工作執行緒上被呼叫,實作時不需要自己加鎖
(除了讀取 state.cancel_requested,那是別的執行緒寫的,但 bool 讀取是安全的)。
"""
import time
from abc import ABC, abstractmethod

from .state import SharedState


class AcquaBackend(ABC):
    def __init__(self, state: SharedState, config: dict):
        self.state = state
        self.config = config

    # ── 生命週期 ────────────────────────────────────
    @abstractmethod
    def initialize(self) -> None:
        """在工作執行緒上初始化(CoInitialize、建立 COM 物件、等待 ACQUA 啟動)。"""

    @abstractmethod
    def pump(self) -> None:
        """訊息幫浦。工作執行緒閒置時會頻繁呼叫,必須是非阻塞的。"""

    @abstractmethod
    def shutdown(self) -> None:
        ...

    # ── 操作 ────────────────────────────────────────
    @abstractmethod
    def connect(self, server: str, database: str, win_auth: bool,
                username: str = "", password: str = "") -> bool:
        ...

    @abstractmethod
    def list_databases(self, server: str) -> list:
        """列出伺服器上的資料庫。不需要先連線 ACQUA。"""

    @abstractmethod
    def refresh_project_groups(self) -> list:
        """回傳 [{"name": str, "projects": [str]}]"""

    @abstractmethod
    def open_project(self, group: str, project: str) -> None:
        """SelectAsActive + 等待 SelectedProjectLoaded"""

    @abstractmethod
    def select_measurement_object(self, title: str, create_if_missing: bool = True) -> None:
        ...

    @abstractmethod
    def write_metadata(self, props: dict) -> None:
        """透過 IAcquaBaseObject.UpdateProperty 寫入自訂欄位。"""

    @abstractmethod
    def list_smds(self, search: str = "") -> list:
        """回傳 [{"row_id": int, "title": str}]。search 為空表示「全部」。"""

    @abstractmethod
    def create_report(self, output_path: str, selection_type: int) -> None:
        ...

    # ── ⭐ 混合模式:變數驅動 ────────────────────────
    @abstractmethod
    def list_variables(self) -> list:
        """回傳 [{"name","value","type","state","state_text","comment"}]。"""

    @abstractmethod
    def set_variables(self, values: dict) -> int:
        """寫入/更新 ACQUA 變數,回傳成功筆數。

        這些變數會被專案樹的 ConditionalExecution 讀取,決定哪些 SMD 會被執行。
        """

    @abstractmethod
    def delete_variables(self, names) -> int:
        """刪掉 ACQUA 變數(官方精靈把灰掉的那一題的變數刪掉,我們照做)。回傳刪了幾個。"""

    def apply_dut_props(self, values: dict) -> dict:
        """⭐ 開跑前把計畫的 DUT 屬性寫進 ACQUA,寫完讀回來比對。

        這就是「事前回答好精靈」:ACQUA 的精靈最後也只是把答案存成變數。
        規則見 acqua/wizard.py 的 dut_writes(讀得到表單的精靈照 HSL 的規則)。
        讀回來對不上就丟例外 —— 呼叫端(/api/run)會拒絕開跑,
        不讓這一批用錯的值量完。
        """
        from .wizard import KEEPS_ACQUA, dut_mismatches, dut_writes
        if not values:
            return {"written": {}, "deleted": [], "notes": []}
        try:
            groups = self.wizard_options() or []
        except Exception as exc:                            # noqa: BLE001
            groups = []
            self.state.log(f"  could not read the wizard forms ({exc}) - writing only what the plan has", "warn")
        current = self.list_variables()
        writes, deletes, notes = dut_writes(values, groups, current)
        self.state.log("DUT properties: writing %d variable(s) to ACQUA%s" % (
            len(writes), (", deleting %d" % len(deletes)) if deletes else ""))
        for n in notes:
            self.state.log("  " + n, "warn" if KEEPS_ACQUA in n else "info")
        self.set_variables(writes)
        if deletes:
            self.delete_variables(deletes)
        bad = dut_mismatches(writes, self.list_variables(), deletes)
        if bad:
            raise RuntimeError("DUT properties did not stick in ACQUA: " + "; ".join(
                "%s wanted %r, read back %r" % b for b in bad))
        self.state.log("  ✓ read back, all match")
        return {"written": writes, "deleted": deletes, "notes": notes}

    def precheck_run(self, row_ids) -> dict:
        """開跑前:照 ACQUA 現在的變數,這批送出去會不會被 ACQUA 的條件擋下。

        規則與實測紀錄見 acqua/condeval.py 的 run_check。沒有專案樹可看的
        後端(模擬)回「沒問題」。
        """
        return {"excluded": [], "missing_settable": {}, "missing_measured": {}}

    @abstractmethod
    def read_results(self, latest_only: bool = True, smd_row_ids=None) -> list:
        """讀出量測的實際數值(含極限值)。Acqua3 介面做不到,走 SQL。"""

    @abstractmethod
    def predict_run_set(self, variables: dict) -> dict:
        """不啟動量測,預測這組變數會跑哪些測項。"""

    # ── ⭐ 逐項執行:兩個後端共用同一條流程 ─────────────────
    #
    # 以前 mock 與 COM 各寫一份迴圈(中止、暫停、擺位、硬體設定、執行紀錄、
    # 收尾摘要),mock 的註解還寫著「行為必須跟真機一致」—— 但沒有東西保證,
    # 而且 mock 那份少了 finally:中途出例外 running 會卡在 True,之後每一批
    # 都被擋「A run is already in progress」。現在流程只有這一份,後端只實作
    # 「這一批怎麼準備 / 一筆怎麼量 / 怎麼收尾」三個鉤子。
    def run_smds(self, row_ids, comment=None, hardware=None) -> None:
        """⭐ 唯一的執行入口:逐項執行指定的測項。

        hardware = {row_id: 硬體設定名稱}(以 MMD 為單位,見 acqua/hwplan.py)。
        中止是**真的中止** —— 排隊的是 Python 迴圈,不送下一筆就停了;
        在途的那一筆會跑完。暫停停在兩筆之間。
        """
        batch = self._begin_batch(row_ids, comment)          # 不合法在這裡丟,什麼都還沒動
        targets = batch["targets"]
        total = len(targets)
        self.state.clear_results()
        self.state.set(running=True, cancel_requested=False, paused=False, current=None)
        stopped = False
        rl = self.state.runlog
        try:
            self.begin_hardware(hardware)
            hw = self.active_hardware_setting()
            self.state.log(f"=== Running {total} item(s), one at a time ===")
            self.state.log(f"    run name: {batch['comment'] or '(none)'}")
            self.state.log(f"    hardware setting: {hw or '(unreadable)'}"
                           + (f" (switched {len(hardware)} time(s) in this batch)" if hardware else ""))
            if rl:
                rl.start(mode="selected", comment=batch["comment"],
                         database=self.state.database,
                         project_group=self.state.open_group,
                         project=self.state.open_project,
                         measurement_object=self.state.measurement_object,
                         planned=[{"row_id": s["row_id"], "title": s["title"]} for s in targets])
            for i, smd in enumerate(targets):
                if not self._may_continue(i, total):
                    stopped = True
                    break
                self.state.set(current={"title": smd["title"], "index": i + 1, "total": total})
                self.state.log(f"[{i + 1}/{total}] {smd['title']}")
                self._item_started(i, smd)
                self.run_before_item(smd)                    # 擺位(app.py 掛的鉤子)
                if self.state.cancel_requested:              # 等換擺位的時候按了 Stop
                    self.state.log(f"■ Stopped - ran {i} / {total} item(s)", "warn")
                    stopped = True
                    break
                self.apply_hardware(smd)
                if self._measure_one(i, smd, batch):         # True = 後面不能再送了
                    stopped = True
                    break
        finally:
            self.state.set(running=False, current=None, progress=None, paused=False,
                           blocking_window=None)
            self._end_batch(batch)
            self.finish_hardware()
            if rl:
                rl.finish(canceled=stopped)
            warn = self.log_setup_warnings()
            hw_warn = self.log_hw_warnings()
            win_warn = self.log_window_warnings()
            snap = self.state.snapshot()["summary"]
            self.state.log(
                f"=== Done: {snap['passed']} PASS / {snap['failed']} FAIL"
                + (f" · ⚠️ {warn} without their setup" if warn else "")
                + (f" · ⚠️ {hw_warn} with wrong hardware conditions" if hw_warn else "")
                + (f" · ⚠️ {win_warn} where ACQUA stopped to ask" if win_warn else "") + " ===")

    def _may_continue(self, i: int, total: int) -> bool:
        """兩筆之間的閘:中止就回 False;暫停就在這裡等(期間照打訊息幫浦)。"""
        while self.state.paused and not self.state.cancel_requested:
            self.pump()
            time.sleep(0.1)
        if self.state.cancel_requested:
            self.state.log(f"■ Stopped - ran {i} / {total} item(s)", "warn")
            return False
        return True

    @abstractmethod
    def _begin_batch(self, row_ids, comment) -> dict:
        """準備一批:驗證(不合法丟例外,這時什麼都還沒動)、批次層級的資源。

        回 {"targets": [{row_id, title, ...}], "comment": str, ...後端自己要的}。
        """

    def _item_started(self, index: int, smd: dict) -> None:
        """一筆開始(擺位與硬體設定之前)。後端重設自己的每筆狀態用。"""

    @abstractmethod
    def _measure_one(self, index: int, smd: dict, batch: dict) -> bool:
        """量這一筆並記下結果(state.add_result / runlog)。**單筆出錯不能丟出去** ——
        記成那一筆的錯誤狀態。回 True = 後面的不能再送(例如 ACQUA 卡死)。"""

    def _end_batch(self, batch: dict) -> None:
        """收掉 _begin_batch 開的批次資源。一定會被呼叫(finally)。"""

    def answer_blocking_window(self, hwnd, action) -> bool:
        """回覆擋住流程的 ACQUA 對話框。沒有視窗監看能力的後端回 False。"""
        return False

    def leftover_windows(self) -> list:
        """ACQUA 現在開著、需要處理的視窗(開跑前的閘門用)。沒有視窗的後端回 []。"""
        return []

    @abstractmethod
    def wizard_options(self) -> list:
        """這個專案的 DUT 屬性表單(格式見 wizard.build_wizard)。"""

    @abstractmethod
    def list_hardware_settings(self) -> list:
        """列出硬體設定 [{"name","active","saved"}]。"""

    @abstractmethod
    def set_hardware_setting(self, name: str) -> list:
        """切換硬體設定。"""

    @abstractmethod
    def active_hardware_setting(self):
        """目前選用的硬體設定名稱。"""

    def log_setup_warnings(self) -> int:
        """跑完把「沒套用到指定擺位」的清單再印一次,回傳筆數。

        ⚠️ 計畫書防線 ⑤:無人值守時沒人看得到執行當下的那一行警告。
           判斷標準是「跑完回來只看最後的摘要,要能看出哪幾筆有疑慮」,
           所以結束前一定要再印一次,而且要印到是哪幾筆。
        """
        rows = self.state.snapshot().get("setup_not_applied") or []
        if not rows:
            return 0
        self.state.log(
            "⚠️ %d item(s) did not get their setup - they may have been measured in the wrong position"
            % len(rows), "warn")
        for w in rows[:20]:
            self.state.log("    %s %s ← wanted '%s' (%s)" % (
                self.smd_number(w.get("row_id")), w.get("title", ""),
                w.get("wanted", ""), w.get("reason", "")), "warn")
        if len(rows) > 20:
            self.state.log("    … and %d more, see the results table" % (len(rows) - 20),
                           "warn")
        return len(rows)

    def log_hw_warnings(self) -> int:
        """跑完把「量測當下硬體條件不對」的清單再印一次,回傳筆數。

        跟 log_setup_warnings 同一個理由:這些結果照樣是 PASS,無人值守時
        只有最後的摘要會被看到。
        """
        return self._log_flagged(
            "hw_warn", "hardware_warning",
            "⚠️ %d item(s) were measured with wrong hardware conditions - do not trust them, PASS or not")

    def log_window_warnings(self) -> int:
        """跑完把「量測中 ACQUA 跳出要人處理的視窗」的清單再印一次。

        要人決定的視窗代表這一筆不該在全自動裡跑(見 winwatch「問人沒人回答」),
        不管最後是誰收的。判定照 ACQUA 的記,但要看得出是哪幾筆、跳了什麼、怎麼收的。
        """
        return self._log_flagged(
            "window_warn", "window_warning",
            "⚠️ ACQUA stopped to ask during %d item(s) - they have a problem, look at them")

    def _log_flagged(self, field: str, csv_column: str, headline: str) -> int:
        """結果上帶著 field 疑慮的,列出前 20 筆,回傳筆數。"""
        rows = [r for r in (self.state.snapshot().get("results") or [])
                if r.get(field)]
        if not rows:
            return 0
        self.state.log(headline % len(rows), "warn")
        for r in rows[:20]:
            self.state.log("    %s %s: %s" % (self.smd_number(r.get("row_id")), r.get("title", ""),
                                             r.get(field)), "warn")
        if len(rows) > 20:
            self.state.log("    … and %d more, see the %s column of the CSV"
                           % (len(rows) - 20, csv_column), "warn")
        return len(rows)

    #: 每一筆測項送出**之前**呼叫,簽章 before_item(smd, idle=None) -> None。
    #: app.py 在這裡掛上「這一筆前面有切換點就先叫 MCC 換擺位」。
    #: idle 是等待期間要定期呼叫的東西(COM 的訊息幫浦)—— 換擺位可能要等好幾分鐘,
    #: 失敗時還會停在那裡等人回覆。
    #:
    #: 為什麼用注入而不是讓 backend 自己做:機構橋接(crane)活在
    #: Flask 那一端,backend 只該管 ACQUA。而且這樣 mock 後端什麼都不用改。
    #:
    #: ⚠️ 這個鉤子**不可以丟例外**。丟了會拖垮整批。
    #:    呼叫完要檢查 cancel_requested:使用者可能在等換擺位的時候按了 Stop。
    before_item = None

    # ── 硬體設定:以 MMD 為單位(規則見 acqua/hwplan.py)────────────
    #: 這一批哪幾筆送出前要切:{row_id: 名稱}。run_smds 開頭設、結束清掉。
    _hw_switches = None
    #: 最後一次切換沒成功時的說明 —— 到下一次切換成功前,每一筆結果都帶著它
    _hw_fail = None
    #: 這一批開始前 ACQUA 用的那一組(跑完切回去)
    _hw_original = None

    def hardware_overview(self) -> dict:
        """{available: [名稱], active, acqua_own: {資料夾路徑: 名稱}}。

        acqua_own = ACQUA 裡資料夾自己指定的(這些我們切整體的沒有效果)。
        """
        names = [h["name"] for h in (self.list_hardware_settings() or []) if h.get("name")]
        return {"available": names, "active": self.active_hardware_setting(),
                "acqua_own": self.acqua_own_hardware()}

    def acqua_own_hardware(self) -> dict:
        """ACQUA 裡資料夾自己指定的硬體設定 {路徑: 名稱}。沒有 SQL 的後端回空的。"""
        return {}

    def begin_hardware(self, switches) -> None:
        """開跑前:記下現在用哪一組,和這一批要在哪幾筆前切。"""
        self._hw_switches = {int(k): str(v) for k, v in (switches or {}).items()}
        self._hw_fail = None
        self._hw_original = self.active_hardware_setting() if self._hw_switches else None

    def apply_hardware(self, smd) -> None:
        """這一筆前面要切硬體設定就切,**讀回來比對**。不丟例外。

        失敗策略:重試一次;還是不對就照跑(停下來等人,過夜沒人會看到),
        但從這一筆起每一筆結果都標「硬體設定沒切到」,跑完的摘要會再列一次 ——
        跟麥克風供電不對同一種處理:數據留著,但明白標成不可信。
        """
        want = (self._hw_switches or {}).get(smd.get("row_id"))
        if want is None:
            return
        got = None
        for _attempt in range(2):
            try:
                if self.active_hardware_setting() != want:
                    self.set_hardware_setting(want)
                got = self.active_hardware_setting()
            except Exception as exc:                        # noqa: BLE001
                got = None
                self.state.log(f"    could not switch the hardware setting: {exc}", "warn")
            if got == want:
                self._hw_fail = None
                self.state.log(f"    hardware setting read back: {want}")
                return
        self._hw_fail = (f"hardware setting not applied: wanted '{want}', ACQUA has '{got or 'unreadable'}'"
                         " - the wiring may be wrong")
        self.state.log("    ✗ " + self._hw_fail, "error")

    def hardware_issue(self) -> str:
        """目前這一筆該帶的硬體設定警告(空字串 = 沒問題)。"""
        return self._hw_fail or ""

    def finish_hardware(self) -> None:
        """跑完:切過的話切回開跑前那一組,下一個人 / 下一個計畫從原狀開始。"""
        orig, self._hw_original = self._hw_original, None
        self._hw_switches, self._hw_fail = None, None
        if not orig:
            return
        try:
            if self.active_hardware_setting() != orig:
                self.set_hardware_setting(orig)
                self.state.log(f"Hardware setting restored to '{orig}'")
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"Could not restore the hardware setting '{orig}': {exc}", "warn")

    def run_before_item(self, smd) -> None:
        """安全地呼叫 before_item。兩個後端都走這支,保險只寫一份。

        鉤子本來就該自己處理失敗並記錄,這裡包 try 是最後一道保險 ——
        擺位有問題的代價是一筆數據可疑,拖垮整批的代價是幾小時白跑。
        """
        if self.before_item is None:
            return
        try:
            self.before_item(smd, idle=self.pump)
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"    setup handling failed (continuing): {exc}", "warn")

    # ── 麥克風供電 ──────────────────────────────────
    # ACQUA 自己會切接線,但**不碰**供電。接線跳到沒供電的通道上時,
    # 量測照樣回報 PASS,數據卻是錯的 —— 所以這一塊要我們自己管。
    @abstractmethod
    def mic_power(self) -> dict:
        """目前的極化電壓狀態 {available, pair, routed, ...}。見 acqua/labcore.py。"""

    @abstractmethod
    def set_mic_power(self, pair: str) -> dict:
        """把 200V 切到指定的通道組('1-2' 或 '3-4')。"""

    # ── 需要人工操作的測項 ──────────────────────────
    #: {row_id: (級別, 理由)}:讀得到原始碼的腳本測項(scriptwiz.gui_check)。
    #: 級別 "waits" = 一定會停下來等人;"may" = 特殊情況才問;"" = 不會開視窗。
    #: 由後端在列測項時填(COM 走 SQL,見 scriptwiz);沒填的走 config 的清單。
    script_reasons = None

    # ── 上下文(server | database | idProject,見 acqua/context.py)──────
    @abstractmethod
    def _project_id(self):
        """目前專案的 idProject。沒有開專案回 None。"""

    def _update_context(self):
        """重算並公布目前的上下文 key。連線、開專案之後呼叫 —— 兩個後端同一支,
        模擬模式的跨上下文防線(/api/run 的 ctx 比對)才測得到。"""
        from .context import context_key
        key = context_key(self.state.server, self.state.database, self._project_id())
        self.state.set(ctx=key)
        return key

    def _reset_context(self, scope, reason):
        """上下文變了 —— 把繫於舊上下文的所有東西一次作廢。兩個後端同一支。

        這是唯一該做這件事的地方。以前是各個函式各自記得清誰,結果每加一個
        狀態欄位就多一個漏網的機會(2026-08-21 就是這樣載到舊庫的測項)。
        名單在 acqua/context.py,那裡有檢查程式看守。

        scope: "database" 換資料庫 / "project" 換專案
        """
        from . import context as _ctx
        fields = (_ctx.DATABASE_SCOPED if scope == "database"
                  else _ctx.PROJECT_SCOPED)
        self.script_reasons = None
        self._drop_context_objects(scope)
        self.state.set(ctx=None, **_ctx.clear_values(fields))
        self.state.log("[context] %s - dropped %d derived field(s)"
                       % (reason, len(fields)), "warn")

    def _drop_context_objects(self, scope):
        """後端自己拿著、綁在舊上下文的物件(COM 的專案 / MO 物件、快取)。預設沒有。"""

    def smd_number(self, row_id) -> str:
        """ACQUA 的 SMD 編號(畫面、log 都用它,不露資料庫內部 id)。查不到回空字串。"""
        s = next((s for s in (self.state.smds or []) if s.get("row_id") == row_id), None)
        return "" if not s or s.get("number") is None else str(s["number"])

    def is_document(self, row_id) -> bool:
        """這一筆只是顯示說明文件(Info…)?列測項時由 _classifier 標好的 document 欄位。"""
        return any(s.get("document") for s in (self.state.smds or [])
                   if s.get("row_id") == row_id)

    def _classifier(self):
        """回傳一個函式:這個測項屬於哪一類,順便在 smd 上記 kind_reason。

            "manual"  會開視窗等人(精靈、訊息框、選資料夾…)。自動勾選一律排除,
                      否則整批就沒辦法無人值守。
            "script"  腳本測項,但原始碼裡沒有任何開視窗的東西 —— 照常跑
            ""        一般測項

        ⭐ 先看**腳本原始碼**(scriptwiz.gui_reason)—— 2026-12-21 盤點 MS Teams SP3:
           人工維護的標題清單漏了 5 個會開視窗的(wav 匯出、兩個 ultrasound 的
           MessageBox、兩個 questionnaire),又多列了一個不會開的
           (Load equipment delay values)。
           原始碼讀不到時(模擬後端、沒有 SQL)才退回 config 的 manual_items。
        """
        import fnmatch
        m = self.config.get("manual_items") or {}
        titles = {str(x).strip() for x in (m.get("titles") or [])}
        pats = [str(x) for x in (m.get("title_patterns") or [])]
        script_types = {int(x) for x in (m.get("script_smd_types") or [])}
        # 只顯示說明文件的測項(Info…):ACQUA 回 Done、不存結果、也不量訊號
        # (2026-12-22 五個資料庫都一樣)—— 不附硬體警告,實機驗證也不挑它們
        doc_types = {int(x) for x in (m.get("document_smd_types") or [])}
        reasons = self.script_reasons or {}

        def classify(smd):
            rid = smd.get("row_id")
            smd["document"] = int(smd.get("smd_type", -1)) in doc_types
            # 量測測項也常掛一支後處理腳本(存 delay、算 MOS…)—— 那些不開視窗的
            # 不另外標,只有「本身就是腳本」的才標 script
            is_script = int(smd.get("smd_type", -1)) in script_types
            if rid in reasons:
                level, why = reasons[rid]
                if level == "waits":
                    smd["kind_reason"] = why
                    return "manual"
                if is_script:
                    smd["kind_reason"] = (
                        "script — may ask in special cases (the window watcher answers): " + why
                        if level == "may" else "script — its source opens no window")
                    return "script"
                return ""
            t = (smd.get("title") or "").strip()
            if t in titles or any(fnmatch.fnmatch(t, p) for p in pats):
                smd["kind_reason"] = "listed in config manual_items"
                return "manual"
            if int(smd.get("smd_type", -1)) in script_types:
                smd["kind_reason"] = "script (source not readable) — may open a window"
                return "script"
            return ""
        return classify

    def _manual_matcher(self):
        """只看標題判斷「要不要人工操作」—— 拿不到 SMDType 時用。"""
        classify = self._classifier()
        return lambda title: classify({"title": title}) == "manual"
