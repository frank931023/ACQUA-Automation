# 開發規範

給要改這個專案的工程師。架構見 [ARCHITECTURE.md](ARCHITECTURE.md),測試見 [TESTING.md](TESTING.md)。

## 1. 環境

```powershell
# 32-bit Python 3.9(對齊 ACQUA 的 x86 安裝),細節見 SETUP.md §2
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe tools\quality.py          # 全部品質檢查,改完一定要跑
```

不用 ACQUA 也能開發:`run mock` 或 `python app.py --backend mock`。

## 2. 核心規則:標準流程,不寫特例

- **同一類操作走同一條流程。** 逐項執行只有 `backend_base.run_smds` 一份;新的後端實作鉤子,
  不另寫迴圈。換擺位只有 `setupcoord`;硬體設定只有 `apply_hardware`。
- **不針對特定資料庫、專案、測項、DUT、擺位寫條件。** 要分辨的東西從資料讀(腳本原始碼、
  `ConditionalExecution`、`SMDType`、設定檔),讀不到才退回設定檔清單 —— 不是寫死在程式裡。
- **修一個 bug 先找根因,再找同類。** 例:發現 mock 的迴圈沒有 `finally` → 根因是流程寫了兩份 →
  合併成一份,兩邊都修好;發現一個 JSON 檔用固定暫存檔名 → 四個模組都是 → 抽出 `jsonfile`。
- **真正必要的例外**寫成明確的規則(設定、策略、轉接層),附註解說明為什麼,並且有測試。

## 3. 寫法

### 錯誤

```python
from acqua.errors import InvalidInput, NotFound, Conflict, ExternalError, best_effort

if not name:
    raise InvalidInput("name is required")            # → HTTP 400,訊息直接給使用者看
with best_effort("關閉視窗監看器"):                    # 失敗不擋流程,但一定留紀錄
    watcher.stop()
```

- 不准 `except: pass`、`except Exception: pass`。真的要吞,用 `best_effort` 或至少記一筆。
- 外部系統(ACQUA、SQL、MCC、labCORE)出錯用 `ExternalError`;重新丟的時候 `raise ... from exc`。
- 路由裡不用自己 `try/except` 轉 400 —— 丟 `AcquaError` 子類,errorhandler 會處理。

### 日誌

- 給人看的:`state.log("訊息", "info" | "warn" | "error")`。
- 不拿 state 的模組:`log = logging.getLogger(__name__)`,WARNING 以上自動進網頁日誌。
- 訊息要能定位:講是哪一筆(SMD 編號 + 名稱)、要什麼、實際是什麼。不印資料庫內部 id 給使用者。
- 密碼、token 不進日誌。

### 輸入驗證

- 在**資料層**驗(`testplans.set_switches`、`mccsettings.add_setup`、`hwplan.clean`、`mccreport.parse`),
  路由只負責轉成 HTTP。同一種資料只有一條規則(例:擺位名稱 `mccsettings.NAME_RE`,前端用同一條先擋)。
- 會拒絕開跑的檢查**全部在動到任何東西之前**做完(見 `/api/run`)。

### 本地檔案

- 一律 `acqua.jsonfile.read(path, default)` / `write_atomic(path, data)`。
- 讀-改-寫要鎖住(見 `testplans._locked`)。
- 路徑從 `app.DATA_DIR` 算,不要寫死專案資料夾。

### 設定

- 行為設定進 `config.example.json`(並同步 `config.json`);機器專屬的進 `.env` + `env.MAPPING`。
- 使用者在網頁上改的(MCC 位址、擺位名稱)進 `mcc_settings.json`。
- 數字常數放在模組頂端並命名(例:`jsonfile.REPLACE_RETRIES`、`ComBackend._SEND_ATTEMPTS`),附單位與理由。

### 命名與註解

- Python:模組 / 函式 / 變數 `snake_case`,類別 `PascalCase`,常數 `UPPER_CASE`,內部用 `_` 開頭。
- 註解寫**為什麼**(實測紀錄、踩過的坑、日期),不寫程式在做什麼。
- 畫面文字英文,程式註解與 log 中文(現行慣例)。

## 4. 新增功能的標準方式

1. 先寫測試描述行為(`tests/`;API 用 `conftest.py` 的 `client` fixture,跑在暫存資料夾)。
2. 業務規則放 `acqua/` 的模組,路由只是薄薄一層。
3. 需要 COM 的命令:`backend_base` 加方法(含預設實作)→ `backend_com` / `backend_mock` 實作 →
   `worker._dispatch` 登記 → 路由用 `_cmd()` 或 `worker.submit()`。`tools/check_ui.py` 會檢查兩個後端都有。
4. 量測中也要能用的 API 不要走佇列(見 ARCHITECTURE §3)。
5. 跑 `tools\quality.py`;動到執行流程、視窗規則、結果紀錄,再對真機跑 `tools\test_sop.py`。
6. 更新文件:README 的對應段落、這幾份 md、`CHANGELOG.md`。

## 5. 新增設備 / 資料來源

| 類型 | 做法 |
|---|---|
| 機構控制器 | `crane.CraneBridge` 子類 + `make_crane`。約定寫進 `docs/`,並做一個 `tools/fake_*.py` 讓測試不用真機 |
| 量測軟體 | `AcquaBackend` 子類(見 ARCHITECTURE §7) |
| 硬體狀態(像 labCORE) | 轉接模組只負責讀寫;判斷「條件對不對」的函式要能不接硬體測試(像 `labcore.mismatch`) |
| 新的資料庫 | 不用改程式。先跑 `tools\audit_scripts.py` 看這個庫讀不讀得懂 |

## 6. 品質閘

`tools\quality.py` 全部通過才算完成:編譯 / 模板 / JS 語法、相依、lint(ruff)、型別(mypy)、
畫面與流程盤點(`check_ui` / `check_context`)、測試、覆蓋率下限。規則設定在 `pyproject.toml`。
CI 設定在 `.github/workflows/quality.yml`(專案目前不是 git repo,放上 GitHub 後才會跑)。
