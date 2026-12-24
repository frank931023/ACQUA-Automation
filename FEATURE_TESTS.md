# 功能 ↔ ACQUA 內部 ↔ 怎麼驗證的

每一個功能:**在 ACQUA 裡實際碰到什麼**(COM 介面、SQL 資料表、Win32 視窗、labCORE),
**自動測試測了什麼**,**有沒有在真機上跑過、看到什麼**。

最後更新:2026-12-23。測試數 485、覆蓋率(不含硬體轉接層)99%。

---

## 0. 先看懂三種「驗證」

| 等級 | 是什麼 | 能證明 | 不能證明 |
|---|---|---|---|
| **單元 / 假物件** | `tests/` 裡的 pytest。COM、SQL、Win32 換成假的(例如 `test_com_loop` 的 `FakeProject`) | **我們的邏輯**照設計動:busy 會重送、沒事件會查資料庫、卡住會停 | ACQUA 真的會那樣回應 |
| **模擬整套** | `--backend mock`:整個服務(網頁路由 → 工作執行緒 → 模擬後端)用假的 ACQUA 跑 | 路由、計畫、序列、錯誤處理整條串得起來 | 同上 |
| **實機** | 服務用 `--backend com` 接真的 ACQUA,`tools/` 底下的腳本打 API,或直接讀 SQL / labCORE | ACQUA 真的照我們以為的方式動 | — |

**模擬通過不等於實機通過。** 下面每一節都把兩者分開寫。實機欄標:

- ✅ **今天跑過**:2026-12-23 這一輪親眼看到結果
- ✅ **之前實測**:日期與結論出自程式碼註解 / 文件裡的實測紀錄(不是這一輪跑的)
- ⚠️ **部分**:有實機證據,但不是整條路都驗過
- ❌ **沒有實機驗證**

---

## 1. 總表

| # | 功能 | 在 ACQUA 裡碰到什麼 | 自動測試 | 實機 |
|---|---|---|---|---|
| 1 | 連線、選資料庫 / 專案 / DUT | COM `Acqua3`:`Dispatch`、`ProjectGroups`、`SelectAsActive`、`SelectedProject`、`MeasurementObjects` | `test_api`、`test_api_branches`、`test_failure_paths` | ✅ 今天 |
| 2 | 列測項、SMD 編號、分類 | SQL `acqua.TreeItems` / `SMDs`;腳本原始碼 `Files` / `BinData` | `test_classify`、`test_scriptwiz*` | ✅ 今天 |
| 3 | 計畫存測項、跨庫還原、自動校正 | SQL 的路徑 + 名稱 + 序號 + 鄰居簽章 | `test_api`、`test_edges`、`test_infra` | ⚠️ 有工具,這一輪沒跑 |
| 4 | DUT 屬性(精靈的答案) | 腳本原始碼 + HSL 函式庫(SQL);COM `UsedVariables` 寫入 / 讀回 | `test_dutprops`、`test_scriptwiz*`、`test_stored_vars` | ✅ 今天(讀);✅ 之前(寫) |
| 5 | 開跑前條件檢查 | SQL `TreeItems.ConditionalExecution` 的 XML | `test_condeval`、`test_dutprops` | ✅ 之前(5 個資料庫校準) |
| 6 | 逐項執行 | COM `StartSingleMeasurement`、事件 `OnFinished*`、`IsMeasuring` | `test_com_loop`、`test_api*` | ✅ 今天(4 輪 SOP) |
| 7 | 視窗監看器 | Win32:`EnumWindows`、子控制項、`BM_CLICK` / `WM_COMMAND` / `WM_CLOSE`、MSAA | `test_winwatch`、`test_com_loop` | ✅ 今天 |
| 8 | 硬體設定(每個 MMD) | COM `MeasurementEngine.HardwareConfig.Settings.ActiveSetting`;SQL `acqua.MMDSettings` | `test_hwplan` | ✅ 之前(12-22,看 labCORE 接線) |
| 9 | 麥克風供電、USB 條件 | 沒文件的 COM `MfeControlLib`(labCORE) | `test_failure_paths`、`test_api_branches` | ✅ 今天(讀);✅ 之前(切換) |
| 10 | 擺位 / MCC | 不碰 ACQUA;HTTP 打 MCC | `test_crane`(真 HTTP + 假 MCC)、`test_setupcoord`、`test_mccsettings` | ❌ 真的 MCC 還沒實作 |
| 11 | 結果數值、CSV、Word 報告 | SQL 結果表;COM `CreateReportForMO` | `test_api_sequence`、`test_api` | ✅ 今天 |
| 12 | 上下文防線(換庫換專案作廢) | 資料庫 + 專案 id 組成 `ctx` | `test_failure_paths`、`tools/check_context.py` | ✅ 今天 |
| 13 | 執行紀錄、中斷接續 | 不碰 ACQUA;`runs/current.json` | `test_api_branches`、`test_infra` | ❌ 沒有真的斷電測過 |
| 14 | 服務本身(單一 COM 執行緒、量測中網頁可用) | COM 只在一條 STA 執行緒上 | `test_infra`、`test_reliability`、`test_api_branches` | ✅ 今天(健康檢查、SSE);⚠️ 量測中不卡的工具這一輪沒跑 |

---

## 2. 每一個功能的細節

### 2.1 連線、選資料庫 / 專案 / DUT

**ACQUA 內部**
- `win32com.client.Dispatch("Acqua3...")` 接上**已經開著**的 ACQUA(不是另開一個)。
- 專案清單:走訪 `ProjectGroups`。沒有群組的專案在 ACQUA 自己合成的「(Unsorted Projects)」底下。
- 開專案:`IProject.SelectAsActive()`,然後要**等標題真的變成要的那個**。
  2026-08-24 實測踩到:`SelectedProjectLoaded` 在上一個專案還開著時就是 True,只等它會拿到舊專案,而且不報錯。
- DUT = 量測物件(MO):`project.MeasurementObjects`。
  - 實測:專案底下一個 MO 都沒有時,讀 `.MeasurementObjects` 本身就丟 "Index out of range",不是空集合。
  - 實測(2026-08-24):`AddMeasurementObject` 在兩個資料庫、三種參數下**一律回 -1**,程式建不出 MO。所以 MO 一定要先在 ACQUA 裡建。
- 連線順序跟網頁一樣:`/api/connect` → `/api/refresh-groups` → `/api/restore`。

**自動測試**
- `test_api.py`:模擬後端整套開專案、選 MO、跑。
- `test_api_branches.py`:restore 的每種失敗(群組改名、專案不見、開不起來、沒記住 MO)。
- `test_failure_paths.py`:模擬後端開不存在的專案會失敗,跟真機一致。

**實機(今天)**
- 重開服務 4 次,每次 connect 約 1 秒、restore 約 20 秒,ZoomRooms_v2020Oct_v1 / Front_of_Room、1477 筆。
- 有一次 restore 逾時 300 秒:ACQUA 還卡在上一筆量測,跳「Cannot initialize python modules while measuring or playback」。錯誤訊息照設計講出原因。

### 2.2 列測項、SMD 編號、分類(要人 / 腳本 / 說明文件)

**ACQUA 內部**
- 不用 COM 列,因為 `FindFirstSMD("")` 回 **0 個**(空字串不等於全部),而且只回 RowID、不回標題;`AcquaDBMask.Connect()` 四種參數都回 False(2026-08-10 實測)。
- 改直接查 SQL:`acqua.TreeItems`、`SMDs`。
  關鍵前提實測過:**`TreeItems.idTreeItem` == COM 的 `SMDRowID`**。`FindFirstSMD("3QUEST")` 回的 20 個 RowID 跟 SQL 查出的 20 個 idTreeItem 交集 20/20。所以 SQL 的 row_id 可以直接餵 `StartSingleMeasurement`。
- 分類:
  - **說明文件**(Info):SMDType 34,ACQUA 回 Done、不存結果。
  - **腳本**:原始碼存在資料庫(`SMDs.rFileCollection` → `FileCollectionLists` → `Files` → `BinData`,zip)。用 Python 的 `ast` 讀,看它會不會開視窗(import tkinter、呼叫 `MessageBox` / `NumberQuery`…,或呼叫 HSL 裡會開視窗的函式)。
  - 「一定會開窗」= 要人,標 `opens a window`,不自動跑。

**自動測試**
- `test_classify.py`:分類規則。
- `test_scriptwiz.py`、`test_scriptwiz_edges.py`:42 個,各種寫法會不會被判成開窗(巢狀呼叫、`if __name__`、類別方法、20 層擴散、語法錯誤退回字串比對)。

**實機(今天)**
- ZoomRooms 1477 筆、MS Teams SP2 都列得出來。
- 「Automatic export of recordings in .wav format」被正確判成 `imports tkinter (opens a window)`;「BGN Wizard」判成 `calls main → calls run_bgn_wizard_gui() (opens a window)`。

### 2.3 計畫存測項、跨庫還原、自動校正

**ACQUA 內部**
- 計畫存的是 **(路徑, 名稱, 序號)**,不是 row_id。row_id 換資料庫一定不同、還會指到別的測項。
- 樹被改過(插一筆、刪一筆)時序號會整組位移,三個欄位**仍然對得上,只是對到別的測項**。所以另外存「鄰居簽章」(前後各兩筆的路徑 + 名稱),用它在同名組裡找回原本那一筆。
- 實測:ZoomRooms 1477 筆裡有 43 個同名組;同一路徑下同名的測項佔 11%。

**自動測試**
- `test_api.py`、`test_edges.py`:存計畫、換專案、還原。
- 實機工具:`tools/test_resolve.py`(六種情境交叉驗證)、`tools/test_selfheal.py`(序號位移時靠鄰居找回)。它們會在資料庫暫時建 `__FPT` / `__SH` 計畫,跑完自己刪。

**實機**:⚠️ 工具在,**這一輪沒跑**。

### 2.4 DUT 屬性(精靈的答案)

這是「過夜不跳精靈」的關鍵:把精靈會問的答案**事先寫進 ACQUA**,精靈那一筆就不用跑。

**表單從哪來(三種,依可信度)**

| 來源 | ACQUA 內部 | 例子 |
|---|---|---|
| ① 照抄精靈腳本 | 腳本呼叫 `HSL.run_universal_questionnaire_gui(題目 dict…)`,題目、選項、預設、灰掉規則都是字面值。按 OK 會寫什麼照抄 HSL 4.2.1 `UniversalQuestionnaire.py` 的規則 | DUT & Measurement Wizard(7 題) |
| ② 自己畫視窗的腳本寫了哪些變數(**今天新增**) | 從原始碼找 `save_var(…)`、`Variables.GetItemOrAdd(…)`,跟著呼叫走進資料庫裡的 HSL zip | BGN Wizard 6 欄、wav 匯出 3 欄 |
| ③ 條件式反推 | `ConditionalExecution` 裡出現過的變數與值 | 上面都讀不到的 |

**寫進 ACQUA**
- COM:`UsedVariables.Add()` → 設 Name / Type / Value / State → `Save()`;刪除用 `Delete(i)` + `Save()`。
- **寫完一定讀回來比對**,對不上就不跑(「DUT properties did not stick in ACQUA」)。

**自動測試**
- `test_dutprops.py`(29):寫什麼、不寫什麼、灰掉的整題刪掉、讀回比對、量測產生的變數不碰。
- `test_scriptwiz*.py`:題目讀取、HSL 灰掉規則。
- `test_stored_vars.py`(13,今天新增):照 HSL 4.2 BGN / wav 匯出的**真實寫法**做的假函式庫,驗證抓得到、型別對、只讀的不算、量測值不誤收。

**實機**
- ✅ 之前實測:變數寫入讀回(2026-08-10);布林、字串都寫得進去讀得回來、`Delete(i)` 有效(2026-12-20,MS Teams SP3)。
- ✅ 今天(只讀 SQL):MS Teams SP2 計畫「test small test」的 DUT 報告,讀出 11 題精靈 + BGN Wizard 6 欄 + wav 匯出 3 欄 + Add volume setting 1 欄。逐支檢查其他會開窗的腳本:量測值(`Lvl_CodedUS`)、算出來的延遲(`D_SND_ADD_EQ`)都**沒有**被誤收。
- ❌ 還沒做:把 BGN 那 6 欄寫進 ACQUA 後真的跑 BGN 測項(現場沒有 HAE 背景噪音設備)。

### 2.5 開跑前條件檢查

**ACQUA 內部**
- 每個節點的 `TreeItems.ConditionalExecution` 是一段 XML(變數、Relation、值、MatchConditions、Action)。**沒有文件**,語意是從資料反推的:
  - Relation 0 / 1 = 等於 / 不等於;6 / 7 = 為真 / 為假。
  - Action 1 = 條件成立就**跳過**;MatchConditions 0 = AND。
- 實測(2026-12-20):逐項送**一樣會**評估條件(連同上層 MMD 的),而且會開對話框停下來等人,所以要事先排除。

**怎麼校準的(之前實測)**
- 用**測項標題當標準答案**:設 `DUT_speakerphone_type=Personal` 時,標題含 Personal 的該跑、含 Shared 的該跳過。四種解讀代入,只有「Action 1 = 跳過、Match 0 = AND」對到 97%(2026-08-20,MS Teams SP2)。
- 6 / 7 原本寫反(2026-12-22 發現):標題含 Premium 的 696 / 696 都用 7、距離類 72 / 72 都用 7,用伺服器上**五個資料庫**重新對過改正。
- 數值比較(≥ ≤ < >)由兩個資料庫 754 筆條件式、90 個數值實例推導。

**自動測試**:`test_condeval.py`、`test_dutprops.py`(上層先決定、缺變數不送、條件擋下的不送)。

**兜底**:算錯時 ACQUA 會開「No measurements started because no relevant condition evaluated True」,監看器按確定、這筆記成沒結果、整批繼續。

### 2.6 逐項執行

**ACQUA 內部**
- `project.StartSingleMeasurement(row_id, use_mmd_settings, MO 標題, 批次名稱)`。批次名稱存成每筆結果的 Description,也就是 ACQUA 裡看到的 run 名稱(今天是 `sop-check`)。
- 等結果(2026-08-21 實測整理的事件行為):
  - `OnFinishedSingleMeasurement` 有時發有時不發;`OnFinishedMeasurements` 單筆也會發,最可靠。
  - `IsMeasuring` 會太早翻回 False,只當保險絲,要**連續閒置 5 秒**才算結束。
  - 搶快送下一筆會一路「Acqua is busy.」(20 筆有 18 筆 Busy)→ 送前一定等 ACQUA 真的閒下來,busy 就等一下重送,最多 6 次。
- 沒收到結果事件 → **查 SQL**:這個 SMD 在這個 DUT 上有沒有比送出前更新的一筆結果。有就照資料庫的判定記,沒有就記 `NoResult`(**不算通過**)。
- 單筆等滿 `item_timeout_sec`(900 秒)ACQUA 還在量 → 整批停下,不往忙碌的 ACQUA 繼續送。
- ❌ 沒有程式化中止:`OnFinishedSingleMeasurement` 回傳 REDO / CANCEL_ALL 都沒效果、`CancelCalculation()` 無效(2026-08-20,1151 筆實測)。中止 = 不送下一筆。

**自動測試**:`test_com_loop.py`(15)。真的 `ComBackend` 流程,只把 COM 換成 `FakeProject`:busy 重送、一直 busy 只跳過那一筆、其他 COM 錯誤記成那筆的錯誤、沒事件就問資料庫、卡住就停、收尾一定執行、視窗問題標在那一筆上。

**實機(今天)**:見第 3 節的 4 輪 SOP。

### 2.7 視窗監看器

**ACQUA 內部**
- 這些視窗開著的時候 `IsMeasuring` 是 True,但**一個 COM 事件都不會發**(2026-08-17 / 08-20 實測),所以只能從 Win32 處理。
- 只看 ACQUA 的行程(`acqua6.exe` 等)的視窗,依 class 分角色:

| class | 角色 | 動作 |
|---|---|---|
| `TfrmDocViewer` | 量測**前**的提示 | 按 OK(關窗或 Cancel = 取消這筆量測) |
| `TfrmResultView` | 量測**後**的「测试结果」 | 內容記進 log 再關;不關 ACQUA 不發結果事件 |
| `#32770` 內文含 *no relevant condition* | 條件擋下 | 按确定 |
| `#32770` 只有一顆按鈕 | 通知 / 警告 / 錯誤 | **馬上按**(沒得選);ⓘ 圖示不標,⚠ / ✖ / 認不出來的標有問題 |
| `#32770` 其他、`TkTopLevel`、沒規則的 `Tfrm*` | 要人決定 | **問人**;15 秒沒人回答自動收掉,那一筆標有問題 |

- ACQUA 是 Delphi 寫的,按鈕是 `TButton` 不是 Win32 `Button`;TaskDialog 的文字(「Delay < 0…」)不在子控制項裡,要從無障礙介面(MSAA)讀。
- **按鈕要確認真的按到**(今天實機抓到的 bug):`BM_CLICK` 對不在前景的對話框沒效果卻照樣回成功。現在按完確認視窗消失,沒消失改送 `WM_COMMAND`(按鈕 ID + `BN_CLICKED`)。

**自動測試**:`test_winwatch.py`(45)。Win32 換成假的:規則怎麼對(內建規則與 `config.example.json` 要給出一樣的決策)、Delphi 按鈕、按不到改問人、同一個 hwnd 隱藏後再出現要再處理、按完確認消失 / 改送 `WM_COMMAND` / 都不行回失敗、沒人回答的收法(取消 > 關閉 > 確定)、收不掉的會重新問;只有一顆按鈕的馬上按、按不掉改問人、只限 `#32770`;四種圖示的辨識(用 `imageres.dll` 的真圖示,不開視窗)與認不出來的情況。

**實機(今天)**
- 每一輪的 7.1.1 / 7.2.1:`TfrmDocViewer` 按 OK → 量測 → `TfrmResultView` 記內容(例:`SND*Source -1228.8 ms 0.00 % Ok`)後關掉。
- `WM_COMMAND` 按法:對一個不在前景的「Delay < 0」警告手動試,0.5 秒關掉。
- 60 秒自動收:第 4 輪全程沒人碰,17:30:48 出現、17:31:49 自動按「确定」(見第 3 節)。(之後改成 15 秒,一顆按鈕的不等)
- **一顆按鈕馬上按 + 圖示辨識(2026-12-24)**:我自己開 4 個真的 MessageBoxW(「Saved Delays」ⓘ、「警告」⚠、「错误」✖、「Missing Associations」是/否/取消),跑真的監看器、只限那個測試行程(碰不到 ACQUA)。結果:前三個馬上按掉、圖示分別認成 info / warning / error;第四個等 3 秒後按「取消」;沒有留下任何視窗,log 全英文。**沒有在 ACQUA 的視窗上驗過**:ACQUA 的「Delay < 0」是 TaskDialog,圖示畫在 DirectUIHWND 裡讀不到 → 會被當成「認不出來 = 有問題」,這正是要的結果,但還沒在實機上看到。

### 2.8 硬體設定(每個 MMD 各自指定)

**ACQUA 內部**
- ACQUA 允許每個 MMD 各自指定硬體設定(SQL `acqua.MMDSettings` 的 `Hardware_Configuration_Setting`),但 **COM 沒有「指定某個 MMD 用哪組」的介面**,只能切整體那一組:`MeasurementEngine.HardwareConfig.Settings.ActiveSetting`(可寫)。
- 做法:計畫記「資料夾 → 硬體設定」,逐項跑時,跨進要換的資料夾**之前**切整體那一組。子資料夾沒指定用最近的上層;都沒指定 = 不動。
- ACQUA 裡資料夾自己指定了的,執行時 ACQUA 用它自己的(`UseMMDSettings=True`),我們切了沒用 → 不切、畫面標出來。今天的 log 就看得到 ACQUA 自己套的:`[MMD settings]: 硬件配置设置: STD:COS_auto_240626_USB`。
- 每次切完**讀回比對**;沒切到就從那一筆起標「硬體設定沒切到」。整批跑完切回開跑前那一組。

**自動測試**:`test_hwplan.py`(7):上層繼承、只在需要不同時才切、切回之前的設定算另一次切換、ACQUA 自己指定的不切、名稱不存在擋下、跑完還原、沒切到的每筆都標。

**實機(之前實測,2026-12-22,SP2)**
- 切換不到 1 秒,讀回名稱正確。
- **用 labCORE 看實際接線**:切換後作用中的接線條數跟著變(7 → 6 → 5 條),切回來接線跟原本完全相同。不是只看 ACQUA 回報的名稱。
- ❌ 還沒做:跨好幾個資料夾、各用不同設定的完整過夜跑,以及每段量到的數據對不對。

### 2.9 麥克風供電、USB 條件(labCORE)

**ACQUA 內部**
- 一組 labCORE 設定有三塊,ACQUA 只管接線;**供電(極化電壓)和 USB 裝置沒人管,設錯也不報錯**。
  2026-09-21 實測:載入某組設定後訊號接到通道 4,但通道 3&4 沒供電,ACQUA 照樣回 PASS。
- 走的是**沒有文件**的 COM 程式庫 `MfeControlLib`(546 個型別,`Acqua3COM.chm` 沒提):
  `LabCoreControl` → `Items(0).AudioWiring.Blocks` → `mic|0|.Settings.ChannelPair(n).PolarizationVoltage`(0 = Off、1 = 200V、2 = 28V)。
- 接到的是 ACQUA 已經開著的 MfeControl 行程(實測連線前後 PID 不變),ACQUA 載入硬體設定時不會覆蓋這裡設的電壓。
- **量測中**每 3 秒取樣一次:接線用到的通道有沒有供電、用到 USB Audio Host 時有沒有 USB 裝置。只能在量測中看,因為 ACQUA 要等量測開始十幾秒後才換成這個 MMD 的接線。
- 有問題不改判定,標 `hw_warn`。

**自動測試**:`test_failure_paths.py`、`test_api_branches.py`(量測中不能切供電、供電快取出錯)。labCORE 本身的 COM 部分沒有自動測試(要真的 labCORE)。

**實機**
- ✅ 今天:每一輪都正確標出「通道 2 極化電壓 Off」「USB Audio Host 0 個裝置」,`tools/labcore.py` 讀到的跟網頁一致。
- ✅ 之前實測:切換供電後讀回驗證;這張卡不支援 28V。
- 今天**沒有切 200V**(要你同意,而且現場沒接麥克風 / DUT)。

### 2.10 擺位 / MCC

**ACQUA 內部**:不碰 ACQUA。服務用 HTTP 打 MCC:
`POST /api/motion/jobs {"setup_id": 擺位名稱, "request_id", "report_url"}`,每秒輪詢;MCC 走完回報 `POST /acqua/api/mcc/report`。擺位名稱就是 `setup_id`(⚙ 設定頁的清單,`mcc_settings.json`)。

**自動測試**
- `test_crane.py`(19):**真的 HTTP**,對 `tools/fake_mcc.py`(照 `docs/MCC_MOTION_API.md` 回應的假 MCC):送出、輪詢、被拒、作業錯誤、同時只能一個、token、連不上、健康檢查。
- `test_setupcoord.py`(19):切換點落在哪一筆、測項不在了切換點往下移、換擺位失敗暫停 → Retry / Skip / Stop、Skip 時整段標「擺位未套用」、等回答時 COM 訊息幫浦繼續跑。
- `test_mccsettings.py`(9):名稱規則、大小寫。

**實機**:❌ MCC 還沒照新約定實作。沒填 MCC 位址時是「simulated」模式,只記錄會送什麼。

### 2.11 結果數值、CSV、Word 報告

**ACQUA 內部**
- 數值:SQL 結果表(數值、單位、上下限、通道)。2026-08-10 用 51_MS_Teams_Rev05_SP2 的真實結果比對過 ACQUA 畫面,欄位對得上。
- CSV:我們自己的結果 + 三種疑慮欄(`setup_not_applied` / `hardware_warning` / `window_warning`)。
- Word:COM `CreateReportForMO`。實測它會開 Word、**可能在檔案寫完前就返回**、沒有回傳值,所以改成「報告產生器設隱藏 → 呼叫 → 輪詢檔案直到出現且大小不再變」。

**自動測試**:`test_api_sequence.py`(報告產生、另存)、`test_api.py`(CSV 有每一筆)。模擬後端的 `create_report` 跟真機一樣產生檔案並回傳路徑。

**實機(今天)**
- 第 ④ 項:我們記的判定 = SQL 裡 ACQUA 存的判定,4 輪都對。
- Word 報告產了 3 次,每次 22 MB、300–420 秒(`reports/report_20261223_*.doc`)。

### 2.12 上下文防線(換資料庫 / 換專案就作廢)

**ACQUA 內部**:`ctx` = 伺服器 | 資料庫 | 專案 id。row_id 換資料庫必然重疊而且指向別的東西,所以送出時 `ctx` 對不上就拒絕(409)。換資料庫作廢 11 項衍生資料、換專案作廢 8 項(清單在 `acqua/context.py`)。

**自動測試**:`test_failure_paths.py`(換庫 / 換專案的作廢)、`test_api.py`(`ctx="other|db|1"` → 409)、`tools/check_context.py`(檢查兩個後端都呼叫同一份作廢)。

**實機(今天)**:服務重開後在 COM 上換資料庫、換專案,log 確認作廢 11 / 8 項。

### 2.13 執行紀錄、中斷接續

**ACQUA 內部**:不碰 ACQUA。每完成一筆就寫 `runs/current.json`,服務或電腦當掉後,測試頁會問要不要接續。

**自動測試**:`test_api_branches.py`(last-run / dismiss / clear-run)、`test_infra.py`(JSON 檔同時寫不互踩、OneDrive 鎖檔有限次重試、壞檔記 warning)。

**實機**:❌ 沒有真的在量測中砍服務或斷電測過。

### 2.14 服務本身

**ACQUA 內部**:COM 物件只能在建立它的那條執行緒用(STA),所以**所有 COM 呼叫排在同一條工作執行緒**。量測時佇列會塞住,所以狀態、健康檢查、計畫、頁面這類 API **不排佇列**,量測中也要照常回應;按視窗按鈕的 API 也不走佇列(只碰 Win32,不碰 COM)。

**自動測試**:`test_infra.py`(工作執行緒生命週期)、`test_reliability.py`(連續很多批,執行緒 / 事件 / 記憶體不成長;兩條執行緒同時改同一個計畫)、`test_api_branches.py`(工作執行緒還沒好時每個路由回 503 而不是 500、閒置自動關閉、port 被佔拒絕啟動)。

**實機**
- ✅ 今天:`/api/health` 4 項全綠、`/api/stream`(SSE)有在流。
- ⚠️ `tools/test_nonblocking.py`(量測中打各 API 量回應時間)**這一輪沒跑**。

---

## 3. 今天的實機 SOP(`tools/test_sop.py`)逐項說明

**挑測項**:目前專案樹裡第一個有可自動跑的測項的資料夾,取前 3 筆(跳過要人、腳本、Info)。
今天是 ZoomRooms_v2020Oct_v1 / COS_auto_Tiny / Basic Test_using Mouth only:
`#6857 7.1.1 Send path - delay`、`#6858 7.1.5 Send path - frequency response_Conf`、`#6859 7.2.1 Receive path - delay`。
會真的量測(喇叭會出聲),結果寫進 ACQUA 資料庫,run 名稱 `sop-check`。

| 檢查 | 怎麼判斷 | 資料從哪來 |
|---|---|---|
| ① 開跑前乾淨、送得出去 | `POST /api/run` 回 200(有殘留視窗會回 409) | 服務 + ACQUA 視窗 |
| ② 每筆恰好一筆結果 | 結果裡每個 row_id 出現剛好一次,送幾筆就幾筆 | `/api/status` 的 results |
| ② 沒有逾時 | log 裡沒有「✗ 等待 … 逾時」 | `/api/events` |
| ③ 沒有自己取消量測 | log 裡沒有 ACQUA 的 "cancelled by user"(關錯視窗就會這樣) | `/api/events` |
| ④ 我們的判定 = 資料庫 | 每一筆的 passed 跟 SQL 裡 ACQUA 存的比 | `/api/values`(SQL) |
| ⑤ 跑完沒留視窗 | **直接列 ACQUA 的視窗**,不看服務狀態 | Win32 |
| ⑥ 疑慮筆數 | `hw_warn` / `window_warn` 只報告,是現場或測項的事 | results |
| ⑦ 產得出 Word | `/api/report` 回 200 且檔案大於 0 | 檔案系統 |

**現場條件**(四輪都一樣):通道 2 沒供電、沒接 USB 音訊裝置。照你說的先假設硬體沒問題,所以量到的是空訊號,每筆都標「硬體條件不對」。7.1.1 量到延遲 −1228.8 ms、相關 0 %,7.1.5 拿它補償 → ACQUA 跳「Delay < 0, can't compensate delay.」。

| 輪 | 程式 | 結果 | 發生什麼 |
|---|---|---|---|
| 0(下午) | 舊版:問人的視窗一直等 | 5 / 8 | 7.1.5 卡 900 秒逾時,第 3 筆不送,ACQUA 留下警告 |
| 1 | + 60 秒沒人回答自動收 | 8 / 8,**不算數** | 60 秒到了監看器說「已按下 确定」,視窗卻還在 —— **抓到 `BM_CLICK` 對背景視窗無效的 bug**。我手動用 `WM_COMMAND` 收掉才跑完 |
| 2 | + 按完確認消失、改送 `WM_COMMAND` | **8 / 8**(含 Word) | 警告 23 秒就被人在 ACQUA 關掉 → 發現「只有自動收的才標記」會漏標 |
| 3 | + 視窗一跳出來就標記 | **7 / 7**(不含 Word) | 7.1.5 標「[警告] Delay < 0…(在 ACQUA 被關掉)」 |
| 4 | 同 3,全程沒人碰 | **7 / 7**,113 秒 | 17:30:48 警告出現 → 17:31:49 自動按「确定」→ 1 秒後 7.1.5 出結果 → 第 3 筆照常量;摘要「1 PASS / 2 FAIL ・ 3 筆硬體條件不對 ・ 1 筆量測中 ACQUA 跳出要人處理的視窗」 |

---

## 4. 還沒有實機驗證的

| 項目 | 為什麼 | 怎麼驗 |
|---|---|---|
| 正常現場條件下的**數據正確性** | 今天沒有 USB 裝置、通道 2 沒供電,量到的是空訊號 | 接好後跑 `tools/test_sop.py` |
| 多資料夾、各用不同硬體設定的完整過夜跑 | 只驗過切換本身(12-22) | 用一個跨資料夾的計畫在序列頁跑 |
| BGN 測項(DUT 屬性寫入 BGN 6 欄之後) | 沒有 HAE 背景噪音設備 | 接好 HAE 後跑一筆 BGN 測項 |
| 真的 MCC | MCC 還沒照新約定實作 | MCC 好了之後在 ⚙ 頁填位址、Test connection、跑一個有切換點的計畫 |
| 計畫跨庫還原、自動校正(這一輪) | 有工具但這一輪沒跑 | `tools/test_resolve.py`、`tools/test_selfheal.py` |
| 量測中網頁不卡(這一輪) | 有工具但這一輪沒跑 | `tools/test_nonblocking.py` |
| 中斷接續 | 沒有真的砍服務 / 斷電 | 量測中關掉服務,重開看「接續跑」 |
| CI | 專案還不是 git repo | 放上 GitHub 後第一次 push |
