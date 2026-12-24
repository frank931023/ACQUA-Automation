# 排錯

先看網頁的日誌(序列頁執行視窗、測試執行頁右下角的提示)與 `run` 的主控台。
網頁顯示 `Internal error [xxxxxxxx]` 時,日誌裡搜那個編號就是 traceback。

## 啟動

| 現象 | 原因 | 處理 |
|---|---|---|
| `Dispatch()` 找不到類別 | ACQUA 沒開,或授權 / dongle 沒插 | 開 ACQUA、插 dongle |
| 位元數印出 64 | 用錯 Python | 用 32-bit 的 `.venv`(SETUP.md §2) |
| 服務起不來、沒錯誤訊息 | port 5000 被上一個行程佔著(它會拒絕啟動並說明) | `run stop`,或照訊息找出 PID |
| ACQUA 卡在啟動畫面(AppLoadFinished 一直 False) | ACQUA 啟動沒完成(最小化、閒置) | 把 ACQUA 視窗叫出來,或重開 ACQUA |
| 所有 COM 呼叫都失敗(`系統呼叫失敗` / `RPC 伺服器無法使用`) | 開了兩個 `Acqua6.exe`,或 ACQUA 重開過而服務還拿著舊連線 | 關掉所有 ACQUA 相關行程(含 Acqualyzer、MfeControl)只開一個;重開服務 |
| 改了網頁沒變 | Jinja 模板有快取 | 重開服務,瀏覽器 Ctrl+F5 |

## 執行

| 現象 | 原因 | 處理 |
|---|---|---|
| 卡在「準備中」 | ACQUA 開了對話框在等人 | 看網頁的「擋路視窗」面板,或到 ACQUA 視窗 |
| 「A run is already in progress」但其實沒在跑 | 上一輪沒收乾淨 | 側欄選單 → Clear stale run state |
| 「Setup(s) not in the ⚙ Settings list」 | 計畫用的擺位名稱不在清單(舊計畫的 `mock-A`、被刪掉的) | ⚙ Settings 會列出「計畫在用、清單沒有」的,按 Add |
| 「hardware setting(s) ACQUA does not have」 | 計畫指定的硬體設定名稱在 ACQUA 裡被改名 / 刪掉 | 計畫編輯器的 🔌 重新選 |
| 「DUT properties did not stick in ACQUA」 | 寫進去讀回來不一樣 | 看日誌是哪個變數;ACQUA 裡那個變數可能是量測產生的 |
| 「ACQUA has a window open」 | 開跑前發現 ACQUA 有殘留視窗 | 到 ACQUA 關掉再按 Run |
| 日誌出現「檢查 ACQUA 殘留視窗失敗」 | 視窗列舉本身出錯,這一批沒經過那道檢查 | 跑完確認結果;反覆出現就重開服務 |
| 結果 PASS 但數據明顯不對 | 麥克風供電跟接線對不上(ACQUA 照樣判 PASS) | 看結果的 hardware_warning;`tools\labcore.py` 查現況 |
| 日誌出現「labCORE 連不上」 | 這段期間沒檢查供電 / USB | 確認 labCORE 連線;那段的結果沒經過硬體條件檢查 |
| 結果全是 `Busy` | ACQUA 卡在前一筆 | 系統逾時後會自己停;到 ACQUA 處理後接續跑 |
| 結果標「量測中 ACQUA 跳出要人處理的視窗」(CSV `window_warning`) | ACQUA 量到一半跳出要人決定的視窗(那一欄寫內容與最後怎麼收的;只有一顆按鈕的馬上按,其他 15 秒沒人回答自動收) | 看那一欄;這筆不可信,修好原因重跑 |
| `window_warning` 是「No valid license to calculate POLQA!」,接著跳「Edit calibration variables / Enter measured values」 | 這台的授權沒有 POLQA(P.863)。算不出 MOS,後面用 MOS 的計算項就開視窗要人手動填值 | 不是接線問題。要嘛換有 POLQA 授權的 dongle,要嘛計畫裡不要勾 POLQA / MOS 的測項 |
| 監看器說「已按下」但視窗還在 | 不會再發生:按完會確認視窗消失,沒消失改送 WM_COMMAND,再不行就當作沒按到、重新問 | 日誌出現「按不到」就到 ACQUA 手動處理 |
| `window_warning` 是「Delay < 0, can't compensate delay.」(一批跳很多次) | 量到的延遲比設備延遲(「Saved Delays」裡的 `D_SND_USB = 40 ms` 這類)還小,扣掉就變負的。最常見:**沒接 USB 音訊裝置(DUT)**,錄到的是靜音,延遲是垃圾值;麥克風通道沒供電也會。每一筆要補償延遲的 send 測項都會跳一次(會標「硬體條件不對」) | 先修現場(接 USB 裝置、供電),重跑延遲那筆再重跑這筆 |
| ACQUA 跳「Cannot initialize python modules while measuring or playback」 | ACQUA 還卡在上一筆量測(通常有別的對話框在等人),這時要它開專案 / 跑腳本就會這樣 | 到 ACQUA 先處理在等的對話框,等量測結束再操作 |
| 結果是 `NoResult` | ACQUA 沒回結果、資料庫也沒有新的一筆(Info 說明文件常這樣) | Info 是正常的;量測測項就是沒量到 |

## 擺位 / MCC

| 現象 | 原因 | 處理 |
|---|---|---|
| 一直顯示「No MCC address — simulated」 | ⚙ Settings 沒填 IP;或 12-24 前的版本:打完 IP 點別處,5 秒後欄位被重讀清空,Save 存了空的 | 填 IP、Save,上面的標籤變「Connected mode」才算存進去;Test connection 測的是欄位裡打的位址 |
| Test connection「Cannot reach」 | IP / port 錯、MCC 沒開、防火牆 | 在 ACQUA 那台 `curl http://<IP>:<port>/api/health` |
| 「has no /api/health」 | 那個位址有東西在回,但不是 MCC | 檢查 port |
| `logs/mcc_reports.md` 一直沒有東西 | 服務只聽 127.0.0.1,MCC 打不到 | `.env` 設 `ACQUA_WEB_HOST=0.0.0.0` 並重開;⚙ 頁會提醒 |
| MCC 回報 401 | ⚙ 設了 token,MCC 回報時沒帶 | MCC 帶 `Authorization: Bearer <同一個 token>` |

## 資料檔

| 現象 | 原因 | 處理 |
|---|---|---|
| 計畫顯示「Plan not found」、日誌有「讀不了 plans\...json」 | 計畫檔壞了(手改、同步衝突) | 從版控或 OneDrive 版本記錄還原那個檔 |
| 存檔偶爾失敗 `PermissionError` | OneDrive / 防毒短暫鎖檔超過重試時間 | 再按一次;常發生就把專案移出 OneDrive 同步資料夾 |

## 開發

| 現象 | 原因 | 處理 |
|---|---|---|
| `tools\quality.py` 的 deps 失敗 | 裝的版本跟 requirements 不同 | `pip install -r requirements-dev.txt` |
| 測試卡住 | 模擬參數被某個測試改慢了沒還原 | `client` fixture 每個測試會重設;自己的測試不要直接改 `config` 以外的東西 |
| 想對真機驗證 | — | `tools\test_sop.py`(會真的量測,見 TESTING.md §6) |
