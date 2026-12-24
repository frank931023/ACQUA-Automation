# ACQUA 測試自動化

用 COM 驅動 HEAD acoustics ACQUA,把「挑測項 → 跑 → 出報告」變成網頁上的操作,
並且可以把多批測試接成一條序列連續跑。ACQUA 精靈要問的事(DUT 屬性)與機構擺位
都**事前**放進計畫裡,開跑後不用人 —— 目標是**過夜、無人值守**的批次。

適用任何 ACQUA 資料庫與專案:專案由 `ctx` 決定,擺位由名稱決定,
程式碼裡沒有綁定任何資料庫、專案或測項編號。

```
瀏覽器  ──HTTP──▶  Flask  ──佇列──▶  工作執行緒(STA)  ──COM──▶  ACQUA
                                          │
                                          └──ADO──▶  SQL Server(測項樹 / 結果 / 數值)
```

機構那一側(天車控制中心 MCC、各台 Pi、Arduino)怎麼跟本專案配合、還有哪些
問題沒解決,見 **[SYSTEM_OVERVIEW.md](SYSTEM_OVERVIEW.md)**。

| 文件 | 給誰 |
|---|---|
| [SOP.md](SOP.md) | 操作與維護:初始化、標準流程、關閉、異常復原、交接 |
| [SETUP.md](SETUP.md) | 新機器環境建置 |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 接手的工程師:分層、執行緒、一批量測的流程、資料、擴充點 |
| [DEVELOPMENT.md](DEVELOPMENT.md) | 改程式的規範:錯誤、日誌、驗證、設定、新增功能 / 設備的標準方式 |
| [TESTING.md](TESTING.md) | 測試分層、一個指令跑完的品質閘、覆蓋率怎麼看、實機驗證 |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | 現象 → 原因 → 處理 |
| [CHANGELOG.md](CHANGELOG.md) | 變更紀錄 |

---

## 快速開始

```bash
cd "ACQUA Automation"
.venv\Scripts\python.exe app.py --backend com     # 真的接 ACQUA
.venv\Scripts\python.exe app.py --backend mock    # 不接 ACQUA,純看流程
```

開 <http://127.0.0.1:5000/>。**ACQUA 要先自己開著**——程式是附掛上去,不會幫你啟動。

> 用 `.venv` 裡的 Python。HEAD 那份 `Python39` 沒有 flask。

三個頁面:

| 網址 | 做什麼 |
|---|---|
| `/` | 入口 |
| `/acqua/` | 連線、開專案、填 DUT 屬性、勾測項、放擺位切換點 → **存成計畫**(這一頁不執行) |
| `/acqua/plans` | 計畫:編輯切換點與硬體設定;把計畫接成序列 → **執行**、Word 報告、紀錄、CSV |
| `/acqua/settings` | ⚙ 設定(側欄的齒輪):MCC 的 IP / port / token、擺位名稱清單、MCC 回報 |

擺位(setup)實際怎麼走由 MCC 管;這裡只有**名稱**(⚙ 設定頁自己加),跑到切換點時把名稱送給 MCC。

測試執行頁只有兩欄(設定・測項),沒有日誌欄:這一頁自己的提示(存好了、勾了幾筆、出錯)
從右下角浮出、幾秒後自己消失;執行時的細節在序列頁的執行視窗裡看。

---

## 上手:三步驟

```
⓪ ⚙ 設定頁 /acqua/settings  填 MCC 的 IP(留空 = 模擬)→ 加擺位名稱(例:RR_2m3)——只要做一次
① 測試執行頁 /acqua/      連線 → 開專案 → 選 DUT → 載入測項
                          → 在標 wizard 的測項上按「…」填精靈的答案 → Apply(自動勾好這台受測物要跑的)
                          → Save as plan
                          (要換擺位的那一筆按「⇄」也可以在這裡放切換點)
② 序列頁 /acqua/plans     計畫的 Edit → 找到那一筆(輸入 SMD 編號或名稱),按「⇄ setup」
                                      → 資料夾標題的「🔌 hardware」選硬體設定(需要的話)
③ 序列頁                  Add 進序列 → 每一步選 DUT / 麥克風供電 / Word 報告 → ▶ Run
```

開跑之後不會跳任何精靈:答案已經在計畫裡,開跑前寫進 ACQUA;擺位到切換點自己換。
只跑一批也一樣:存成計畫、在序列頁加進去按 ▶ Run(序列只有一步)。

> 2026-12-22 起**執行只在序列頁**。測試執行頁拿掉了 Run / Pause / Stop / Word report / CSV
> 與統計數字 —— 兩個地方都能跑,等於兩套執行畫面、兩套出錯時的處理。紀錄明細(`_records.html`)
> 與通知(`_notify.html`)搬到序列頁;有序列在跑時,測試執行頁右下角會出現共用的進度小框。

測項清單最前面的數字是 **ACQUA 自己的 SMD 編號**(`SMDs.Number`,專案內 1…N、照樹的順序;
實測 1151/1151 跟樹的順序一致),後面的 `#3595` 是 row_id(送給 COM 用的)。

標籤(2026-12-21 起看**腳本原始碼**判斷,不再靠人維護的標題清單):

| 標籤 | 意思 | 自動勾選 |
|---|---|---|
| `wizard` | 一定會開問卷視窗;題目讀得到 → 在 DUT 屬性裡回答,「⋯」只顯示它的題目 | 不勾 |
| `opens a window` | 一定會開視窗等人(訊息框、選資料夾、輸入數值…),沒有題目可以事先回答 | 不勾 |
| `script` | 腳本測項,不會開視窗,或**只在特殊情況才問**(多台 labCORE 時問哪台、出錯時的訊息框、呼叫外部程式)→ 照常跑,真的跳出來時視窗監看器接手。滑鼠移上去看原因 | 照條件 |

「一定」怎麼判斷(`acqua/scriptwiz.py` 的 `gui_check`,不靠名單,換資料庫也成立):

- 讀的是**資料庫裡的原始碼**:`.aqs` 指名的 `.py` 附檔,或直接寫在 `.aqs` 裡的 `<Script>`
  (ZoomRooms 的 switch devices 是這種)
- 開視窗的東西:視窗套件(tkinter…)、HEAD 的輸入框(`NumberQuery` / `TextQuery` /
  `ChoiceQuery`、`MessageBox`,來源是 ACQUA 安裝目錄的 `ACQUALyzerScripting.tlb`)、
  Win32 `MessageBoxW`(經由變數呼叫也抓得到)、問卷
- **專案自己帶的 HSL**(`HSL_<版本>.zip`)也一起讀:找出 HSL 裡哪些函式會開視窗,
  沿著呼叫往外擴散 —— 腳本呼叫的 HSL 函式叫什麼名字都一樣抓得到
- 呼叫在 `if` / `while` / `except` 裡 = 只是「可能」;每一條**不是出錯中止**的分支都會呼叫 =「一定」

換資料庫之前先跑 **`python tools/audit_scripts.py`**(只連 SQL,不需要 ACQUA):對伺服器上每個
ACQUA 資料庫、每個專案跑同一套判斷,把讀不懂的地方列出來(讀不到原始碼、題目讀不出來、
沒附 HSL、條件式出現不認得的寫法…)。2026-12-22 對 5 個資料庫 15 個專案跑過:沒有 ✗;
ZoomRooms 與 Demo 庫沒附 HSL(⚠,只能看函式名稱判斷)。

### DUT 屬性 = 事前回答 ACQUA 的精靈

標 `wizard` 的測項(DUT & Measurement Wizard、Hardware options、BGN Wizard…)會開視窗等人。
它們做的事其實只有一件:**把答案存成 ACQUA 變數**,後面的測項再依這些變數決定跑不跑
(`ConditionalExecution`)。所以網頁上的「DUT properties」就是同一張表,答案存進計畫的
`variables`。

**表單從哪來 —— 讀精靈腳本本身,不是猜**(`acqua/scriptwiz.py`)

腳本測項的原始碼存在資料庫裡(`SMDs.rFileCollection → FileCollectionLists → Files → BinData`,
每個檔各包成一個 zip)。HEAD 的精靈多半是 `HSL.run_universal_questionnaire_gui(題目 dict…)`,
題目、選項標籤、說明、預設、灰掉規則都是字面值,照抄得到。按 OK 之後寫什麼也照抄
HSL(同樣在資料庫裡,`HSL_4.2.1.zip` 的 `UniversalQuestionnaire.py`):

| 情況 | ACQUA 的精靈 = 我們 |
|---|---|
| 單選題 | 一定有值;沒選過 = 預設那一格(通常第一格)。計畫沒選時編輯器會標「default」 |
| 勾選題 | 每一格都寫 True / False |
| 整題被灰掉(例:選 Personal → 收音 / 播放距離) | 那題的變數**刪掉** —— 就算勾了 3.5 m 也一樣 |
| 單一選項被灰掉(例:Shared → 「desk phone」) | 改回預設值 |
| 精靈固定會寫的值(例:`DUT_disable_warning_*`) | 照寫 |

MS Teams SP2/SP3 實測讀到 4 支:DUT & Measurement Wizard(7 題,`DUT_speakerphone_type` 有
**Both** —— 條件式裡從沒出現過,以前反推的表單選不到)、Hardware options、
Conference3 54 dB 播放方式、Ultrasound 音量模式。

**自己畫視窗的**(BGN Wizard 的 `run_bgn_wizard_gui`、wav 匯出的 `WavExportGUI`)讀不到題目,
但讀得到**按 OK 後寫哪些變數**(`scriptwiz.stored_variables`,連同它呼叫的 HSL):

| 怎麼看出來 | 例 |
|---|---|
| `save_var(NAME, …)`、`Variables.GetItemOrAdd(NAME)` 是寫入;`get_var_value` / `GetItem` / `Exists` 只拿來判斷型別 | wav 匯出的 3 個 |
| NAME 是字面、模組常數、`self.x = '…'`、`類別.X`;用迴圈變數存的(解不出來)拿那個類別的常數 | BGNSettings 的 6 個 |
| 型別:tkinter `BooleanVar` / `IntVar` 的 `.get()`、`True/False`、`var_type=bool` → 勾選 / 數字,其餘文字 | `WAV_export` 是勾選 |

只收「一定會開窗」的腳本(只有出錯才跳訊息的不算),只收它**寫入**的變數(讀的可能是量測值)。
選項讀不出來:條件式有提到的用條件式的(`BGNSoftware` = 3PASS / HAE),其餘是文字欄 ——
`BGNControl` 要填 `Manual` / `CmdFile` / `Automatic`,`BGNConnection` 要填 `USB` / `TCP`(HSL 的 BGNSettings 只收這些)。
MS Teams SP2 實測:BGN Wizard 6 欄、wav 匯出 3 欄、「Add volume setting」1 欄。
讀不到函式庫時退回條件式反推;`wizard_scopes` 是那時候的備援。

**開跑時**(單次執行與序列的每一步都一樣):

1. 答案照上表寫進 ACQUA、該刪的刪掉,**讀回來比對**,對不上就不跑
   - 反推的那一類:有填的照寫;沒勾的寫 False(不存在的話 ACQUA 會停下來問);沒選的沿用
     ACQUA 目前的值並在 log 講出來;量測過程產生的變數不碰
2. 照 ACQUA **現在**的變數檢查這一批(見下方 SOP「開跑前」)
3. 精靈測項本身不跑 —— 答案已經寫進去了

沒填 DUT 屬性的計畫(舊計畫都是)不動 ACQUA 的變數,卡片上會標
「DUT properties not set」。DUT 屬性在**存計畫時**決定(測試執行頁),計畫編輯器不再改它
(2026-12-23 拿掉);要換就在測試執行頁重填、重存計畫。

### 擺位切換點

**任何一筆**前面都可以放**擺位切換點**:「從這一筆開始用擺位 Y」。兩個地方能放:

- 計畫編輯器:輸入 SMD 編號或名稱找到那一筆,游標移上去按「⇄ setup」
- 測試執行頁:每一列的「⇄」,Save as plan 會一起存進計畫。
  掛在沒勾的那一筆上時,往下移到下一筆有勾的(標籤變黃色,滑鼠移上去會講)

下拉選單只列 **⚙ 設定頁的擺位名稱**;清單是空的時候會帶你去設定頁加。

放好之後標籤就**標在那一筆上**:「↓ 擺位名 ✕」,意思是這一筆和它下面的全部都用這個擺位,
直到下一個切換點;管到的範圍左邊有一條色帶。每一段依序輪流用綠 / 紫 / 藍
(`_ui.html` 的 `.sw0/1/2`),相鄰兩段一定不同色。名稱不在清單裡的標籤是紅色,那個計畫開跑前會被擋下。畫面上的編號一律是 ACQUA 的 SMD 編號
(跟 ACQUA 的「SMD編號」欄相同),不顯示資料庫內部 id。

> 以前只能放在資料夾交界(怕拆開「錄音 → 分析」)。2026-12-21 依使用者要求拿掉 ——
> 要不要拆開由放的人決定。

序列的說明行會列出每一步的切換點:

```
① 專案 A / 某資料夾 ・ 226 項
   setup: stays where the rig is, then RR 2.3m → RR 3.5m
② 專案 B / DUT_A ・ 40 項
   setup: stays at RR 3.5m (from the previous plan)
```

每一步可以各自指定 run 名稱、DUT、Word 檔名與位置。

> 舊版的「ACQUA 裡的 `Setup` 標籤」與 ACQUA 掛鉤(`HOOK_setup_bridge.py`)已拿掉,
> 擺位只看計畫上的切換點。

---

## 設計上的幾個關鍵決定

### 逐項送,而不是整批交給 ACQUA

`StartMeasurements` 會讓 ACQUA 自己決定跑哪些,互動精靈一定會跳出來等人,
中間也插不進擺位切換。改成用 `StartSingleMeasurement` 一筆一筆送:

- 勾幾項就跑幾項,順序照計畫
- **中止是真的能停**——排隊的是 Python 的 for 迴圈,不送下一筆就結束了
- 精靈事前回答(DUT 屬性),精靈測項本身排除
- 每一筆之前可以換擺位、檢查硬體

> ⚠️ **逐項送 ACQUA 一樣會評估條件**(2026-12-20 實測,MS Teams SP3)。連同上層
> 資料夾的條件,兩種情況會開對話框停住:
>
> | 情況 | ACQUA 的對話框 |
> |---|---|
> | 條件要用的變數不存在 | 「执行条件 —— Variable "HRT_available" does not exist」(忽略并继续 / 跳过该测试 / 取消所有) |
> | 條件說這一筆不跑 | 「No measurements started because no relevant condition evaluated True.」(确定) |
>
> 所以「事前寫好變數」不是可有可無:沒寫的話,過夜跑到第一筆有條件的測項就卡住。
> 開跑前的檢查(`condeval.run_check`)就是為了在送出前把這兩種擋掉。

### 上下文(context)貫穿全域

`ctx = server | database | idProject`。所有繫在 `row_id` 上的東西都屬於某個 ctx。

> 為什麼要這麼嚴格:不同資料庫的 `idTreeItem` 各自從小編號開始、**必然重疊**。
> 實測 `#2443` 在一個庫是 `Info: MS Teams Information`,在另一個庫是
> `H. Analy. 3QUEST TS103`。送錯不會報錯,只會安靜地跑到別的測項。

三道防線(`acqua/context.py`):

1. **作廢**——換庫/換專案時,`_reset_context()` 一次清掉所有衍生狀態
2. **ctx 比對**——前端送出時聲明「我是在哪個上下文挑的」,不符就拒絕
3. **歸屬驗證**——開跑前確認每個 `row_id` 都屬於當前專案

計畫存的是**路徑 + 名稱**而不只是 `row_id`,跨庫執行時重新對應,對不上的明白回報。

### 視窗監看器取代不存在的自動化介面

ACQUA 跑到某些測項會開視窗等人。COM 沒有介面可以回答它們——`UserReaction` 的
ByRef 回傳在 pywin32 下**送不到 ACQUA**。所以 `acqua/winwatch.py` 直接用 Win32 API
找視窗、按按鈕,規則寫在 `config.json` 的 `blocking_windows`。

規則照**視窗在一筆量測裡的角色**定,不照測項(2026-12-19 實機確認):

| 視窗 class | 什麼時候出現 | 動作 | 為什麼 |
|---|---|---|---|
| `TfrmDocViewer` | 量測**前**:SMD 附的提示文件(Info 測項也是它) | 按 **OK** | 關窗或 Cancel = ACQUA 取消這筆量測 |
| `TfrmResultView` | 量測**後**:「测试结果」摘要 | 內容記進 log,再關掉 | 不關的話 ACQUA 不發結果事件,卡到逾時 |
| `#32770` 內文含 *no relevant condition evaluated True* | ACQUA 的條件擋下這一筆 | 按**确定** | 開跑前的檢查本來就會先排除;出現代表預測漏了,按掉讓整批繼續(這筆記成沒結果) |
| `#32770` | 隨時:Win32 / TaskDialog(`Missing Associations`、`Access violation`、`Delay < 0` …) | 問人 | 錯誤對話框代表 ACQUA 狀態或資料可疑 |
| `TkTopLevel` | 隨時:Tcl/Tk 精靈 | 問人 | 關掉可能等於取消 |
| 其他 `Tfrm*` | 沒有規則的 ACQUA 視窗 | 問人 | 以前會讓那一筆安靜地卡到逾時 |

**要人處理的視窗 → 這一筆有問題。** 量測中跳出要人決定的視窗,本身就代表這一筆
不該在全自動裡跑。視窗**一跳出來**這一筆就標成 `window_warn`(判定照 ACQUA 的記),
內容寫視窗說了什麼、最後怎麼收的(網頁上回答 / 在 ACQUA 被關掉 / 自動收掉)。

有人在旁邊就在網頁上回答(網頁會倒數「N 秒後自己按 X」);等滿 `run.unanswered_window_sec`
(預設 15 秒)沒人回答,監看器把內容記進 log,按最不往前推的那顆:**取消 > 關閉 > 確定**,
都沒有就關窗(逐項送,所以「取消」只影響這一筆),整批繼續。

**只有一顆按鈕的標準對話框(`#32770`)不等人**:沒得選,等也沒用 —— 記內容、馬上按。
是不是問題看圖示:ⓘ 通知(例如腳本的「Saved Delays」)不標;⚠ / ✖ / 認不出來的標
`window_warn`。圖示是拿 `imageres.dll` 的標準圖示逐像素比對(2026-12-24 對真的
MessageBoxW 驗過四種)。網頁與 log 一律英文:ACQUA 的「确定 / 错误 / 警告」顯示成
OK / Error / Warning,按的仍是原文。

按按鈕一律**確認視窗真的消失**才算按到:ACQUA 不在前景時 `BM_CLICK` 會安靜地沒效果
(2026-12-23 實機),沒消失就改送 `WM_COMMAND`;還是在就當作沒按到(改問人 / 再等一輪)。

以前是等到 `item_timeout_sec`(900 秒)整批停下 —— 2026-12-23 實機:一個
「Delay < 0, can't compensate delay.」就讓後面全部不送。設成 `null` = 一直等人。

> 同一個 class 角色不同時(都是 `#32770`),規則可以多寫一個 `message` 用內文分辨;
> 標題(「错误」/ "Error")跟語系有關,不拿來分。
>
> ACQUA 是 Delphi 寫的,按鈕是 `TButton` 不是 Win32 的 `Button`;TaskDialog 的文字
> 不在子控制項裡,要從無障礙介面(MSAA)讀。兩個都處理了,網頁上看得到 ACQUA
> 到底在問什麼、有哪些按鈕可以按。

---

## 一筆測項的標準流程(SOP)

不管哪個資料庫、哪個專案、哪種測項,每一批、每一筆都走同一套流程。每一步失敗時
怎麼處理也是固定的 —— 原則是**寧可停下來講清楚,也不要產出看起來正常的假結果**。

**開跑前(每一批一次,`/api/run`)**

1. 上下文:`ctx` 對得上、每個 `row_id` 都屬於目前的專案(見下一節)
2. **ACQUA 要是乾淨的**:開著任何符合規則的視窗(殘留的錯誤對話框、上一輪的提示)
   就拒絕開跑,回 409 列出是哪幾個視窗。序列的每一步也經過這裡
3. **DUT 屬性寫進 ACQUA**,讀回來比對(見上方「DUT 屬性」)。對不上 → 409,什麼都不跑
4. **條件檢查**:照 ACQUA 現在的變數,看這一批送出去會不會被 ACQUA 的條件擋下

   從最外層的資料夾往內一層層看,第一個有結論的就算數(上層已經擋下就不看下層 ——
   選 Personal 時精靈把距離變數刪掉,那些變數只出現在 Shared 資料夾裡面)。

   | 結果 | 處理 |
   |---|---|
   | 要用的 DUT 屬性沒設(精靈的變數) | **這幾筆不送**(= 在 ACQUA 的對話框按「跳过该测试」),log 講出缺哪個。以前是整批拒絕 —— 序列半夜第三步被拒,前兩步白跑 |
   | 條件說這一筆不跑(不是給這台受測物的) | **不送**,log 列出來;掛在上面的擺位切換點往下移 |
   | 要用的量測值還沒產生 | 只警告 —— 同一批前面的測項可能會產生它 |
5. 擺位預檢(序列頁,見下方「擺位」)

**每一筆**

| 步驟 | 做什麼 | 出問題時 |
|---|---|---|
| ① 擺位 | 這一筆是切換點就先叫 MCC 換擺位 | 暫停等 Retry / Skip / Stop |
| ② 送出前 | 等 ACQUA 真的閒下來;記下資料庫裡這個 SMD 在這個 DUT 上最新的結果 id | — |
| ③ 送出 | `StartSingleMeasurement` | 回 busy 就等一下重送,6 次不行記 `Busy` |
| ④ 量測中 | 監看器照上表處理視窗;**每 3 秒取樣一次硬體條件**(見下) | 硬體條件有問題記在這筆的 `hw_warn`;跳出要人處理的視窗記在 `window_warn`,`unanswered_window_sec` 秒沒人回答就收掉 |
| ⑤ 拿結果 | 優先用 ACQUA 的結果事件 | 沒事件 → 查資料庫:多了一筆就照資料庫的判定記(`source=sql`),沒有就記 `NoResult` |
| ⑥ 逾時 | 單筆等滿 `item_timeout_sec` | ACQUA 還卡在這一筆 → **整批停下**,講出卡在哪個視窗。往忙碌的 ACQUA 繼續送只會得到一串假的 `Busy`(視窗已經在 ④ 收掉,走到這裡代表收不掉或 ACQUA 真的卡死) |

**量測中的硬體條件(`labcore.condition_issues`)**

ACQUA 會自己切接線,但不管供電和 USB 裝置,設錯也不報錯。實測(2026-12-19)
接線用到 USB 但沒接 USB 裝置:Delay 量到 −1228.8 ms、Correlation 0 %,**ACQUA 判 OK**。
所以量測進行中檢查:

- 接線用到的麥克風通道,那一對的極化電壓有沒有開
- 接線用到 USB Audio Host 時,有沒有任何 USB 音訊裝置

只能在量測中看 —— ACQUA 要等量測開始十幾秒後才換成這個 MMD 的接線,閒置時看到的是預設那組。
有問題的結果**不改判定**(那是 ACQUA 的判定),而是標成 `hw_warn`,跟擺位警告一樣
活到最後:結果表、統計區、序列摘要、CSV 的 `hardware_warning` 欄、跑完的 log 摘要。

**跑完**

監看器收掉、殘留在畫面上的「等人回答」清掉;擺位未套用、硬體條件不對、量測中跳出要人處理的視窗的清單各印一次
(CSV 對應 `setup_not_applied` / `hardware_warning` / `window_warning` 欄)。

> 驗證這整套流程的是 `tools/test_sop.py`:對目前專案真的跑幾筆,檢查「每筆恰好一筆結果、
> 沒有逾時、沒有自己把量測取消、我們的判定 = 資料庫的判定、跑完沒有殘留視窗、
> 出得了 Word 報告」。挑測項時跳過需人工的、腳本,與只顯示說明文件的 Info(ACQUA 對它回 Done、不存結果,驗不到東西)。

**報告跟怎麼跑無關**:`CreateReportForMO` 讀的是資料庫裡這個 DUT 的結果。逐項跑的
結果一樣寫進資料庫(上面的 ④ 就在驗這件事),所以報告照出。報告只會有真的跑過的測項
—— 整批跑也一樣,被條件擋下的本來就沒有結果。

### 讀數值走 SQL,不走 COM

`AcquaDBMask.Connect()` 一律回 False;`FindFirstSMD("")` 回 0 筆而且不給標題。
所以測項列舉、數值、極限值全部改走 ADO 直連 SQL(`acqua/sqlcat.py`)。
已驗證 `idTreeItem == SMDRowID`。

---

## 專案結構

```
app.py                 Flask:路由 + StepRunner
acqua/
  worker.py            工作執行緒:COM 只在這裡碰,外面透過命令佇列
  backend_base.py      後端介面
  backend_com.py       真的 COM 實作
  backend_mock.py      模擬實作(同一組介面)
  state.py             共享狀態 + SSE 事件
  context.py           ⭐ 上下文規則:哪些狀態屬於哪個專案
  sqlcat.py            SQL 目錄:測項樹、數值、量測物件
  winwatch.py          擋路視窗的偵測與回答
  condeval.py          ConditionalExecution 的求值 + 開跑前的條件檢查(run_check)
  scriptwiz.py         ⭐ 腳本測項的原始碼(資料庫):會不會開視窗、精靈的題目、按 OK 寫什麼(照 HSL)
  wizard.py            DUT 屬性表單(讀得到的精靈 + 條件式反推補洞);→ ACQUA 變數的規則(dut_writes)
  testplans.py         計畫的本地儲存(plans/*.json)
  crane.py             ⭐ 機構橋接:送擺位名稱(setup_id)給 MCC;沒填 MCC 位址時假裝送出(mock)
  mccsettings.py       ⚙ 設定頁:MCC 位址 / token、擺位名稱清單與命名規則(mcc_settings.json)
  mccreport.py         MCC 回報(POST /acqua/api/mcc/report)→ logs/mcc_reports.md
  setupcoord.py        ⭐ 擺位協調:切換點 -> MCC 作業、等到位、失敗時暫停(Retry/Skip/Stop)
  hwplan.py            硬體設定以 MMD 為單位:哪個資料夾用哪組、繼承、哪幾筆前面要切
  labcore.py           ⭐ labCORE 麥克風供電:ACQUA 不管這塊,只能我們管
  prefs.py             每個資料庫上次用什麼(prefs.json)
  runlog.py            執行紀錄(runs/current.json)
  constants.py         TypeLib 來的列舉
  env.py               讀 config.json + 套 .env(app 與 tools 共用 load_config)
  errors.py            例外階層(InvalidInput / NotFound / Conflict / ExternalError)與 best_effort()
  jsonfile.py          本地 JSON 檔的讀寫(唯一暫存檔 + 原子 replace + 鎖檔重試;壞檔記 warning)
templates/
  _ui.html             ⭐ 共用設計系統 + armConfirm() 二次確認 helper
  _runmini.html        右下角進度視窗(跨頁)
  _leaveguard.html     離站提醒(兩頁共用,頁面只給 window.__isBusy)
  _nav.html            側邊欄 + 抽屜(含「清除殘留」)
  _gate.html           開頁前的就緒檢查
  _dutprops.html       ⭐ DUT 屬性編輯器(兩頁共用;一個 values 模型,切換精靈不丟答案)
  index.html           測試執行:挑測項、DUT 屬性(精靈測項的「…」)、擺位切換點、存成計畫
  plans.html           計畫編輯器(擺位切換點 + 硬體設定)與執行序列
  settings.html        ⚙ 設定:MCC 位址、擺位名稱、MCC 回報
  home.html            入口
tools/
  quality.py           ⭐ 品質閘:build / deps / lint / types / invariants / tests / coverage 一個指令
  check_context.py     上下文一致性檢查
  check_ui.py          前端與路由的機械化盤點
  test_sop.py          ⭐ 實機 SOP 驗證:對目前專案真的跑幾筆,檢查流程的不變條件
  test_nonblocking.py  ⭐ 量測進行中 UI 還能不能用(會真的跑一次量測)
  live_client.py       上面兩支共用:打服務 API、從目前專案挑測項(不寫死 row_id)
  fake_mcc.py          照 docs/MCC_MOTION_API.md 回應的假 MCC,可以單獨跑
  export_acqua_scripts.py  把資料庫裡的 ACQUA Python 腳本解出來(只讀)
  test_resolve.py      跨庫測項對應
  test_selfheal.py     專案樹變動後的自我校正
  labcore.py           讀 labCORE 硬體現況(麥克風 / USB / 接線)
  dump_typelib.py      倒出 COM 型別庫
  preflight.py         啟動前自檢
  survey.py            跨資料庫的假設盤點
tests/                 pytest(不用 ACQUA、不用 MCC、資料放暫存資料夾;分層見 TESTING.md)
  conftest.py          整套服務起在暫存資料夾(模擬後端)的 fixture
  test_api.py          API / 端到端:存計畫 → 跑 → 紀錄 / CSV、開跑前的拒絕、中止 / 暫停、錯誤回應
  test_api_sequence.py 序列頁的每一步(preflight → prepare → run)、報告另存、接回、服務行程起停
  test_com_loop.py     ComBackend 的逐項執行邏輯(COM 換成假物件;不是實機驗證)
  test_infra.py        JSON 檔、錯誤分類、日誌、設定載入、prefs、執行紀錄、工作執行緒
  test_edges.py        邊界與異常 + 性質測試(固定亂數種子)
  test_failure_paths.py 每一條失敗策略(上下文作廢、讀回對不上、MCC 逾時 / 斷線、鎖檔…)
  test_api_branches.py 網頁層每一條分支(條件排除、切換點搬移、SQL 路由、健康檢查、SSE、main)
  test_reliability.py  連續很多批不洩漏(ACQUA_SOAK=200 = 長時間版)、同時改同一個計畫
  test_crane.py        HttpCrane 對假 MCC(送出的 body、回報 report_url、連線測試)、MockCrane
  test_mccsettings.py  擺位命名規則、MCC 位址解析、token 保留/清除、回報驗證與 md 表格
  test_setupcoord.py   切換點存取、資料夾交界、Retry/Skip/Stop、預檢
  test_hwplan.py       硬體設定:繼承、只在不同時切、ACQUA 自己指定的不切、切不到就標記、跑完切回
  test_condeval.py     條件式語意(Relation 6/7 以測項標題校準)
  test_classify.py     測項分類:原始碼優先、標題清單備援、Info = 說明文件
  test_winwatch.py     視窗規則(內建與 config.example.json 要一致)、Delphi 按鈕、按不到改問人、
                       按完確認消失(否則改送 WM_COMMAND)、沒人回答自動收掉
  test_dutprops.py     DUT 屬性寫什麼 / 不寫什麼、讀回比對、開跑前的條件檢查
  test_stored_vars.py  自己畫視窗的腳本寫了哪些變數(照 HSL 4.2 的 BGN / wav 匯出寫法)、怎麼進表單
acqua_scripts/
  SETUP_AUTOMATION_PLAN.md  擺位自動化的計畫書與進度(前半是舊的標籤版本,看最後的變更紀錄)
  其他 *.py            從資料庫匯出、加了說明的 ACQUA 腳本範例(見該資料夾 README)
docs/MCC_MOTION_API.md  給 MCC 實作的移動作業 API(只送 setup_id)
docs/diagrams/        系統圖(.mmd 原始檔 + 產生的 .svg)
SYSTEM_OVERVIEW.md    三個專案(本專案 / MCC / Pi)怎麼配合、已知問題
ARCHITECTURE.md / DEVELOPMENT.md / TESTING.md / SOP.md / TROUBLESHOOTING.md / CHANGELOG.md
pyproject.toml        品質工具設定(ruff / mypy / pytest / coverage)
.github/workflows/    CI(跟 tools/quality.py 同一套)
```

### 為什麼 COM 只在工作執行緒碰

COM 的 STA 綁執行緒。所有 COM 物件都由 `AcquaWorker` 持有,Flask 用命令佇列
跟它溝通。中止/暫停**刻意不走佇列**——`run_smds` 正在阻塞那條執行緒,
排進去就永遠輪不到。

SQL 不同:`raw_query()` 自己確保呼叫端執行緒有 COM(ADO 也是 COM),
所以像「DUT 下拉選單」這種查詢可以直接在請求執行緒做,不用排隊等量測跑完。

> 這裡踩過一個坑:一開始寫成「用完就 `CoUninitialize`」,結果拆掉 apartment
> 之後工作執行緒對 ACQUA 的 proxy 全部斷線。**初始化之後不要收。**

---

### 擺位:這裡只送名稱,其他都是 MCC 的事

這裡**不碰任何位置**:沒有座標、沒有韌體數值、不管歸位與避撞。⚙ 設定頁只存兩樣東西:
MCC 在哪裡(IP / port / token),以及擺位**名稱**清單。名稱就是送給 MCC 的 `setup_id`,
MCC 那邊要有同名的擺位。API(兩個方向)見 [docs/MCC_MOTION_API.md](docs/MCC_MOTION_API.md)。

| 方向 | 什麼時候 | 內容 |
|---|---|---|
| → MCC `POST /api/motion/check` | 按 Run 之後、開始之前,每個用到的擺位 | `{setup_id}` |
| → MCC `POST /api/motion/jobs` | 跑到切換點 | `{setup_id, request_id, report_url}` |
| → MCC `GET /api/motion/jobs/<id>` | 每秒,直到 done / error / aborted | —(**這個結果決定到位沒有**) |
| → MCC `GET /api/health` | ⚙ 設定頁的 Test connection | — |
| MCC → `POST /acqua/api/mcc/report` | MCC 走完 | `{request_id, job_id, setup_id, state, error}` → **目前只記進 `logs/mcc_reports.md`** |

**擺位名稱規則**:英文字母、數字、`_`、`-`;1–32 字;字母或數字開頭;不能有空白、其他符號、
全形字或中文;大小寫不分(`RR_2m3` = `rr_2M3`,清單裡不能重複)。理由:名稱會原封不動
出現在 JSON、網址、MCC 指令與 log 裡,這樣兩邊不會因為跳脫、編碼或看不見的空白對不上。
規則在 `acqua/mccsettings.py`(網頁先擋、伺服器再檢查一次)。

⚠️ 服務預設只聽 `127.0.0.1`,別台的 MCC 打不到回報網址。要收回報就在 `.env` 設
`ACQUA_WEB_HOST=0.0.0.0` 並重開(網頁也會變成區網都連得到)。⚙ 設定頁會提醒。

**切換點存在計畫的測項上**(`items[i].setup = {id, name}`),意思是「從這一筆開始用這個擺位」:

- 任何一筆都能放(2026-12-21 起;以前只能放資料夾交界)。
- 不會自動重排測項順序。
- 序列第一步沒有切換點時,就在目前位置量(或上一步結束時的位置)。
- 有切換點的那一筆在 ACQUA 專案裡對不上時,切換點往下移到下一筆對得上的測項。
- 重新存計畫時,切換點會照 (row_id, 標題) 帶到新的測項清單。

**按下 Run 之後、真的開始之前**,序列裡每個用到的擺位:不在 ⚙ 清單裡的直接判定不行
(被刪掉、或 2026-12-23 以前的 `mock-a`…;設定頁會列出來、按 Add 加回),
在清單裡的問一次 MCC `POST /api/motion/check`。有任何一個不過就不讓跑,畫面列出原因。

**跑到一半換擺位失敗**(被拒、error、逾時)時,序列暫停,讓人選:

| 按鈕 | 做什麼 |
|---|---|
| Retry | 再送一次 |
| Skip | 不換了,這一段在目前位置量,每一筆記成「擺位未套用」 |
| Stop | 中止整個序列 |

⚙ 設定頁的 MCC IP 留空時用 mock:不發 HTTP,log 印出本來會送的內容,假裝 3 秒走完。

### 擺位沒套用到時,警告要活到最後

選了 Skip 的那幾筆是在當下位置量的,數據可能是錯的,所以警告必須活到最後:

| 在哪裡看得到 | 形式 |
|---|---|
| 執行畫面 / 右下角小視窗 | 橘色警告框,帶最近一筆是哪個 |
| 跑完的統計區 | 「⚠️ N items did not get their required setup」+ 看明細 |
| 執行紀錄 | 獨立一區,**不併進 PASS / FAIL** —— 一筆可以同時 PASS 又可疑 |
| 每一筆結果 | `results[].setup_warn`,也進 `runs/current.json` |
| CSV 匯出 | `setup_not_applied` 欄位 |
| Word 報告 | 報告是 ACQUA 產的、改不了,所以另存時在隔壁寫一份
            `<報告名>.擺位警告.txt` |
| 瀏覽器通知 | 「3 pass / 0 fail — ⚠️ 2 without the required setup」 |

理由很直接:無人值守時沒有人看得到執行當下那一行。
**一個沒人看到的警告等於沒有警告。**

---

## 結果狀態碼

判定完全來自 ACQUA,我們只翻譯(`acqua/constants.py`):

| 碼 | 名稱 | 意思 | 算通過 |
|---:|---|---|:--:|
| 0 | Undefined | 未定義 | ✗ |
| 1 | Done | 量完,**沒有判定標準** | ✓ |
| 2 | OK | 判定通過 | ✓ |
| 3 | **Not OK** | 量完但**超出標準** | ✗ |
| 4 | Error | 量測過程出錯 | ✗ |
| 5 | User canceled | 被中止 | ✗ |
| 6 | Not possible | 缺前置條件 | ✗ |
| 7 | Ignored | 略過 | ✓ |
| 8 | Not OK (not required) | 沒過但非必要項 | ✓ |

負數是我們自己標的,不跟 ACQUA 的號碼空間相撞:

| 碼 | 名稱 | 意思 |
|---:|---|---|
| −1 | NoResult | 等到逾時都沒收到結果事件(**不是通過,是不知道**) |
| −2 | Busy | ACQUA 持續忙碌,這筆沒送出去 |
| −3 | Exception | 送出或等待時我們這邊丟了例外 |

網頁上按「看明細」可以按狀態碼展開,看到是哪幾個測項。

---

## run 的名稱

傳給 `StartSingleMeasurement` 的 `ResultComment`,ACQUA 存成結果的 `Description`,
也就是在 ACQUA 裡看到的 run 名稱。**整批共用一個**——ACQUA 就是這樣設計的。

開跑前會跳出視窗讓你命名,最近用過的 8 個存在瀏覽器裡。

---

## 已知限制

| 限制 | 說明 |
|---|---|
| 不能新增量測物件 | `AddMeasurementObject` 實測**一律回 −1 且不寫任何資料**。新 DUT 要在 ACQUA 裡建,網頁只列出現有的讓你選 |
| Standards 群組不能執行 | ACQUA 回「This is a standard. It cannot be modified」。要先在 ACQUA 裡複製成實際專案 |
| `UserReaction` 無效 | pywin32 的 ByRef 出參送不回 ACQUA,所以 REDO/CANCEL 那條路是死的 |
| 中斷後不能續跑 | `runs/current.json` 有記錄,但續跑邏輯還沒做 |
| 機構預設是 mock | ⚙ 設定頁沒填 MCC IP 時不發 HTTP,只在 log 印出本來會送的內容(`crane.py`)。填了就走 `HttpCrane` 打 MCC,但 MCC 還要改成收 `{setup_id}`、加 `/api/motion/check`、走完打 `report_url` |
| MCC 回報只記錄 | `POST /acqua/api/mcc/report` 收到的只寫進 `logs/mcc_reports.md`;到位沒有仍以輪詢為準 |
| 直接在 ACQUA 按開始不會換擺位 | 擺位只在從網頁開跑時切換 |
| 條件式的數值比較未驗證 | `Relation` 2/3/4 的語意是推的,`condeval.py` 有標出來 |
| 預測不是 ACQUA 本身 | 精靈「寫什麼」是照抄的(準);「條件擋不擋」是我們照條件式自己算的(Relation / Action 的語意從資料反推,用測項標題當標準答案校準;Relation 6 / 7 在 2026-12-22 發現寫反、已用五個資料庫 776 筆對過改正;「上層先決定」也是推的)。算錯時的後果有兜底:ACQUA 開「No measurements started…」→ 監看器按掉、這筆記成沒結果、整批繼續 |
| 自己畫視窗的精靈讀不到選項 | 寫哪些變數讀得到(BGN Wizard 6 欄、wav 匯出 3 欄),但選項只有條件式提到的才有,其餘是文字欄,要照 HSL 接受的值填 |
| 條件要用的量測值 | 例如 `Lvl_CodedUS_MAX`,由前面的測項算出來。開跑前只能警告,同一批沒有產生它的測項時,ACQUA 會開「Variable … does not exist」等人 |
| 中止擋不住在途的那一筆 | 中止是「不送下一筆」。只剩一筆在跑時按下去會等它跑完 |
| 硬體條件不對只標記不擋 | 量測中會抓到(見 SOP),標成 `hw_warn`,但**不會中止**:閒置時的接線不是量測時的接線,開跑前沒辦法事先判斷;要擋只能在量測已經開始之後 |
| 過夜沒人回答的對話框 | 只有一顆按鈕的馬上按;其他等 `unanswered_window_sec`(15 秒)後自動收掉(取消 > 關閉 > 確定),整批繼續;那一筆一跳出視窗就標了 `window_warn`。收掉之後 ACQUA 怎麼處理那一筆(存不存結果、存什麼)由 ACQUA 決定,所以只標記不改判定 |

---

## 硬體設定:誰管哪一塊

一組 labCORE 硬體設定包含三塊,**ACQUA 只自動處理第一塊**(2026-09~10 實測):

| | 誰負責 | 說明 |
|---|---|---|
| `Connections` 接線路由 | **ACQUA 自己** | 量測開始時載入該 MMD 宣告的那組,結束後還原 |
| `MicCardSettings` 供電 / 極化電壓 | **我們** | ACQUA 完全不碰 |
| `usbaudio` USB 音訊參數 | **我們** | ACQUA 完全不碰 |

哪一組設定:資料夾在 ACQUA 裡自己指定了(SQL `MMDSettings`,型別 14 =
`Hardware_Configuration_Setting`)就用它的;沒指定(Global Setting —— SP2 Speakerphone
155 個資料夾全部都是)就用**整體使用中的那一組**,而那一組 COM 切得到。

### 以 MMD 為單位選硬體設定

計畫編輯器裡每個資料夾標題右邊有「🔌 hardware」:選一組,這個資料夾**和它底下的
子資料夾**都用它(子資料夾可以再各自指定)。沒指定 = 不動,沿用當下那一組。

跑的時候(acqua/hwplan.py、backend_base.apply_hardware):

| 步驟 | 做什麼 | 失敗時 |
|---|---|---|
| 開跑前 | 計畫用到的名稱 ACQUA 裡都要有 | 有一個沒有 → **整批不開跑**(設定錯,過夜跑下去全部白量) |
| 開跑前 | 資料夾在 ACQUA 裡自己指定了 → ACQUA 會用它的 | 不切,log 講清楚;畫面上顯示「(ACQUA)」 |
| 跨進要換的資料夾 | 切整體那一組,**讀回比對** | 重試一次;還是不對就照跑,但到下一次切成功前每一筆結果都標「硬體設定沒切到」,摘要再列一次 |
| 跑完 | 切回開跑前那一組 | 切不回 → log 警告 |

✅ 2026-12-22 SP2 實機:切換 < 1 秒、讀回正確;labCORE 接線跟著變(7 → 6 → 5 條)、
切回來完全一樣;實跑兩個資料夾兩組設定,第一筆在 `Teams_chamber_v5` 下訊號真的走
通道 4 與 2(原本那組只用 2),跑完自動切回原本那組;不存在的名稱 → 409、一筆都沒送。

⚠️ 換了接線,**供電不會跟著換**(見上表)。切到用通道 3/4 的設定時,那一組的極化電壓
要另外開,不然結果會被標成「硬體條件不對」。
⚠️ 硬體設定跟測項不搭時 ACQUA 可能開對話框(實測 `Missing Associations`:
「Turning device columns with no association found」),目前沒有規則 → 停下來問人。

但供電那塊沒人管,而且**設錯不會報錯**:實測把 Ch1&2 的極化電壓關掉再跑,
ACQUA 照樣回報 `PASS`,資料卻是廢的。更危險的是載入 `Teams_chamber_v5` 這類
用通道 4 的設定時,ACQUA 會把訊號路由過去,但供電還留在 Ch1&2。

所以序列的每一步都可以指定供電走哪一組通道(預設 Channels 1 & 2),
`prepare` 會在「載入測項」之後、開跑之前套用。

> 怎麼測出來的:用 `Record` 類測項(不能用 `Analy.` 類 —— 分析不碰音訊硬體,
> 會得到假陰性),0.4 秒取樣一次接線與供電,看量測前後的變化。

---

## 非阻塞:按下執行就可以走人

量測跑在伺服器的工作執行緒,瀏覽器只是看板。換頁、關頁、縮小都不影響它。

但這個承諾很容易破:**工作執行緒是單執行緒**,所有 COM 命令排同一個佇列。
量測一跑起來佇列就塞住,任何「要排進佇列才能回答」的唯讀 API 都會卡到量測結束,
整個網頁看起來就像當掉。

所以路由分兩類:

```
不排佇列(量測中必須照常回應)   status / health / plans / mic-power 的 GET
                                blocking / status-codes / last-run / 所有頁面
要排佇列(量測中本來就該擋下)   run / open-project / list-smds / 寫入類
```

`tools/test_nonblocking.py` 會在**真的有量測在跑**的狀態下把兩類都打一遍並量時間。
曾經抓到 `/api/mic-power` 卡滿 20 秒(當時走了佇列),改讀快取後是 0.03 秒。

### 二次確認

嚴重且不可逆的動作用兩段式確認(按一下變紅並改字,幾秒沒有第二下就放下),
而不是 `confirm()` —— 後者會擋住整個分頁,而這些按鈕常出現在量測正在跑的時候:

| 動作 | 確認方式 |
|---|---|
| 中止執行 / 中止序列 | 兩段式(`armConfirm`,在 `_ui.html`) |
| 停止服務(就緒視窗) | 兩段式 |
| 刪除計畫 | 要把計畫名稱完整打一次 |
| 清除殘留紀錄 | `confirm()`,強制清除再問一次 |
| 離開站台(執行中) | 瀏覽器原生提醒,站內換頁不攔 |

---

## 檢查程式

`pip install -r requirements-dev.txt` 之後,回傳碼 0 = 通過(細節見 [TESTING.md](TESTING.md)):

```bash
# 不需要 ACQUA、資料庫或服務 —— 不碰任何設備、不碰真的資料
.venv\Scripts\python.exe tools\quality.py          # ⭐ 全部:編譯 / 相依 / lint / 型別 / 盤點 / 測試 / 覆蓋率
.venv\Scripts\python.exe -m pytest                 # 只跑測試(498 個)
.venv\Scripts\python.exe tools\check_context.py    # 上下文一致性(quality.py 也會跑)
.venv\Scripts\python.exe tools\check_ui.py         # 前端與路由的機械化盤點(quality.py 也會跑)

# 要接真的 ACQUA(服務用 --backend com 起來),而且已經開好專案與 DUT
.venv\Scripts\python.exe tools\test_sop.py         # ⭐ SOP:真的跑 3 筆,驗流程的不變條件
.venv\Scripts\python.exe tools\test_nonblocking.py # 量測中 UI 還能不能用
.venv\Scripts\python.exe tools\test_resolve.py     # 跨庫測項對應
.venv\Scripts\python.exe tools\test_selfheal.py    # 專案樹變動後的自我校正
```

> 改了視窗規則、逐項執行、結果紀錄這幾塊,單元測試過了還不夠 —— 一定要跑一次
> `test_sop.py`。它抓的是「ACQUA 沒照我們以為的方式動」,那是單元測試永遠測不到的。

會抓什麼:

- 狀態欄位有沒有分類(新增欄位忘了決定歸屬會被叫出來)
- JS 取用的 id 是否存在、按鈕是否有人接、fetch 的路由是否存在
- worker 命令兩個 backend 是否都實作
- 切換專案的防線是否還在
- 擺位:切換點任何一筆前面都能放、對不上時往下移、失敗時 Retry / Skip / Stop、
  警告活到最後 —— `tests/test_setupcoord.py` 測的是真的 `setupcoord`,不是另寫一份規則
- 視窗規則:提示窗按 OK、結果窗關掉、對話框問人、按不到改問人、內建規則與範本設定一致
  —— `tests/test_winwatch.py`
- DUT 屬性:照 HSL 規則寫 / 刪、反推的沒勾寫 False、量測產生的不碰、讀回比對、
  上層先決定、條件會擋的與缺變數的不送 —— `tests/test_dutprops.py`
- 腳本:會不會開視窗(tkinter / questionnaire / 經由變數呼叫的 MessageBoxW)、從 zip 取出、
  官方 DUT 精靈的題目與灰掉規則、內嵌在 .aqs 的腳本、f-string 與具名常數的題目、
  「每條非錯誤分支都問 = 一定」、HSL 函式分級 —— `tests/test_scriptwiz.py`(用 `acqua_scripts/` 的副本)
- 測項分類:原始碼優先、標題清單只是備援、Info 標成說明文件 —— `tests/test_classify.py`
- 條件式:勾了 3.5 m 才跑 3.5 m、Premium 要求才跑 Premium(Relation 6/7)—— `tests/test_condeval.py`
- 硬體設定以 MMD 為單位:子資料夾繼承、只在不同時切、ACQUA 自己指定的不切、切不到照跑但每筆標記、跑完切回 —— `tests/test_hwplan.py`(流程走模擬後端,跟真機同一支 `apply_hardware`)
- 換資料庫前:這個庫讀不讀得懂 —— `tools/audit_scripts.py`
- 整條 SOP 在真的 ACQUA 上的不變條件 —— `tools/test_sop.py`

> 這些檢查是被真實 bug 逼出來的。舉例:區間替換不小心刪掉 `renderBlocking()`,
> 頁面照樣載入,直到有人按下去才炸。括號平衡、語法檢查都查不出這種洞。

---

## 設定

兩個檔案,分工不同:

- **`config.json`:行為設定**,每台機器都一樣。新機器直接 `copy config.example.json config.json`,
  兩份內容一樣,只差資料庫位址。
- **`.env`:這台機器的事實**(資料庫位址、帳密、port),會蓋過 `config.json`
  的同名欄位。對應表在 `acqua/env.py` 的 `MAPPING`。
- **`mcc_settings.json`:⚙ 設定頁存的**(MCC 位址、token、擺位名稱)。在網頁改,改完立刻生效;
  含 token,不進版控。

| `config.json` 區塊 | 用途 |
|---|---|
| `database` | 預設資料庫(通常留空,由 `.env` 提供) |
| `target` | 網頁沒選 DUT 時的預設量測物件 |
| `run` | `use_mmd_settings`、單筆逾時 `item_timeout_sec`、問人的視窗多久沒人回答就收掉 `unanswered_window_sec`、預設批次名稱 `result_comment` |
| `setup_controller` | 換擺位最長等多久(MCC 位址在 ⚙ 設定頁) |
| `report` | 報告暫存資料夾、報告選取方式 |
| `metadata` | 開跑時寫進量測物件的欄位 |
| `blocking_windows` | 量測中 ACQUA 開的視窗怎麼處理(按 OK / 關掉 / 問人),見「視窗監看器」 |
| `manual_items` | **備援**:讀不到腳本原始碼時(模擬、沒有 SQL)才用的「需人工」標題清單。平常看原始碼 |
| `manual_items.document_smd_types` | 只顯示說明文件的測項(Info…)的 SMDType(預設 34)。ACQUA 對它回 Done、不存結果、不量訊號 → 不附硬體警告,`test_sop.py` 也不挑它 |
| `wizard_scopes` | 備援:讀不到題目、也讀不出寫了哪些變數(例如讀不到 HSL)的精靈,點它的「⋯」時顯示哪些前綴的變數 |

`prefs.json`(自動產生)記每個資料庫上次用的專案與 DUT,連線後會自動接回去。

`config.json` 選用的 `mock` 區塊只影響模擬後端:`fail_rate`(預設 0.18)、`seconds_per_smd`
(預設 `[0.8, 2.2]`)、`report_seconds`。環境變數 `ACQUA_DATA_DIR` 把執行期資料
(計畫、prefs、⚙ 設定、執行紀錄、報告暫存)放到別的資料夾 —— 自動測試用暫存資料夾就是靠它。
