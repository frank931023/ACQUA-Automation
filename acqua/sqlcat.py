"""直接查 ACQUA 的 SQL 資料庫 —— 列舉測項與讀取數值結果。

## 為什麼是這條路(2026-08-10 實機驗證後的決定)

原本規劃走 `AcquaDBMask`,但實測發現:

- `AcquaDBMask.Application.Connect()` **四種參數組合全部回傳 False**,連不上
- `GetActiveObject("AcquaDBMask.Application")` 也失敗(不在 ROT 裡)

而 Acqua3 自己的 `FindFirstSMD` 只能「搜尋」不能「列舉」:

- `FindFirstSMD("")` → **0 個**(空字串不等於全部)
- 只回傳 RowID,**不回傳標題**,做不出勾選清單

所以改直接查 SQL。關鍵前提已經實測確認:

```
✅ acqua.TreeItems.idTreeItem  ==  Acqua3 的 SMDRowID
   驗證方式:FindFirstSMD("3QUEST") 回傳的 20 個 RowID
             與 SQL 查出的 20 個 idTreeItem 完全一致(交集 20/20)
```

也就是說,SQL 查到的 `row_id` 可以直接餵給 `StartSingleMeasurement(SMDRowID, ...)`。

## 連線方式

用 ADODB(pywin32 內建,不需要額外裝驅動)。因為是 COM 物件,
**只能在已經 CoInitialize 的執行緒上使用** —— 也就是 AcquaWorker 那條。
"""
from typing import Dict
import threading

import win32com.client

# ACQUA 的資料表都在 acqua schema 下,不是 dbo
_SCHEMA = "acqua"

_PROVIDERS = ("MSOLEDBSQL", "SQLOLEDB")


def _val(x):
    """ADO 的 NULL 會變成 None;順便把 COM 的日期等型別轉成好處理的形式。"""
    if x is None:
        return None
    return x


_COM_READY = threading.local()


def _ensure_com():
    """確保這條執行緒有 COM 可用。

    ADODB 是 COM。工作執行緒啟動時就 CoInitialize 過了,但 Flask 的請求
    執行緒沒有 —— 直接 Dispatch 會失敗(2026-08-24:DUT 選單的路由就是
    這樣回「連不上」)。

    ⚠️ **初始化之後不要 CoUninitialize。**
       試過「用完就收」,結果把 apartment 拆掉,連帶讓工作執行緒對 ACQUA
       的 proxy 斷線,之後每個 COM 呼叫都丟
       (-2147220995, '物件未連接到伺服器')。
       Flask 的執行緒是長期重用的,留著 COM 沒有代價。
    """
    if getattr(_COM_READY, "done", False):
        return
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:                                       # noqa: BLE001
        pass            # 已經初始化過就算了
    _COM_READY.done = True


def raw_query(server: str, database: str, sql: str) -> list:
    """對指定的 server/database 執行查詢。任何執行緒都可以呼叫。"""
    _ensure_com()
    return _raw_query(server, database, sql)


def _raw_query(server: str, database: str, sql: str) -> list:
    cn = win32com.client.Dispatch("ADODB.Connection")
    last = None
    for prov in _PROVIDERS:
        try:
            cn.Open(f"Provider={prov};Data Source={server};"
                    f"Initial Catalog={database};Integrated Security=SSPI;"
                    f"TrustServerCertificate=yes")
            last = None
            break
        except Exception as exc:                            # noqa: BLE001
            last = exc
    if last is not None:
        raise RuntimeError(f"No OLE DB provider could connect: {last}")
    try:
        rs = cn.Execute(sql)[0]
        names = [rs.Fields.Item(i).Name for i in range(rs.Fields.Count)]
        out = []
        while not rs.EOF:
            out.append({n: _val(rs.Fields.Item(i).Value) for i, n in enumerate(names)})
            rs.MoveNext()
        rs.Close()
        return out
    finally:
        try:
            cn.Close()
        except Exception:                                   # noqa: BLE001
            pass


def list_databases(server: str) -> list:
    """列出伺服器上的資料庫,標出哪些是 ACQUA 庫並附測項數量。

    判斷依據:有沒有 `acqua.AcquaDB` 這張表(ACQUA 建庫時一定會建)。
    用三段式名稱 OBJECT_ID('[db].acqua.AcquaDB') 跨資料庫檢查,不用逐一連線。
    """
    # 第一步:只拿清單與狀態。⚠️ 這裡不能碰 OBJECT_ID —— 一旦有資料庫處於
    # RESTORING / OFFLINE / RECOVERING,查詢會直接丟例外把整個列表打掉。
    rows = raw_query(server, "master", """
        SELECT d.name, d.state_desc, d.create_date
        FROM sys.databases d
        WHERE d.database_id > 4
        ORDER BY d.name
    """)

    online = [r["name"] for r in rows
              if str(r.get("state_desc", "")) == "ONLINE"
              and "'" not in r["name"] and "]" not in r["name"]]

    # 第二步:只對「上線中」的庫做 ACQUA 判定與計數,一次查完
    info: Dict[str, dict] = {}
    if online:
        union = " UNION ALL ".join(
            f"SELECT '{n}' AS db, "
            f"CASE WHEN OBJECT_ID('[{n}].acqua.AcquaDB') IS NOT NULL THEN 1 ELSE 0 END AS is_acqua, "
            f"(SELECT COUNT(*) FROM [{n}].acqua.SMDs) AS smds, "
            f"(SELECT COUNT(*) FROM [{n}].acqua.MMDs) AS mmds, "
            f"(SELECT COUNT(*) FROM [{n}].acqua.Results) AS results"
            for n in online)
        try:
            for c in raw_query(server, "master", union):
                info[c["db"]] = c
        except Exception:                                   # noqa: BLE001
            # 有可能某個 ONLINE 的庫沒有 acqua schema,整句 UNION 就編譯失敗。
            # 退回逐一查詢 —— 慢一點但不會全滅。
            for n in online:
                try:
                    got = raw_query(server, "master",
                                    f"SELECT 1 AS is_acqua, "
                                    f"(SELECT COUNT(*) FROM [{n}].acqua.SMDs) AS smds, "
                                    f"(SELECT COUNT(*) FROM [{n}].acqua.MMDs) AS mmds, "
                                    f"(SELECT COUNT(*) FROM [{n}].acqua.Results) AS results")
                    info[n] = got[0]
                except Exception:                           # noqa: BLE001
                    info[n] = {"is_acqua": 0}

    out = []
    for r in rows:
        name = r["name"]
        state = str(r.get("state_desc", ""))
        c = info.get(name, {})
        out.append({
            "name": name,
            "is_acqua": bool(c.get("is_acqua")),
            "online": state == "ONLINE",
            "state": state,
            "smds": int(c.get("smds") or 0),
            "mmds": int(c.get("mmds") or 0),
            "results": int(c.get("results") or 0),
        })
    return out


#: 鄰居簽章要看多遠。實測 ZoomRooms(1477 筆、43 個同名組):
#:     ±1 只看標題 → 3 組碰撞      ±6 只看標題 → 還是 1 組碰撞
#:     ±2 且含鄰居路徑 → 0 組碰撞
#: 加路徑才有效,因為重複的區塊通常位在不同的 MMD 底下。
_SIG_WINDOW = 2


def _neighbour_sig(smds, i) -> str:
    """一筆測項的「鄰居簽章」—— 它前後幾筆各是誰(路徑+名稱)。

    為什麼需要:同一組同路徑同名的測項,彼此只有位置(序號)能分辨,
    而位置會因為增刪或順序調換而位移 —— 位移之後身分鍵仍然「對得上」,
    只是對到別的測項。鄰居不會跟著位移,所以它是獨立的一票。

    這也是**跨專案仍然有效**的特徵:同一套測試計畫複製到另一個專案時,
    局部順序通常保持不變,即使整體位置改變。
    """
    import hashlib
    parts = []
    for d in range(-_SIG_WINDOW, _SIG_WINDOW + 1):
        if d == 0:
            continue
        j = i + d
        if 0 <= j < len(smds):
            parts.append("%s|%s" % (smds[j].get("path") or "",
                                    smds[j].get("title") or ""))
        else:
            parts.append("")            # 樹的頭尾
    raw = "\x00".join(parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]


def fingerprint_of(smds) -> str:
    """測項樹的結構指紋。

    用來回答一個問題:**這個計畫存檔之後,專案樹有沒有被動過?**

    序號(occ)是依樹狀順序算出來的,樹一改序號就整組位移 ——
    而位移之後 (路徑, 名稱, 序號) 三個欄位仍然「對得上」,
    只是對到別的測項。所以必須有一個獨立的證據來判斷樹動過沒有。

    只雜湊「路徑 + 名稱」的序列:那正是決定序號的東西。
    測項改名、搬家、增刪都會讓指紋改變;純粹改測項內容則不會 ——
    那也正確,因為那不影響身分。
    """
    import hashlib
    h = hashlib.sha1()
    for s in smds or []:
        h.update(("%s\t%s\n" % (s.get("path") or "",
                                 s.get("title") or "")).encode("utf-8"))
    return "%s:%d" % (h.hexdigest()[:16], len(smds or []))


class SqlCatalog:
    def __init__(self, state):
        self.state = state
        self.server = None
        self.database = None
        self._tree_cache = None

    # ── 連線 ────────────────────────────────────────
    def connect(self, server: str, database: str) -> bool:
        self.server, self.database = server, database
        self._tree_cache = None
        try:
            rows = self.query("SELECT DB_NAME() AS db, SUSER_NAME() AS usr")
            self.state.log(f"[SQL] connected to {server} / {rows[0]['db']} (user {rows[0]['usr']})")
            return True
        except Exception as exc:                            # noqa: BLE001
            self.state.log(f"[SQL] connection failed: {exc}", "error")
            return False

    def query(self, sql: str) -> list:
        """執行查詢,回傳 [dict]。每次都開新連線 —— ADO 連線很輕,不值得為此管生命週期。"""
        return raw_query(self.server, self.database, sql)

    # ── 測項樹 ──────────────────────────────────────
    def tree(self, project_title=None, project_id=None):
        """整棵專案樹(含 ConditionalExecution)。說明見 _load_tree。"""
        return self._load_tree(project_title, project_id)

    def _load_tree(self, project_title=None, project_id=None):
        """一次把整棵 TreeItems 撈回來,在 Python 端組樹。

        ACQUA 用 nested set 存樹:某節點的祖先 = LeftNode 更小且 RightNode 更大的節點。

        ⚠️ **優先用 project_id,不要用標題。**
           資料庫裡會有同名專案 —— Standards 群組的「標準範本」跟實際執行的
           專案標題一模一樣(實測 idProject 3 與 6 都叫
           "MS Teams v5 Rev05 SP2 - Speakerphone",各 1151 個 SMD)。
           用標題篩會兩個都撈到,測項數量直接變兩倍。

           project_id 來自 COM 的 IProjectSelected.RowID,那是 ACQUA
           當下真正在用的那一個,不會有歧義。
        """
        where = ""
        if project_id is not None:
            where = f"WHERE ti.rProject = {int(project_id)}"
        elif project_title:
            safe = str(project_title).replace("'", "''")
            where = f"WHERE p.Title = N'{safe}'"
        rows = self.query(f"""
            SELECT ti.idTreeItem, ti.Title, ti.LeftNode, ti.RightNode,
                   it.name AS ItemType, ti.ConditionalExecution,
                   p.Title AS ProjectTitle,
                   s.SMDType, s.Number, s.NeedsRef, s.CreatesRef, s.RefFilename
            FROM {_SCHEMA}.TreeItems ti
            JOIN {_SCHEMA}.TItemTypes it ON it.idItemType = ti.rItemType
            JOIN {_SCHEMA}.Projects   p  ON p.idProject   = ti.rProject
            LEFT JOIN {_SCHEMA}.SMDs  s  ON s.idSMDItem   = ti.idTreeItem
            {where}
            ORDER BY ti.LeftNode
        """)
        for r in rows:
            r["Title"] = (r.get("Title") or "").strip()
        return rows

    def mmd_settings(self, project_id, type_name="Hardware_Configuration_Setting",
                     tree_rows=None) -> dict:
        """ACQUA 裡**資料夾自己指定**的設定:{資料夾路徑: 設定名稱}。

        ✅ 2026-12-22 實測:acqua.MMDSettings(rMMDItem → TreeItems、rMMDSettingType →
           TMMDSettingTypes.Name)。SP2 Speakerphone 155 個 MMD 只有 1 個有自己的
           設定(圖表),硬體設定一個都沒有 —— 全部用整體的那一組。
        路徑寫法跟測項的 path 一樣(祖先 + 自己,用「 / 」接),見 acqua/hwplan.py。
        COM 沒有寫這張表的介面,所以這裡只讀。
        """
        safe = str(type_name).replace("'", "''")
        got = self.query(f"""
            SELECT m.rMMDItem, m.Title
            FROM {_SCHEMA}.MMDSettings m
            JOIN {_SCHEMA}.TMMDSettingTypes st ON st.idMMDSettingType = m.rMMDSettingType
            JOIN {_SCHEMA}.TreeItems t ON t.idTreeItem = m.rMMDItem
            WHERE t.rProject = {int(project_id)} AND st.Name = N'{safe}'
        """)
        if not got:
            return {}
        rows = tree_rows if tree_rows is not None else self._load_tree(project_id=project_id)
        mmds = sorted((r for r in rows if r["ItemType"] == "IType_MMD"),
                      key=lambda r: r["LeftNode"])
        by_id = {int(r["idTreeItem"]): r for r in mmds}
        out = {}
        for g in got:
            me = by_id.get(int(g["rMMDItem"]))
            if me is None:
                continue
            chain = [m["Title"] for m in mmds
                     if m["LeftNode"] <= me["LeftNode"] and m["RightNode"] >= me["RightNode"]]
            out[" / ".join(chain)] = str(g.get("Title") or "").strip()
        return out

    def smd_scripts(self, project_title=None, project_id=None) -> list:
        """腳本測項的檔案:[{row_id, filename, blob}](.aqs 與 .py,blob 是 zip)。

        ✅ 2026-12-21 實測(MS Teams SP3):腳本 SMD 的原始碼就存在資料庫裡 ——
           SMDs.rFileCollection → FileCollectionLists → Files → BinData。
           解開與判讀見 acqua/scriptwiz.py。
        """
        if project_id is not None:
            where = "ti.rProject = %d" % int(project_id)
        elif project_title:
            where = "p.Title = N'%s'" % str(project_title).replace("'", "''")
        else:
            raise ValueError("project_title or project_id is required")
        return self.query(f"""
            SELECT ti.idTreeItem AS row_id, f.Filename AS filename, b.BinData AS blob
            FROM {_SCHEMA}.TreeItems ti
            JOIN {_SCHEMA}.Projects p ON p.idProject = ti.rProject
            JOIN {_SCHEMA}.SMDs s ON s.idSMDItem = ti.idTreeItem
            JOIN {_SCHEMA}.FileCollectionLists l ON l.rFileCollection = s.rFileCollection
            JOIN {_SCHEMA}.Files f ON f.idFile = l.rFile
            JOIN {_SCHEMA}.BinData b ON b.rFile = f.idFile
            WHERE {where} AND (f.Filename LIKE '%.py' OR f.Filename LIKE '%.aqs')
        """)

    def project_libraries(self, project_title=None, project_id=None) -> list:
        """專案附帶的 Python 函式庫(HSL_<版本>.zip):[{filename, blob}]。

        ✅ 2026-12-21 實測:MS Teams 的每個專案都帶一份 HSL_4.2.1.zip(FT_AdditionalProject)。
           用來判斷腳本呼叫的 HSL 函式會不會開視窗(scriptwiz.library_gui_names)。
        """
        if project_id is not None:
            where = "f.rProject = %d" % int(project_id)
        elif project_title:
            where = ("f.rProject IN (SELECT idProject FROM %s.Projects WHERE Title = N'%s')"
                     % (_SCHEMA, str(project_title).replace("'", "''")))
        else:
            raise ValueError("project_title or project_id is required")
        return self.query(f"""
            SELECT f.Filename AS filename, b.BinData AS blob
            FROM {_SCHEMA}.Files f JOIN {_SCHEMA}.BinData b ON b.rFile = f.idFile
            WHERE {where} AND f.Filename LIKE '%.zip'
        """)

    def list_mobjects(self, project_id=None, project_title=None) -> list:
        """某個專案底下現有的量測物件(DUT)標題。

        走 SQL 而不是 COM —— 這是為了讓「選 DUT」這個動作不需要先把 ACQUA
        切到那個專案。跨庫排序列時,使用者是在還沒切過去之前就要選的。
        """
        if project_id is not None:
            where = "WHERE m.rProject = %d" % int(project_id)
        elif project_title:
            safe = str(project_title).replace("'", "''")
            where = "WHERE p.Title = N'%s'" % safe
        else:
            return []
        rows = self.query(f"""
            SELECT m.Title, m.idMObject
            FROM {_SCHEMA}.MObjects m
            JOIN {_SCHEMA}.Projects p ON p.idProject = m.rProject
            {where}
            ORDER BY m.idMObject
        """)
        return [str(r["Title"] or "").strip() for r in rows
                if str(r["Title"] or "").strip()]

    def list_smds(self, project_title=None, search="", project_id=None) -> list:
        """列出測項。回傳 [{row_id, title, smd_type, group, path,
                            needs_ref, ref_file, conditional}]

        `row_id` 可直接用於 `IProjectSelected.StartSingleMeasurement()`。
        """
        rows = self._load_tree(project_title, project_id)
        self._tree_cache = rows
        mmds = [r for r in rows if r["ItemType"] == "IType_MMD"]

        # ⚠️ 同一條路徑下同名的測項很常見 —— 實測 ZoomRooms 有 11% 這樣。
        #    所以每一筆再記一個「在這組裡的第幾個」(依樹狀順序),
        #    這樣 (路徑, 名稱, 序號) 在專案內必然唯一,跨庫還原才對得回來。
        seen: dict = {}
        out = []
        for r in rows:
            if r["ItemType"] != "IType_SMD":
                continue
            # 祖先 = 包住它的 MMD,依 LeftNode 排序即為由外而內
            anc = [m["Title"] for m in mmds
                   if m["LeftNode"] < r["LeftNode"] and m["RightNode"] > r["RightNode"]]
            cond = r.get("ConditionalExecution")
            path = " / ".join(anc)
            title = r["Title"]
            key = (path, title)
            occ = seen.get(key, 0)
            seen[key] = occ + 1
            out.append({
                "row_id": int(r["idTreeItem"]),
                "title": title,
                "smd_type": int(r["SMDType"]) if r.get("SMDType") is not None else -1,
                # ACQUA 自己的 SMD 編號(SMDs.Number):專案內 1…N,依樹狀順序
                "number": int(r["Number"]) if r.get("Number") is not None else None,
                "group": anc[-1] if anc else "",          # 直屬 MMD
                "path": path,
                "occ": occ,                               # 同路徑同名的第幾個
                "needs_ref": bool(r.get("NeedsRef")),
                "ref_file": (r.get("RefFilename") or "").strip(),
                "conditional": bool(cond and str(cond).strip()),
            })

        # 鄰居簽章要等整串排好才算得出來(out 已經是樹狀順序)
        for i in range(len(out)):
            out[i]["sig"] = _neighbour_sig(out, i)

        if search:
            s = search.lower()
            out = [x for x in out
                   if s in x["title"].lower() or s in x["path"].lower()]
        return out

    def missing_reference_files(self, smds: list) -> list:
        """回傳需要參考檔、但檔案在系統上找不到的測項。

        ⚠️ [未驗證] 參考檔的搜尋路徑未知 —— ACQUA 可能有自己的 reference 目錄。
        目前只做「有沒有標記需要參考檔」的彙整,不做實際檔案存在檢查。
        """
        need = [s for s in smds if s["needs_ref"] and s["ref_file"]]
        by_file: dict = {}
        for s in need:
            by_file.setdefault(s["ref_file"], []).append(s["title"])
        return [{"ref_file": k, "smds": v} for k, v in sorted(by_file.items())]

    # ── 數值結果 ────────────────────────────────────
    def read_results(self, project_title=None, mo_title=None,
                     latest_only=True, smd_row_ids=None, project_id=None) -> list:
        """讀出量測的實際數值(含極限值)。

        回傳 [{smd, smd_row_id, dut, status, status_name, passed, created,
                values:[{title, value, unit, precision, channel,
                         lower_limit, upper_limit, status, status_name,
                         passed, type}]}]

        ✅ 已用 51_MS_Teams_Rev05_SP2 的真實結果驗證(2026-08-10):
           Results / TreeItems / MObjects / TStatusTypes 的 join 正確。
           過程中修掉一個會導致判定相反的 bug —— `rStatus` 是 TStatusTypes 的
           **外鍵**(idStatusType 1..5),不是狀態值(0/1/2/4/8)。

        ⚠️ [仍未驗證] `ResultSingleValues` 的欄位對應 —— 用來驗證的那 3 筆結果
           來自腳本型 SMD,沒有產生任何數值(ResultSingleValues 為 0 筆)。
           要等有真正的量測結果才能核對 value/unit/limit 這幾欄。
        """
        conds = []
        # 專案優先用 id:同一個庫裡有同名專案(標準範本 vs 實際專案),
        # 用標題會把兩邊的結果混在一起。見 _load_tree 的說明。
        if project_id is not None:
            conds.append(f"p.idProject = {int(project_id)}")
        elif project_title:
            safe_p = str(project_title).replace("'", "''")
            conds.append(f"p.Title = N'{safe_p}'")
        if mo_title:
            safe = str(mo_title).replace("'", "''")
            conds.append(f"mo.Title = N'{safe}'")
        if smd_row_ids:
            ids = ",".join(str(int(i)) for i in smd_row_ids)
            conds.append(f"r.rSMDItem IN ({ids})")
        where = ("WHERE " + " AND ".join(conds)) if conds else ""

        # ⚠️ r.rStatus / sv.rStatus 是 TStatusTypes 的**外鍵**(idStatusType),
        #    不是狀態值本身。必須 join 出 Name/Value,直接拿 rStatus 當狀態會判定相反。
        #      idStatusType 1..5  →  Value 0/1/2/4/8
        rows = self.query(f"""
            SELECT r.idResult, r.rSMDItem, r.CreationDate,
                   ti.Title AS SMDTitle, mo.Title AS MOTitle,
                   rst.Name AS ResultStatusName, rst.Value AS ResultStatusValue,
                   sv.Title AS ValueTitle, sv.SingleValue, sv.Unit,
                   sv.DecimalPrecision, sv.ChannelName, sv.SingleValueType,
                   sv.LowerLimit, sv.UpperLimit,
                   vst.Name AS ValueStatusName, vst.Value AS ValueStatusValue
            FROM {_SCHEMA}.Results r
            JOIN {_SCHEMA}.TreeItems ti ON ti.idTreeItem = r.rSMDItem
            JOIN {_SCHEMA}.Projects  p  ON p.idProject   = ti.rProject
            LEFT JOIN {_SCHEMA}.MObjects mo ON mo.idMObject = r.rMObject
            LEFT JOIN {_SCHEMA}.TStatusTypes rst ON rst.idStatusType = r.rStatus
            LEFT JOIN {_SCHEMA}.ResultSingleValues sv ON sv.rResult = r.idResult
            LEFT JOIN {_SCHEMA}.TStatusTypes vst ON vst.idStatusType = sv.rStatus
            {where}
            ORDER BY r.rSMDItem, r.CreationDate DESC, sv.idResultSingleValue
        """)

        by_result = {}
        order = []
        for r in rows:
            rid = r["idResult"]
            if rid not in by_result:
                sname = str(r.get("ResultStatusName") or "")
                by_result[rid] = {
                    "result_id": int(rid),
                    "smd": (r.get("SMDTitle") or "").strip(),
                    "smd_row_id": int(r["rSMDItem"]),
                    "dut": (r.get("MOTitle") or "").strip(),
                    "status": r.get("ResultStatusValue"),      # 0/1/2/4/8
                    "status_name": sname,                      # Status_OK / Status_NotOK …
                    "passed": sname in ("Status_OK", "Status_Done",
                                        "Status_NotOKNotRequired"),
                    "created": str(r.get("CreationDate") or ""),
                    "values": [],
                }
                order.append(rid)
            if r.get("ValueTitle") is not None or r.get("SingleValue") is not None:
                vname = str(r.get("ValueStatusName") or "")
                by_result[rid]["values"].append({
                    "title": (r.get("ValueTitle") or "").strip(),
                    "value": r.get("SingleValue"),
                    "unit": (r.get("Unit") or "").strip(),
                    "precision": r.get("DecimalPrecision"),
                    "channel": (r.get("ChannelName") or "").strip(),
                    "lower_limit": r.get("LowerLimit"),
                    "upper_limit": r.get("UpperLimit"),
                    "status": r.get("ValueStatusValue"),
                    "status_name": vname,
                    "passed": vname in ("Status_OK", "Status_NotOKNotRequired"),
                    "type": r.get("SingleValueType"),
                })

        results = [by_result[i] for i in order]
        if latest_only:
            seen, keep = set(), []
            for x in results:                # 已依 CreationDate DESC 排序
                if x["smd_row_id"] in seen:
                    continue
                seen.add(x["smd_row_id"])
                keep.append(x)
            results = keep
        return results

    #: TStatusTypes.Name -> ACQUA 事件用的 EMEResult 碼。兩邊的數值**不一樣**
    #: (SQL 的 NotOK 是 4,事件的 DoneNotOk 是 3),所以照名稱對,不照數值。
    STATUS_TO_CODE = {"Status_Unknown": 0, "Status_Done": 1, "Status_OK": 2,
                      "Status_NotOK": 3, "Status_NotOKNotRequired": 8}

    def latest_result(self, smd_row_id, mo_title, project_id) -> dict:
        """這個測項在這個 DUT 上**最新的一筆**結果:{result_id, code, status_name}。
        一筆都沒有回 {"result_id": 0}。

        用途:跑一筆之前記下 result_id,跑完沒收到結果事件時再查一次 ——
        id 變大了就是 ACQUA 真的存了一筆新結果,用資料庫的判定;沒變就是真的沒有。
        比對 id 而不是時間:CreationDate 由 ADO 帶回來時時區標錯,比時間會出事。
        """
        safe = str(mo_title or "").replace("'", "''")
        rows = self.query(f"""
            SELECT TOP 1 r.idResult, rst.Name AS StatusName
            FROM {_SCHEMA}.Results r
            JOIN {_SCHEMA}.MObjects mo ON mo.idMObject = r.rMObject
            LEFT JOIN {_SCHEMA}.TStatusTypes rst ON rst.idStatusType = r.rStatus
            WHERE r.rSMDItem = {int(smd_row_id)} AND mo.Title = N'{safe}'
              AND mo.rProject = {int(project_id)}
            ORDER BY r.idResult DESC
        """)
        if not rows:
            return {"result_id": 0}
        name = str(rows[0].get("StatusName") or "")
        return {"result_id": int(rows[0]["idResult"]), "status_name": name,
                "code": self.STATUS_TO_CODE.get(name, 0)}
