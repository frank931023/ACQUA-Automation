# 變更紀錄

最新的在上面。只記行為、架構、相容性會影響到人的改動。

## 2026-12-24(傍晚)— 計畫名稱與說明可以改

- 計畫細節的名稱、說明後面有 ✎,按下去就地改(Enter 存、Esc 取消)。走原本就有的
  `POST /api/plans/<id>`:只動名稱與說明,測項、切換點、硬體設定、DUT 屬性、來源、建立時間都不動
  (`test_rename_keeps_hardware_and_switches` 鎖住)。卡片與序列裡的名稱跟著更新。

## 2026-12-24(下午)— 視窗不再白等、網頁全英文、序列頁跑版

- **只有一顆按鈕的標準對話框馬上按**(沒得選,等人沒意義)。用圖示分:ⓘ 通知(「Saved Delays」)
  不標;⚠ / ✖ / 認不出來的標 `window_warn`。有選項的視窗寬限 **60 → 15 秒**
  (`run.unanswered_window_sec`)。
- 網頁的「ACQUA is asking」會倒數「N 秒後自己按 X」,講清楚不回答也沒關係 —— 以前寫
  「waiting for you」卻又自己關掉,看起來互相矛盾。也顯示視窗內文。
- **網頁與 log 全英文**:後端所有 log / 錯誤訊息、步驟名稱、`window_warning` / `hardware_warning`
  欄位、擺位警告檔(`*.setup-warnings.txt`,以前叫 `*.擺位警告.txt`)、MCC 回報紀錄的表頭。
  ACQUA 的標準字(确定 / 错误 / 警告…)顯示成英文,按的仍是原文(`winwatch.english`)。
  ⚠ 會比對 log 字串的外部腳本要跟著改。
- 序列頁:擺位名稱一長整列被拆成一字一行、還多一條橫向捲軸 → 改成一般換行文字,欄寬不被內容撐開。

## 2026-12-24 — ⚙ 設定頁:打的 MCC 位址會被清掉

- **修正**:設定頁每 5 秒重讀一次設定,只要游標離開 IP 欄就把它蓋回已存的值(空的),
  按 Save 存進去的是空位址 → 看起來像「IP 被擋掉」、一直是模擬。現在位址 / port / token
  有沒存的修改時不覆蓋,並提示「Not saved yet」;Save 成功後才恢復自動更新。
- **Test connection 測欄位裡打的位址**(以前只測已存的,沒存過就永遠回「simulated」)。
  什麼都不存;token 沒打就用存著的。`POST /api/settings/mcc/test` 不帶 body = 測已存的(原行為)。

## 2026-12-23(晚上)— 自己畫視窗的精靈:讀出它寫了哪些變數

- DUT 屬性表單多一種來源:**自己畫視窗的腳本按 OK 後寫哪些變數**(`scriptwiz.stored_variables`,
  連同它呼叫的 HSL)。BGN Wizard 從 1 欄(只有條件式提到的 `BGNSoftware`)變成 6 欄
  (`BGNControl` / `BGNConnection` / `BGNSetup` / `BGNHostIP` / `BGNPort`),
  wav 匯出(以前「opens a window」、點不開)變成 3 欄,可以在計畫裡事先填。
- 只收一定會開窗的腳本、只收寫入的變數。選項讀不出來的是文字欄。
- 計畫的 DUT 報告(`/api/plans/<id>/dut`)也讀 HSL;讀不到不影響表單其餘部分。
- MS Teams SP2 實機(唯讀 SQL)確認:BGN Wizard 6 欄、wav 匯出 3 欄、Add volume setting 1 欄,
  其他腳本沒有誤收(量測值、算出來的延遲都沒進表單)。**還沒做的**:把這些值寫進 ACQUA 後
  真的跑一次 BGN 測項(現場沒有 HAE 背景噪音設備)。
- 測試 472 → 485。

## 2026-12-23(傍晚)— 要人處理的視窗 = 這一筆有問題;按鈕要確認真的按到

### 行為
- **量測中 ACQUA 跳出要人處理的視窗(規則是 ask),這一筆就標成有問題**(結果的 `window_warn`、
  CSV `window_warning` 欄、統計 `summary.window_warn`、跑完的摘要、序列完成摘要的 ▣)。
  判定照 ACQUA 的記,不管最後是網頁上回答、在 ACQUA 被關掉、還是自動收的 —— 欄位寫明是哪一種。
- **沒人回答就自動收掉,整批繼續**:等 `run.unanswered_window_sec`(預設 60 秒,`null` = 一直等人),
  記下內容,按「取消 > 關閉 > 確定」,都沒有就關窗。以前是等到 `item_timeout_sec`(900 秒)整批停下 ——
  過夜一個「Delay < 0, can't compensate delay.」就讓後面全部不送。

### 修正
- **`BM_CLICK` 送到不在前景的對話框會安靜地沒效果**,監看器卻記成「已按下」,那一筆卡到逾時(實機抓到)。
  `winwatch.click_button` 改成按完確認視窗真的消失;沒消失改送 `WM_COMMAND`(實機同一個框 0.5 秒關掉);
  還是在就回「沒按到」。量測前提示窗的 OK、網頁上選的按鈕都走這一支。
- 自動收不掉的視窗不會被當成「處理過」,下一圈重新問、再等一輪。
- 跑完的三種疑慮清單(擺位 / 硬體 / 視窗)收成 `backend_base._log_flagged` 一份。

### 實機(現場仍是通道 2 沒供電、沒接 USB 裝置;使用者說先假設硬體沒問題)
- 第二輪 `test_sop.py` **8 / 8**(含 Word 報告 22 MB / 406 秒);第三輪(標記版)**7 / 7**(不含報告),
  7.1.5 正確標成「跳出要人處理的視窗」(警告被人在 ACQUA 關掉)。
- 第四輪全程沒人碰:**7 / 7**,警告等滿 60 秒自動按「确定」、7.1.5 1 秒後出結果、整批跑完(113 秒)。
- 測試 454 → 472。

## 2026-12-23(下午)— 實機 SOP、覆蓋率補到 99%

### 實機
- 對 ACQUA 跑 `tools/test_sop.py`:5 / 8 通過。沒過的是現場條件(通道 2 沒供電、沒接 USB 音訊裝置
  → 延遲量成負的 → ACQUA 跳「Delay < 0」等人),流程照設計停下。細節見 TESTING.md §6。
  (之後改成「要人處理的視窗 = 這一筆有問題、沒人回答就收掉」,見上一段,重跑 8 / 8。)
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
