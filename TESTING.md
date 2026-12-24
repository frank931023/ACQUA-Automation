# 測試

> 每個功能在 ACQUA 內部碰到什麼、自動測試與實機各驗了什麼:見 [FEATURE_TESTS.md](FEATURE_TESTS.md)。

## 1. 一個指令

```powershell
.venv\Scripts\python.exe tools\quality.py          # 全部品質檢查(約 2.5 分鐘)
.venv\Scripts\python.exe tools\quality.py --fast   # 跳過覆蓋率
.venv\Scripts\python.exe -m pytest                 # 只跑測試
.venv\Scripts\python.exe -m pytest tests\test_api.py -k cancel   # 只跑某幾個
```

`quality.py` 的步驟:build(編譯、模板、JS 語法)→ deps → lint → types → invariants
(`check_ui` / `check_context`)→ tests → coverage(下限見 `tools/quality.py` 的 `COVERAGE_FLOOR`)。
覆蓋率明細:`reports\coverage\index.html`。

**自動測試不碰任何實體設備,也不碰專案資料夾裡真的資料**:`tests/conftest.py` 把
`ACQUA_DATA_DIR` 設成暫存資料夾才 import `app`,而且會檢查;設錯整個測試直接停下來。

## 2. 測試的分層

| 層 | 檔案 | 驗什麼 | 相依 |
|---|---|---|---|
| 單元 | `test_condeval`、`test_hwplan`、`test_mccsettings`、`test_scriptwiz*`、`test_stored_vars`、`test_dutprops`、`test_classify`、`test_winwatch`(規則)、`test_infra`、`test_edges` | 規則本身:條件式、命名規則、硬體設定繼承、腳本會不會開視窗、JSON 檔、錯誤分類、設定載入 | 無 |
| 失敗路徑 | `test_failure_paths` | 每一條「出錯時怎麼辦」:上下文作廢、DUT 屬性讀回對不上、硬體設定切不回、擺位鉤子炸掉、幫浦 / 供電快取出錯、MCC 逾時 / 斷線 / 錯誤 body、鎖檔、壞檔 | 無 |
| 流程(COM 換假物件) | `test_com_loop` | ComBackend 的逐項執行:busy 重送、沒事件就問資料庫、卡住就停、單筆出錯不拖垮整批、收尾一定執行 | 無(**不代表 ACQUA 會照這樣回應**) |
| 整合(真的 HTTP) | `test_crane` | HttpCrane ⇄ 假 MCC(`tools/fake_mcc.py`):送出、輪詢、拒絕、逾時、token、回報 | 本機 port |
| API / 端到端 | `test_api`、`test_api_sequence`、`test_api_branches` | 整套服務(路由 → 工作執行緒 → 模擬後端):存計畫、序列每一步、開跑前的拒絕、中止 / 暫停 / 復原、報告另存、⚙ 設定、MCC 回報、開跑前的條件排除與切換點搬移、SQL 路由(假 `SqlCatalog`)、健康檢查、SSE、`main()`、**真的起一個服務行程再關掉** | 模擬後端 |
| 可靠度 | `test_reliability` | 連續很多批:執行緒、事件、記憶體不成長;兩條執行緒同時改同一個計畫 | 模擬後端 |
| 回歸 | 散在各檔,名稱或 docstring 寫「回歸」 | 每個修過的 bug 一個測試(見 §5) | — |
| 實機 | `tools/test_sop.py`、`tools/test_nonblocking.py`、`tools/test_resolve.py`、`tools/test_selfheal.py` | ACQUA 真的照我們以為的方式動 | **真的 ACQUA,會真的量測** |

長時間版(soak):`set ACQUA_SOAK=200` 再跑 `tests/test_reliability.py`(200 批 × 5 筆,約 35 秒)。

性質測試沒有用 hypothesis(不多釘一個套件):`test_edges.py` 用固定亂數種子產生大量輸入,
驗「對任何輸入都成立」的規則(擺位命名規則、硬體設定切換點、JSON 來回)。種子固定 → 可重現。

## 3. 寫測試的規矩

- AAA(Arrange / Act / Assert),一個測試驗一件事;名稱寫成一句話講行為。
- 驗**結果**(回應、檔案內容、狀態),不驗內部呼叫順序。
- 會等的東西不用 `sleep` 猜時間:等到條件成立(`conftest.wait_idle`),或把模擬的時間設成 0
  (`config["mock"]["seconds_per_smd"]`)。需要「還在跑」的測試把每筆設成 1 秒 —— `/api/run` 自己會等 1.5 秒。
- 外部相依用假的:模擬後端、假 MCC、假 COM 物件。**假的通過 ≠ 實機通過**,報告裡要分開講。
- 不准:刪測試讓它通過、把 assert 放寬、`pytest.skip` 掉失敗的、為了覆蓋率寫沒有驗證的測試。

## 4. 覆蓋率怎麼看

`quality.py` 印兩個數字:

| 數字 | 範圍 | 意思 |
|---|---|---|
| 不含硬體轉接層 | `acqua/*` + `app.py`,扣掉 `backend_com` / `sqlcat` / `labcore` / `winwatch` | **閘門用這個**。業務邏輯與服務本身 |
| 含全部 | 全部 | 參考。轉接層大部分只能對真機跑 |

轉接層裡能不接硬體測的部分仍然有測(`test_com_loop` 測 ComBackend 的流程、`test_winwatch` 測視窗規則、
`labcore.mismatch` 的判斷),只是不計入閘門 —— 那些檔案大部分是 COM / Win32 / SQL 呼叫本身。

### 為什麼不是 100%(2026-12-23 實測:不含硬體轉接層 99%)

剩下沒跑到的每一行都查過原因,**沒有用 `pragma: no cover` 蓋掉任何會執行的程式**:

| 位置 | 原因 |
|---|---|
| `wizard.py` 的 `if …: continue`、`app.py` 的兩處 `continue`、`hwplan.py` 87→90 | **Python 3.9 的限制**:編譯器把 `if 條件: continue` 直接編成跳回迴圈開頭,`continue` 那一行不產生執行事件 —— 測試確實走過(`sys.settrace` 實測),覆蓋率工具看不到。專案必須用 32-bit 3.9(ACQUA 的需求),不能換版本 |
| `scriptwiz.py` 682 的生成式 | `next(o for o in … if o["var"] == key)` 一定找得到(key 本身就取自這些選項);「找不到」那條分支在資料上不可能發生 |
| `app.py` 48–49 | import 時 `sys.stdout.reconfigure` 失敗的退路(主控台被導向成不是文字串流)—— 跟執行環境有關,測試行程裡重現不了 |
| `app.py` 的 `if DATA_DIR != BASE_DIR` 的 False 分支 | 測試**刻意**一定用暫存資料夾(`conftest.py` 會擋),所以「資料在專案資料夾」這條在測試裡不會發生 |

`pyproject.toml` 排除的只有抽象方法的宣告本體(`...`、`raise NotImplementedError`)—— 子類一定會覆寫,執行到就是 bug。

行程層級的東西(`main()`、閒置自動結束、開瀏覽器、`/api/shutdown`)在測試行程裡直接呼叫,
把 `app.run` / `os._exit` / `webbrowser.open` 換成假的;另外 `test_service_process_starts_serves_and_shuts_down`
真的起一個子行程再關掉(子行程的覆蓋率不計入)。

## 5. 回歸測試對照(這一輪修的)

| Bug | 測試 |
|---|---|
| 模擬後端的迴圈沒有 `finally`,中途出例外 `running` 卡在 True | `test_api.py::test_a_crash_inside_a_measurement_does_not_leave_running_stuck`、`test_com_loop.py::test_a_bug_in_the_loop_still_cleans_up` |
| 硬體設定名稱錯時,已經先把 DUT 屬性寫進 ACQUA 才回 409 | `test_api.py::test_refused_run_does_not_write_dut_properties_first` |
| 切換點 `index` 是 null 時回 500(TypeError) | `test_api.py::test_switch_validation_is_a_400_with_a_reason` |
| 模擬模式沒有 ctx,跨上下文防線測不到 | `test_api.py::test_run_refusals`(`ctx="other|db|1"` → 409) |
| 路由出例外回 HTML 500,前端只看到「not valid JSON」 | `test_api.py::test_unexpected_error_returns_json_with_a_reference_in_the_log` |
| JSON 檔固定暫存檔名,同時寫會互踩;壞檔安靜當成沒有 | `test_infra.py::test_concurrent_writers_never_corrupt_the_file`、`test_missing_file_is_quiet_corrupt_file_warns` |
| OneDrive 鎖檔時 `os.replace` 直接失敗 | `test_infra.py::test_replace_retries_a_transient_lock_then_gives_up` |
| 計畫的讀-改-寫沒有鎖,同時改切換點與硬體設定會互相蓋掉 | `test_reliability.py::test_repeated_plan_saves_from_two_threads_keep_the_file_valid` |
| 殘留視窗檢查失敗時安靜回「沒有」,閘門等於沒有 | `test_edges.py::test_leftover_window_check_failure_is_not_silent` |
| 模擬的 `create_report` 不產生檔案、不回路徑(跟真機不一樣) | `test_api_sequence.py::test_report_generate_and_save_as` |
| 擺位鉤子在 ready 之後才由另一條執行緒掛上(有空窗) | `test_infra.py::test_worker_lifecycle_and_unknown_command` |
| 模擬後端換專案時只清 MO 與測項,舊專案的結果 / 變數 / 預測留著(真機會全部作廢) | `test_failure_paths.py::test_switching_project_clears_everything_tied_to_the_old_one` |
| 服務還在啟動(工作執行緒還沒好)時按 Stop,`/api/cancel` 回 500 | `test_api_branches.py::test_commands_explain_a_missing_or_broken_worker` |
| `/api/run`、`/api/restore`、`/api/plans/<id>/prepare` 在工作執行緒不在時回 500 | 同上 |
| 量測中跳出要人處理的視窗沒人回答 → 等到 900 秒逾時、整批停下(實機) | `test_winwatch.py::test_unanswered_window_is_dismissed_with_the_least_committal_button` 等 |
| `BM_CLICK` 對不在前景的對話框沒效果,卻記成「已按下」(實機) | `test_winwatch.py::test_click_that_does_nothing_falls_back_to_wm_command`、`::test_click_is_only_reported_when_the_dialog_really_went_away` |
| 收不掉的視窗被當成「處理過」,不再問 | `test_winwatch.py::test_window_that_stays_open_after_being_dismissed_is_asked_again` |
| 跳出要人處理的視窗、但被人在 ACQUA 關掉的那一筆沒有標記(實機) | `test_com_loop.py::test_a_window_that_asks_flags_the_item_even_if_someone_closes_it` |

## 6. 實機驗證(會真的量測)

服務用 `--backend com` 起來、ACQUA 開好專案與 DUT 之後:

```powershell
.venv\Scripts\python.exe tools\test_sop.py          # 真的跑 3 筆,驗 SOP 的不變條件
.venv\Scripts\python.exe tools\test_nonblocking.py  # 量測中 UI 還能不能用
```

**動到逐項執行、視窗規則、結果紀錄、硬體設定時一定要跑**(單元測試抓不到「ACQUA 沒照我們以為的動」)。

### 2026-12-23 實機結果(ZoomRooms_v2020Oct_v1 / Front_of_Room,迴圈搬到 `backend_base` 之後)

`test_sop.py`:**5 / 8 通過**。

| 檢查 | 結果 |
|---|---|
| ① 開跑前 ACQUA 乾淨、送得出去 | 通過 |
| ③ 沒有自己把量測取消掉 | 通過 |
| ④ 我們記的判定 = ACQUA 資料庫的判定 | 通過 |
| ⑦ 產得出 Word 報告 | 通過(22 MB,304 秒) |
| ② 每一筆恰好一筆結果、沒有逾時 | **沒過**:第 2 筆(7.1.5)卡 900 秒逾時,第 3 筆照規則不送 |
| ⑤ 跑完 ACQUA 沒有留下視窗 | **沒過**:`警告` 「Delay < 0, can't compensate delay.」+ `Diagram` |

原因是**現場條件**,不是流程:麥克風通道 2 沒有極化電壓、接線用到 USB Audio Host 但沒接 USB 音訊裝置
(系統當下就標了「硬體條件不對」)→ 第 1 筆 7.1.1 量到的延遲是 −1228.8 ms / 相關 0 % → 第 2 筆用它補償,
ACQUA 跳警告等人。流程照設計:不認得的視窗不亂按 → 等到逾時 → 後面不送 → 摘要列出。

### 2026-12-23 傍晚:改成「要人處理的視窗 = 這一筆有問題」之後

現場條件沒變(使用者說沒有 USB 裝置,先假設硬體沒問題),測項同上三筆。

| 輪 | 程式 | 結果 | 備註 |
|---|---|---|---|
| 1 | 只有「60 秒自動收」 | 8 / 8,**但不算數** | 60 秒到了監看器說「已按下 确定」,視窗卻還在 —— **`BM_CLICK` 對不在前景的對話框沒效果**。我手動用 `WM_COMMAND` 收掉(0.5 秒就關)才跑完。抓到 bug,修了 `click_button` |
| 2 | + 按完確認消失、改送 `WM_COMMAND` | **8 / 8**(Word 22 MB / 406 秒) | 警告 23 秒就被人在 ACQUA 關掉 → 發現「只有自動收的才標記」會漏標 |
| 3 | + 一跳出來就標記 | **7 / 7**(`--no-report`) | 7.1.5 標成「[警告] Delay < 0, can't compensate delay.(在 ACQUA 被關掉)」,摘要列出;警告 45 秒內被人關掉 |
| 4 | 同 3,全程沒人碰 ACQUA | **7 / 7**(`--no-report`,113 秒) | 17:30:48 警告出現 → 17:31:49 等滿 60 秒自動按「确定」→ 1 秒後 7.1.5 出結果 → 第 3 筆照常量。7.1.5 標「(沒人回答,已自動按「确定」)」 |

「要人處理的視窗」整條策略(標記 → 60 秒沒人回答自動收 → 整批繼續)在實機上都走過了。

### 2026-12-24:一顆按鈕馬上按、15 秒、全英文

起因:使用者跑 484 筆(MS Teams SP2,沒接 USB 裝置),「Delay < 0」跳二十幾次,每次等 60 秒;
「Saved Delays」(腳本的通知)、「No valid license to calculate POLQA!」、「编辑校正变量」也都在等。

| 驗什麼 | 怎麼驗 | 結果 |
|---|---|---|
| 一顆按鈕馬上按、圖示分通知 / 出事 | 自己開 4 個真的 `MessageBoxW`(ⓘ「Saved Delays」、⚠「警告」、✖「错误」、是/否/取消「Missing Associations」),真的 `WindowWatcher` 只看那個測試行程 | 前三個馬上按掉,圖示 info / warning / error 都認對;第四個等 3 秒按「取消」;沒有留下視窗;log 全英文 |
| 圖示辨識的根據 | 同上,四種圖示逐像素比對 | 只有 `imageres.dll` #81 / #84 / #98 / #99 各自對上一種;`LoadIcon(IDI_*)` 一個都對不上 |
| 服務重開後的網頁 | — | **沒驗**:使用者的服務在他自己的終端機跑舊程式,要他重開 |
| ACQUA 自己的視窗 | — | **沒驗**:沒有在 ACQUA 的「Delay < 0」(TaskDialog)上看到新行為。它的圖示讀不到 → 當成有問題(要的結果) |

同一天另外對真機打過(唯讀):`/api/mos`、`/api/plans/<id>/mos`、`/api/plans/<id>/dut`(SQL)、
`/api/health`、`/api/stream`(SSE)—— 都正常。換成新程式重開服務後,連線 / 換專案的上下文作廢
(搬到 `backend_base._reset_context`)在 COM 上正常;開專案因為 ACQUA 還卡在上一筆量測而逾時
(ACQUA 跳「Cannot initialize python modules while measuring or playback」)。

## 7. 沒有自動測試的(Unverified)

| 項目 | 原因 | 怎麼驗 |
|---|---|---|
| 逐項執行在**正常現場條件**下跑完整批 | 12-23 現場沒接 USB 裝置、供電不對;流程 8 / 8 跑完,但數據是空訊號(§6) | 現場接好後 `tools/test_sop.py` |
| SQL 讀取(`sqlcat` 本身) | 要 SQL Server。路由的分支用假 `SqlCatalog` 測;12-23 對真機唯讀打過 | 實機:序列頁選 DUT、計畫編輯器 |
| 視窗監看器真的去按 ACQUA 的視窗(`winwatch` 的 Win32 部分) | 要 ACQUA 的視窗。12-23 實機有按到 TfrmDocViewer / TfrmResultView;`WM_COMMAND` 按法對 #32770 警告有效 | `tools/test_sop.py` |
| labCORE 讀寫(`labcore` 的 COM 部分) | 要 labCORE。12-23 實機有讀到供電狀態(標出通道 2 沒電) | `tools/labcore.py` |
| 真的 MCC | MCC 還沒實作新約定 | `tools/fake_mcc.py` 已驗 HTTP 流程 |
| 權限不足(資料夾沒寫入權)| 需要另一個 Windows 帳號 | 寫入失敗會丟 OSError → JSON 500 帶編號(errorhandler 有測) |
| CI(`.github/workflows/quality.yml`) | 專案目前不是 git repo | 放上 GitHub 後第一次 push |
