# 系統總覽:ACQUA 自動化 × 天車控制中心 × Pi 控制端

> 最後更新:2026-12-19
>
> **2026-12-19 改版:** 擺位不再看 ACQUA 的 `Setup` 標籤,改成**計畫(Plan)上的切換點**;
> 擺位只存在 MCC,我們只送 `setup_id`。`docs/diagrams/` 裡 04、05、06、08、12、13 幾張圖還是舊流程,待重畫。
>
> 這份文件說明三個專案怎麼一起運作:各自負責什麼、資料怎麼流、彼此約定了什麼,
> 以及目前還有哪些問題和沒做完的部分。各專案的細節請看各自的 README。
>
> 圖的原始檔在 `docs/diagrams/*.mmd`(Mermaid),改完要重新產生 `.svg`,見 [docs/diagrams/README.md](docs/diagrams/README.md)。

| 專案 | 位置 | 一句話 |
|---|---|---|
| **ACQUA Automation** | 本資料夾 | 驅動 ACQUA 量測;跑到計畫的切換點時,請 MCC 換擺位 |
| **Motion Control Center(MCC)** | [frank931023/pc-led-controller](https://github.com/frank931023/pc-led-controller) | 管所有 Pi,把指令送到正確的 Pi,一台一次只跑一個指令 |
| **Pi 控制端** | [frank931023/pi-arduino-connection-test-0717](https://github.com/frank931023/pi-arduino-connection-test-0717) | 每台 Pi 上一份,把 HTTP 指令轉成 Serial 給 Arduino |

---

## 1. 全景圖

![全景圖](docs/diagrams/01_context.svg)

圖上沒畫的兩條次要連線:
- 人可以直接開 MCC 的網頁(`:5001`)手動操作機構。這時自動化送的指令會收到 `409`,見 §6 問題 8。
- 每台 Pi 上的 beszel-agent(選用)會主動把健康資料送到 Beszel hub。

![責任分層](docs/diagrams/02_layers.svg)

**原則:每一層只跟相鄰的那一層講話。**
- ACQUA Automation 不直接連 Pi,一律經過 MCC。MCC 已經處理好裝置鎖、逾時和狀態判斷,重寫一份只會多一個要維護的地方。
- MCC 不懂 ACQUA。擺位(setup)存在 MCC,位置、順序、避撞都由 MCC 決定。
- Pi 不懂「軸屬於哪個總成」,只把字串原樣轉給 Arduino。

---

## 2. 各專案負責什麼

### 2.1 ACQUA Automation(本專案)

| 負責 | 不負責 |
|---|---|
| 用 COM 驅動 ACQUA,一筆一筆送測項(`StartSingleMeasurement`) | 寫入 ACQUA 的資料庫(一律唯讀,目前 0 筆寫入) |
| 從 SQL 讀專案樹、條件執行 | 擺位的內容:位置、韌體數值、歸位、避撞(全部是 MCC 的事) |
| 計畫上的**擺位切換點**(`items[i].setup = {id, name}`),在計畫詳細頁編輯 | 建立 / 編輯擺位(在 MCC 做) |
| 按 Run 後先請 MCC 預檢每個用到的擺位,不過就不跑 | 看實機即時位置、手動推機構(屬於 MCC 的網頁) |
| 跑到切換點送 `setup_id` 給 MCC、等到位;失敗時暫停讓人選 Retry / Skip / Stop | |
| 麥克風卡極化電壓(ACQUA 不碰這塊) | |
| 自動關掉 ACQUA 的彈窗(`winwatch`) | |

主要模組:

| 模組 | 角色 |
|---|---|
| `acqua/testplans.py` | 計畫存檔(`plans/*.json`),含切換點的存取與重存時帶過去 |
| `acqua/setupcoord.py` | `SetupCoordinator`:切換點 → MCC 作業 → 等到位;失敗暫停;預檢 |
| `acqua/crane.py` | `CraneBridge`:`MockCrane`(沒設 MCC,假裝送出)/ `HttpCrane`(接 MCC)。只送 `setup_id` |
| `acqua/labcore.py` | 麥克風卡供電 |

![ACQUA Automation 內部元件](docs/diagrams/03_components.svg)

### 2.2 MCC(pc-led-controller)

- 裝置清單 = Ansible 的 `deploy/ansible/inventory.yml`(`pi_id` → host / port / 名稱 / 車種);網頁上設的顯示名稱、停車位置存在 `data/device_settings.json`。
- 背景每 5 秒檢查每台 Pi 的狀態:`online` / `busy` / `no-arduino` / `offline`。**30 秒沒有任何 API 呼叫就暫停檢查。**
- **一台裝置一次只跑一個指令**,前一個沒結束就回 `409`。Pi 本身也會擋,所以直接打 Pi API 的腳本送的指令一樣擋得住。
- 指令逾時以 Pi 回報的值為準,自己再多等 5 秒。
- 指令表(按鈕、逾時、Home all 順序)來自每台 Pi 的 `/api/commands`。
- Beszel 健康監控(CPU、溫度、容器)和告警(webhook)。
- 用 Ansible 部署多台 Pi。

MCC 眼中一台裝置的狀態:

![裝置狀態](docs/diagrams/09_device_state.svg)

### 2.3 Pi 控制端(pi-arduino-connection-test-0717)

- 一台 Pi 接一片 Arduino。`.env` 裡的 `PI_ID`、`BOARD`(`mega` / `uno`)、序列埠、逾時,每台各自設定。
- 把指令補上換行寫進 Serial,一直讀到 `OK` 或 `ERROR` 為止。韌體穿插的心跳行(`HB,...`)和結果後面的提示字元 `>> ` 在這裡就濾掉了。
- 每個指令(不論誰送的)和 Arduino 回的每一行記在 Pi 的 `/api/log`(最近 50 筆),MCC 的 Devices 頁就顯示它。
- 在 `/api/status` 回報 `board`、`rig_name`、`command_timeout`、`max_command_timeout`、`app_version`。
- 也有**唯讀**的本機網頁 `http://<Pi>:5000/`(狀態與最近的指令,不能送指令;MCC Devices 頁的 Pi page ↗ 會開它)。會動機構的操作只在 MCC 做。

---

## 3. 一筆測項從開始到量測

只有一種開跑方式:從我們的網頁(單次執行或序列)。直接在 ACQUA 按開始**不會**換擺位
(舊的 ACQUA 掛鉤已拿掉)。

```
按 Run(序列頁)
  │
  ├─ 預檢:序列裡每個用到的 setup_id → POST /api/motion/check
  │    有一個不過 → 列出原因,不開始
  │
  └─ 每個計畫:
       開專案、對應測項(找不到切換點那一筆 → 切換點往下移)
       開跑前:ACQUA 開著要處理的視窗(錯誤對話框、上一輪的提示)→ 拒絕,列出是哪幾個
       開跑前:計畫的 DUT 屬性(精靈的答案)寫進 ACQUA 變數,讀回比對,對不上 → 不跑
       開跑前:照 ACQUA 現在的變數檢查條件(逐項送 ACQUA 一樣會評估,擋下就開對話框停住)
               要用的 DUT 屬性沒設 → 那幾筆不送,講出變數名(其他照跑)
               條件說不跑的那幾筆 → 不送(切換點往下移)
       每一筆量測前 before_item:
         這一筆是切換點? ── 否 ──▶ 直接量
           │ 是
           ▼
         POST /api/motion/jobs {setup_id} → 每秒 GET 進度
           ├ done            → 量
           └ 被拒/error/逾時 → 暫停,畫面跳 Retry / Skip / Stop
                                Skip:這一段在目前位置量,每筆記「擺位未套用」
       量:StartSingleMeasurement → 提示窗按 OK、結果窗記下內容再關、對話框問人
           (跳出來這筆就標「有問題」;只有一顆按鈕 → 馬上按;其他 15 秒沒人回答 → 記內容、收掉、繼續)
           量測中每 3 秒看一次供電 / USB,不對就記「硬體條件不對」
           沒收到結果事件 → 查資料庫;逾時而 ACQUA 還卡著 → 整批停下
```

每一步失敗時怎麼處理,完整的表在 README「一筆測項的標準流程(SOP)」。

序列第一步沒有切換點時,就在目前位置量(或上一步結束時的位置)。

---

## 4. 介面約定

### 4.1 ACQUA Automation → MCC

**只送擺位名稱**(⚙ 設定頁的清單,名稱 = `setup_id`),MCC 決定怎麼走,我們每秒問一次進度;
MCC 走完回報給我們(目前只記錄)。MCC 的位址與 token 也在 ⚙ 設定頁。
**完整約定在 [docs/MCC_MOTION_API.md](docs/MCC_MOTION_API.md)**。
我們這邊(`HttpCrane`、`tools/fake_mcc.py`)已照它實作;**MCC 的 `mcc/routes/motion.py` 還是舊格式,要改**。

| 用途 | 呼叫 | 備註 |
|---|---|---|
| 預檢 | `POST /api/motion/check` `{setup_id}` | 只檢查不動。200 = 可以跑;否則回跟作業一樣的拒絕 |
| 送出作業 | `POST /api/motion/jobs` `{setup_id, request_id, report_url}` | 回 `job_id` |
| 查進度 | `GET /api/motion/jobs/<job_id>` | `state`:`queued` / `running` / `done` / `error` / `aborted`(**以這個為準**) |
| 連線測試 | `GET /api/health` | ⚙ 設定頁的 Test connection |
| 回報(MCC → 我們) | `POST /acqua/api/mcc/report` `{request_id, job_id, setup_id, state, error}` | 目前只記進 `logs/mcc_reports.md` |

擺位清單不再跟 MCC 要(以前的 `GET /api/room/setups`):使用者在 ⚙ 設定頁自己加名稱。

被拒絕或作業失敗時,序列暫停讓人選 Retry / Skip / Stop。
有設 `API_TOKEN` 的話,⚙ 設定頁的 Token 填同一個值(回報時 MCC 也要帶)。

### 4.2 MCC → Pi

`POST /api/command`、`GET /api/status`、`GET /api/commands`、`GET|POST /api/ping`。MCC 一定會明確轉發 `timeout`。

### 4.3 Pi → Arduino(韌體指令)

每台 Pi 接一台台車(cart),每種台車跑自己的韌體。完整指令表在 pc-led-controller 的
`commandFromSinh.md`,按鈕清單在 Pi 專案的 `commands.py`。跟擺位有關的:

| 指令 | 意思 | 台車 |
|---|---|---|
| `SXC` / `SYC` / `SZC` | 校正(量兩顆極限開關之間的行程,存進 EEPROM,只需做一次) | Ceiling、HAT、Dixie / Table(Y) |
| `SXH` / … | 歸位 | 同上 |
| `SXP` / … | 查位置 | 同上 |
| `SXMA,<mm>` / `SXMR,<mm>` / … | 移動到絕對位置 / 相對移動 | 同上 |
| `RC` `RH` `RP` `RM,<deg>` | 轉盤(−180 ~ 180°) | Ceiling、HAT |
| `EGP` `ESP,<cm>` | 相機升降(載著 8 顆喇叭),離地 82 ~ 182 cm,不用歸位 | Camera lift |
| `SXML` / `SXMR` | 左 / 右排相機移到中間 | Camera lift |
| `TC` `TH` `TF` `TP` `TO,<mm>` | 桌子:校正、歸位、收起、查詢、打開到 725 ~ 775 mm | Front / Rear table |
| `RT` / `RB` | 相機轉到上 / 下 | Dixie |
| `ERC` | 前 / 後台車(EEPROM) | Ceiling、Table |
| `?` | 回報天車名稱 | 全部 |

**滑台、轉盤、桌子移動前必須先校正和歸位**,否則移動會回 `Exceeded Max travel.`。
MCC 不會自動歸位:Arduino 重開機(Pi 重開、重新部署、USB 重插)後,要先在 MCC 的 Devices 頁按 Home,否則預檢 / 作業回 `409`。

---

## 5. 名詞對照

![資料關係](docs/diagrams/08_data_model.svg)

| 這邊叫 | 那邊叫 | 對應方式 |
|---|---|---|
| 切換點 | 計畫測項上的 `setup: {id, name}` | 「從這一筆開始用這個擺位」 |
| 擺位(setup) | MCC 的擺位 | 用**名稱**對應(⚙ 設定頁的清單,名稱 = `setup_id`,大小寫不分)。MCC 要有同名的擺位 |
| 裝置(device / pi) | MCC 的 `pi_id` = Pi 的 `PI_ID`(`pi-01` ~ `pi-07`) | 只在 MCC 與 Pi 之間;我們這邊不碰 |
| 總成(HATS、喇叭台…) | Pi 回報的 `rig_name` | 目前沒有對應關係,可以拿來核對接線 |

---

## 6. 已知問題(接上真機前要處理)

| # | 狀態 | 問題 | 後果 | 建議 / 處理 |
|---|---|---|---|---|
| 1 | ✅ 我們這邊已修 | 韌體的 `RP` / `TP` 查詢會**順便讓轉盤歸位**;舊版 `HttpCrane` 每 2 秒查一次所有軸 | 轉盤會一直自己歸位 | 2026-11-24 改成不主動查位置,以 MCC 作業結束時回報的 `positions` 為準。**MCC 實作作業時也不要在中途查 `RP` / `TP`** |
| 2 | 🟡 移到 MCC | **行程對不上**:19 根軸有 14 根超過韌體上限。例如 `hats.z` 需要 3700 mm(Z 上限 300)、`speakers.x` 需要 1500 mm(X 上限 1000)、`hats.head` 要到 −15°(T 只有 0–90°) | 韌體回 `Exceeded Max travel.` + `ERROR`,機構不動 → 擺位全部記成未套用 | 2026-12-19 起位置只存在 MCC,這件事整個在 MCC 那邊處理 |
| 3 | 🟡 移到 MCC | 軸 ↔ Pi 接線**還沒在現場核對**(MCC `room.json` 每列都標 GUESS) | 接錯台:動到別的機構 | 我們這邊已不存對照表(`crane.AXES` 已刪),只剩 MCC 一份 |
| 4 | ✅ 不再適用 | 舊韌體的 `TM`(傾角)不會真的動 | — | 新韌體沒有傾角指令:`hats.head` 改成沒接線,不送給 MCC |
| 5 | ✅ 已修 | 舊版移動逾時寫死 90 秒,Pi 預設 130 | 長距離移動被誤判失敗 | 每個指令的逾時交給 MCC(它本來就用 Pi 回報的值);我們只有整個換擺位的總逾時(`move_timeout_sec`,預設 900 秒) |
| 6 | ✅ 已修 | 沒有帶 `API_TOKEN` | MCC 設了 token 之後全部 `401` | ⚙ 設定頁填 Token,會送 `Authorization: Bearer` |
| 7 | ✅ MCC 處理 | 「校正 / 歸位」沒有對外 API | 過夜批次沒辦法在開跑前確保機構已歸位 | MCC 的移動作業會先把沒歸位過(或 Arduino 重開過)的軸歸位再移動。校正(`C`)仍要在 MCC 網頁手動做一次 |
| 8 | 🟡 MCC | 有人在 MCC 網頁手動操作時,作業會被 `409` 拒絕 | 序列暫停,等人按 Retry | 由 MCC 決定:作業內遇到單台忙碌時要等一下再送,還是直接拒絕並寫清楚原因 |
| 9 | ✅ 已移除 | 舊版解析位置查詢回應的方式跟韌體文件不同 | — | 不再查位置,這段程式已刪除 |
| 10 | ✅ 已移除 | 舊版每 2 秒輪詢,讓 MCC 一直在檢查狀態 | — | 只在作業進行中每秒查一次進度,作業結束就停 |

問題 1 的過程(舊版;我們這邊已修,但 MCC 實作作業時要避免同樣的事):

![轉盤一直歸位](docs/diagrams/11_issue_homing.svg)

> ⚙ 設定頁的 MCC IP 是空的時用 `MockCrane`(不發 HTTP,log 印出本來會送的內容)。
> MCC 改成收 `{setup_id}` 之前,可以用 `tools/fake_mcc.py` 當 MCC 把整條路跑通。

---

## 7. 擺位與移動:全部交給 MCC

```
ACQUA Automation 負責                  MCC 負責
────────────────                        ────────
哪一筆開始換哪個擺位(計畫的切換點)    擺位的內容(建立、存檔、每根軸的位置)
開跑前問每個擺位能不能跑                 這個擺位怎麼安全地走到
跑到切換點送 setup_id、等到位才量        ・哪根先動、會不會撞、能不能同時動
失敗 → 暫停讓人選 Retry / Skip / Stop    ・歸位、逾時、409、超出行程的判斷
```

理由:會不會撞、能不能同時動,都是**機構本身**的知識;MCC 本來就管著裝置清單、鎖和 Home all 順序。
擺位只存一份(在 MCC),兩邊不用同步。以後換機構或韌體,只需要改 MCC。

| 誰 | 狀態 |
|---|---|
| ACQUA Automation | ✅ `HttpCrane` 送 `setup_id`(+ `request_id`、`report_url`);⚙ 設定頁、預檢、暫停、切換點編輯、回報接收都完成;`tests/test_crane.py`、`tests/test_setupcoord.py`、`tests/test_mccsettings.py` 全過 |
| MCC | ⬜ `mcc/routes/motion.py` 要改成收 `{setup_id}`(名稱,大小寫不分)、加 `POST /api/motion/check`、`GET /api/health`、走完打 `report_url` |
| 測試用 | `tools/fake_mcc.py`:照新規格回應的假 MCC,可以單獨跑 |

---

## 8. 尚未完成

接上真機的建議順序(紅色是一定要先做的):

![路線圖](docs/diagrams/13_roadmap.svg)

### 硬體串接
- [ ] MCC:行程對齊、軸 ↔ Pi 接線現場核對(§6 第 2、3 項)
- [ ] 真機韌體上線。目前 Arduino 燒的是 **LED 模擬版**,機構還沒接上
- [ ] MCC 改成新的移動作業 API:收 `{setup_id}`、加 `POST /api/motion/check`([docs/MCC_MOTION_API.md](docs/MCC_MOTION_API.md);我們這邊已完成,用假 MCC 測過)
- [ ] 碰撞規則和移動順序(MCC 那邊,還沒設計)
- [ ] 先用 LED 模擬台跑一批真的測項,再上真機

### ACQUA 這一側
- [ ] 條件執行的數值條件(例如 `Lvl_CodedUS_MAX >= 70`):目前開跑前只能警告「量測值還沒產生」。要改成**跑到那一筆才用實際變數值判斷**
- [x] 精靈在無人值守時不跳出來:改成事前回答(計畫的 DUT 屬性,開跑前寫進 ACQUA),精靈測項本身不跑(2026-12-20)
- [x] 精靈的題目讀自它的腳本(資料庫裡的原始碼),寫入照抄 HSL 規則;「會不會開視窗」也看原始碼(2026-12-21,`acqua/scriptwiz.py`)
- [x] 擺位切換點任何一筆前面都能放,測試執行頁也能放(2026-12-21)
- [ ] BGN Wizard 自己畫視窗,題目仍從條件式反推
- [x] 換資料庫前的稽核工具 `tools/audit_scripts.py`:所有資料庫、所有專案跑同一套判斷(2026-12-22)
- [x] 執行只在序列頁;測試執行頁只負責挑測項、存成計畫(2026-12-22)
- [ ] MMD 設定:每一類的設定清單與「全域使用中」COM 讀寫得到;「資料夾用哪個」只能在 ACQUA 改(見 COM 指南 §11c)

### 長期穩定運行
- [ ] 登入 Windows 時自動在背景啟動(`tools/install_task.ps1` 要改成不開視窗、當掉自動重啟、等 ACQUA 開好才開始),**目前還沒安裝**
- [ ] Docker Desktop 設成登入時自動啟動(MCC 容器已設 `restart: unless-stopped`)

---

## 9. 執行環境與部署

![部署](docs/diagrams/10_deployment.svg)

| 元件 | 跑在哪 | Port | 為什麼 |
|---|---|---|---|
| ACQUA 6 | Windows 桌面 | — | 需要 dongle、桌面視窗 |
| ACQUA Automation | Windows **原生**(`.venv`,`run stay`) | 5000 | 要用 COM 連桌面上的 ACQUA,也要點掉桌面彈窗。Docker 或 Windows 服務都碰不到使用者的桌面 |
| MCC + Beszel hub | PC 上的 Docker | 5001 / 8090 | 不碰桌面,適合放 Docker |
| Pi 控制端 | 每台 Pi 的 Docker | 5000 | 映像檔在 ghcr,用 Ansible 部署 |

**注意 port:我們的服務和每台 Pi 都用 5000**,一個在 PC、一個在 Pi,所以不衝突。但不要把 Pi 控制端也跑在這台 PC 上。

啟動順序:Docker Desktop(MCC 會自動起來)→ ACQUA → `run stay`。序列裡有切換點但 MCC 沒開時,預檢會擋下來不讓跑。

---

## 10. 小細節與坑

- **超出範圍會被韌體拒絕**:回一行原因(`Exceeded Max travel.`、升降機的 `Range must be between 82cm to 182cm`)再加 `ERROR`,機構不動。MCC 把它當成那一軸失敗,我們這邊從 job 的 `error` 看到原因。
- **擺位用 `id` 對應**:在 MCC 改擺位名稱沒關係;刪掉擺位的話,用到它的計畫會在預檢被擋下來。
- **跑到一半移動失敗會暫停等人**(Retry / Skip / Stop),不會自己往下跑。選 Skip 的那一段會記進跑完的摘要與報告旁的 `.擺位警告.txt`。
- **MCC 只能跑 1 個 worker**:狀態快取和指令鎖都在記憶體裡,多開 worker 會各自上鎖。
- **MCC 的指令紀錄存在每台 Pi 的記憶體裡**(最近 50 筆),Pi 容器重啟就沒了。要追查長期的移動紀錄,看我們這邊的 log。
- **MCC 的 `API_TOKEN` 只是共用密碼**,沒有 HTTPS;Pi 的 API 完全沒有驗證。只能在受信任的區網使用。
- **指令必須單行**:中間夾換行會變成兩個指令,但 Pi 只等一個 `OK` / `ERROR`,之後的回應全部錯位。
- **麥克風供電與換擺位都只在從網頁開跑時發生**。直接在 ACQUA 按開始,兩者都沿用現況。
- **同一個 row id 在不同資料庫是不同的測項**。所以每次開跑都要帶 `ctx`(server | database | idProject),對不上就拒絕。
