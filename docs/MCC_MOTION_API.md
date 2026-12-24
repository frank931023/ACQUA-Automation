# MCC 移動作業 API(ACQUA Automation ⇄ pc-led-controller)

> 狀態:**ACQUA Automation 這邊已改好,MCC 那邊還沒跟上。**
> - ACQUA Automation:`acqua/crane.py` 的 `HttpCrane`(真的 MCC)/ `MockCrane`(沒填 MCC 位址時假裝送出);
>   回報接收 `POST /acqua/api/mcc/report` → `acqua/mccreport.py`。
> - 假 MCC:`tools/fake_mcc.py`,行為就是這份規格(包含走完後的回報)。
> - MCC 目前的 `mcc/routes/motion.py` 還是舊格式(收 `{label, targets}`),
>   要改成收 `{setup_id}`、加 `POST /api/motion/check`、走完打 `report_url`,由 MCC 那邊自己動手。
>
> 最後更新:2026-12-23(MCC 位址與擺位名稱改在網頁的 ⚙ 設定頁;加上 MCC → ACQUA Automation 的回報)

---

## 一句話

ACQUA Automation **只送擺位名稱**(`setup_id`)。名稱是在 ACQUA Automation 的 ⚙ 設定頁填的,
MCC 那邊要有**同名**的擺位;那個擺位對到哪些軸、先動哪根、會不會撞,**全部由 MCC 決定**。
MCC 做不了就回錯誤、一根軸都不動。走完後 MCC 把結果**回報**給 ACQUA Automation。

```
ACQUA Automation                                   MCC
────────────────                                   ───
⚙ 設定頁:MCC 的 IP / port / token、擺位名稱清單
Plan 裡哪一筆開始換哪個擺位(從清單挑)
按 Run 之前:每個用到的擺位
   不在清單裡 → 直接擋下,不問 MCC
   在清單裡   ──POST──▶  /api/motion/check {setup_id}
                                                    有這個擺位嗎?軸有沒有 Home?裝置在不在線?
             有一個不行就不讓跑 ◀─────────────────  200 或錯誤原因
跑到切換點    ──POST──▶  /api/motion/jobs {setup_id, request_id, report_url}
                         ◀────────────────────────  202 {job_id}
每秒問一次進度 ──GET───▶ /api/motion/jobs/<job_id>   自己排順序、避撞、送韌體指令
等到 done 才開始量下一筆 ◀───────────────────────  queued / running / done / error / aborted
                                                    走完(或失敗、中止)
              ◀──POST── /acqua/api/mcc/report {request_id, job_id, setup_id, state, error}
記進 logs/mcc_reports.md(目前只記錄)
```

ACQUA Automation 這邊**完全沒有位置資料**:沒有房間座標、沒有韌體數值、沒有軸對照表。

---

## 0. 設定(ACQUA Automation 的 ⚙ 設定頁)

網頁左邊側欄的 **⚙**(`/acqua/settings`),存在 `mcc_settings.json`(機器專屬、含 token,不進版控)。
改完立刻生效,不用重開服務。

| 欄位 | 說明 |
|---|---|
| IP address | MCC 那台電腦的區網 IP(或主機名稱)。也接受 `192.168.1.50:5001`、`http://192.168.1.50:5001`。**留空 = 模擬**(什麼都不送) |
| Port | 預設 `5001` |
| Token | MCC 有設 `API_TOKEN` 就填同一個值;兩個方向都用它(見 §5)。畫面不會顯示已存的 token |
| Setups | 擺位名稱清單,使用者自己加;放切換點時的下拉選單只列這些 |

**Test connection** 打 `GET /api/health`,200 就算通(什麼都不動、什麼都不存)。測的是欄位裡打的位址,還沒按 Save 也能先測。

### 擺位名稱規則

名稱就是 `setup_id`,會原封不動出現在 JSON、網址、MCC 的指令與 log 裡,所以:

- 只能用 **英文字母、數字、底線 `_`、連字號 `-`**
- **1–32 字**,**字母或數字開頭**
- **不能有空白**(前後的空白也不行)、不能有 `/ . " '` 等符號、不能有全形字或中文
- **大小寫不分**:`RR_2m3` 與 `rr_2M3` 是同一個;清單裡不能重複。送出時用清單裡的寫法

例:`RR_2m3`、`AR_1m5`、`HATS-left`。規則寫在 `acqua/mccsettings.py` 的 `NAME_RE`
(網頁用同一條先擋,伺服器一定再檢查一次)。

**MCC 那邊要怎麼對**:收到的 `setup_id` 用**不分大小寫**的方式比對自己擺位的名稱(或另外存一個 ID 欄位,
值跟這邊的名稱一樣)。對不到回 `404`。

---

## 1. 預檢(ACQUA Automation → MCC)

```
POST http://<MCC>:<port>/api/motion/check
Content-Type: application/json
Authorization: Bearer <API_TOKEN>        ← ⚙ 設定頁有填 token 才帶(以下皆同)
```

```json
{ "setup_id": "RR_2m3" }
```

**只檢查、不動。** 判斷「現在送這個作業會不會被收下」。

| 回應 | 意思 |
|---|---|
| `200` | 可以跑 |
| 其他(`400` / `404` / `409` / `503` …)+ `{"status":"error","error":"原因"}` | 跟送作業會收到的拒絕一樣。例如擺位不存在、有軸沒 Home、裝置 offline |

ACQUA Automation 在使用者按下 Run 之後、真的開始之前,對整個序列裡**每個用到的擺位**各呼叫一次
(不在 ⚙ 清單裡的擺位直接判定不行,不會問 MCC)。**有任何一個不過就不讓跑**,
畫面列出哪個擺位、被哪些 Plan 用到、原因,讓使用者修好後按「再檢查一次」。

---

## 2. 送出作業(ACQUA Automation → MCC)

```
POST http://<MCC>:<port>/api/motion/jobs
Content-Type: application/json
```

```json
{
  "setup_id":   "RR_2m3",
  "request_id": "18f3a2b4c5d",
  "report_url": "http://192.168.1.20:5000/acqua/api/mcc/report"
}
```

| 欄位 | 說明 |
|---|---|
| `setup_id` | 擺位名稱(⚙ 清單裡的寫法)。**必填**,MCC 只靠它決定去哪 |
| `request_id` | ACQUA Automation 這邊的作業編號。回報時請原樣帶回,兩邊的 log 才對得起來 |
| `report_url` | 走完要回報的網址(§5)。這台電腦往 MCC 那邊用的 IP + 服務的 port。算不出來時不帶 |

MCC 不認得的欄位請忽略(以後可能加,例如計畫名稱)。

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

## 3. 查進度(ACQUA Automation → MCC)

```
GET http://<MCC>:<port>/api/motion/jobs/<job_id>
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

## 4. 連線測試(ACQUA Automation → MCC)

```
GET http://<MCC>:<port>/api/health
```

回 `200`(body 隨意)就算通。只給 ⚙ 設定頁的 **Test connection** 用,不需要 token。

---

## 5. 回報(MCC → ACQUA Automation)

作業結束(`done` / `error` / `aborted`)時,MCC 打作業 body 裡的 `report_url`:

```
POST http://<ACQUA Automation>:5000/acqua/api/mcc/report
Content-Type: application/json
Authorization: Bearer <API_TOKEN>        ← ⚙ 設定頁有填 token 時必帶,同一個值
```

```json
{
  "request_id": "18f3a2b4c5d",
  "job_id":     "j-1a2b3c",
  "setup_id":   "RR_2m3",
  "state":      "done",
  "error":      null
}
```

| 欄位 | 必填 | 說明 |
|---|---|---|
| `setup_id` | ✅ | 走的是哪個擺位 |
| `state` | ✅ | `done` / `error` / `aborted`(`queued` / `running` 也收,想報進度可以送) |
| `request_id` | | 作業 body 裡的 `request_id`,原樣帶回 |
| `job_id` | | MCC 的作業編號 |
| `error` | | 失敗原因 |
| 其他 | | 會一起記下來(例如 `duration_s`、最後位置) |

| 回應 | 意思 |
|---|---|
| `200` `{"status":"success","recorded":true}` | 收到、記下來了 |
| `400` `{"status":"error","error":"…"}` | 格式不對(不是 JSON 物件、`state` 不認得、沒有 `setup_id`),**什麼都沒記** |
| `401` | 有設 token 但沒帶或帶錯 |

**目前只記錄**:每一筆加一行到 ACQUA Automation 的 `logs/mcc_reports.md`(Markdown 表格),
最近 20 筆也顯示在 ⚙ 設定頁。**換擺位成不成功仍以 §3 的輪詢為準** —— 回報沒到、晚到都不影響量測。
等兩邊對得起來之後,再決定要不要用回報取代輪詢。

⚠️ ACQUA Automation 預設只聽 `127.0.0.1`(本機)。MCC 在別台電腦時,要在 ACQUA Automation 那台的
`.env` 設 `ACQUA_WEB_HOST=0.0.0.0` 並重開服務,MCC 才打得到(網頁也會變成區網都連得到)。
⚙ 設定頁遇到這種情況會提醒。

---

## 6. 輪詢、逾時、失敗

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

## 7. 切換點怎麼對到作業

- 切換點存在 Plan 的測項上:`items[i].setup = {id, name}`(id = 名稱),意思是「**從這一筆開始**用這個擺位」。
  任何一筆都能放。
- 序列裡第一個 Plan 如果第一筆沒有切換點,就在目前的位置量(或上一個 Plan 結束時的位置)。
- 有切換點的那一筆在 ACQUA 專案裡找不到、或被條件排除時,切換點往下移到下一筆真的會送的測項。
- Plan 裡的名稱不在 ⚙ 清單裡(被刪掉、或 2026-12-23 以前的 `mock-a`…)→ 開跑前擋下。
  ⚙ 設定頁會列出這些「計畫在用、清單沒有」的名稱,按 **Add** 就加回清單。

---

## 8. 沒有 MCC 也能跑

⚙ 設定頁的 IP 留空時用 `MockCrane`:**不發任何 HTTP**,log 印出本來會送的內容,停 3 秒當作走完:

```
    [mock MCC] POST /api/motion/jobs {"setup_id": "RR_2m3", "request_id": "18f3…"}  (not sent — no MCC address in ⚙ Settings)
    [mock MCC] GET /api/motion/jobs/<id> -> done  (pretended)
```

預檢永遠過(名稱還是要在清單裡)。

要測真的 HTTP 流程(包含回報),用假 MCC:

```powershell
# 終端機 1:照這份規格回應的假 MCC(認得 AR_1m5 / RR_2m3 / RR_3m5)
.venv\Scripts\python.exe tools\fake_mcc.py --port 5001
#   --fail "原因"       每個作業都以 error 結束
#   --not-ready "原因"  每個作業與預檢都回 409(模擬有軸沒 Home)
#   --token abc         要求 Authorization: Bearer abc(回報時也帶)

# 網頁 ⚙ 設定頁:IP 127.0.0.1、port 5001;擺位清單加 RR_2m3 等
```

自動測試:`.venv\Scripts\python.exe -m pytest tests\test_crane.py tests\test_setupcoord.py tests\test_mccsettings.py`
(自己起假 MCC,不用服務、不用 ACQUA)。
