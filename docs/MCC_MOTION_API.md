# MCC 移動作業 API(ACQUA Automation ⇄ pc-led-controller)

> 狀態:**ACQUA Automation 這邊已改好,MCC 那邊還沒跟上。**
> - ACQUA Automation:`acqua/crane.py` 的 `HttpCrane`(真的 MCC)/ `MockCrane`(沒設 MCC 時假裝送出)。
> - 假 MCC:`tools/fake_mcc.py`,行為就是這份規格。
> - MCC 目前的 `mcc/routes/motion.py` 還是舊格式(收 `{label, targets}`),
>   要改成收 `{setup_id}`、加 `POST /api/motion/check`,由 MCC 那邊自己動手。
>
> 最後更新:2026-12-19

---

## 一句話

ACQUA Automation **只送擺位 ID**。擺位存在 MCC、在 MCC 建立;位置、歸位、先動哪根軸、
會不會撞到,**全部由 MCC 決定**。MCC 做不了就回錯誤、一根軸都不動。

```
ACQUA Automation                          MCC
────────────────                          ───
Plan 裡哪一筆開始換哪個擺位
按 Run 之前:每個用到的擺位   ──POST──▶  /api/motion/check {setup_id}
                                           檢查擺位在不在、軸有沒有 Home、裝置在不在線…
             有一個不行就不讓跑 ◀────────  200 或錯誤原因
跑到切換點                    ──POST──▶  /api/motion/jobs {setup_id}
每秒問一次進度                ──GET───▶  自己排順序、避撞、送韌體指令
等到 done 才開始量下一筆      ◀────────  done / error
```

這邊**完全沒有位置資料**:沒有房間座標、沒有韌體數值、沒有軸對照表。
舊版的 `setups/*.json`、3D 房間頁、`AXES` 對照都已移除。

---

## 1. 擺位清單

```
GET /api/room/setups
Authorization: Bearer <API_TOKEN>        ← MCC 有設 API_TOKEN 才帶(以下皆同)
```

```json
{
  "status": "success",
  "setups": [
    { "id": "s-reverb-2m3", "name": "RR 2.3m", "description": "…", "group": "…", "problems": [] }
  ]
}
```

| 欄位 | 說明 |
|---|---|
| `id` | 擺位 ID。ACQUA Automation 存進 Plan、送作業時只用這個 |
| `name` | 顯示用。Plan 會順便存一份,MCC 連不上時畫面還有名字可看 |
| `description` `group` | 選填,顯示用 |
| `problems` | 選填。MCC 已知這個擺位有問題時寫原因(字串陣列),Plan 編輯頁會標出來 |

用在:Plan 詳細頁設定切換點時的下拉選單。

---

## 2. 預檢

```
POST /api/motion/check
Content-Type: application/json
```

```json
{ "setup_id": "s-reverb-2m3" }
```

**只檢查、不動。** 判斷「現在送這個作業會不會被收下」。

| 回應 | 意思 |
|---|---|
| `200` | 可以跑 |
| 其他(`400` / `404` / `409` / `503` …)+ `{"status":"error","error":"原因"}` | 跟送作業會收到的拒絕一樣。例如擺位不存在、有軸沒 Home、裝置 offline |

ACQUA Automation 在使用者按下 Run 之後、真的開始之前,對整個序列裡**每個用到的擺位**各呼叫一次。
**有任何一個不過就不讓跑**,畫面列出哪個擺位、被哪些 Plan 用到、MCC 回的原因,讓使用者修好後按「再檢查一次」。

---

## 3. 送出作業

```
POST /api/motion/jobs
Content-Type: application/json
```

```json
{ "setup_id": "s-reverb-2m3" }
```

### 回應

**成功(作業已排入,還沒走完)**:`202`

```json
{ "status": "success", "job_id": "j-1a2b3c" }
```

**拒絕**:作業不成立,一根軸都不會動。

| 狀態碼 | 什麼時候(由 MCC 決定,下面只是例子) |
|---|---|
| `400` | body 格式錯、沒帶 `setup_id` |
| `401` | 有設 `API_TOKEN` 但沒帶或帶錯 |
| `404` | 沒有這個擺位 |
| `409` | 已經有作業在跑、裝置正忙、有軸沒 Home |
| `503` | 裝置 offline / 還沒 IP |

body 一律 `{"status":"error","error":"原因"}`,`error` 的文字會原樣顯示給使用者看。

---

## 4. 查進度

```
GET /api/motion/jobs/<job_id>
```

```json
{
  "status": "success",
  "job": { "job_id": "j-1a2b3c", "state": "done", "error": null }
}
```

| 欄位 | 說明 |
|---|---|
| `state` | `queued` / `running` / `done` / `error` / `aborted` |
| `error` | `error` / `aborted` 時寫原因,其他時候 `null` |
| 其他欄位 | MCC 想放什麼都可以(例如 `label`、最後位置),ACQUA Automation 不讀 |

找不到這個 `job_id`(例如 MCC 重啟過)回 `404`,ACQUA Automation 當成失敗。

---

## 5. 輪詢、逾時、失敗

- 每 **1 秒**查一次,直到 `done` / `error` / `aborted`。
- 總共最多等 `move_timeout_sec`(預設 **900 秒**,在 ACQUA Automation 的 `config.json`)。
  MCC 自己的逾時要**短於**這個,才能回報明確原因。
- 查詢暫時連不上不算失敗(機構可能還在走),繼續查到總逾時為止。
- 同一時間只有一個作業。

**作業失敗(被拒、`error`、`aborted`、逾時)時,序列暫停**,畫面跳出原因和三個按鈕:

| 按鈕 | 做什麼 |
|---|---|
| Retry | 同一個 `setup_id` 再送一次作業 |
| Skip | 不換了,在目前位置繼續量;這一段(到下一個切換點前)每一筆都記成「擺位未套用」 |
| Stop | 中止整個序列 |

---

## 6. 切換點怎麼對到作業

- 切換點存在 Plan 的測項上:`items[i].setup = {id, name}`,意思是「**從這一筆開始**用這個擺位」。
- 只能放在資料夾(path)的交界:同一個資料夾裡的測項不能切一半。
- 序列裡第一個 Plan 如果第一筆沒有切換點,就在目前的位置量(或上一個 Plan 結束時的位置)。
- 有切換點的那一筆在 ACQUA 專案裡找不到時,切換點往下移到下一筆找得到的測項。

---

## 7. 沒有 MCC 也能跑

沒設 `ACQUA_SETUP_CONTROLLER` 時用 `MockCrane`:**不發任何 HTTP**,log 印出本來會送的內容,
停 3 秒當作走完:

```
    [mock MCC] POST /api/motion/jobs {"setup_id": "mock-b"}  (not sent — no MCC configured)
    [mock MCC] GET /api/motion/jobs/<id> -> done  (pretended)
```

擺位清單是固定的三個(`mock-a` / `mock-b` / `mock-c`),預檢永遠過。

要測真的 HTTP 流程,用假 MCC:

```powershell
# 終端機 1:照這份規格回應的假 MCC
.venv\Scripts\python.exe tools\fake_mcc.py --port 5001
#   --fail "原因"       每個作業都以 error 結束
#   --not-ready "原因"  每個作業與預檢都回 409(模擬有軸沒 Home)

# .env
ACQUA_SETUP_CONTROLLER=http://127.0.0.1:5001

# 終端機 2
.\run stay
```

自動測試:`.venv\Scripts\python.exe -m pytest tests\test_crane.py tests\test_setupcoord.py`
(自己起假 MCC,不用服務、不用 ACQUA)。
