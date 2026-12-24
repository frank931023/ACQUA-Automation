# 架構

給要接手、修改這個專案的工程師。操作步驟見 [SOP.md](SOP.md),開發規範見
[DEVELOPMENT.md](DEVELOPMENT.md),測試見 [TESTING.md](TESTING.md)。
三個系統(本專案 / MCC / Pi)怎麼配合見 [SYSTEM_OVERVIEW.md](SYSTEM_OVERVIEW.md)。

## 1. 一張圖

```
瀏覽器(templates/*.html)
   │  HTTP / JSON(/acqua/api/*)、SSE + 輪詢(/acqua/api/events)
   ▼
app.py ─ Flask 路由:驗證輸入、組流程、回 JSON。**不碰 COM**
   │            │                     │
   │ submit()   │ 擺位鉤子              │ 讀寫本地檔(acqua/jsonfile.py)
   ▼            ▼                     ▼
acqua/worker.py        acqua/setupcoord.py ──► acqua/crane.py ──HTTP──► MCC
COM 工作執行緒(STA)    切換點 → 換擺位              HttpCrane / MockCrane
   │ 單一佇列
   ▼
acqua/backend_base.py  ← 共用流程(逐項執行的 SOP、硬體設定、警告)
   ├─ backend_com.py   ACQUA COM(Acqua3)+ sqlcat(SQL Server)+ winwatch(Win32)+ labcore
   └─ backend_mock.py  模擬(不需要 ACQUA;自動測試與 UI 開發用)

acqua/state.py ─ SharedState:工作執行緒寫、Flask 執行緒讀的唯一交會點(含日誌事件)
```

## 2. 分層與責任

| 層 | 模組 | 做什麼 | 不做什麼 |
|---|---|---|---|
| UI | `templates/` | 顯示、收集輸入、呼叫 API | 不決定業務規則(規則在後端,畫面只是先擋一次) |
| Web | `app.py` | 路由、輸入驗證、開跑前的閘門、錯誤轉 HTTP | 不碰 COM / Win32 物件(一律 `worker.submit()`) |
| 流程 | `backend_base.py`、`setupcoord.py`、`hwplan.py`、`condeval.py`、`wizard.py` | 逐項執行、擺位、硬體設定、條件式、精靈答案 | 不知道是真機還是模擬 |
| 轉接 | `backend_com.py`、`sqlcat.py`、`winwatch.py`、`labcore.py`、`crane.py` | 跟 ACQUA / SQL / 視窗 / labCORE / MCC 講話 | 不含業務決策 |
| 資料 | `testplans.py`、`prefs.py`、`mccsettings.py`、`runlog.py`、`mccreport.py`、`jsonfile.py` | 本地檔案 | 不做 HTTP |
| 共用 | `state.py`、`errors.py`、`env.py`、`context.py`、`constants.py` | 狀態、錯誤分類、設定、上下文 key、列舉 | — |

依賴方向只往下:`app.py → acqua.*`;`acqua/` 不 import `app`。沒有循環 import。

## 3. 執行緒

| 執行緒 | 誰 | 做什麼 |
|---|---|---|
| Flask 請求執行緒(多條) | werkzeug | 處理 HTTP;讀 `state`;下命令給 worker |
| `acqua-com-worker`(一條) | `worker.AcquaWorker` | **唯一**碰 COM 的執行緒(STA);閒置時打訊息幫浦、更新麥克風供電快取 |
| `winwatch` | 量測期間 | 監看 ACQUA 跳出來的視窗,照規則按掉或回報「在等人」;只有一顆按鈕的標準對話框馬上按(看圖示分通知 / 出事);等 `unanswered_window_sec` 沒人回答就收掉並回報給後端(後端把那一筆標 `window_warn`) |
| `crane-mock` | 模擬機構 | 假裝換擺位(每個作業一條,短命) |
| `idle-watchdog` | `--idle-exit` | 沒人用且沒在跑就收工 |

**為什麼 COM 只在一條執行緒**:ACQUA 的事件要 STA;跨執行緒碰 COM 物件會靜默壞掉。
**量測中也要能回應的 API**(中止、暫停、回答對話框、殘留視窗、麥克風供電)不走佇列 ——
佇列被 `run_smds` 塞住時排進去等於永遠不會被處理。它們只碰旗標、Win32 或快取。

## 4. 一批量測的流程(SOP)

全部在 `backend_base.AcquaBackend.run_smds`,兩個後端共用同一份。後端只實作三個鉤子:

```
/api/run(app.py)
  ① 只讀檢查 —— 任何一項不過就 4xx,什麼都還沒動:
       ctx 一致?有專案 / DUT?row_id 屬於這個專案?ACQUA 沒有殘留視窗?
       切換點的擺位名稱在 ⚙ 清單裡?硬體設定名稱 ACQUA 裡有?
  ② 寫 DUT 屬性(精靈的答案)→ 讀回比對,不一致就 409
  ③ 照 ACQUA 現在的變數算條件:會被擋的不送;切換點往下移到下一筆真的會送的
  ④ worker.submit("run_smds", row_ids, comment, hardware)

backend_base.run_smds
  _begin_batch()          後端:驗證、開批次資源(COM:視窗監看器)   ← 失敗丟例外,什麼都沒動
  running=True、執行紀錄 start
  每一筆:
    _may_continue()       中止 → 停;暫停 → 在兩筆之間等
    _item_started()       後端:重設這一筆的狀態
    run_before_item()     擺位(setupcoord 鉤子;失敗 → 暫停等 Retry / Skip / Stop)
    apply_hardware()      硬體設定(以 MMD 為單位;切不到 → 照跑但每筆標記)
    _measure_one()        後端:量這一筆、記結果;回 True = 後面不能再送(ACQUA 卡死)
  finally(一定執行):
    running=False、_end_batch()、硬體設定切回、執行紀錄 finish、
    擺位未套用 / 硬體條件不對的清單再印一次
```

狀態轉換只有這幾條:`idle → running`(run_smds 開始)、`running ⇄ paused`(兩筆之間)、
`running → idle`(finally,不論正常、中止、例外)。`cancel_requested` 由 `/api/cancel` 設、
下一批開始時清掉。

## 5. 資料

| 資料 | 位置 | 誰寫 | 備註 |
|---|---|---|---|
| 計畫 | `plans/<id>.json` | `testplans.TestPlans` | 進版控;跨庫靠 (路徑, 名稱) 對應,不靠 row_id |
| 每個資料庫上次用什麼 | `prefs.json` | `prefs.Prefs` | 機器專屬 |
| MCC 位址、token、擺位名稱 | `mcc_settings.json` | `mccsettings.MccSettings` | 機器專屬、含 token,不進版控 |
| 執行紀錄(中斷可續跑) | `runs/current.json` | `runlog.RunLog` | 每完成一筆寫一次 |
| MCC 回報 | `logs/mcc_reports.md` | `mccreport.MccReports` | 目前只記錄 |
| 報告暫存 | `reports/` | ACQUA | 另存後搬走 |

所有 JSON 都經 `acqua/jsonfile.py`:唯一暫存檔名 + 原子 replace(OneDrive 鎖檔時有限次重試)、
壞檔記 warning 而不是安靜當成沒有。讀-改-寫的地方有鎖(計畫、prefs、執行紀錄)。

`ACQUA_DATA_DIR` 可以把上表全部搬到別的資料夾(自動測試用暫存資料夾,才不會碰到正式資料)。

## 6. 錯誤與日誌

- **例外階層**(`acqua/errors.py`):`InvalidInput`(400)、`NotFound`(404)、`Conflict`(409)、
  `ExternalError`(502),都繼承自 `AcquaError`,而且同時是內建的 `ValueError` / `KeyError` /
  `RuntimeError` —— 舊的 `except ValueError` 照樣抓得到。
- **web 層統一處理**:`AcquaError` → `{ok: false, error}` + 它的狀態碼;沒預期的例外 →
  JSON 500 + 錯誤編號,編號與 traceback 記進日誌。
- **盡力而為**:失敗不該擋流程的地方一律 `with best_effort("做什麼"):`,失敗一定留紀錄。
  不准 `except: pass`。
- **日誌只有一條路**:給人看的訊息走 `state.log(text, level)`(網頁日誌、SSE)。不拿 state 的模組用
  `logging.getLogger(__name__)`,`state.attach_logging` 把 `acqua.*` 的 WARNING 以上轉進 `state.log`。

## 7. 擴充點

| 要加的東西 | 從哪裡接 | 不要動 |
|---|---|---|
| 新的量測後端(另一版 ACQUA、別的量測軟體) | 繼承 `AcquaBackend`,實作 `_begin_batch` / `_measure_one`(+ 選用 `_item_started` / `_end_batch` / `_drop_context_objects`)與其他抽象方法(變數、硬體設定、供電、精靈表單 —— 沒有預設實作,忘了寫會在建立時就報錯);`worker.make_worker` 加一個 `backend` 值 | `run_smds` 流程 |
| 新的機構控制器 | 繼承 `crane.CraneBridge`,實作 `_start` / `_refresh` / `check` / `ping`;`make_crane` 決定用哪個 | `setupcoord` |
| ACQUA 新的對話框 | `config.json` 的 `blocking_windows` 加規則(格式見 `winwatch.py`) | 程式碼 |
| 新的「需要人工」測項 | 先看 `scriptwiz` 讀不讀得到原始碼;讀不到才加 `manual_items` | 寫死標題 |
| 新的設定值 | `config.example.json`(行為)或 `.env` + `env.MAPPING`(機器專屬) | 程式裡寫死 |
| 新的本地資料檔 | `jsonfile.read` / `write_atomic` | 自己寫 open / json.dump |

## 8. 重要的設計決定

- **逐項送(StartSingleMeasurement),不用 StartMeasurements 整批交給 ACQUA**:整批沒辦法排除任何
  項目,互動精靈一定跳出來等人;逐項才能「按下開始就走人」,中止也才是真的中止。
- **上下文 key(server | database | idProject)貫穿全域**:跨資料庫的 row_id 必然重疊、指到別的
  東西。所有繫在 row_id 上的東西都帶著 ctx,不一致就拒絕(`acqua/context.py`)。
  換資料庫 / 換專案時的作廢只有一份:`backend_base._reset_context` 照 `context.py` 的名單清,
  後端只在 `_drop_context_objects` 丟掉自己拿著的物件(COM 的專案 / MO、SQL 目錄)。
- **讀數值走 SQL,不走 COM**:Acqua3 介面讀不到數值。
- **擺位只送名稱給 MCC**:這邊沒有任何位置資料;會不會撞、先動哪根由 MCC 決定。
- **「沒有結果」不算通過**:ACQUA 沒回結果、資料庫也沒有新的一筆 → `NO_RESULT`,不是 PASS。
- **mock 與真機共用流程**:流程只寫一份(`backend_base`),mock 只換掉「一筆怎麼量」——
  自動測試測到的就是真機會跑的那份流程。
