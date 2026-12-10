# MCC 移動作業 API(ACQUA Automation ⇄ pc-led-controller)

> 狀態:**兩邊都已實作**。ACQUA Automation 這邊是 `acqua/crane.py` 的 `HttpCrane`,
> MCC 那邊是 `mcc/routes/motion.py`。
> 測試用的假 MCC:`tools/fake_mcc.py`,行為就是這份規格。
>
> 指令名稱照韌體的指令表(SXMA / SYMA / SZMA / RM / ESP / TO),Pi 編號是 `pi-01` ~ `pi-07`。
>
> 最後更新:2026-12-04

---

## 一句話

ACQUA Automation 跑測試時,換擺位會把 **「擺位名稱 + 每台 Pi 的目標位置」** 一次送給 MCC,
**怎麼走(順序、歸位、逾時)由 MCC 決定**,走完回報結果。

```
ACQUA Automation                         MCC
────────────────                         ───
哪一筆測項要哪個擺位         ──POST──▶  收到 {label, targets}
房間座標 → 韌體數值(換算在這邊)        查對照表、檢查韌體限制與是否已歸位
每秒問一次進度               ──GET───▶  逐根送 SZMA / RM / ESP …
等到 done 才開始量測         ◀─────────  回報 done / error + 最後位置
```

為什麼名稱和目標一起送、不是只送名稱:只送名稱的話 MCC 得自己存一份擺位,
兩邊就要同步,遲早對不上。擺位的唯一來源是 ACQUA Automation 的 `setups/*.json`,
名稱只是給 MCC 顯示、記錄用。

---

## 1. 送出作業

```
POST /api/motion/jobs
Content-Type: application/json
Authorization: Bearer <API_TOKEN>        ← MCC 有設 API_TOKEN 才帶
```

```json
{
  "label": "location2",
  "targets": {
    "pi-05": { "SYMA": 3350, "SXMA": 550, "SZMA": 450, "RM": 0 },
    "pi-01": { "ESP": 130 }
  }
}
```

| 欄位 | 說明 |
|---|---|
| `label` | 擺位名稱。只用來顯示與記錄,MCC 不需要認得它 |
| `targets` | `{裝置 ID: {指令: 數值}}`。裝置 ID = MCC 裝置清單的 `pi_id`(`pi-01` ~ `pi-07`) |
| 指令鍵 | 韌體的**絕對移動**指令:見下表。**跟 MCC 的停車位置 `park` 是同一種格式** |
| 數值 | 韌體單位的整數(見下表) |

| 指令鍵 | 軸 | 單位 | 韌體限制 | 哪些台車有 |
|---|---|---|---|---|
| `SXMA` `SYMA` `SZMA` | 滑台 X / Y / Z | 公釐,從歸位開關算起 | 校正過的行程 | Ceiling、HAT(Dixie、Table 只有 Y) |
| `RM` | 轉盤 | 度 | -180 ~ 180 | Ceiling、HAT |
| `ESP` | 相機升降(載著 8 顆喇叭) | 離地公分 | 82 ~ 182 | Camera lift |
| `TO` | 桌子打開的高度 | 公釐 | 725 ~ 775 | Front / Rear table |

**一個作業 = 一個擺位裡所有接了線的軸**,包括看起來已經在那裡的軸(ACQUA Automation 這邊的位置
可能是推估的,韌體才知道真正在哪)。還沒接線的軸(`AXES` 裡 `pi` 是 `None`)不送。

MCC 實際送給 Pi 的就是 `"<指令>,<數值>"`,例如 `SYMA,3350`。

### 回應

**成功(作業已排入,還沒走完)** —— `202`:

```json
{ "status": "success", "job_id": "j-1a2b3c" }
```

**拒絕** —— 作業不成立,一根軸都不會動:

| 狀態碼 | 什麼時候 | body 範例 |
|---|---|---|
| `400` | body 格式錯、裝置不在 MCC 的軸對照表(`room.json`)、不認得的指令鍵、那台 Pi 沒有那根軸、數值不是數字、超出韌體限制或行程 | `{"status":"error","error":"pi-01 ESP: 200 is outside its travel 82 … 182 cm"}` |
| `401` | 有設 `API_TOKEN` 但沒帶或帶錯 | 同上格式 |
| `409` | 已經有一個移動作業在跑,或某台裝置正忙(例如有人在網頁手動操作),或某根軸自 Arduino 重開後還沒 Home(MCC 不會自動歸位,要有人在 MCC 的 Devices 頁按 Home) | 同上格式,例如 `"error":"Some axes are not homed …: Not homed: micRig1.x (pi-02 SXH)"` |
| `503` | 某台裝置 offline / no-arduino / **還沒有 IP**(還沒部署) | 同上格式 |

ACQUA Automation 收到拒絕時:那一筆測項記成「擺位未套用」(附上 `error` 的文字),
**照常量測**,不重試。

---

## 2. 查進度

```
GET /api/motion/jobs/<job_id>
Authorization: Bearer <API_TOKEN>        ← 同上
```

```json
{
  "status": "success",
  "job": {
    "job_id": "j-1a2b3c",
    "label": "location2",
    "state": "done",
    "error": null,
    "positions": {
      "pi-05": { "SYMA": 3350, "SXMA": 550, "SZMA": 450, "RM": 0 },
      "pi-01": { "ESP": 130 }
    }
  }
}
```

| 欄位 | 說明 |
|---|---|
| `state` | `queued` / `running` / `done` / `error` / `aborted` |
| `error` | `error` / `aborted` 時寫原因,其他時候 `null` |
| `positions` | **選填。** 作業結束時每根軸實際在哪,格式同 `targets`。有給的話 ACQUA Automation 會用它判斷「到位了沒」;沒給就假設到了目標(標成推估) |

找不到這個 `job_id`(例如 MCC 重啟過)回 `404`,ACQUA Automation 會當成失敗。

### `done` 的條件

**每一個**送出去的指令都回了 `OK`。

韌體做不了就回 `ERROR`,前面一行是原因(超出行程的 `Exceeded Max travel.`、升降機的
`Range must be between 82cm to 182cm`),機構沒動。MCC 這種情況回 `state: "error"`,
`error` 寫是哪台哪根軸和原因,例如 `"pi-05 SZMA,3350: Exceeded Max travel (not calibrated / homed?)"`。

逾時、Pi 斷線,同樣是 `error`。

---

## 3. 輪詢與逾時

- ACQUA Automation 每 **1 秒**查一次進度,直到 `done` / `error` / `aborted`。
- 總共最多等 `move_timeout_sec`(預設 **900 秒**,在 ACQUA Automation 的 `config.json`)。
  超過就記成「移動逾時」、照常量測。所以 MCC 自己的逾時要**短於** 900 秒,才能回報明確原因。
- 查詢暫時連不上不算失敗(機構可能還在走),會繼續查到總逾時為止。
- 同一時間只會有一個作業:ACQUA Automation 在前一個作業結束前不會送下一個。

---

## 4. MCC 在作業裡做的事

| 項目 | 做法 |
|---|---|
| **順序** | 照軸對照表的順序一根一根走(跟 3D 房間頁的擺位作業是同一套) |
| **歸位** | 滑台、轉盤、桌子沒歸位過(或 Arduino 重開過)就先送 `SXH` / `RH` / `TH`… 再移動。相機升降 `ESP` 不用歸位 |
| **韌體限制** | 送出前就檢查 ESP 82–182、TO 725–775、RM ±180 與校正過的行程,超出整個作業拒絕(400) |
| **逾時** | 用每台 Pi 回報的 `command_timeout` |
| **不在作業中查 `RP` / `TP`** | 韌體已知行為:這兩個查詢會順便觸發轉盤歸位 |

---

## 5. 數值怎麼來的(供核對)

ACQUA Automation 的擺位存房間座標(公尺 / 度,以房間中心為 0)。送出前在 `acqua/crane.py` 換算:

```
滑台 SXMA/SYMA/SZMA:韌體公釐 = (場景值 − 該軸行程下限 lo) × 1000
轉盤 RM:度數直接送
相機升降 ESP:韌體公分 = 場景值(離地公尺)× 100
桌子 TO:韌體公釐 = 場景值(公尺)× 1000
```

例:`hats.z` 行程 −1.85 ~ 1.85 m,擺位值 1.50 m → `(1.50 − (−1.85)) × 1000 = 3350` → `"SYMA": 3350`。
`speakers.lift` 1.30 m → `"ESP": 130`。

每根軸接在哪台 Pi、哪根韌體軸,在 `acqua/crane.py` 的 `AXES`,**要跟 MCC 的 `mcc/room.json`
一樣**(那邊每一列都還標著 GUESS,沒在現場核對過):

| 軸 | Pi | 韌體軸 |
|---|---|---|
| `speakers.lift` | pi-01 Camera lift cart | ESP |
| `hats.x` / `hats.z` / `hats.mrp` / `hats.rot` | pi-05 HAT cart | SXMA / SYMA / SZMA / RM |
| `tableFront.z` | pi-06 Front table cart | SYMA |
| `tableBack.z` | pi-07 Rear table cart | SYMA |
| `micRig1.x` / `.z` / `.h` | pi-02 Front ceiling cart | SXMA / SYMA / SZMA |
| `micRig2.x` / `.z` / `.h` | pi-03 Rear ceiling cart | SXMA / SYMA / SZMA |
| `speakers.x`、`screen.*`、`hats.head`、`tableFront.lift`、`tableBack.lift` | 還沒接線 | — |

還沒接線的軸照樣能在 3D 頁擺、存進擺位,只是不會送給 MCC(當作到了目標,標成推估)。
整個擺位都只有沒接線的軸時,不呼叫 MCC,作業直接完成。

---

## 6. 不用真的 MCC 就能測

```powershell
# 終端機 1:起一個照這份規格回應的假 MCC
.venv\Scripts\python.exe tools\fake_mcc.py --port 5001

# .env
ACQUA_SETUP_CONTROLLER=http://127.0.0.1:5001

# 終端機 2:照常起服務、跑測試
.\run stay
```

自動測試:`.venv\Scripts\python.exe tools\test_mcc_jobs.py`(自己起假 MCC,不用服務、不用 ACQUA)。

也可以直接接真的 MCC 的模擬模式:MCC 3D 房間頁打開 Simulation,作業照樣會跑,只是不碰硬體。
