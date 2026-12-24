# 標準作業程序(SOP)

給操作、維護這套系統的人。每一步都寫了「做什麼、怎麼確認、失敗怎麼辦」。
細節:環境建置 [SETUP.md](SETUP.md)、架構 [ARCHITECTURE.md](ARCHITECTURE.md)、
測試 [TESTING.md](TESTING.md)、排錯 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。

---

## 1. 環境建置(新機器,一次)

| 步驟 | 做什麼 | 確認 |
|---|---|---|
| 1 | 裝 ACQUA 6、插 ACOPT18 dongle、SQL Server 可連 | ACQUA 開得起來 |
| 2 | **32-bit** Python 3.9 建 `.venv`,`pip install -r requirements.txt` | `python -c "import struct;print(struct.calcsize('P')*8)"` 印 32 |
| 3 | `copy config.example.json config.json`、`copy .env.example .env`,`.env` 填資料庫位址 | — |
| 4 | dump TypeLib(SETUP.md §4,不要跳過) | `tools\dump_typelib.py` 跑完 |
| 5 | `run check` | 每一項都 OK |

完整步驟與常見的坑:SETUP.md。

## 2. 系統初始化(每次開機)

1. 先開 ACQUA,等主視窗出來(啟動畫面消失)。
2. `run`(或 `run stay`:不要閒置自動結束)。瀏覽器會自動開。
3. 開頁時的就緒檢查(授權服務、ACQUA 行程、COM)全部綠燈才繼續。紅的照畫面寫的修。
4. 測試執行頁:**Connect** → 選專案 **Open** → 選 DUT **Select** → **Load items**。

確認:左側欄的點是白的;測項清單出來、前面的號碼是 ACQUA 的 SMD 編號。

## 3. 設定(Configuration)

| 要改的 | 在哪裡 | 生效 |
|---|---|---|
| MCC 的 IP / port / token、擺位名稱 | 網頁側欄 **⚙ Settings** | 立刻 |
| 資料庫位址、帳密、網頁 port | `.env` | 重開服務 |
| 視窗規則、逾時、需人工的測項清單、報告格式 | `config.json`(範本 `config.example.json`) | 重開服務 |

擺位名稱規則:英文字母、數字、`_`、`-`,1–32 字,字母或數字開頭,不分大小寫,要跟 MCC 上的名稱一樣。
⚙ 頁的 **Test connection** 確認 MCC 連得到。MCC 在別台電腦又要收它的回報:`.env` 設
`ACQUA_WEB_HOST=0.0.0.0`(網頁也會變成區網可連)。

## 4. 標準操作流程

```
① 測試執行頁  連線 → 開專案 → 選 DUT → 載入測項
              → 精靈測項(標 wizard)按「…」填答案 → Apply(自動勾好這台 DUT 要跑的)
              → 需要換擺位的那一筆按「⇄」放切換點
              → Save as plan
② 序列頁      計畫的 Edit:確認切換點(↓ 名稱)、資料夾的 🔌 hardware
              → Add 進序列 → 每一步選 DUT / 麥克風供電 / Word 報告
③ ▶ Run       開跑前會檢查:擺位名稱在清單裡、MCC 收得下、硬體設定名稱存在、ACQUA 沒有殘留視窗
              → 有一項不過就不開跑,畫面講原因
④ 跑完        看摘要:PASS / FAIL、「擺位未套用」、「硬體條件不對」的清單 —— 有疑慮的數據不可信
              → CSV、Word 報告另存
```

開跑之後可以走人:精靈答案已經在計畫裡,擺位到切換點自己換,ACQUA 的提示窗由視窗監看器處理。

## 5. 正常關閉

1. 確認沒有在跑(序列頁沒有進度視窗)。在跑的話先 **Stop**(目前這一筆量完才停)。
2. `run stop`,或「Not ready」視窗的 **Stop**(按兩下確認)。`run` 啟動的會在閒置 90 秒後自己結束。
3. 最後關 ACQUA。

**不要**在量測中直接關 ACQUA 或砍 Python 行程 —— ACQUA 會停在 `IsMeasuring=True`。

## 6. 異常處理與復原

| 狀況 | 系統怎麼做 | 你要做的 |
|---|---|---|
| ACQUA 跳出要人處理的對話框 | 畫面顯示視窗內容、按鈕與倒數;**只有一顆按鈕的馬上按,其他 15 秒沒人回答就自動收掉**(取消 > 關閉 > 確定),整批繼續。那一筆一跳出視窗就標「量測中 ACQUA 跳出要人處理的視窗」(不管誰收的) | 在場就在網頁上選按鈕;過夜回來看摘要裡那幾筆,修好重跑 |
| 換擺位失敗(MCC 拒絕、逾時、回報 error) | 序列暫停在那一筆前面 | **Retry** / **Skip**(這一段每筆標「擺位未套用」)/ **Stop** |
| 硬體設定切不到 | 照跑,每筆標「硬體設定沒切到」 | 跑完看清單,修好重跑那些 |
| 麥克風供電跟接線對不上 | 照跑,每筆標「硬體條件不對」 | 同上 |
| ACQUA 在某一筆卡住超過 `item_timeout_sec` | 後面不送了,紀錄標成「中止」 | 到 ACQUA 處理 → 測試執行頁「接續跑」 |
| 服務、電腦當掉 | `runs/current.json` 有每一筆的紀錄 | 重開 → 測試執行頁會問要不要接續(把沒跑的勾起來) |
| 送不出新的一批(「already in progress」但其實沒在跑) | — | 側欄選單 → **Clear stale run state** |
| 網頁顯示 `Internal error [xxxxxxxx]` | 編號與 traceback 已記進日誌 | 把編號給維護的人(日誌裡搜那個編號) |

## 7. 測試

| 時機 | 指令 |
|---|---|
| 改了任何程式 | `.venv\Scripts\python.exe tools\quality.py`(不碰設備) |
| 改了逐項執行、視窗規則、結果紀錄、硬體設定 | 再加 `tools\test_sop.py`(**會真的量測**,要接 ACQUA) |
| 換一個新的資料庫之前 | `tools\audit_scripts.py`(讀不讀得懂這個庫的腳本) |

## 8. 新增功能、設備、資料來源

照 [DEVELOPMENT.md](DEVELOPMENT.md) §4、§5。原則:同一類操作走同一條流程,從設定或資料讀,
不針對特定資料庫 / 專案 / 測項寫條件;先寫測試;`quality.py` 全過;更新文件與 CHANGELOG。

## 9. 維護與交接

- 交接時一起交:`.env`、`config.json`、`mcc_settings.json`、`plans/`、`prefs.json`(都不在版控或是機器專屬)。
- 版本:`requirements*.txt` 是實測可用的完整快照,不要只升一個套件;升級後跑 `quality.py` + `test_sop.py`。
- 每次修 bug:找根因 → 找同類 → 修共用的地方 → 補回歸測試(TESTING.md §5 的表也更新)。
- 已知限制與剩下的技術債:README「已知限制」、`CHANGELOG.md` 最新一節的「尚待處理」。
