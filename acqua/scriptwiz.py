# -*- coding: utf-8 -*-
"""ACQUA 腳本測項的真正內容 —— 從資料庫讀原始碼,不用猜。

為什麼有這支(2026-12-21)
──────────────────────────
以前「精靈問什麼」是從測項的條件式反推的(wizard.scan_variables),
「這個腳本會不會開視窗」是靠 config 裡一份人工維護的標題清單。兩個都是猜:

  ・反推的精靈少了選項 —— DUT_speakerphone_type 真正有 Personal / Shared /
    **Both** 三個值,條件式裡只出現前兩個,所以表單上根本選不到 Both
  ・反推的精靈不知道選項之間的連動 —— 選 Personal 時官方精靈會把收音 /
    播放距離整區灰掉、**刪掉**那些變數;我們的表單卻讓人「Personal + 3.5 m」
  ・「Automatic export of recordings in .wav format」不在清單裡,被標成
    「會自己跑完的腳本」—— 實際上它開一個 Tk 視窗等人選資料夾

但每個腳本測項的原始碼其實都在資料庫裡:

    SMDs.rFileCollection → FileCollectionLists → Files(.aqs + .py)→ BinData
    BinData 是 zip,裡面就是那支 .py。.aqs 的 ExternalScriptFilename 指名是哪支

HEAD 的精靈幾乎都是同一個函式 `HSL.run_universal_questionnaire_gui(*query_dicts)`,
每一題是一個字面上的 dict(題目、變數名、選項、預設、灰掉規則)。HSL 本身也在
資料庫裡(Files 的 HSL_<版本>.zip),所以「按下 OK 會寫什麼」也照抄得到:

    單選題          一定有值。沒選過 = 第 DefaultRadioButtonBulletPosition 個(預設第 0 個)
    勾選題          每一格都寫,True / False(預設 DefaultCheckBoxesValues,沒給 = False)
    整區被灰掉      那一區的變數**刪掉**(不寫,原本有的也刪)
    單一選項被灰掉  勾選框 → 改回預設值(照寫);單選 → 選到它的話改選第一個沒被灰掉的
    跟 questionnaire 同一層、參數全是字面值的 save_var(...)   照寫(例如
                    DUT_disable_warning_* = False)

出處:HSL 4.2.1 `HelperTools/UniversalQuestionnaire.py` 的 gray_out、
_find_not_to_save_vars、_save_choice_dict。

自己畫視窗的腳本
────────────────
BGN Wizard 的 `run_bgn_wizard_gui`、wav 匯出的 WavExportGUI 沒有可以照抄的表單,
但**按 OK 後寫哪些變數**讀得到(stored_variables,連同它呼叫的 HSL)。
讀不到的是選項(BGNControl 可以是 Manual / CmdFile / Automatic 這種)——
條件式有提到的用條件式的,其餘是文字欄。
"""
from __future__ import annotations

import ast
import io
import re
import zipfile

QUESTIONNAIRE = "run_universal_questionnaire_gui"

#: 開視窗的徵兆。import 到這些模組 / 呼叫到這些函式就算「會停下來等人」。
_GUI_MODULES = ("tkinter", "Tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6", "wx")
_GUI_CALLS = {"Tk", "Toplevel", "mainloop", "askdirectory", "askopenfilename",
              "askopenfilenames", "asksaveasfilename", "askstring", "askinteger",
              "askfloat", "askyesno", "askokcancel", "askquestion", "askretrycancel",
              "showinfo", "showwarning", "showerror", "input", "MessageBox",
              # ACQUAlyzer 腳本 API 自己的輸入框(ACQUALyzerScripting.tlb 的 IHelperFunctions)
              "NumberQuery", "NumberQueryEx", "TextQuery", "TextQueryEx",
              "ChoiceQuery", "ChoiceQueryEx",
              # MeasurementEngine 上會開編輯 / 設定視窗的方法
              "EditVariables", "ShowSettings", "EditActive", "EditStored", "Organize",
              "DoInputCalibration", "DoMouthEqualization", "DoHfrpCalibration"}
_GUI_CALL_RE = re.compile(r"^run_\w*gui$|_gui$|^show_\w*(dialog|message|msg)\w*$", re.I)
_WIN32_BOX = re.compile(r"^(MessageBox|DialogBox|GetOpenFileName|GetSaveFileName)\w*$")


# ── 從 BinData 取出原始碼 ───────────────────────────────────────

def unpack(blob) -> str:
    """BinData → 文字。ACQUA 把每個檔案各自包成一個只有一個檔的 zip。"""
    if blob is None:
        return ""
    b = bytes(blob)
    if b[:2] == b"PK":
        try:
            z = zipfile.ZipFile(io.BytesIO(b))
            names = z.namelist()
            if names:
                b = z.read(names[0])
        except zipfile.BadZipFile:
            pass
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


_RE_EXT = re.compile(r"<ExternalScriptFilename>(.*?)</ExternalScriptFilename>", re.S)
_RE_INLINE = re.compile(r"<Script>(.*?)</Script>", re.S)


def pick_sources(rows) -> dict:
    """SQL 撈回來的 [{row_id, filename, blob}] → {row_id: {"file", "source"}}。

    一個 SMD 會有一個 .aqs 和若干個附檔;.aqs 指名用哪支 .py。
    沒指名(或指名的不在)就拿唯一的那支 .py。
    程式碼也可能直接寫在 .aqs 裡(`<Script>…</Script>`)—— 2026-12-21 ZoomRooms 的
    62 個「switch devices」都是這樣,沒有任何 .py 附檔。
    """
    import html
    by_row: dict = {}
    for r in rows or []:
        by_row.setdefault(int(r["row_id"]), []).append(r)
    out = {}
    for rid, files in by_row.items():
        want, inline = None, None
        for f in files:
            if str(f.get("filename") or "").lower().endswith(".aqs"):
                text = unpack(f.get("blob"))
                m = _RE_EXT.search(text)
                if m:
                    want = m.group(1).strip().lower()
                m = _RE_INLINE.search(text)
                if m and m.group(1).strip():
                    inline = {"file": str(f["filename"]).strip() + " (inline)",
                              "source": html.unescape(m.group(1))}
        pys = [f for f in files if str(f.get("filename") or "").lower().endswith(".py")]
        hit = [f for f in pys if str(f["filename"]).strip().lower() == want] if want else []
        f = (hit or (pys if len(pys) == 1 else []) or [None])[0]
        if f is not None:
            out[rid] = {"file": str(f["filename"]).strip(), "source": unpack(f.get("blob"))}
        elif inline:
            out[rid] = inline
    return out


# ── 會不會開視窗 ────────────────────────────────────────────────
#
# 分兩級,因為過夜時兩種的後果不一樣:
#
#   WAITS  一定會停下來等人(精靈、選資料夾、「請把音量調到 100 %」)
#          → 自動勾選不勾,畫面標「wizard / opens a window」
#   MAY    只有特殊情況才問(多台 labCORE 時問選哪台、出錯時跳訊息框)
#          → 照常跑;真的跳出來時由視窗監看器接手(規則見 winwatch)
#
# 「一定」= 那個呼叫不在 if / while / except 裡(`if __name__ == "__main__":` 例外,
# 那就是腳本的主體)。2026-12-21 讀 HSL 4.2.1 時發現:LabCore 只在接了好幾台時才
# ChoiceQuery、存 delay 只在 create_report=True 時跳 MessageBox —— 不分兩級的話,
# 所有碰到 labCORE 的腳本都會被當成「要人」。

WAITS, MAY = "waits", "may"



def _call_name(node):
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return ""


def _is_main_guard(node):
    t = getattr(node, "test", None)
    return (isinstance(node, ast.If) and isinstance(t, ast.Compare)
            and isinstance(t.left, ast.Name) and t.left.id == "__name__")


def _nodes(node):
    """ast.walk,但不進到巢狀的 def / class / lambda。"""
    yield node
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield from _nodes(child)


def _marker(n, gui_imports):
    """單一節點是不是開視窗的東西。回理由或 ''。"""
    if isinstance(n, ast.Call):
        name = _call_name(n)
        if name == QUESTIONNAIRE:
            return "asks questions (%s)" % QUESTIONNAIRE
        if name in _GUI_CALLS or _GUI_CALL_RE.search(name or ""):
            return "calls %s() (opens a window)" % name
        if name in gui_imports:
            return "uses %s (opens a window)" % name
    elif isinstance(n, ast.Attribute) and _WIN32_BOX.match(n.attr):
        return "uses %s (Windows message box)" % n.attr
    elif isinstance(n, ast.Name) and n.id in gui_imports:
        return "uses %s (opens a window)" % n.id
    return ""


_EXT_CALLS = {"system", "popen", "startfile", "Popen", "call", "check_call", "check_output",
              "run", "ShellExecute", "ShellExecuteEx", "WinExec", "spawnl", "spawnv"}
_EXT_MODULES = {"os", "subprocess", "win32api", "shell", "win32process"}


def _external(n):
    """呼叫外部程式(os.system、subprocess…)→ 理由;那支程式會不會開視窗看不到。"""
    f = n.func
    hit = ((isinstance(f, ast.Attribute) and f.attr in _EXT_CALLS
            and isinstance(f.value, ast.Name) and f.value.id in _EXT_MODULES)
           or (isinstance(f, ast.Name) and f.id == "Popen"))
    if not hit:
        return ""
    arg = _literal(n.args[0]) if n.args else None
    return "runs an external program%s — what it does cannot be read" % (
        (" (%s)" % str(arg)[:80]) if isinstance(arg, str) else "")


def _hit_of(n, imp, lib, own):
    """節點 n → (級別, 理由) 或 None。級別是「被呼叫的那個東西本身」的級別。"""
    why = _marker(n, imp)
    if why:
        return WAITS, why
    if not isinstance(n, ast.Call):
        return None
    ext = _external(n)
    if ext:
        return MAY, ext
    f = n.func
    if isinstance(f, ast.Name) and f.id in lib:
        return lib[f.id][0], "calls %s → %s" % (f.id, lib[f.id][1])
    if isinstance(f, ast.Attribute):
        base = f.value
        if own and isinstance(base, ast.Name) and base.id == "self" and f.attr in own:
            return own[f.attr][0], "calls self.%s → %s" % (f.attr, own[f.attr][1])
        if isinstance(base, ast.Call) and isinstance(base.func, ast.Name):
            key = base.func.id + "." + f.attr            # Cls(...).run()
            if key in lib:
                return lib[key][0], "calls %s → %s" % (key, lib[key][1])
    return None


def _expr_hits(stmt, imp, lib, own):
    """一個「簡單」敘述(不是 if / while / try …)裡所有的命中。"""
    return [h for n in _nodes(stmt) for h in [_hit_of(n, imp, lib, own)] if h]


_RAISED = "\x00raised"          # 這條路一定以 raise 結束(出錯中止)—— 不算「沒問」


def _must(stmts, imp, lib, own):
    """依序執行這串敘述,是不是**一定**會碰到 WAITS 等級的東西 → 理由 / '' / _RAISED。

    if:每一條**不是出錯中止**的分支都會碰到才算(官方 DUT 精靈三個分支各呼叫一次
    問卷 = 一定;Set nominal DUT playback volume 的 USB / Bluetooth 都問音量,
    else 是 raise —— 也算一定)。`if __name__ == "__main__":` 就是主體,照算。
    while / except 不算一定。
    """
    for st in stmts or []:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(st, ast.Raise):
            return _RAISED
        if isinstance(st, ast.If):
            for h in _expr_hits(st.test, imp, lib, own):
                if h[0] == WAITS:
                    return h[1]
            if _is_main_guard(st):
                r = _must(st.body, imp, lib, own)
            else:
                a, b = _must(st.body, imp, lib, own), _must(st.orelse, imp, lib, own)
                if a and b:
                    r = b if a == _RAISED else a
                else:
                    r = ""
            if r:
                return r
        elif isinstance(st, (ast.For, ast.AsyncFor, ast.With, ast.AsyncWith)):
            head = st.iter if isinstance(st, (ast.For, ast.AsyncFor)) else None
            for h in (_expr_hits(head, imp, lib, own) if head is not None else []):
                if h[0] == WAITS:
                    return h[1]
            r = _must(st.body, imp, lib, own)
            if r and r != _RAISED:
                return r
        elif isinstance(st, ast.Try):
            r = _must(st.body, imp, lib, own) or _must(st.finalbody, imp, lib, own)
            if r and r != _RAISED:
                return r
        elif isinstance(st, ast.While):
            for h in _expr_hits(st.test, imp, lib, own):
                if h[0] == WAITS:
                    return h[1]
        else:
            for h in _expr_hits(st, imp, lib, own):
                if h[0] == WAITS:
                    return h[1]
    return ""


def _gui_imports(tree):
    """這支模組從視窗套件 import 進來的名字(Tk、filedialog、messagebox…)。"""
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] in _GUI_MODULES:
            out.update(a.asname or a.name for a in n.names)
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.name.split(".")[0] in _GUI_MODULES:
                    out.add((a.asname or a.name).split(".")[0])
    return out


def _scan(node, imp, lib, own=None):
    """一段程式(整支模組或一個函式)會不會開視窗 → (WAITS|MAY|'', 理由)。

    lib  已知會開視窗的函式 / 類別 {名字: (級別, 理由)}
    own  這個類別自己的方法 {名字: (級別, 理由)} —— 處理 self.x() 與 Cls(...).x()
    """
    body = node.body if hasattr(node, "body") and isinstance(node.body, list) else [node]
    why = _must(body, imp, lib, own)
    if why and why != _RAISED:
        return WAITS, why
    for n in _nodes(node):
        h = _hit_of(n, imp, lib, own)
        if h:
            return MAY, h[1]
    return "", ""


def library_gui_names(files) -> dict:
    """HSL 這類函式庫裡會開視窗的函式 / 類別 → {名字: (WAITS|MAY, 理由)}。

    files = {路徑: 原始碼}。為什麼要讀函式庫:專案腳本呼叫的是 HSL 的函式
    (`run_bgn_wizard_gui`、以後可能叫別的名字),靠名字猜會漏;HSL 本身就在
    資料庫裡,直接讀它最準,換資料庫、換 HSL 版本也成立。

    類別:`__init__` 一定會開 = WAITS;其他方法會開的另外記成 `類別.方法`
    (給 `Cls(...).run()` 用)。屬性呼叫 `x.foo()` 不擴散 —— 方法名太常撞名。
    """
    funcs, classes = [], []
    for src in (files or {}).values():
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        imp = _gui_imports(tree)
        for n in ast.walk(tree):
            if isinstance(n, ast.ClassDef):
                classes.append((n, imp))
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs.append((n, imp))
    lib: dict = {}
    for _ in range(20):                          # 擴散到不再變為止
        before = dict(lib)
        for node, imp in funcs:
            r = _scan(node, imp, lib)
            if r[0] and (node.name not in lib or (r[0] == WAITS and lib[node.name][0] == MAY)):
                lib[node.name] = r
        for cls, imp in classes:
            own: dict = {}
            for _ in range(5):
                for m in cls.body:
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        r = _scan(m, imp, lib, own)
                        if r[0]:
                            own[m.name] = r
            for mname, r in own.items():
                lib[cls.name + "." + mname] = r
            init = own.get("__init__")
            if init:
                lib[cls.name] = init
            elif own and cls.name not in lib:
                lib[cls.name] = (MAY, "some methods open a window, e.g. %s" % next(iter(own)))
        if lib == before:
            break
    return lib


def library_files(blob) -> dict:
    """HSL_<版本>.zip(外面又包一層 zip)→ {路徑: 原始碼}。"""
    if blob is None:
        return {}
    b = bytes(blob)
    out = {}
    try:
        z = zipfile.ZipFile(io.BytesIO(b))
        names = z.namelist()
        if len(names) == 1 and names[0].lower().endswith(".zip"):
            z = zipfile.ZipFile(io.BytesIO(z.read(names[0])))
        for n in z.namelist():
            if n.lower().endswith(".py"):
                out[n] = z.read(n).decode("utf-8", "replace")
    except zipfile.BadZipFile:
        pass
    return out


def gui_check(source: str, library_gui=None):
    """這支腳本會不會開視窗等人 → (WAITS|MAY|'', 理由)。

    看的是程式本身:import 了視窗套件、呼叫了開對話框的函式,或者呼叫了
    函式庫(HSL)裡會開視窗的函式(library_gui = library_gui_names 的結果)。
    解析失敗(語法錯)時退回字串比對、當成 WAITS —— 寧可多標,不要漏標。
    """
    if not source:
        return "", ""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        hit = re.search(r"\b(tkinter|%s|messagebox|filedialog)\b" % QUESTIONNAIRE, source)
        return (WAITS, "source mentions %s" % hit.group(1)) if hit else ("", "")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] in _GUI_MODULES:
                    return WAITS, "imports %s (opens a window)" % a.name
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in _GUI_MODULES:
                return WAITS, "imports %s (opens a window)" % node.module
    lib = dict(library_gui or {})
    # 只認這支腳本真的從函式庫 import 進來的名字
    imported = {a.asname or a.name: a.name for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom) and n.module for a in n.names}
    local = {alias: lib[name] for alias, name in imported.items() if name in lib}
    local.update({k: v for k, v in lib.items() if "." in k and k.split(".")[0] in imported})
    # 腳本自己定義的函式也要擴散(main() 呼叫 helper(),helper 開視窗)
    defs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for _ in range(5):
        for d in defs:
            r = _scan(d, set(), local)
            if r[0]:
                local[d.name] = r
    return _scan(tree, set(), local)


def gui_reason(source: str, library_gui=None) -> str:
    """一定會停下來等人 → 理由;否則 ''。"""
    level, why = gui_check(source, library_gui)
    return why if level == WAITS else ""


# ── 把 questionnaire 的題目讀出來 ──────────────────────────────

class _FStrings(ast.NodeTransformer):
    """f'… {x} …' → '… {x} …'(選項標籤裡常放連線種類之類的變數,值本身是字面的);
    名字換成腳本裡直接賦值的常數(`vol_ctrl_var_name = 'VOL_control'`)。"""
    def __init__(self, consts=None):
        self.consts = consts or {}

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load) and node.id in self.consts:
            return ast.copy_location(ast.Constant(value=self.consts[node.id]), node)
        return node

    def visit_JoinedStr(self, node):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(str(v.value))
            else:                                  # 語法上只剩 FormattedValue
                parts.append("{%s}" % ast.unparse(v.value))
        return ast.copy_location(ast.Constant(value="".join(parts)), node)


def _literal(node, consts=None):
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        pass
    try:
        import copy
        tree = _FStrings(consts).visit(copy.deepcopy(node))
        return ast.literal_eval(ast.fix_missing_locations(tree))
    except (ValueError, SyntaxError, TypeError):
        return None


def _constants_of(tree):
    """`名字 = 字面常數` 的賦值(只取整支腳本裡只被賦值一次的,免得取到錯的那一次)。"""
    seen, out = {}, {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    seen[t.id] = seen.get(t.id, 0) + 1
                    if isinstance(n.value, ast.Constant) and isinstance(
                            n.value.value, (str, int, float, bool)):
                        out[t.id] = n.value.value
    return {k: v for k, v in out.items() if seen.get(k) == 1}


def _parents(tree):
    par = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            par[child] = node
    return par


def _stmt_list_of(stmt, par):
    """stmt 所在的那一串敘述(函式本體 / if 的某一支)。"""
    p = par.get(stmt)
    for field in ("body", "orelse", "finalbody"):
        lst = getattr(p, field, None)
        if isinstance(lst, list) and stmt in lst:
            return lst
    return []


def _owning_stmt(node, par):
    while node is not None and not isinstance(node, ast.stmt):
        node = par.get(node)
    return node


def _norm_triggers(spec, frames_by_title):
    """{'觸發的題目': 選項標籤 或 [標籤…]} → [{"var", "in": [值…]}](任一成立就灰)。

    單選題的觸發 → 那個變數等於其中一個值;勾選題的觸發 → 那幾格其中一格有勾。
    """
    out = []
    for trig_title, opts in (spec or {}).items():
        f = frames_by_title.get(trig_title)
        if f is None:
            continue
        labels = opts if isinstance(opts, list) else [opts]
        if f["type"] == "radio":
            vals = [o["value"] for o in f["options"] if o["label"] in labels]
            if vals:
                out.append({"var": f["var"], "in": vals})
        else:
            for o in f["options"]:
                if o["label"] in labels:
                    out.append({"var": o["var"], "in": [True]})
    return out


def _frame(d):
    """一個 query dict → 一題。看不懂的回 None(丟掉,不硬猜)。"""
    if not isinstance(d, dict) or not d.get("Frame Title") or not d.get("Options"):
        return None
    opts = [str(x) for x in d["Options"]]
    tips = list(d.get("Tooltips") or [])
    tip = lambda i: str(tips[i]) if i < len(tips) else ""          # noqa: E731
    if d.get("CheckBoxesFlag"):
        names = list(d.get("VarNamePerCheckBox") or [])
        if len(names) != len(opts):
            return None
        defs = list(d.get("DefaultCheckBoxesValues") or [False] * len(opts))
        return {"title": str(d["Frame Title"]), "type": "checks",
                "options": [{"label": opts[i], "var": str(names[i]), "tip": tip(i),
                             "default": bool(defs[i]) if i < len(defs) else False}
                            for i in range(len(opts))],
                "_gray": d.get("GrayOutWholeFrame") or {},
                "_gray_items": d.get("GrayOutSingleRadioButtonOrCheckBox") or {}}
    if not d.get("VarName"):
        return None
    vals = list(d.get("Values") or opts)
    if len(vals) != len(opts):
        return None
    pos = d.get("DefaultRadioButtonBulletPosition", 0)
    pos = pos if isinstance(pos, int) and 0 <= pos < len(opts) else 0
    return {"title": str(d["Frame Title"]), "type": "radio", "var": str(d["VarName"]),
            "options": [{"label": opts[i], "value": vals[i], "tip": tip(i)}
                        for i in range(len(opts))],
            "default": vals[pos],
            "_gray": d.get("GrayOutWholeFrame") or {},
            "_gray_items": d.get("GrayOutSingleRadioButtonOrCheckBox") or {}}


def parse_wizard(source: str):
    """原始碼 → {"frames": [...], "constants": {var: value}};不是 questionnaire 回 None。

    一支腳本裡可能有好幾個呼叫(官方 DUT 精靈依 labCORE 有沒有藍牙模組分三支),
    取**題目最多**的那一個 —— 其他幾支是它的子集,只差在藍牙那一題。

    每一題:
      radio   {"title", "type": "radio", "var", "default",
               "options": [{"label", "value", "tip"}],
               "gray": [{"var", "in"}], "gray_items": {值: [{"var", "in"}]}}
      checks  {"title", "type": "checks",
               "options": [{"label", "var", "tip", "default"}],
               "gray": [...], "gray_items": {變數: [...]}}
    gray = 任一條件成立時整題灰掉(變數刪掉);gray_items = 單一選項灰掉的條件。
    """
    try:
        tree = ast.parse(source or "")
    except SyntaxError:
        return None
    par = _parents(tree)
    consts = _constants_of(tree)
    assigns = []                                  # (lineno, name, value node)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigns.append((node.lineno, t.id, node.value))
    best = None
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _call_name(node) == QUESTIONNAIRE):
            continue
        dicts = []
        for a in node.args:
            if isinstance(a, ast.Dict):
                dicts.append(_literal(a, consts))
            elif isinstance(a, ast.Name):
                cands = [v for ln, n, v in assigns if n == a.id and ln <= node.lineno]
                if cands:
                    dicts.append(_literal(cands[-1], consts))
        frames = [f for f in (_frame(d) for d in dicts) if f]
        if best is None or len(frames) > len(best[0]):
            best = (frames, node)
    if not best or not best[0]:
        return None
    frames, call = best

    by_title = {f["title"]: f for f in frames}
    for f in frames:
        f["gray"] = _norm_triggers(f.pop("_gray"), by_title)
        gi = {}
        for label, spec in (f.pop("_gray_items") or {}).items():
            opt = next((o for o in f["options"] if o["label"] == label), None)
            if opt is None:
                continue
            key = opt["value"] if f["type"] == "radio" else opt["var"]
            conds = _norm_triggers(spec, by_title)
            if conds:
                gi[key] = conds
        f["gray_items"] = gi

    # 跟 questionnaire 同一串、參數全是字面值的 save_var(...) —— 每次按 OK 都會寫的固定值
    constants = {}
    stmt = _owning_stmt(call, par)
    for s in _stmt_list_of(stmt, par):
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) \
                and _call_name(s.value) == "save_var" and len(s.value.args) >= 2:
            name, value = _literal(s.value.args[0], consts), _literal(s.value.args[1], consts)
            if isinstance(name, str) and isinstance(value, (bool, int, float, str)):
                constants[name] = value
    return {"frames": frames, "constants": constants}


# ── 按下 OK 會寫什麼(照抄 HSL)──────────────────────────────────

def _hit(conds, state):
    return any(state.get(c["var"]) in c["in"] for c in conds or [])


def frame_vars(f):
    return [f["var"]] if f["type"] == "radio" else [o["var"] for o in f["options"]]


def resolve(frames, answers):
    """表單的答案 → ACQUA 會留下的狀態。完全照 HSL UniversalQuestionnaire 的規則。

    answers  {變數: 值};沒給的用那一題的預設(單選 = 預設那一格,勾選 = 預設值)
    回 {"values": {變數: 值}(會寫的), "deleted": [變數](會刪的),
        "grayed": [題目標題], "changed": [(變數, 原本, 改成, 為什麼)]}

    HSL 每改一格就重算一次灰掉,所以這裡迭代到不再變為止。
    """
    answers = answers or {}
    state = {}
    for f in frames:
        if f["type"] == "radio":
            v = answers.get(f["var"])
            ok = [o["value"] for o in f["options"]]
            state[f["var"]] = v if v in ok else f["default"]
        else:
            for o in f["options"]:
                v = answers.get(o["var"])
                state[o["var"]] = bool(v) if isinstance(v, bool) else (
                    str(v).strip().lower() in ("true", "1", "yes", "on")
                    if v is not None else o["default"])
    asked = dict(state)
    grayed = []
    for _ in range(8):
        before = dict(state)
        grayed = [f["title"] for f in frames if _hit(f.get("gray"), state)]
        for f in frames:
            if f["title"] in grayed:               # 整題灰掉 → 回預設(之後會被刪掉)
                if f["type"] == "radio":
                    state[f["var"]] = f["default"]
                else:
                    for o in f["options"]:
                        state[o["var"]] = o["default"]
                continue
            for key, conds in (f.get("gray_items") or {}).items():
                if not _hit(conds, state):
                    continue
                if f["type"] == "radio":
                    if state[f["var"]] == key:     # 選到被灰掉的那格 → 改選第一個別的
                        other = next((o["value"] for o in f["options"] if o["value"] != key), key)
                        state[f["var"]] = other
                else:
                    opt = next(o for o in f["options"] if o["var"] == key)
                    state[key] = opt["default"]
        if state == before:
            break
    deleted = [v for f in frames if f["title"] in grayed for v in frame_vars(f)]
    values = {k: v for k, v in state.items() if k not in deleted}
    changed = []
    for k, v in asked.items():
        if k in deleted:
            if answers.get(k) not in (None, False, ""):
                changed.append((k, answers.get(k), None, "question greyed out"))
        elif v != values[k]:
            changed.append((k, v, values[k], "option greyed out"))
    return {"values": values, "deleted": deleted, "grayed": grayed, "changed": changed}


# ── 自己畫視窗的腳本:它存了哪些變數 ──────────────────────────────
#
# 讀不到表單(不是 questionnaire)的腳本 —— BGN Wizard 的 run_bgn_wizard_gui、
# wav 匯出的 WavExportGUI —— 題目畫在它自己的視窗裡,但**按 OK 之後做的事**
# 一樣是把值存成 DUT 變數。存哪些變數看得到:
#
#     寫:save_var(NAME, 值, ...)、Variables.GetItemOrAdd(NAME)
#     讀:get_var_value(NAME, var_type=...)、Variables.GetItem / Exists(NAME)
#
# **只回寫入的變數** —— 讀的可能是別支腳本或量測產生的(Lvl_CodedUS 這種),
# 讀只拿來判斷型別(get_var_value 的 var_type=bool / int / float)。
#
# NAME 怎麼解:字面字串、模組常數、`self.x`(類別裡 `self.x = '字串'`)、
# `類別.X`(類別層級 `X = '字串'`)。解不出來(迴圈變數)而且在某個類別裡的,
# 就拿那個類別層級的識別字形字串常數 —— BGNSettings 就是這樣:
# `for var_name in self.valid_keys(): Variables.GetItem(var_name)`,
# 而 valid_keys 回的就是 Control / Connection / Software … 那幾個常數。
#
# 會跟著呼叫走進函式庫(HSL):腳本呼叫 run_bgn_wizard_gui → 它用 BGNSettings。
# 值的型別:save_var 的值是 tkinter 的 BooleanVar / IntVar / DoubleVar 的 .get()、
# True / False,或讀的時候 var_type=bool / int / float,就分別當勾選 / 數字,其餘當文字。選項(Automatic / USB …)讀不出來,
# 條件式有提到的話由 wizard.build_wizard 補上。

_VAR_WRITES = {"save_var", "GetItemOrAdd"}
_VAR_FUNCS = {"save_var", "get_var_value"}
_VAR_METHODS = {"GetItemOrAdd", "GetItem", "Exists"}
_TK_KIND = {"BooleanVar": "bool", "IntVar": "number", "DoubleVar": "number"}
_TYPE_KIND = {"bool": "bool", "int": "number", "float": "number"}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_UNITS = 400


def _ctor_name(node):
    return _call_name(node) if isinstance(node, ast.Call) else ""


def _class_info(cls):
    """類別層級的字串常數、`self.x = '字串'`、`self.x = 某類別()`。"""
    consts, attrs, ctors = {}, {}, {}
    for st in cls.body:
        if isinstance(st, ast.Assign) and isinstance(st.value, ast.Constant) \
                and isinstance(st.value.value, str):
            for t in st.targets:
                if isinstance(t, ast.Name):
                    consts[t.id] = st.value.value
    for n in ast.walk(cls):
        if not isinstance(n, ast.Assign):
            continue
        for t in n.targets:
            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                    and t.value.id == "self":
                if isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
                    attrs[t.attr] = n.value.value
                elif _ctor_name(n.value):
                    ctors[t.attr] = _ctor_name(n.value)
    return {"consts": consts, "attrs": attrs, "ctors": ctors}


def _is_var_call(n) -> bool:
    """save_var(...) / get_var_value(...) / Variables.GetItemOrAdd(...) 這類、而且有引數。"""
    if not isinstance(n, ast.Call) or not n.args:
        return False
    if isinstance(n.func, ast.Name):
        return n.func.id in _VAR_FUNCS
    return (isinstance(n.func, ast.Attribute) and n.func.attr in _VAR_METHODS
            and isinstance(n.func.value, ast.Name) and n.func.value.id == "Variables")


def stored_variables(source: str, files=None) -> list:
    """這支腳本(連同它呼叫到的函式庫)**寫入**哪些 DUT 變數 → [{name, kind}]。

    kind:"bool" / "number" / "text"。照第一次看到的順序。解析失敗回 []。
    """
    try:
        script = ast.parse(source or "")
    except SyntaxError:
        return []
    trees = []
    for src in (files or {}).values():
        try:
            trees.append(ast.parse(src))
        except SyntaxError:
            continue
    funcs: dict = {}
    classes: dict = {}
    consts_of: dict = {}
    for t in [script] + trees:
        consts_of[id(t)] = _constants_of(t)
        for top in t.body:
            if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs.setdefault(top.name, []).append((top, t))
            elif isinstance(top, ast.ClassDef):
                classes.setdefault(top.name, []).append((top, t))
    info = {}

    def cinfo(cls):
        if id(cls) not in info:
            info[id(cls)] = _class_info(cls)
        return info[id(cls)]

    def resolve(arg, cls, mod):
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return [arg.value]
        if isinstance(arg, ast.Name):
            v = consts_of[id(mod)].get(arg.id)
            return [v] if isinstance(v, str) else None
        if isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name):
            if arg.value.id == "self" and cls is not None:
                v = cinfo(cls)["attrs"].get(arg.attr) or cinfo(cls)["consts"].get(arg.attr)
                return [v] if v else None
            for c, _m in classes.get(arg.value.id, []):
                v = cinfo(c)["consts"].get(arg.attr)
                if v:
                    return [v]
        return None

    def kind_of(value, cls):
        # self.x.get(),self.x = BooleanVar()
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) \
                and value.func.attr == "get" and isinstance(value.func.value, ast.Attribute) \
                and isinstance(value.func.value.value, ast.Name) \
                and value.func.value.value.id == "self" and cls is not None:
            return _TK_KIND.get(cinfo(cls)["ctors"].get(value.func.value.attr, ""), "text")
        if isinstance(value, ast.Constant) and isinstance(value.value, bool):
            return "bool"
        return "text"

    found: dict = {}
    written: list = []
    queue = [(n, script, n if isinstance(n, ast.ClassDef) else None) for n in script.body]
    seen: set = set()
    while queue and len(seen) < _MAX_UNITS:
        unit, mod, cls = queue.pop(0)
        if id(unit) in seen:
            continue
        seen.add(id(unit))
        for n in ast.walk(unit):
            # 跟著呼叫 / 引用走進函式庫的函式與類別
            ref = None
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                ref = n.func.id
            elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
                ref = n.value.id
            if ref:
                queue += [(f, m, None) for f, m in funcs.get(ref, [])]
                queue += [(c, m, c) for c, m in classes.get(ref, [])]
            if not (isinstance(n, ast.Call) and _is_var_call(n)):
                continue
            name = _call_name(n)
            names = resolve(n.args[0], cls, mod)
            if names is None:
                # 解不出來:在類別裡就拿那個類別層級、長得像變數名的字串常數
                names = ([v for v in cinfo(cls)["consts"].values() if _IDENT.match(v)]
                         if cls is not None else [])
            kind = "text"
            if name == "save_var" and len(n.args) > 1:
                kind = kind_of(n.args[1], cls)
            for k in n.keywords:
                if k.arg == "var_type" and isinstance(k.value, ast.Name):
                    kind = _TYPE_KIND.get(k.value.id, kind)
            for v in (x for x in names if _IDENT.match(x)):
                if v not in found or (found[v] == "text" and kind != "text"):
                    found[v] = kind
                if name in _VAR_WRITES and v not in written:
                    written.append(v)
    return [{"name": v, "kind": found[v]} for v in written]
