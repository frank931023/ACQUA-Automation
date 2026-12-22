# 移植到另一台電腦

這份是「把專案 clone 到新機器並跑起來」的完整步驟。
架構本身是可移植的 —— 原始碼裡**沒有任何硬編碼路徑**,機器相關的東西全部集中在 `config.json`。

---

## 0. 新機器必須先具備

| 項目 | 為什麼 | 沒有的後果 |
|---|---|---|
| **ACQUA 6 已安裝** | 提供 COM 介面,也順便提供 Python | `Dispatch()` 找不到類別 |
| **ACOPT18 授權 + dongle 已插入** | COM 介面本身是選配授權 | `Dispatch()` 直接失敗 |
| SQL Server + ACQUA 資料庫 | 測項定義存在資料庫裡 | 沒東西可跑 |
| 每個專案**要有量測物件 (MO)** | 實測限制,見下方 ⚠️ | 沒得選,而且程式建不出來 |
| 量測硬體(視測項而定) | 真正的量測需要 MFE / labCORE / 治具 | 量測失敗 |

> ⚠️ **所有 MO 都必須在 ACQUA GUI 裡建立,程式一個也建不出來。**
>
> 實測 2026-08-10:專案底下一個 MO 都沒有時,`IProjectSelected.MeasurementObjects`
> 會直接丟 `Index out of range` —— 連集合物件都拿不到。
>
> 實測 2026-08-25:就算已經有 MO、集合拿得到,
> `IMObjects.AddMeasurementObject(Title, Description)` 仍然**一律回傳 -1
> 且資料庫完全沒有新資料**(兩個資料庫、三種參數組合都試過)。
> TypeLib 說它回傳「新物件的索引」,-1 就是失敗。
>
> 所以網頁上的 DUT 欄位是**下拉選單**,只列出既有的;要新的請在 ACQUA 裡建。

---

## 1. 取得程式碼

```powershell
git clone <repo-url> "ACQUA Automation"
cd "ACQUA Automation"
```

---

## 2. 建立 Python 環境

**不需要自己安裝 Python。** HEAD 原廠隨 ACQUA 附了一套 32-bit Python 3.9,
位元數剛好對得上 ACQUA(x86),而且 pywin32 已經內建。

```powershell
& "C:\Program Files (x86)\Common Files\HEAD shared\Python39\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**驗證位元數 —— 必須印出 32:**

```powershell
.\.venv\Scripts\python.exe -c "import struct; print(struct.calcsize('P')*8)"
```

> ⚠️ 系統 PATH 上的 `python` 常常是 Microsoft Store 的空殼,**不能用**。
> ⚠️ 如果新機器的 HEAD Python 路徑不同,自己調整;找不到的話就去 python.org
> 裝 **32-bit** 版(一定要 32-bit,ACQUA 的 TypeLib 只註冊了 win32 分支)。

---

## 3. 建立設定檔

```powershell
copy config.example.json config.json
```

`config.json` 已在 `.gitignore` 裡,**不會進版控**。

`config.json` 是**行為設定**(ACQUA 的視窗怎麼處理、哪些測項需人工、逾時多久),
每台機器都一樣,複製過來通常**不用改**。這台機器專屬的東西改在 `.env`(見第 8 節):

| `.env` | 說明 |
|---|---|
| `ACQUA_DB_SERVER` | ⚠️ **機器名會不一樣**,格式 `機器名\ACQUADBSERVER` |
| `ACQUA_DB_NAME` | ACQUA 資料庫名稱 |
| `ACQUA_WEB_PORT` | 網頁 port(預設 5000) |

想改行為的話,`config.json` 裡常動的是 `target.measurement_object`(沒選 DUT 時的預設)、
`run.result_comment`(預設批次名稱)、`report.output_dir`(報告暫存資料夾)。
各區塊用途見 README「設定」。

> `prefs.json` 會自己產生,記住每個資料庫上次用的專案與 DUT ——
> 之後連線就會自動接回去,不用每次重點一遍。

### 不用自己猜 server 名稱

**方法 A(推薦)** —— 啟動 app 後按左欄的「**掃描**」,會列出該機器上所有 ACQUA
資料庫,含測項數與已有結果數。

**方法 B** —— 讀 ACQUA 自己記的連線紀錄:

```powershell
Get-ItemProperty "HKCU:\Software\HEAD acoustics\HEAD Analyser ACQUA\ACQUA3\MRUConnections"
```

格式是 `伺服器?資料庫?旗標?上次開的專案`。

---

## 4. ⭐ 重新 dump TypeLib(不要跳過)

```powershell
.\.venv\Scripts\python.exe tools\dump_typelib.py --enums-only
```

**為什麼必須做:** `acqua/constants.py` 裡的列舉數值(特別是 `EMEResult`)是從
**原本那台機器**的 ACQUA TypeLib 抓出來的。新機器如果 ACQUA 版本不同,數值**可能不一樣**。

重點檢查這幾個,跟 `acqua/constants.py` 比對:

```
EMEResult:
  emeresultMeasDoneOk               = 2    ← PASS
  emeresultMeasDoneNotOk            = 3    ← FAIL
  emeresultIgnore                   = 7
  emeresultMeasDoneNotOkNotRequired = 8    ← 沒過但非必要,不該算 FAIL
```

數值不同就直接改 `constants.py`。**判定錯了整份測試報告就是錯的。**

> 這個工具是**唯讀**的:用 `LoadRegTypeLib` 讀型別資訊,不會啟動 ACQUA、
> 不產生 gencache 快取檔。

---

## 5. 分段驗證

### 5.1 模擬模式(不碰 ACQUA)

```powershell
.\.venv\Scripts\python.exe app.py --backend mock
```

開 `http://127.0.0.1:5000`,把流程點一遍。這步只驗證程式本身沒問題。

### 5.2 真實模式

```powershell
.\.venv\Scripts\python.exe app.py --backend com
```

或把 `config.json` 的 `backend` 改成 `"com"`。

**建議的驗證順序:**

1. 連線 → 右上角應顯示 `機器名\ACQUADBSERVER / 資料庫名`
2. 掃描 → 確認列出的資料庫與測項數合理
3. 開啟專案 → 選受測物
4. 載入測項 → 數量應與 ACQUA GUI 專案樹一致
5. 挑一個 **`Info:` 開頭、SMDType=34** 的測項跑跑看
   (純資訊、不驅動硬體,是最安全的白老鼠)

### 5.3 跑檢查程式

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt   # 只要一次(pytest)
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe tools\check_context.py
.\.venv\Scripts\python.exe tools\check_ui.py
```

都不需要 ACQUA。pytest 測擺位協調、MCC 橋接、視窗規則、DUT 屬性與開跑前的條件檢查;後兩支印「結論:全部通過」,
抓「按鈕沒接 handler」「fetch 打到不存在的路由」「新增狀態欄位忘了決定它屬於哪個專案」
這類**頁面照樣載入、但按下去才炸**的問題。

### 5.3a SOP 實測(會真的跑 3 筆量測)

開好專案與 DUT 之後:

```powershell
.\.venv\Scripts\python.exe tools\test_sop.py
```

從目前專案第一個可自動執行的資料夾挑 3 筆真的跑,檢查流程本身:每筆恰好一筆結果、
沒有逾時、沒有自己把量測取消、我們的判定 = 資料庫的判定、跑完沒有殘留視窗、
產得出 Word 報告(會叫起 Word,要一兩分鐘;`--no-report` 略過)。
新機器、換 ACQUA 版本、換介面語言時**一定要跑** —— 視窗的按鈕字、出現時機都可能不一樣。
最後列出的「量測時硬體條件不對」是現場(供電、USB 裝置)要處理的,不是程式錯。

### 5.3b 非阻塞實測(會真的跑一次量測)

```powershell
.\.venv\Scripts\python.exe tools\test_nonblocking.py --guards   # 只驗防呆
.\.venv\Scripts\python.exe tools\test_nonblocking.py            # 完整(含量測)
```

完整版需要先在網頁上連線、開專案、選 DUT、載入測項。它會送出一筆量測,
然後在**量測進行中**狂打唯讀 API 與五個頁面,確認:

- 唯讀 API 全部 3 秒內回應(實際約 0.03 秒)
- 五個頁面都載得動
- 再按執行會立刻被擋下(409),不是卡住
- 中止有效

> 這支是被一個真實破口逼出來的:`/api/mic-power` 原本走工作佇列,
> 量測中會卡滿 20 秒才逾時 —— 整個網頁看起來像當掉。

### 5.3c 硬體現況

```powershell
.\.venv\Scripts\python.exe tools\labcore.py
```

印出麥克風供電、USB Audio Host、目前接線,並檢查「接線用到的通道有沒有供電」。
最後一行寫「供電與接線相符」才正常。

### 5.4 換一個資料庫試試

左欄選另一個資料庫按連線。應該看到:

- 日誌出現「上下文 ... 已作廢 N 項衍生資料」
- 測項清單清空,專案 / DUT 也清空
- 如果這個資料庫以前用過,會自動接回上次的專案與 DUT

這一步在驗**跨資料庫的隔離**。不同資料庫的 `idTreeItem` 必然重疊,
沒隔離乾淨的話會安靜地跑到別的測項 —— 那是最難發現的一種錯。

### 5.5 擺位與機構

擺位怎麼走只存在 MCC;這裡只有擺位**名稱**。測項要哪個擺位由**計畫上的切換點**決定(在計畫詳細頁編輯,
見 `README.md`「擺位」)。新機器上:

1. 網頁側欄的 **⚙ 設定**:填 MCC 那台的區網 IP 與 port(預設 5001);留空就是模擬機構。
   MCC 有設 `API_TOKEN` 的話 Token 填同一個值。按 **Test connection** 確認連得到。
   再把擺位名稱加進清單(要跟 MCC 上的名稱一樣;規則:英文字母、數字、`_`、`-`,不能有空白)。
   存在 `mcc_settings.json`,不進版控。
   換擺位時送 `{setup_id, request_id, report_url}`,MCC 要先實作 `docs/MCC_MOTION_API.md`;
   在那之前可以用 `tools\fake_mcc.py` 當 MCC 測整條路
2. MCC 在別台電腦、又要收 MCC 的回報時:`.env` 設 `ACQUA_WEB_HOST=0.0.0.0` 並重開服務
3. 直接在 ACQUA 按執行**不會**換擺位(舊的 ACQUA 掛鉤已拿掉),要從網頁開跑

---

## 6. 移植時容易踩的坑

| # | 坑 | 症狀 |
|:-:|---|---|
| 1 | Python 不是 32-bit | `Dispatch` 報 class not registered |
| 2 | 忘了 dump TypeLib | pass/fail 判定相反或亂跳 |
| 3 | `server` 用舊機器名 | 連線失敗 |
| 4 | 專案沒有任何 MO | `Index out of range` |
| 5 | 沒插 dongle / 沒授權 | `Dispatch()` 失敗 |
| 6 | 改了 `templates/index.html` 沒重啟 | 看不到變更(Jinja 有快取,`debug=False` 不自動重載) |
| 7 | ACOPT 模組授權不足 | 測項執行時失敗(非程式問題) |

---

## 7. 專案資料夾以外的東西

專案資料夾 `ACQUA Automation/` 裡已經包含程式、文件(`README.md`、這份、
`ACQUA_COM_自動化開發指南.md`、`acqua_scripts/`)、計畫 `plans/` 與擺位 `setups/`。
上一層還有這些,**程式不需要**:

| 檔案 | 要不要帶 |
|---|---|
| `../Acqua3COM.chm` | 不用 —— 2012 年版已過時,而且程式不讀它 |
| `../SMD/` | 不用 —— 官方精靈的副本。程式直接從資料庫讀腳本(`acqua/scriptwiz.py`) |
| `../Example Applications/` | 不用 —— 原廠 VB 範例,純參考 |

**程式碼對這些是零相依**,只有註解裡提到而已。

---

## 8. `.env`:這台機器專屬的值

```powershell
copy .env.example .env
```

`.env` 只放「換一台機器就要改」的東西:後端、SQL Server 與資料庫、帳密、
網頁位址與 port、報告暫存資料夾。天車控制中心(MCC)的位址改在網頁的 ⚙ 設定頁填。
對應表在 `acqua/env.py` 的 `MAPPING`。行為設定(ACQUA 的視窗怎麼處理、哪些測項
需人工、逾時)留在 `config.json`。

優先權:真正的環境變數 > `.env` > `config.json`。沒有 `.env` 也能跑,
那就完全照 `config.json`。`.env` 不進版控。

---

## 附:重建環境的一鍵指令

```powershell
git clone <repo-url> "ACQUA Automation"
cd "ACQUA Automation"
& "C:\Program Files (x86)\Common Files\HEAD shared\Python39\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -c "import struct; print('bits =', struct.calcsize('P')*8)"
copy config.example.json config.json
copy .env.example .env
notepad .env
.\.venv\Scripts\python.exe tools\dump_typelib.py --enums-only
.\.venv\Scripts\python.exe app.py --backend mock
```

---

## 9. 常見狀況

| 現象 | 原因與處理 |
|---|---|
| `Dispatch()` 找不到類別 | ACQUA 沒開,或 ACOPT18 授權 / dongle 沒插 |
| 位元數印出 64 | 用錯 Python。ACQUA 的 TypeLib 只註冊 win32 分支 |
| 「這是 Standards 群組裡的標準範本」 | ACQUA 不允許直接執行範本,要先在 ACQUA 裡複製成實際專案 |
| 換庫後測項還是舊的 | 這是已修掉的 bug。若又出現,跑 `tools/check_context.py` |
| 執行卡在「準備中」不動 | 看 ACQUA 視窗有沒有對話框在等人。網頁上的「擋路視窗」面板也會顯示 |
| `running` 一直是 True 送不出新的一批 | 上一輪可能沒收乾淨。按標頭的「清除殘留」 |
| 「Not ready」視窗說 COM 不通,但 dongle 明明插著 | 幾乎都是它正忙。視窗上會直接寫 `busy: open_project` 之類的,等它跑完就好。真的死掉會寫 `thread not alive` |
| 想收工不想留一個行程佔著 port | 「Not ready」視窗上的 **Stop**(按兩下確認),或 `run stop` |
| 報告產生很久 | 結果多的時候本來就慢(1400+ 筆要好幾分鐘)。ACQUA 是在背景寫檔,不是卡住 |
| 所有 COM 呼叫都失敗(`系統呼叫失敗`) | **先數一下有幾個 `Acqua6.exe`**。兩個實例會搶同一個 COM 註冊,全部失效。全關掉(含 `Acqualyzer`、`MfeControl`)再開一個 |
| 服務起不來但沒有錯誤訊息 | 多半是 port 5000 還被上一個行程佔著,它會拒絕啟動並說明。`run stop` 或砍掉佔用的 PID |
| 量測結果 PASS 但數據明顯不對 | 查麥克風供電:`tools\labcore.py`。訊號接到沒供電的通道上時,ACQUA 照樣回報 PASS |
| 量測中網頁變很慢 | 不該發生。跑 `tools\test_nonblocking.py` 找出是哪支 API 排進了工作佇列 |
