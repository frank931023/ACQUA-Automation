# 變更紀錄

最新的在上面。只記行為、架構、相容性會影響到人的改動。

## 2026-12-23(下午)— 實機 SOP、覆蓋率補到 99%

### 實機
- 對 ACQUA 跑 `tools/test_sop.py`:5 / 8 通過。沒過的是現場條件(通道 2 沒供電、沒接 USB 音訊裝置
  → 延遲量成負的 → ACQUA 跳「Delay < 0」等人),流程照設計停下。細節見 TESTING.md §6。
  **現場修好後要再跑一次。**
- SQL 路由、健康檢查、SSE 對真機唯讀打過,正常。

### 修正
- **工作執行緒還沒好時按 Stop,`/api/cancel` 回 500**;`/api/run`、`/api/restore`、`prepare` 同樣。
  「工作執行緒能不能用」收成一支 `_worker_problem()` + 裝飾器 `@_needs_worker`(以前每支路由各寫一份,漏了)。
- **模擬後端換專案時只清 MO 與測項**,舊專案的結果 / 變數 / 預測留著(真機會全部作廢)。
  作廢搬到 `backend_base._reset_context`,兩個後端同一份;COM 只在 `_drop_context_objects` 丟自己的物件。

### 清理
- `backend_base` 裡 8 個兩個後端都覆寫、從來不會執行的「預設實作」改成抽象方法
  (新後端忘了實作會在建立時就報錯,不會安靜地回空值)。
- 刪掉語法上不可能發生的分支:`testplans._migrate` 的非 dict 檢查、`scriptwiz` 的兩處;
  `jsonfile._replace` 改寫成沒有死分支的形式。
- `tools/check_context.py` 改成檢查「作廢只有一份、兩個後端都呼叫」。

### 測試
- 302 → 454 個(新增 `test_failure_paths.py`、`test_api_branches.py`,補 wizard / scriptwiz / setupcoord 的分支)。
- 覆蓋率(不含硬體轉接層)85% → 99%;核心 18 個模組 100%(剩下的是 Python 3.9 的 `continue` 量不到等,
  逐項原因見 TESTING.md §4);`app.py` 68% → 99%。

## 2026-12-23 — 全面審查、重構、自動化品質閘

### 架構
- **逐項執行的流程只剩一份**:`backend_base.AcquaBackend.run_smds`(中止、暫停、擺位、硬體設定、
  執行紀錄、收尾摘要)。`backend_com` / `backend_mock` 只實作 `_begin_batch` / `_item_started` /
  `_measure_one` / `_end_batch`。以前兩份各寫,模擬那份少了 `finally`。
- **上下文 key 的更新搬到共用層**(`_update_context`);模擬後端也會算 ctx,跨上下文防線在模擬模式測得到。
- **`app.py` 啟動拆成 `start_services()` / `stop_services()` / `main()`**;blueprint 在模組層級註冊。
  `import app` 就有完整路由,測試與正式啟動走同一套。
- **`ACQUA_DATA_DIR`**:執行期資料(計畫、prefs、⚙ 設定、執行紀錄、MCC 回報、報告暫存)可以放到別的資料夾。
- 擺位鉤子在工作執行緒建好 backend 時就掛上(以前是另一條執行緒等 ready 之後才掛,有空窗)。

### 錯誤處理與日誌
- 新增 `acqua/errors.py`:`InvalidInput` / `NotFound` / `Conflict` / `ExternalError`(都相容於內建例外)
  與 `best_effort()`。web 層統一轉 HTTP;沒預期的例外回 JSON 500 + 錯誤編號(以前是 HTML 頁)。
- 安靜吞掉錯誤的地方改成會留紀錄:殘留視窗檢查失敗、執行紀錄寫不進去、視窗監看器收不掉、
  後端收工失敗、labCORE 連不上(每種原因講一次)、metadata 寫入失敗。
- `acqua.*` 的 logging WARNING 以上轉進網頁日誌(`state.attach_logging`)。

### 資料與並行
- 新增 `acqua/jsonfile.py`,取代四份各寫的 JSON 讀寫:唯一暫存檔名(以前固定 `.tmp`,同時寫會互踩)、
  OneDrive 鎖檔時有限次重試、壞檔記 warning(以前安靜當成沒有)。
- 計畫、prefs、執行紀錄的讀-改-寫加鎖。

### 修正
- `/api/run`:會拒絕的檢查(擺位名稱、硬體設定名稱)搬到寫 DUT 屬性**之前** —— 以前拒絕了卻已經改了 ACQUA 的變數。
- `/api/plans/<id>/switches`:`index` 是 null / 非數字、項目不是物件、擺位名稱不合規則 → 400(以前有的會 500)。
- 模擬後端 `create_report` 跟真機一樣產生檔案並回傳路徑(報告另存流程才測得到)。
- 模擬後端開不存在的專案會失敗(跟真機一致)。
- `sqlcat.list_databases` 的變數重複使用、幾處例外沒有 `from exc`、`subprocess.run` 沒有 `check`。

### 設定
- `config.json` 新增選用的 `"mock"` 區塊:`fail_rate`、`seconds_per_smd`、`report_seconds`(只影響模擬後端)。

### 品質
- `tools/quality.py`:build / deps / lint / types / invariants / tests / coverage 一個指令跑完。
- `pyproject.toml`(ruff、mypy、pytest、coverage 設定);`requirements-dev.txt` 加 coverage、ruff、mypy。
- `.github/workflows/quality.yml`(尚未驗證:專案還不是 git repo)。
- 測試 145 → 302(API / 端到端 / 服務行程起停 / 可靠度 / 性質測試 / ComBackend 流程)。
  覆蓋率(不含硬體轉接層,line+branch)45% → 85%;mypy 64 個錯誤 → 0;lint 有意義的規則 0 錯誤。
- 文件:ARCHITECTURE、DEVELOPMENT、TESTING、SOP、TROUBLESHOOTING、本檔。

### 尚待處理
- 逐項執行的迴圈搬家之後**還沒對真機跑 `tools/test_sop.py`**(邏輯不變,流程已用假 COM 物件驗)。
- `app.py` 仍有 1700 多行;路由可以依主題拆成幾個 blueprint(這一輪沒拆,怕無關的大改動)。
- 前端 `index.html` / `plans.html` 各有一份 `esc` / `post` 等小工具,可以收進 `_ui.html`。
- MCC 回報目前只記錄,換擺位成不成功仍以輪詢為準。

## 2026-12-23 — ⚙ 設定頁、MCC 雙向 API
- 側欄 ⚙:MCC 的 IP / port / token、擺位名稱清單(命名規則 `[A-Za-z0-9][A-Za-z0-9_-]{0,31}`,大小寫不分)。
- 送 MCC:`{setup_id, request_id, report_url}`;MCC 回報 `POST /acqua/api/mcc/report` → `logs/mcc_reports.md`。
- `.env` 的 `ACQUA_SETUP_CONTROLLER*` 移除;不再跟 MCC 要擺位清單。
- 計畫編輯器的 DUT 屬性區塊、測試頁的 DUT 屬性列與日誌欄拿掉;切換點區段輪流換色。

## 2026-12-22
- 硬體設定以 MMD(資料夾)為單位指定與切換;條件式 Relation 6 / 7 語意改正(原本寫反);
  SMD 編號取代內部 id;Info 說明文件不附硬體警告。
