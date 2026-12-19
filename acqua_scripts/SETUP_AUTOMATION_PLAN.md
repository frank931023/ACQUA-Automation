# 讓 ACQUA 自己知道「這個測項要哪個擺位」

> **第二次大工程** ・ 規劃與執行紀錄
> 開始日期 2026-10-16 ・ 狀態(2026-11-18):**網頁驅動的路線完成並真機驗過;ACQUA 直接跑的掛鉤外部半邊驗完,ACQUA 那半邊待使用者在 ACQUA 裡貼上實測**
>
> ⚠️ **2026-12-19 起整個方向改了**:不再用 ACQUA 的 `Setup` 標籤,改成**計畫(Plan)上的切換點**;
> 擺位只存在 MCC,我們只送 `setup_id`。下面大部分內容是標籤版本的歷史紀錄,
> 現行做法看最後的變更紀錄、`README.md` 與 `docs/MCC_MOTION_API.md`。

---

## 這份文件怎麼用

這不是寫完就放著的規劃書,是**一邊做一邊填的工作紀錄**。

每個階段都有「☐ 待做 / 結果:____」的欄位。做完一步就回來把結果寫進去 ——
包含失敗的結果。半年後要回頭查「當初為什麼這樣決定」,靠的就是這些紀錄。

文件分三部分:

| 章節 | 用途 |
|---|---|
| 1–4 | **為什麼做、憑什麼說可行** —— 證據在這裡,不用重查 |
| 5–6 | **怎麼做** —— 依序的步驟,有勾選框 |
| 7–9 | **做完會怎樣、還有什麼沒解決** |

---

## 1. 要解決的問題

### 現況

ACQUA 的 DUT & Measurement Wizard 跑完之後,會依照勾選的條件把專案樹裡
對應的測項打開。那一組測項是**依測試邏輯**組織的 —— 送話、收話、迴音、
不同頻寬、不同音量。

但那組測項**天生橫跨多個物理擺位**:有的要在無響室、有的在殘響室,
收音距離 1.5 m 跟 2.3 m 是不同的桌台位置。

目前的自動化流程被迫這樣處理:

```
擺位 A 的測項  →  存成 plan 1
擺位 B 的測項  →  存成 plan 2
擺位 C 的測項  →  存成 plan 3
                  ↓
            排成執行序列,中間人工移動機構
```

**問題是這個切法不自然。** Wizard 的輸出不是照擺位分的,硬切會把
同一個測試邏輯的測項拆到不同 plan,而且每次 Wizard 的勾選改變,
整套 plan 都要重新切一次。

### 想要的

**一個 plan 從頭跑到尾,擺位自己切換。**

每個測項在 ACQUA 裡就帶著「我需要哪個擺位」的資訊,跑到它之前
機構自動移動到位,移完繼續跑。

---

## 2. 關鍵發現:這個機制已經存在

查證過程中最重要的發現 —— **不需要從零發明,ACQUA 的資料模型本來就支援,
而且你的專案已經在用,只是沒人拿它驅動機構。**

### 2.1 每個測項可以帶自訂標籤

存在 `acqua.TreeItems.AdvancedDescription`(每個測項一欄):

```xml
<Properties>
  <UserDefinedProperties>
    <UserDefinedProperty name="Room">RR</UserDefinedProperty>
    <UserDefinedProperty name="DUTType">SHAR</UserDefinedProperty>
  </UserDefinedProperties>
  <HRTSettings/>
</Properties>
```

在 ACQUA UI 裡叫 **Tags**:專案樹右鍵測項 → `Edit Tags`。
樹的 `Keywords` 欄位打開後可以一眼看完整棵樹的標籤。

**實際使用量:**

| 資料庫 | SMD 總數 | 有標籤 |
|---|---|---|
| `51_MS_Teams_Rev05_SP2` | 4304 | **1858** |
| `ACQUA_auto_v2026Aug` | 1477 | 90 |
| MMD 群組(兩個庫) | 577 / 182 | **0** ← 只標 SMD,不標群組 |

### 2.2 既有標籤本來就在描述物理擺位

這是最關鍵的一點。SP2 已經在用的標籤:

| 標籤 | 值 | 這其實是什麼 |
|---|---|---|
| `Room` | AR (1092) / RR (534) | **無響室 / 殘響室** |
| `DUTType` | SHAR / PERS / SH15 / SH23 | **共享/個人空間、1.5m/2.3m 收音距離** |
| `Position` | P1 / P2 | 擺放位置 |
| `snd_distance` / `rcv_distance` | snd_default / rcv_default | 送收話距離 |
| `UseCase` | E2E / DI / PREP / OL | (測試情境,非擺位) |
| `Export to .wav` | Channel 1, Channel 2 | **會驅動行為** —— 見 2.4 |

**`Room` 和 `DUTType` 就是擺位資訊。** 缺的只是把它接到機構。

### 2.3 ACQUA 原生就有「每測項自帶硬體位置」

不只自訂標籤,`TreeItems` 還有兩個原生欄位:

```
TurningDevices    {"TurningDevices":[{"Angle":"-60","DeviceType":"HRT","GUID":"..."}]}
                  SP2 約 676 個測項設了實際轉盤角度(0/-30/-45/-60/-90/45 度)

HHPSettingName    "STD:Default (0,0,0) rel AHP"
                  222 個測項指向具名的話筒定位器設定
```

**這證明「每個測項帶著自己的硬體位置」是 ACQUA 設計裡本來就有的概念。**
我們要做的事跟它同構,只是對象換成天車/桌台。

> ⚠️ ACQUA 會不會**自動執行** `TurningDevices` 的角度,尚未驗證 ——
> 沒有 HRT 轉盤可以測。如果會,那一塊根本不用我們管。

### 2.4 標籤不只是註記,有些真的會驅動行為

`after_each_measurement.py` 裡:

```python
if Tags.Exists('Export to .wav'):
    ... 匯出 wav ...
```

**所以「標籤 → 腳本讀取 → 做事」這條路是現成的生產模式,不是我們發明的。**

---

## 3. 前提證明

把「推測」跟「查證過」分清楚。以下每一條都有直接證據。

### 3.1 ACQUA 本體改不了,但腳本層可以

| 事實 | 證據 |
|---|---|
| ACQUA 是 Delphi,安裝目錄 **0 個 .py** | 遞迴搜尋 `C:\Program Files (x86)\HEAD Analyzer ACQUA` |
| 內建 Python 3.9.13 + 完整科學計算堆疊 | `C:\Program Files (x86)\Common Files\HEAD shared\Python39` |
| `HEAD` 套件幾乎全是編譯過的 `.pyd` | 不可改,更新會覆蓋 |
| **使用者腳本存在 SQL,共 107 支相異** | `acqua.Files` + `acqua.BinData`(ZIP 壓縮) |

### 3.2 生命週期掛鉤存在且每筆量測都跑

型別 `FT_Script`,四支:

```
before_each_measurement.py      每筆量測前
after_each_measurement.py       每筆量測後
after_canceled_measurement.py   被中止時
OnProjectOpen.py                開專案時
```

全文已解出,放在同資料夾的 `hook_1` ~ `hook_4`。

### 3.3 掛鉤可以擋下量測

`before_each_measurement.py` 的現有程式碼:

```python
if forbidden_char in meas_obj_title:
    raise Exception(f"Invalid Measurement Object name '{meas_obj_title}' ...")
```

**`raise` = 這一筆不會開始,訊息顯示給操作者。** 這是生產中的用法,不是我們推測的。

### 3.4 ⭐ 掛鉤已經在對外呼叫硬體

**這是整個計畫最關鍵的一條證據。**

```
before_each_measurement.py
  from HSL import BGNConfigurator
        ↓
HSL/MeasurementHandlings/BGN/BGNRemote.py
  import socket
  _connect() / _send_command() / disconnect()
        ↓
  背景噪音(BGN)系統 —— 外部硬體
```

**你的量測流程裡,已經有一個掛鉤在用網路控制外部硬體。**
我們要加的只是第二個對象(機構),模式完全相同。

### 3.5 腳本環境的能力

實測 import 結果:

| 模組 | 有 | 用途 |
|---|---|---|
| `requests` | ✅ | HTTP 呼叫我們的服務 |
| `socket` / `urllib` | ✅ | 同上 |
| `tkinter` / `hdpitkinter` | ✅ | 表單 GUI |
| `clr` (pythonnet) | ✅ | WinForms / WPF |
| `webbrowser` | ✅ | 開瀏覽器 |
| **Qt / webview / 3D 引擎** | ❌ | **不能在 ACQUA 裡重做 3D 介面** |

### 3.6 ACQUA 會自動套用 MMD 的硬體設定(但只有接線)

2026-09 實測結論,寫在這裡當前例:

| 一組硬體設定的三塊 | ACQUA 自動處理? |
|---|---|
| `Connections` 接線路由 | ✅ 量測開始套用、結束還原 |
| `MicCardSettings` 麥克風供電 | ❌ 完全不碰 |
| `usbaudio` USB 音訊參數 | ❌ 完全不碰 |

「該用哪組」記在 `MMDSettings` 型別 14(`Hardware_Configuration_Setting`)。

**意義:ACQUA 已經有「測項宣告需求 → 執行時自動滿足」的機制。**
我們要做的是同一個模式,對象換成機構位置。

### 3.7 執行順序由我們控制

我們的 `/api/run` 不是整批丟給 ACQUA,是**逐筆送 `StartSingleMeasurement`**。

```
for 每個測項:
    送出 → 等完成 → 收結果 → 送下一筆
                    ↑ 這個空檔是我們的
```

**所以重新排序、在兩筆之間插入移動,完全不需要動 ACQUA。**

---

## 4. 實測數據:這件事值不值得做

以 `51_MS_Teams_Rev05_SP2` 的 Speakerphone 專案為例(2302 個測項):

```
相異擺位組合                      12–13 種
按專案樹順序跑,擺位變動          41 次
照擺位分組跑,只需切換            11 次
```

假設一次移動兩分鐘:

```
照樹順序    41 × 2 分 ≈ 82 分鐘  純移動時間
照擺位分組  11 × 2 分 ≈ 22 分鐘
```

### 分組會不會拆散相依的測項?

Record → Analy 這類相依在同一個 MMD 內。檢查結果:

```
葉層 MMD(含 2 個以上測項)          134 組
真的含兩種不同擺位的                   8 組(6%)
```

**94% 的測項組本身就是同一個擺位** —— 照組分批安全,只有 8 組要個別處理。

> 📌 **重要規則:沒有標籤 = 沿用當下擺位。**
> 1370 個測項沒有擺位標籤,它們是 prep / stabilize / delay 之類的輔助項。
> 一開始我把「沒標籤」當成一種獨立擺位,算出 283 次切換 —— 那是錯的。

### 要標幾個測項?

**41 個轉折點,不是 2302 個。** 只在擺位改變的那一筆下標籤:

```
測項 001   Setup = RR-SHAR-1.5m     ← 標
測項 002   (不標)                   ← 沿用
   ...
測項 058   Setup = AR-default       ← 標(這裡要換)
```

---

## 5. 目標架構

### 5.0 ⭐ 定案:在 SMD 明確指定擺位名稱

> **這一節經過兩次翻轉,過程寫在下面。結論是回到最初的做法,但現在有數據支撐。**
>
> | 版本 | 做法 | 為什麼改 |
> |---|---|---|
> | 初版 | SMD 加 `Setup = <擺位名稱>` | —— |
> | 修正一 | 改用既有語意標籤 + 對照表 | ACQUA 做不出同步的下拉選單 |
> | **定案** | **回到 `Setup` 標籤** | **語意標籤資訊不足,見 5.0.2** |

#### 5.0.1 為什麼不能在 ACQUA 裡做下拉選單(這部分仍然成立)

| 查證結果 | 影響 |
|---|---|
| ACQUA 的 Tag 編輯器是**自由輸入** | 打錯字會靜默對不上 |
| 沒有「允許值清單」的機制 | DB 裡沒有這種表;`frmKeywordList` 收集的是**這個專案已經用過的值** |
| **腳本不能寫標籤** | `Tags` 只有 `Exists` / `Value`,881 支腳本裡沒有任何 setter |

**所以「ACQUA 裡出現一個同步自網頁的下拉選單」技術上做不到。**
打字是唯一的輸入方式 —— 必須靠驗證來補,見 5.0.3。

實證:`ACQUA_auto_v2026Aug` 裡同時存在 `Position=pos1` 和 `Position=POS1`,
正是自由輸入的典型後果。

#### 5.0.2 ⭐ 為什麼語意標籤不夠用(決定性證據)

曾經考慮「不在 ACQUA 存擺位名稱,改用既有的 `Room` / `DUTType` 等語意標籤
對照到擺位」。**實測推翻了這個想法。**

用 `TurningDevices`(ACQUA 自己存的真實轉盤角度)當檢驗:

| 語意組合 | 測項數 | 底下有幾種轉盤角度 |
|---|---|---|
| `Room=AR` | 1092 | **6** |
| `Room=RR` | 470 | **7** |
| (無語意標籤) | 2634 | **4** |
| `Room=RR DUTType=SHAR` | 40 | 2 |

**涵蓋 97% 測項的三大組合,每一個底下都有多種實際硬體配置。**

Speakerphone 專案的狀態數對比:

```
只看語意標籤              12 種狀態 ・ 41 次切換
+ 定位器 HHPSettingName   13 種     ・ 283 次
+ 轉盤角度               24 種     ・ 720 次   ← 真實硬體狀態數
```

**原因不是資料品質不好,是本質問題:**
語意標籤描述的是**測試條件**(在哪個房間、什麼裝置類型),
不是**物理擺位**。同一個房間、同一種裝置,機構可以擺成好幾種樣子。

> 📌 轉盤角度是 ACQUA 自己的欄位。如果 ACQUA 會自動轉(待驗證,
> 見第 8 節),`Setup` 標籤就不必涵蓋轉盤 —— 狀態數會從 24 降到 13。

#### 5.0.3 打字的四道防線

既然只能打字,就要讓錯誤**早點、大聲地**暴露:

**① 開跑前一次驗完,不要跑到才發現**

```
載入測項 → 收集所有 Setup 標籤 → 全部比對擺位清單
   ⚠️ 3 個測項的擺位找不到:
      「RR-共享-1.5」  → 最接近:「RR-共享-1.5m」
      「AR default」   → 最接近:「AR-default」
      「pos1」         → 沒有相近的
   [ 修正後重試 ]  [ 仍要執行 ]
```

跑了兩小時才卡住最糟,所以**最晚不能晚於按下執行的那一刻**。

⚠️ 選「仍要執行」是允許的(見第 8 節的決定),但那些測項會在
**當下的位置**量測 —— 數據可能是錯的。所以防線 ⑤ 不是選配。

**② 模糊比對給建議** —— 差一個字的直接指出最接近的是哪個。

**③ ACQUA 自己會幫一點忙** —— 同一個專案第一次打完之後,那個值會出現在
keyword 清單裡,後面的測項可以挑。**打錯風險集中在每個專案的第一次。**

**④ 網頁改擺位名稱時要擋** —— 這是最大的隱患。改名會讓所有指向它的標籤
失效,而且沒有任何跡象。改名前要查「有幾個測項用這個名字」並警告。
另外需要一支定期跑的同步檢查工具。

**⑤ ⭐ 找不到擺位時,警告要活到最後**

這是「不移動、跳通知、繼續測」這個決定的**必要配套**。

無人值守時沒有人看得到執行中的通知 —— 按下執行就走人了。
一個沒人看到的 toast 等於沒有警告。所以:

```
執行中     找不到擺位 → 不移動滑軌 → 記一筆 → 繼續
                                       ↓
結果紀錄   那幾筆標記「擺位未套用:<名稱>(找不到)」
                                       ↓
跑完摘要   ⚠️ 342 筆完成,其中 12 筆未套用指定擺位
              這些結果可能是在錯誤的位置量到的
              [ 看是哪幾筆 ]
                                       ↓
Word 報告  同樣要帶這個標記(不然交出去的報告看不出問題)
```

**判斷標準:跑完回來只看最後的摘要,要能看出哪幾筆有疑慮。**

> **已實作(2026-10-30)**,見第 2 階段清單。
> 一處要修正原本的設計:Word 報告是 ACQUA 自己產的,內容改不了 ——
> 所以改成另存時在報告隔壁寫一份 `<報告名>.擺位警告.txt`,
> 讓警告跟著檔案一起交出去。

#### 5.0.4 讀取規則(定案 2026-10-16,2026-11-17 加上資料夾繼承)

**只看 `Setup` 標籤的名稱,其他一律不碰。**

```
1. 測項自己有 Setup                     → 用自己的
2. 沒有 → 看同一個資料夾的其他測項:
      只出現一種擺位                    → 用它
      出現兩種以上                      → 不猜,記一筆
      一個都沒有                        → 再往上一層資料夾,同樣規則
3. 一路到專案根部都沒有                 → 沿用當下擺位

名稱找不到對應的擺位                    → 不移動,記一筆,繼續跑
```

**為什麼繼承是看「同資料夾的其他測項」:** ACQUA 介面**不能對資料夾加
標籤**(使用者 2026-11-17 實測)。資料庫也證實:SP2 標了 1858 個測項,
577 個資料夾一個都沒標。所以讓資料夾裡標了的那幾筆代表這個資料夾 ——
實際效果是**每個資料夾標一筆就夠**。那 6% 擺位混雜的資料夾,規則 2
不會亂猜,會要你個別標。

**為什麼不是「沿用上一筆」(照順序往前找):** 順序一變結果就安靜地跟著變,
有人在 ACQUA 裡拖動測項,擺位就換了。用資料夾判斷只跟「在哪個資料夾」有關。

實作:`acqua/setuptags.py` 的 `resolve()`(一次讀整棵專案樹)。
測試:`tools/test_setupflow.py` 第 6 節,每條規則一個案例。

- ACQUA 既有的 `Room` / `DUTType` / `Position` / `TurningDevices` /
  `HHPSettingName` **全部原封不動**,不讀取、不推論、不影響擺位判斷
- 擺位名稱是獨立的一層,跟那些標籤沒有關係

語意標籤唯一的用途是**第 1 階段的盤點工具**拿來建議「哪些測項可能該標」,
人工確認後才下 —— 不參與執行期的任何決策。

---

#### (以下為修正一的紀錄,已不採用,保留以免重走冤枉路)

初版規劃是「在 SMD 加 `Setup = <擺位名稱>` 標籤」。曾經因為下列理由推翻 ——
但 5.0.2 的證據顯示替代方案行不通,所以又改了回來。

#### 為什麼不行

| 查證結果 | 影響 |
|---|---|
| ACQUA 的 Tag 編輯器是**自由輸入** | 打錯字會靜默對不上 |
| 沒有「允許值清單」的機制 | DB 裡沒有這種表;`frmKeywordList` 收集的是**這個專案已經用過的值** |
| **腳本不能寫標籤** | `Tags` 只有 `Exists` / `Value`,881 支腳本裡沒有任何 setter |

**所以「ACQUA 裡出現一個同步自網頁的下拉選單」技術上做不到。**

實證:`ACQUA_auto_v2026Aug` 裡同時存在 `Position=pos1` 和 `Position=POS1` ——
大小寫不一致,正是自由輸入的典型後果。

#### 改成:用既有的語意標籤 + 我們這端的對照表

```
ACQUA 端(完全不動)                   我們這端(網頁下拉選單)
──────────────────                   ──────────────────────
Room=AR                        →     [ AR-default       ▾ ]
Room=RR                        →     [ RR-default       ▾ ]
Room=RR DUTType=SHAR           →     [ RR-共享-1.5m     ▾ ]
Room=RR DUTType=SHAR Position=P1 →   [ RR-共享-P1       ▾ ]
DUTType=SH15 / SH23 / SH35 / SH45 →  [ 收音 1.5/2.3/... ▾ ]
```

**對照表的規模(實測):**

| 資料庫 | 已標語意標籤的測項 | 相異組合 |
|---|---|---|
| `51_MS_Teams_Rev05_SP2` | 1670 | **12** |
| `51_MS_Teams_Rev05_SP3` | 1670 | **12** |
| `ACQUA_auto_v2026Aug` | 90 | 5 |

12 列的對照表,不是 2302 筆標籤。

#### 這樣解決了什麼

| 需求 | 怎麼滿足 |
|---|---|
| 網頁新增擺位,ACQUA 要跟得上 | **ACQUA 根本不需要知道** —— 新增後在網頁改對應即可 |
| 要下拉選單,不要打字 | 下拉在**網頁**上,那裡本來就有完整的擺位清單 |
| 不能打錯字 | 語意標籤由測試標準定義、已經存在,不是我們輸入的 |
| 擺位改名 | 我們這端用 id 對應、顯示名稱,改名不影響 |
| **認證專案** | **一個標籤都不用加** —— 1670 個已經標好了 |

#### `Setup` 標籤降級成「例外覆寫」

語意標籤無法表達的個案才用,例如:
- 第 4 節那 8 組真混合的 MMD
- 臨時的一次性擺位

讀取時的優先順序:

```
1. 這個測項有 Setup 標籤        → 直接用(覆寫)
2. 語意標籤組合命中對照表        → 用對照表的擺位
3. 都沒有                       → 沿用當下擺位
```

---

```
┌─ 資訊來源 ─────────────────────────────────────────┐
│  主要:既有語意標籤 Room / DUTType / Position …      │
│        + 我們這端的對照表(網頁下拉選單維護)          │
│  例外:SMD 的 Setup 標籤(覆寫用,少數個案)           │
│  都存在 acqua.TreeItems.AdvancedDescription         │
└───────────────┬────────────────────────────────────┘
                │
        ┌───────┴────────┐
        ↓                ↓
┌───────────────┐  ┌──────────────────┐
│ 外部執行器     │  │ ACQUA 掛鉤        │
│ (效率)        │  │ (正確性)         │
├───────────────┤  ├──────────────────┤
│ 讀標籤         │  │ 每筆量測前觸發     │
│ 照擺位分組     │  │ 讀這筆的 Setup    │
│ 11 次而非 41   │  │ 比對實際位置       │
│ 批與批之間移動 │  │ 不符 → 移動或記錄  │
└───────────────┘  └──────────────────┘
         ↓                  ↓
     POST /api/room/apply  ← 同一支 API
                ↓
         crane.py → Raspberry Pi → 機構
```

### 為什麼兩個都要

**外部執行器是效率,掛鉤是正確性。**

| | 只有外部執行器 | 加上掛鉤 |
|---|---|---|
| 從我們的網頁跑 | ✅ 正確且有分組最佳化 | ✅ 同上 |
| 有人直接在 ACQUA UI 按執行 | ❌ 擺位錯了照樣跑完 | ✅ 掛鉤補上移動 |
| 外部執行器有 bug 漏移動 | ❌ 靜默產生廢資料 | ✅ 掛鉤補上移動 |

這跟 9 月測出來的「麥克風供電設錯照樣回報 PASS」是同一類問題 ——
**量測系統不會告訴你物理條件錯了。** 掛鉤是唯一能擋在量測真正開始前的位置。

> 💡 我一度以為「掛鉤只能照樹的順序跑所以效率差」—— **那是錯的**。
> 順序是外部執行器決定的,掛鉤只是被動接收。兩者不衝突。

### 3D 介面能不能做進 ACQUA?

**不能重做,但可以叫出來。**

ACQUA 的 Python 沒有 Qt / webview / 3D 引擎,畫不了 WebGL 場景。
但腳本可以:

```python
import webbrowser
webbrowser.open('http://127.0.0.1:5000/soundproofroom')
```

一行,把現成的 3D 頁叫出來,而且永遠跟網頁版同步。
**不建議在 ACQUA 裡重做一套。**

---

## 6. 開發步驟

> 做完一步回來填結果。**失敗的結果一樣要寫** —— 那才是最有價值的紀錄。

### 第 0 階段:先炸掉最大的風險 🔴 最優先

目的:**在投入任何開發之前,確認掛鉤架構可行。**
如果 0.2 不過,整個設計要改(掛鉤改成只檢查不移動)。

估計半天。全部在 `ACQUA_auto_v2026Aug` 的實驗專案上做,**不碰認證專案**。

#### 0.1 建立實驗場
- ☑ **改用 `AUTOMATION_TEST_0806`** —— 完成 2026-11-16

  不複製專案了,直接用現成的測試庫:5 個專案(test1…test5)、3 個 SMD。
  比「10–20 個測項」小很多,但**夠用**,而且是一個真的空庫,
  搞砸了也沒有任何東西會壞。

  ```
  test1  #11 Info HEAD acoustics Rotating Reflector (HRR I)  type 34
         #13 New Python Script SMD                           type 43
         MO:MO1 / New Measurement Object
  test2  #12 Volume Control                                  type 34
  ```
- ☐ 確認它有 `before_each_measurement.py`(沒有的話要先建)
- 結果:第 ①② 段已在這個庫上驗完(見 0.4 與第 3 階段)

#### 0.2 ⚠️ 掛鉤能阻塞幾分鐘嗎
BGN 的指令是毫秒級,移動機構是**分鐘級**。ACQUA 可能有逾時。

- ☐ 在掛鉤最前面加 `import time; time.sleep(180)`
- ☐ 跑一筆 Record 測項
- ☐ 觀察:ACQUA 撐得住嗎?我們的網頁顯示什麼?心跳有沒有被誤判成死掉?
- 結果:________________________________________________
- **如果失敗** → 掛鉤改成非阻塞:只檢查、不符就 `raise`,移動交給外部執行器

#### 0.3 `raise` 在逐項模式下回報成什麼
- ☐ 掛鉤改成無條件 `raise Exception("setup test")`
- ☐ 跑一筆,記錄:我們收到的狀態碼是?UI 訊息看得懂嗎?
- 結果:________________________________________________

#### 0.4 UI 改標籤後,我們讀得到嗎  ✅ **完成 2026-11-16**
- ☑ 在 ACQUA UI 給三個測項加 `Setup`(使用者手動加,不是程式寫的)
- ☑ 用 SQL 查 `AdvancedDescription`,確認格式與讀取
- 結果:**讀得到,格式跟我們的 regex 預期完全一致。**

  ```xml
  <Properties><UserDefinedProperties>
    <UserDefinedProperty name="Setup">location1</UserDefinedProperty>
  </UserDefinedProperties></Properties>
  ```

  當時的 `setuptags.read_setup_tags()` 直接回 `{11: 'location1', 12: 'location2',
  13: 'location1'}` —— 不是看原始 SQL,是走我們正式的讀取程式。
  (加上資料夾繼承之後換成 `setuptags.load_tree()` + `resolve()`。)

  順帶確認:標籤之前是空的 `<Properties/>`,加一個標籤就長出
  `<UserDefinedProperties>` 這層。空庫也不用特別處理。

#### 0.4b ⭐ 為什麼標籤只能手動加(2026-11-16 實測)

**COM 完全沒有辦法讀寫 SMD 的標籤。** 這條要寫死在這裡,免得以後又去試:

```
整個 Acqua3 型別庫 17 個型別,沒有任何 SMD / TreeItem 物件。
有 UpdateProperty 的只有 ProjectGroup / Project / MeasurementObject 三層。

FindFirstSMD('Info')   -> 11      ← 回的是 int(row id),不是物件
FindFirstSMD('Python') -> 13
FindFirstSMD('')       -> -1      ← 空字串不等於「全部」(舊紀錄再次確認)
對回傳值取 RowID / QueryProperty / UpdateProperty 全部 AttributeError
```

所以加標籤只有兩條路:**ACQUA UI 手動**(正規),或**直接寫 SQL**
(違反本專案「絕不寫 ACQUA 資料庫」的原則,僅測試庫可考慮)。

附帶再次確認:`idTreeItem == SMDRowID`(#11、#13 都對上)。

#### 0.4c ⭐ 掛鉤在 ACQUA 裡拿得到什麼(2026-11-17,讀型別庫)

HEAD 安裝目錄有 `ACQUALyzerScripting.tlb` —— **腳本介面**的型別庫,
掛鉤裡用的 `Smd` / `Tags` 就定義在這裡(跟 COM 的 Acqua3 型別庫是兩回事):

```
ISmd   Title / Path / SMDType / Filename / Namespace / LoopNumber ...
       ResultComment(可寫)  Cancel / CancelMsg / CancelSilently(可寫)
       → 沒有 row id
ITags  Count / Names / Values / ValueFromIndex / IndexOfName
       → 只有這一筆自己的標籤,沒有任何往上找的功能
```

對掛鉤這條路(ACQUA 直接跑)的影響:

| 問題 | 結論 |
|---|---|
| 掛鉤能自己做資料夾繼承嗎 | 不能 —— `Tags` 只看得到自己。要問服務 |
| 掛鉤能告訴服務「我是哪一筆」嗎 | 不行:(路徑 + 標題)約一成撞名 |
| 能告訴服務「我在哪個資料夾」嗎 | **可以**:裝有測項的資料夾路徑,兩個主力庫都 0 重複 |
| ⚠️ 但 | SP2 有**同名的專案**(proj 1 與 4 都叫 `... - Handset`),光靠路徑分不出是哪一個 |

所以掛鉤端的繼承要等 `Smd.Path` 的實際格式(診斷掛鉤
`HOOK_diagnose_smd.py`)—— 看它帶不帶得出資料庫或專案的身分
(`Filename` / `Namespace` 也印出來比對)。在那之前掛鉤維持原樣:
自己沒標就沿用當下。網頁跑的那條路**已經有繼承**,因為它知道 row id。

兩個額外收穫,之後要驗:
- **`ResultComment` 可寫** —— 掛鉤可以把「擺位未套用」寫進 ACQUA 自己的
  量測結果。如果 ACQUA 的 Word 報告帶得出這個欄位,「報告改不了只好
  放 .txt」的限制就解決了
- **`Cancel` / `CancelSilently` 可寫** —— 不必 `raise` 就能乾淨地取消一筆
  (0.3 的答案可能就在這裡)

#### 0.5 腳本編輯流程
- ☐ 用 ACQUA 的編輯器改一支腳本並存檔
- ☐ 確認:DB 的 `BinData` / `FileSize` / `CRCValue` / `ChangeDate` 有更新
- ☐ 確認:`C:\ACQUA_Files\File_Cache\` 的副本有同步
- 結果:________________________________________________

---

### 第 1 階段:唯讀盤點(零風險)  ✅ **完成 2026-10-16**

- ☑ 工具 `tools/setup_inventory.py` —— 唯讀,不需要服務在跑
- ☑ 支援三種模式:`--project` 整個專案 ・ `--plan` 單一計畫 ・ `--json`
- ☑ 2026-11-18 改寫:判斷規則改用執行時同一份 `setuptags.resolve()`(含資料夾
  繼承),不再自己寫一份;加 `--project-id` —— 同一個庫裡可能有同名專案
  (SP2 的 proj 1 與 4 都叫 `MS Teams v5 Rev05 SP2 - Handset`),用標題找到
  不只一個時列出 id 要人指定,不會把兩棵樹混在一起
- ☑ `--suggest` 輸出轉折點清單(= 之後要標籤的候選)
- ☑ 名稱對不上時給模糊比對建議(防線 ②)
- ☑ 列出同一 MMD 內標了多個擺位的群組
- ☐ 決定擺位命名規則(見第 8 節)—— **還沒決定**

**執行結果:**

```
ZoomRooms_v2020Oct_v1              1477 個測項,已標 0,建議轉折點 42 個
MS Teams SP2 - Speakerphone        2302 個測項,已標 0,建議轉折點 41 個
計畫 20260821-163928-c34d           226 個測項,已標 0

存好的擺位 3 個:0915-1 ・ monday ・ math  （都是隨手取的測試名稱)
```

**目前狀態:沒有任何測項標了 `Setup`**,所以擺位不會自動切換 ——
全程沿用當下位置。這是預期的,標籤還沒開始下。

**工具怎麼用:**

```bash
.venv\Scripts\python.exe tools\setup_inventory.py --project "專案標題" [--db 資料庫]
.venv\Scripts\python.exe tools\setup_inventory.py --project "專案標題" --suggest
.venv\Scripts\python.exe tools\setup_inventory.py --project-id 6 --db 資料庫
.venv\Scripts\python.exe tools\setup_inventory.py --plan <計畫 id>
```

**設計上的一個取捨:** 建議轉折點用的是既有語意標籤(`Room` / `DUTType` /
`Position`)。那些標籤**不足以決定擺位**(5.0.2 已證明),但拿來
**圈出「這裡換場景了」的位置**夠用 —— 把 2302 個測項縮到 41 個候選。
人看那 41 個,決定要標什麼名字。**這是建議,不是自動化。**

---

### 第 2 階段:標籤 + 驗證(只動自己的庫)

見 5.0 —— 在 SMD 明確指定擺位名稱,靠驗證補打字的不足。

- ☐ 先定義擺位命名規則(見第 8 節),確定之後才開始標
- ☐ 在實驗專案照第 1 階段的清單加 `Setup` 標籤
- ☑ **驗證(防線 ①②)** —— `/acqua/api/setup-check`,**完成 2026-11-17**

  收集這批的標籤(含資料夾繼承)→ 比對存好的擺位 → 回報:
  幾筆自己標 / 幾筆繼承 / 幾筆沒有、**找不到的名稱附最接近的建議**、
  判斷不出來的(資料夾混雜)、會切換幾次。

  兩種問法:`{row_ids, ctx}`(剛勾的那幾筆)或 `{plan_id}`(存好的計畫)。
  依 ctx 判斷而不是目前開著的專案 —— 序列裡的計畫可能在別的資料庫,
  開跑前就要能查。純 SQL,不排 COM 佇列,量測中也能回應。

- ☑ **接進開跑前的畫面** —— **警告但不擋**,**完成 2026-11-17**

  ```
  單批頁   「為這一批命名」視窗裡多一塊檢查結果,看完再按 Run
  序列頁   每一步的說明行直接顯示(setup: location1 · 2 problem(s)),
          按 Details 看完整清單 —— 按 Run 之前就看得到,不用多一個視窗
  ```

  畫法放在共用的 `_ui.html`(`setupCheckHtml()`),兩頁一份。

- ☑ **網頁不再幫每個計畫配擺位** —— **完成 2026-11-17**

  拿掉的:計畫的 setup 下拉選單、「沒設擺位」提醒、步驟之間那 5 秒的
  「Moving to new setup」、`testplans.py` 的 `setup` 欄位(舊檔讀到就丟掉,
  下次存檔自然消失)。plans.html 少了 169 行。

  理由:① 那段移動是**寫死的假動作**,從來沒移動過任何東西;
  ② 跟標籤是兩個來源,會打架(計畫說 A、標籤說 B,機構先移 A 再移 B);
  ③ 標籤從 ACQUA 直接跑也讀得到,計畫上的設定只有網頁看得到。

  擺位清單(`/setups`)與 3D 頁保留 —— 標籤的名稱要對得上那裡存的擺位。
- ☑ **結果標記(防線 ⑤)** —— **完成 2026-10-30**

  標記焊在結果那一筆上(`results[].setup_warn`),不是讓畫面去 join。
  理由:它要跟著 `runs/current.json`、跟著 CSV 一起活下來,而且擺位是
  **送出前**判斷的 —— 記結果的時候那筆警告一定已經存在。

  `state.add_result()` 改成回傳剛記下的那一筆,呼叫端拿它去寫 runlog,
  所以「這筆有沒有疑慮」只查一次、只有一份答案。

  `state.setup_not_applied` 是唯一的那份清單。原本 `app.py` 另外又存了
  一份 `_setup_plan["not_applied"]` —— 兩份就有兩個要清的地方,清漏一邊
  會把上一輪的警告蓋到這一輪的結果上,所以砍掉了。

- ☑ **跑完摘要(防線 ⑤)** —— **完成 2026-10-30**

  ```
  summary.setup_warn            摘要直接數得出疑慮筆數
  === 結束:N PASS / M FAIL ・ ⚠️ K 筆擺位未套用 ===
  跑完再列一次清單(最多 20 筆)   backend_base.log_setup_warnings()
  執行畫面 / 統計區 / 紀錄明細      橘色警告框,沒疑慮就整塊隱藏
  瀏覽器通知                     「3 pass / 0 fail — ⚠️ 2 without the
                                 required setup」
  ```

  紀錄明細裡獨立一區,**不併進狀態碼分組** —— 一筆可以同時 PASS 又可疑,
  那是兩件不同的事。

  序列(plans.html)每一步都會清掉 `summary` 與 `setup_not_applied`,
  所以每一步跑完當下就把疑慮抄進 `stepResults`,跑完的摘要才是整個序列的
  加總,不是最後一步的數字。

- ☑ **Word 報告(防線 ⑤)** —— **完成 2026-10-30**

  報告是 ACQUA 用 `CreateReportForMO` 自己產的,**我們改不了它的內容**。
  所以改成讓警告跟著檔案走:另存時在報告隔壁寫一份同名的
  `<報告名>.擺位警告.txt`(UTF-8 with BOM,Excel 直接開得開),
  列出 row_id / 指定擺位 / 原因 / 測項。沒有疑慮就不產生這個檔。

  `/api/report/save` 回傳 `setup_note`(檔名)讓前端可以提。

- ☑ **端對端測試** —— `tools/test_setupflow.py`,**完成 2026-10-30**

  23 項,用模擬後端跑,不需要 ACQUA / 資料庫 / 機構。
  這條鏈跨 5 個檔(setuptags / app / backend / state / runlog),
  每一段單獨看都對,串起來漏一處就變成「靜默產生可能錯誤的數據」。

  涵蓋:讀取規則三條、鉤子不中斷整批、標記活到結果與 runlog、
  乾淨的一輪不該出現警告、**上一輪的警告不會跟到這一輪**。

- ☐ **同步檢查工具(防線 ④)**:列出整個資料庫的 `Setup` 標籤
      vs 實際擺位,兩邊對不上的都列出來
- ☐ 網頁:擺位改名前先查有幾個測項指著它,警告
- ◐ 執行器:開跑前顯示「這批會切換 N 次擺位,預估移動 M 分鐘」(只顯示)
      —— 切換次數已經顯示在開跑前檢查裡;**預估分鐘還沒做**
      (要等真機的移動速度,mock 的數字沒有參考價值)
- 結果:________________________________________________

---

### 第 3 階段:外部執行器驅動(機構仍是 mock)

- ☑ 新增 `/api/room/current` —— **完成 2026-10-16**

  比對目前每根軸的位置與每個存好的擺位,全部落在容差內就算命中。
  容差:線性軸 1 cm、旋轉軸 1 度 —— 要求完全相等的話永遠不會命中,
  每一筆都會白跑一次移動。

  回傳 `setup` / `setup_id` / `estimated`(位置是不是推估的)/
  `moving` / `closest`(最接近的三個與差距)。

  實測:套用 `monday` 之後正確回報 `setup=monday`,
  移動過程中可看到逼近(0.64 → 0.19 → 0.0)。
- ☑ 執行器:照擺位分組排序,但不拆 MMD —— **完成 2026-10-30**

  `acqua/setuptags.py`:`group_by_setup()` 以 MMD 群組為單位排序,
  群組的擺位取「裡面第一個有標籤的」,群組內原本的順序完全保留。
  不能拆的理由:群組裡常常是「錄音 → 分析」,分析要讀錄音的結果。

  **加了一道保險 `reorder_if_better()`。** 單元測試踩到真問題:
  `[10,11,12,20,21,30,31]` 重排之後切換次數從 **3 變成 4** ——
  群組 A 裡面同時有兩個擺位(實測約 6% 的群組是這樣),不管排到哪裡
  群組內部還是要切換。現在兩種順序都算一次,誰少用誰,相同就維持原順序。

  實測:混合群組 3 → 3(不重排,正確);乾淨分組 6 → 2(照常優化)。

- ☑ 逐項迴圈:下一筆擺位不同 → 移動 → 等 → 再送 —— **完成 2026-10-30**

  `backend_base.before_item` 鉤子,由 `app.py` 掛上
  `SetupCoordinator.before_item()`(`acqua/setupcoord.py`;2026-11-18 從
  `app.py` 的 `_ensure_setup_before_item()` 抽出來)。兩個後端都走
  `run_before_item()`,保險只寫一份。模擬後端也會跑這個鉤子 ——
  不然整條擺位流程只能上真機才驗得到。

  鉤子**不丟例外**:擺位有問題的代價是一筆數據可疑,
  拖垮整批的代價是幾小時白跑。

  四種不套用的情況都記一筆繼續跑:沒有機構橋接 / 找不到這個擺位 /
  移動逾時(`setup_controller.move_timeout_sec`,預設 900 秒)/
  移動完成但位置對不上。

- ~~機構 mock,所以實際行為是「跳出來叫人手動移、等按確認」~~ —— 不做了(2026-11-17):模擬機構本身就會照標稱速度「移動」,整條流程不用人介入就能驗;原本步驟之間那段假的「Moving to new setup」也一起拿掉
- ☑ ⭐ **用真的 `Setup` 標籤跑完一輪** —— **完成 2026-11-16**

  `AUTOMATION_TEST_0806` / test1,#11 與 #13 都標 `location1`:

  ```
  擺位:2 筆有指定 ・ 會切換 1 次 ・ 用到 location1
  [1/2] Info HEAD acoustics Rotating Reflector (HRR I)
        移動到擺位「location1」…
        已就位:「location1」
        → PASS(Done)
  [2/2] New Python Script SMD          ← 同一個擺位,**沒有重複移動**
        → PASS(Done)
  === 結束:2 PASS / 0 FAIL ===
  ```

  順帶驗到 winwatch 自動關掉 SMDType 34 的 Info 說明視窗 ——
  不然這一筆會卡住等人按確定。

- 結果:第 3 階段的執行器部分完成,加上上面這一輪真標籤實測。
  測試(2026-11-18 現況):
      `tools/test_setupflow.py`   41 項,**跑的是真的** setuptags + setupcoord +
                                  RoomSetups + 模擬後端,只有機構與測項樹是假的
                                  (之前是另寫一份同規則的鉤子來測 —— 規則改了
                                  測試也不會發現,已換掉)
      `tools/test_hook_bridge.py` 15 項,用服務上任意兩個位置不同的擺位
      `tools/check_ui.py` 第 K 節  接線與結構檢查

  改寫 test_setupflow 時順帶抓到一個真 bug:`RoomSetups._new_id()` 的尾碼是
  毫秒數,同一毫秒存兩個擺位會拿到同一個 id,第二個靜靜蓋掉第一個。
  已改成隨機尾碼並確認檔名沒被用過。

#### ⚠️ 這一輪抓到的 bug(2026-11-16)

**第一次跑的時候,移動其實 51 秒就到位了,卻被誤報「移動逾時」,
而且每一筆要白等滿 900 秒。**

根因:`crane` 的作業跑完**不會被清掉**,它留在那裡當紀錄,只是
`state` 從 `running` 變成 `done`。但兩處後端程式在等 `job` 變成 `None`:

```python
while time.time() < deadline:
    if not (bridge.snapshot().get("job")):   # ← 永遠等不到
        break
```

影響兩個地方:
- `_ensure_setup_before_item()`(現在是 `SetupCoordinator._move_to()`)—— 每一筆誤報未套用,整批多花 900 秒/筆
- `/api/room/current` 的 `moving` —— 第一次移動之後**永遠**回報移動中

`crane` 本來就有一支寫對的 `busy()`(`state in ("running","aborting")`),
3D 前端每一處也都用對了 —— 只有後端這兩處漏掉。兩處都改成用 `busy()`,
並加了回歸檢查。

> **教訓:同一個判斷有兩種寫法時,錯的那個不會報錯,只會默默多等。**
> 這正是「用真資料跑一次」才抓得到的東西 —— 單元測試全綠。

> **到這裡「一個 plan 跨多個 setup」就成立了** —— 只是移動還要人。

---

### 第 4 階段:掛鉤安全網

- ☑ **掛鉤程式寫好了** —— `acqua_scripts/HOOK_setup_bridge.py`,2026-11-16

  ⚠️ 那支**不是**匯出的副本,是要**貼進 ACQUA 腳本編輯器**的新程式。
  放在那個資料夾只是方便 review。

  三條規則都照 5.0.4 實作,而且**完全不 raise**。
  改用 `urllib` 而不是 `requests` —— 兩個在 ACQUA 環境都有(§3.5),
  但 urllib 是標準庫,少一個「換台機器就可能不見」的相依。

- ☑ **外部那半邊已驗完** —— `tools/test_hook_bridge.py`,15 項全過

  做法:把 `ACQUAlyzer` 的 `Tags` / `Smd` 換成假的,**掛鉤本身一行都不改**
  地跑。所以驗到的是真正會在 ACQUA 裡跑的那段程式:

  ```
  1. 沒有 Setup 標籤      -> 不移動也不回報、不印多餘訊息
  2. 擺位找得到           -> 真的移到 location2、回報已就位
  3. 已經在位置上         -> 認得出來,不白跑一次移動
  4. 擺位找不到           -> 不移動、記一筆、機構沒亂動、不丟例外
  5. 服務連不上           -> 不丟例外,訊息講得出是連不上
  ```

- ☑ 補上 `/api/room/not-applied` 端點(掛鉤回報用,**不排 COM 佇列**)
- ☑ `/api/room/apply` 改成也收 `setup_name` —— 標籤存的是名稱,
      不該逼掛鉤自己去查一次 id
- ☐ 🔴 **ACQUA 那半邊:掛鉤能不能卡住幾分鐘**(= 0.2,仍然是唯一的硬未知)
      腳本裡有 `SELFTEST_SLEEP` 可以直接用,**10 → 60 → 180 分段加**
- ☐ 貼進實驗專案的 `before_each_measurement.py`
- ☐ 測試:繞過網頁直接從 ACQUA UI 跑,確認擺位會被處理
- 結果:外部半邊 15/15 通過;ACQUA 半邊還沒測。

原始草稿(已被 `HOOK_setup_bridge.py` 取代,保留當對照):

```python
import requests
from ACQUAlyzer import Tags, Smd

SERVICE = "http://127.0.0.1:5000"

def ensure_setup():
    if not Tags.Exists("Setup"):
        return                          # 沒標 = 沿用當下
    want = Tags.Value("Setup")

    # ⚠️ 這裡**不 raise**。第 8 節決定:找不到擺位就不移動、記一筆、繼續。
    #    中斷整晚的批次代價太高,一個打錯的名稱不該讓整批作廢。
    #    代價是那幾筆會在當下的位置量測 —— 所以一定要記錄下來(防線 ⑤)。
    try:
        now = requests.get(f"{SERVICE}/api/room/current", timeout=10).json()
        if now.get("setup") == want:
            return                          # 已經在位置上

        r = requests.post(f"{SERVICE}/api/room/apply",
                          json={"setup_name": want}, timeout=900).json()
        if r.get("ok"):
            return
        note = r.get("error") or "unknown"
    except Exception as exc:
        note = str(exc)

    # 移動失敗 -> 告訴服務記一筆,讓它出現在跑完的摘要與報告裡。
    # 只在 ACQUA 視窗印訊息是不夠的:無人值守時沒有人看得到。
    try:
        requests.post(f"{SERVICE}/api/room/not-applied",
                      json={"smd": Smd.Title, "wanted": want, "reason": note},
                      timeout=10)
    except Exception:
        pass                                # 連記錄都失敗就算了,不能擋住量測
```

---

### 第 5 階段:接真機構

- ☐ Raspberry Pi 的 HTTP 介面
- ☐ `crane.py` 從 mock 切成 http(`ACQUA_SETUP_CONTROLLER` 環境變數,介面已預留)
- ☐ `movingToSetup()` 從假的五秒改成真的等待就位
- ☐ 安全:移動前確認房間無人;移動中無法中止個別軸(韌體沒有中止指令)
- 結果:________________________________________________

---

### 第 6 階段:認證專案(最後,要先問人)

- ☐ 確認「新增 Tag」不影響 MS Teams 認證效力
- ☐ 確認後才在 SP2 / SP3 加標籤
- 結果:________________________________________________

---

## 7. 預期成果

### 做完第 3 階段

- 一個 plan 可以橫跨多個擺位,不必再為了擺位把 Wizard 的輸出硬切
- 開跑前就知道「這批會切換幾次、大概多久」
- 移動還是人工,但**時機與順序由系統決定**,不會漏

### 做完第 5 階段

- 按下執行後真的可以走人,機構自己移動
- 移動次數從 41 降到 11(約 60 分鐘的節省,每批)

### 做完第 4 階段(安全性,獨立於上面)

- 不管誰啟動的,擺位不對就不會開始量測
- 消除「物理條件錯了但回報 PASS」這類最難查的錯誤

---

## 8. 仍有疑慮 / 待決定

### 🔴 硬阻塞

**機構控制完全沒做。** `crane.py` 現在回的是模擬位置,
`movingToSetup()` 是固定五秒的假動作。在 Raspberry Pi 那端做好之前,
第 3、4 階段都只能到「算出來、叫人手動移」。

### ⚠️ 技術未知(第 0 階段要驗證)

| | 為什麼擔心 |
|---|---|
| 掛鉤能不能阻塞數分鐘 | BGN 指令是毫秒級,沒有先例 |
| `raise` 在逐項模式的表現 | 會變成哪個狀態碼?訊息傳得到前端嗎 |
| UI 編輯是否正確回寫 | 從沒實際改過 |
| `TurningDevices` 是否自動執行 | 沒有 HRT 轉盤可測 |

### 🤔 要你決定

**擺位命名規則。** 🔴 **這個要先定,而且定了就不要改。**

名稱會被打進 ACQUA 的標籤裡,改名會讓所有指向它的標籤靜默失效(見 5.0.3 ④)。
目前只有 `monday`、`0915-1` 兩個擺位,沒有規則。

建議用「可讀 + 可推」的結構,例如:

```
<房間>-<裝置類型>-<距離/位置>
   RR-SHAR-1.5m      殘響室、共享空間、1.5 公尺
   AR-default        無響室、預設
   RR-SHAR-P1        殘響室、共享空間、位置 1
```

要考慮的:**要不要把轉盤角度編進名稱**(例如 `RR-SHAR-1.5m-45deg`)。
取決於 ACQUA 會不會自動轉轉盤 —— 那是第 0 階段之後才能回答的問題。
在那之前建議**先不編**,狀態數少一半(24 → 13)。

> **✅ 測試期決定(2026-10-16):先用現有的 `monday` 等名稱,不糾結命名。**
>
> 理由:ACQUA 有「在标签值中搜索和替代」(見第 9 節),改名的成本
> 比原本預估低很多 —— 不必在開始前就把名字定死。
>
> 正式開始標大量測項之前再定規則即可。

- 正式規則決定:________________________________________________

**~~連不到服務 / 找不到擺位時的行為~~ → ✅ 已決定 2026-10-16**

> **不移動滑軌,跳通知,繼續測。**

理由:中斷整晚的批次代價太高,一個打錯的名稱不該讓整批作廢。

⚠️ **必要配套:防線 ⑤**(5.0.3)。無人值守時沒人看得到執行中的通知,
所以警告必須寫進結果紀錄、跑完摘要、以及 Word 報告 ——
**跑完回來只看摘要,要能看出哪幾筆有疑慮。**

沒有防線 ⑤ 的話,這個決定會變成「靜默產生可能錯誤的數據」,
跟我們 9 月測出來的「供電錯了照樣回報 PASS」是同一類問題。

**~~既有標籤怎麼處理~~ → ✅ 已決定 2026-10-16**

> **全部保留,完全不動。** 擺位只從 `Setup` 名稱抓,其他標籤不讀取、
> 不推論、不影響判斷。見 5.0.4。

---

**那 8 組真混合的 MMD。** 分組時要拆開,還是整組取其中一個擺位?
需要看過那 8 組才能判斷。

> 📌 採用「只看 `Setup` 名稱」之後,這題的形式變了:
> 同一個 MMD 裡如果有兩個測項標了不同的 `Setup`,分組就會拆到它。
> 第 1 階段的盤點工具要把這種情況列出來。

- 決定:________________________________________________

**認證專案能不能動。** 加新 Tag 是加法,不改既有資料,但仍然寫進
MS Teams SP2/SP3 的資料庫。要先確認不影響認證效力。

- 決定:________________________________________________

---

## 9. 未來使用者怎麼用

### 日常:什麼都不用做

標籤設好之後,三種跑法都會自動移機構:

```
網頁單批   選專案 → 勾測項 → 執行(命名視窗裡先看到標籤檢查)
網頁序列   排好計畫 → 執行(每一步的說明行先看到標籤檢查)
ACQUA 直接 照平常按執行(專案掛上 HOOK_setup_bridge.py,服務要開著)
                 ↓
   每一筆送出前:需要的擺位跟現在不同 -> 移過去、等到位 -> 才量
   名稱找不到 / 判斷不出來 / 移動失敗 -> 不移動、照常量、記進跑完的摘要
```

**每個資料夾標一筆就夠** —— 沒標的測項會看同一個資料夾裡其他測項的
`Setup`(只有一種就跟著用,兩種以上就不猜、記一筆,都沒有再往上一層)。
ACQUA 不能直接對資料夾加標籤,這是替代做法。

> ⚠️ ACQUA 直接跑的那條路目前**還沒有資料夾繼承** —— 掛鉤只看得到自己那筆
> 的標籤,要等 `Smd.Path` 的格式確認(`HOOK_diagnose_smd.py`)。在那之前,
> 從 ACQUA 直接跑的測項要各自標。

### 新增一個擺位

```
① 網頁 → 聲學測試室 3D → 設定模式 → 拖曳排好 → 儲存成擺位
② ACQUA → 要用它的測項 → 右鍵 Edit Tags → Setup = <剛才的擺位名稱>
③ 網頁按執行時會自動驗證名稱對不對,打錯會警告並給建議(但不擋,你可以選擇照跑)
```

⚠️ 第 ② 步是**自由輸入**,ACQUA 做不出同步的下拉選單(見 5.0.1)。
所以第 ③ 步的驗證不是選配,是必要的。

同一個專案裡第一次打完之後,那個值會出現在 ACQUA 的 keyword 清單裡,
後面的測項可以用挑的。

### 需要調整某個測項的擺位

```
ACQUA → 專案樹右鍵該測項 → 编辑标签... → 改 Setup 的值
```

改完可以在網頁上看一次標籤檢查,或跑 `tools/setup_inventory.py --project ...`,確認名稱還對得上。

#### ⚠️ 不是在「SMD 瀏覽工具」那個面板

那個面板顯示的是**量測設定**(訊號源、通道數、分析範圍、容差、
Special features)。標籤不在裡面,要從**專案樹上右鍵**進去。

#### ACQUA 的標籤功能比預期好用(2026-10-16 查語系檔發現)

介面是簡體中文,對應的選單文字:

| 功能 | 中文選單 | 為什麼重要 |
|---|---|---|
| 編輯標籤 | **编辑标签...** | 單一測項 |
| 批次編輯 | (多選後右鍵) | 程式裡有 `frmMultiTagsEditor` —— **一次標多個測項**,41 個轉折點不用一個一個點 |
| 儲存標籤組 | **保存标签组** | 把一組標籤存起來重複套用 —— **避開重複打字的錯字風險** |
| 套用標籤組 | **使用标签组** | 同上 |
| **搜尋取代** | **在标签值中搜索和替代...** | ⭐ **直接解掉「擺位改名會讓標籤全失效」** —— 改名後把舊值一次換成新值 |
| 顯示標籤欄 | **显示所有标签列** | 整棵樹的標籤一目了然,不用一個個點進去看 |

**建議的操作流程:**

```
1. 專案樹打開「显示所有标签列」
2. Ctrl 複選要標的測項(或整個群組)
3. 右鍵 → 编辑标签...
4. 添加新的标签 → 标签名 Setup ・ 标签值 <擺位名稱>
5. 用「保存标签组」存起來,下次直接套
```

> 📌 「搜尋取代」的存在讓 5.0.3 防線 ④ 的風險**大幅下降** ——
> 擺位改名不再是災難,用取代功能一次改完即可。
> 但同步檢查工具仍然要做,因為要先知道哪些對不上。

把樹的 `Keywords` 欄位打開,可以一眼看完整棵樹的標籤分布。

### 怎麼知道這批會怎麼跑

開跑前會顯示:

```
這批 342 個測項,會用到 4 種擺位,切換 3 次
  RR-SHAR-1.5m   188 個測項
  RR-SHAR-2.3m    96 個
  AR-default      54 個
  (沿用當下)       4 個
預估移動時間 6 分鐘
```

---

## 附錄 A:技術速查

### 標籤存哪裡

```sql
SELECT Title, CAST(AdvancedDescription AS nvarchar(max))
FROM acqua.TreeItems
WHERE idTreeItem = 1692
```

格式:

```xml
<Properties>
  <UserDefinedProperties>
    <UserDefinedProperty name="Setup">RR-SHAR-1.5m</UserDefinedProperty>
  </UserDefinedProperties>
  <HRTSettings/>
</Properties>
```

### 腳本存哪裡

```
權威     acqua.Files + acqua.BinData（ZIP 壓縮,開頭 PK)
         FT_Script       = 生命週期掛鉤
         FT_SMDUsedFile  = 單一測項腳本
快取     C:\ACQUA_Files\File_Cache\<專案名>_<GUID>\
```

⚠️ 不要直接改快取(會被覆蓋),也不要直接寫 SQL
(要自己處理 `FileSize` / `CRCValue` / `ChangeDate`)。用 ACQUA 的編輯器。

### 腳本連到測項

```
SMDs.rFileCollection → FileCollectionLists.rFileCollection → Files.idFile
SMDs.idSMDItem == TreeItems.idTreeItem    （同一個 id 空間)
```

樹狀路徑用 `TreeItems.LeftNode` / `RightNode` 的巢狀集合往上爬。

### 腳本可用的 API

```python
from ACQUAlyzer import Smd, Tags, SubProject, MeasObject, ResultFiles, SingleValues
from HEAD import const
from HEAD.AcquaBasic import Results, Variables
from HSL import (run_universal_questionnaire_gui, save_var, get_var_value,
                 get_tag_values, AnalysisDiagram, BGNConfigurator)
import requests, socket, webbrowser, tkinter     # 都可用
```

`ACQUAlyzer` 與 `HSL` 不在檔案系統上 —— ACQUA 執行腳本時注入,
所以腳本只能在 ACQUA 裡跑。

### 我們這端的 API

```
已有   GET  /api/room/setups      擺位清單
已有   POST /api/room/apply       依名稱套用擺位到實機 {setup_name}(掛鉤用)
已有   GET  /api/room/axes        軸定義
已有   GET  /api/room/current     現在在哪個擺位
```

---

## 附錄 B:相關文件

| 位置 | 內容 |
|---|---|
| `acqua_scripts/README.md` | 腳本範例與導覽 |
| `acqua_scripts/HOOK_setup_bridge.py` | 要貼進 ACQUA `before_each_measurement.py` 的擺位掛鉤 |
| `acqua_scripts/HOOK_diagnose_smd.py` | 診斷掛鉤:看 `Smd.Path` 等欄位實際長什麼樣 |
| `acqua_scripts/hook_1_before_each_measurement.py` | SP2 原本的掛鉤(參考;擺位那段要接在它前面) |
| `acqua/setuptags.py` ・ `acqua/setupcoord.py` | 標籤規則 ・ 標籤 -> 機構動作 |
| `acqua_scripts/index.json` | 全部 107 支腳本的目錄 |
| `README.md`(專案根) | 硬體設定誰管哪一塊、非阻塞設計 |
| `ACQUA_COM_自動化開發指南.md` 第 11b 章 | 硬體控制的 COM 路徑 |
| `tools/export_acqua_scripts.py` | 重新解出腳本(唯讀) |

---

## 變更紀錄

| 日期 | 內容 |
|---|---|
| 2026-10-16 | 建立。完成查證與規劃,待第 0 階段驗證 |
| 2026-10-16 | **設計修正(5.0)**:擺位名稱不存進 ACQUA。查證發現 Tag 編輯器是自由輸入、沒有允許值清單、腳本也不能寫標籤 —— 無法做出「同步自網頁的下拉選單」。改用既有語意標籤(1670 個測項已標)+ 我們這端 12 列的對照表。認證專案因此**一個標籤都不用加**。第 2 階段整個改寫 |
| 2026-10-16 | **設計再修正(5.0 定案)**:實測 `TurningDevices` 發現語意標籤不足以決定硬體 —— `Room=AR` 底下有 6 種轉盤角度、`Room=RR` 有 7 種,涵蓋 97% 測項的三大組合都是多對一。真實硬體狀態 24 種,語意只能分出 12 種。**回到在 SMD 明確指定 `Setup` 名稱**,並補上四道驗證防線 |
| 2026-10-16 | **決定**:(1) ACQUA 既有標籤全部保留不動,擺位只從 `Setup` 名稱抓;(2) 找不到對應擺位時**不移動、跳通知、繼續測**。配套新增防線 ⑤ —— 警告必須寫進結果紀錄、跑完摘要與 Word 報告,因為無人值守時沒人看得到執行中的通知 |
| 2026-10-16 | **第 1 階段完成**。`tools/setup_inventory.py` 可用,三種模式(專案 / 計畫 / JSON)都驗過。ZoomRooms 建議 42 個轉折點、MS Teams Speakerphone 41 個。目前兩個專案都還沒有任何 `Setup` 標籤 |
| 2026-10-16 | **第 3 階段部分完成**:`/api/room/current` 可用並實測通過。另外查 ACQUA 語系檔發現標籤功能比預期好用 —— 有批次編輯、標籤組、**搜尋取代**(大幅降低改名風險)。測試期命名先用 `monday` 不糾結 |
| 2026-10-30 | 防線 ⑤ 完成(結果標記、跑完摘要、Word 報告旁的警告清單)、執行器分組與逐項移動、端對端測試 |
| 2026-11-16 | 用真的 `Setup` 標籤跑完一輪;抓到「等移動看 job 有沒有值」的 bug,改用 `busy()`。掛鉤 `HOOK_setup_bridge.py` 寫好,外部半邊 15 項全過 |
| 2026-11-17 | **資料夾繼承**(ACQUA 不能對資料夾加標籤,改看同資料夾其他測項);開跑前標籤檢查 `/acqua/api/setup-check`;拿掉網頁上每個計畫配擺位 |
| 2026-11-18 | 整理:擺位協調從 `app.py` 抽成 `acqua/setupcoord.py`;test_setupflow 改測真的程式碼(抓到擺位 id 撞號 bug);setup_inventory 改用共用規則並支援同名專案;測試與工具不再綁特定擺位名稱或資料庫 |
| 2026-11-24 | **拿掉 3D 頁的即時模式**:本專案只設計擺位,看實機位置、手動推機構屬於 MCC。刪除 `live.js`、`/api/room/live`、`/api/room/move`、`/api/room/stop`、擺位頁的「套用到實機」;`/api/room/apply` 只收 `setup_name`(掛鉤用);擺位不再有 `source` 欄位。修好 3D 頁「three.js 載入失敗」提示框的語法錯誤(之前根本不會顯示) |
| 2026-11-24 | 3D 尺寸搬到 `soundproofroom/src/spec.json`(純資料,出處寫在每區 `_src`);修好 Vite build(頂層 await 需要 es2022)。全專案整理:刪掉沒人呼叫的整批執行 `run_measurements` 與 `run_mode`;`crane.py` 拿掉沒人讀的裝置狀態(每次 snapshot 都多打一次 MCC);`config.example.json` 補齊 `manual_items` 等行為設定(新機器照抄原本會漏掉人工測項判斷),兩份設定檔拿掉 6 個沒人讀的欄位;設定讀取統一走 `acqua/env.load_config`(`survey.py` 原本沒套 `.env`);刪掉 index.html 約 30 行沒用到的 CSS |
| 2026-11-24 | **換擺位整組交給 MCC**:`HttpCrane` 改成送 `POST /api/motion/jobs {label: 擺位名稱, targets: {pi: {SZM: 公釐…}}}`、每秒查 `GET /api/motion/jobs/<id>`;順序、並行、防撞由 MCC 決定。不再主動查位置(RP/TP 會讓轉盤歸位)、逐軸逾時交給 MCC、支援 `ACQUA_SETUP_CONTROLLER_TOKEN`。規格 `docs/MCC_MOTION_API.md`(MCC 還沒實作);假 MCC `tools/fake_mcc.py`;`test_mcc_jobs` 29 項全過,`test_hook_bridge` 經假 MCC 全過 |
| 2026-12-04 | **改用新韌體指令與 MCC 的接線**:`crane.py` 的鍵改成 `SXMA` / `SYMA` / `SZMA` / `RM` / `ESP`(相機升降,離地公分)/ `TO`(桌高,公釐),Pi 編號改成 `pi-01`~`pi-07`,接線照 MCC 的 `room.json`(未在現場核對);還沒接線的軸不送給 MCC、整組都沒接線就不呼叫 MCC。`fake_mcc.py` 改收新鍵,並修好 Windows 上 401 會變成連線被中止的問題;`HttpCrane` 連線被重設時也會給清楚的錯誤。`docs/MCC_MOTION_API.md`、`SYSTEM_OVERVIEW.md` 同步更新 |
| 2026-12-19 | **改回計畫(Plan)驅動,拿掉 ACQUA 內部標籤**。切換點存在計畫測項上(`items[i].setup = {id, name}`,「從這一筆開始用這個擺位」),在計畫詳細頁編輯,只能放在資料夾交界,不自動重排。擺位只在 MCC 建立,我們只送 `{setup_id}`(`POST /api/motion/jobs`),位置、歸位、避撞全部交給 MCC。按 Run 先對每個用到的擺位打 `POST /api/motion/check`,不過就不跑;跑到一半失敗暫停,讓人選 Retry / Skip / Stop(Skip 那一段記成擺位未套用)。沒設 MCC 時 `MockCrane` 不發 HTTP,只在 log 印出本來會送的內容。刪除:`setuptags.py`、`roomsetups.py`、`setups/`、3D 頁 `soundproofroom/`、擺位清單頁、`HOOK_setup_bridge.py`、`HOOK_diagnose_smd.py`、`/acqua/api/setup-check`、照擺位重排、`test_setupflow` / `test_hook_bridge` / `test_mcc_jobs` / `setup_inventory`。新增 `tests/test_crane.py`、`tests/test_setupcoord.py`。**MCC 那邊要改成收 `{setup_id}`、加 `/api/motion/check`** |
| | |
