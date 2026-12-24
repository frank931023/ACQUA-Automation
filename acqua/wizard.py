# -*- coding: utf-8 -*-
"""DUT 屬性表單 —— ACQUA 精靈的答案,事前填好、開跑前寫進 ACQUA。

表單從哪來(依可信度)
────────────────────
① **精靈腳本本身**(2026-12-21 起)—— 腳本測項的原始碼存在資料庫裡,
   HEAD 的精靈多半是 `run_universal_questionnaire_gui(題目 dict…)`,
   題目、選項、預設、灰掉規則都照抄得到。按 OK 會寫什麼也照抄 HSL。
   見 acqua/scriptwiz.py。

② **自己畫視窗的腳本寫了哪些變數**(2026-12-23 起,scriptwiz.stored_variables)
   —— BGN Wizard、wav 匯出這種:題目讀不到,但按 OK 後存哪些變數看得到
   (連同它呼叫的 HSL)。只收「一定會開窗」的腳本、只收它**寫入**的變數。
   選項讀不出來:條件式有提到的用條件式的選項,其餘是文字 / 勾選 / 數字欄。

③ **從條件式反推**(scan_variables)—— 只用在上面都讀不到的變數上。
   每個變數的可能值寫在
   `TreeItems.ConditionalExecution` 裡:

    <Condition>
      <Variable>BGNSoftware</Variable>
      <Relation>0</Relation>          ← 0 = 等於
      <Value>HAE</Value>
    </Condition>

   ⚠️ 這是推的:選項只看得到條件式提到的值,選項之間的連動也看不到。
   以前整張表都這樣推,結果 DUT_speakerphone_type 少了 Both,而且表單讓人
   選出官方精靈不可能產生的組合(Personal + 3.5 m)。
"""
from __future__ import annotations

from collections import defaultdict

from .condeval import (parse, REL_EQ, REL_NE, REL_IS_TRUE, REL_IS_FALSE,
                       REL_GE, REL_LE, REL_LT, REL_GT)

#: 數值比較用到的關係運算子。只被這些用到的變數 = 量測過程算出來的。
_NUMERIC_RELS = {REL_GE, REL_LE, REL_LT, REL_GT}

#: 人能事先設定的關係運算子(等於 / 不等於 / 為真 / 為假)。
_SETTABLE_RELS = {REL_EQ, REL_NE, REL_IS_TRUE, REL_IS_FALSE}


def scan_variables(tree_rows, prefixes=None):
    """掃出專案裡所有被條件式用到的變數。

    回傳 [{
        "name":     變數名
        "kind":     "choice"(有列舉值)/ "bool"(為真/為假)/ "number"
        "values":   ["Personal", "Shared"]     kind == choice 才有
        "used_by":  被幾個節點的條件式引用
        "relations": [0, 1, ...]               出現過哪些關係運算子
    }]
    依「影響幾個測項」由多到少排序 —— 影響最大的擺前面,人比較好選。

    ⭐ 哪些變數該進精靈:**看它被怎麼使用**,不是看它叫什麼名字。

    只被數值比較(>= <= < >)用到的變數,值是量測過程算出來的
    (`Lvl_CodedUS_MAX`、`RCV_SFI_VIOL` 這種),人沒辦法事先設,
    放進精靈只會讓人以為可以填。反之只要出現過 == / != / 為真 / 為假,
    就是人設得了的。

    先前是靠寫死的前綴清單(DUT_ / HRT_ / …)。盤點發現那份清單漏掉
    Lvl_ / RCV_ / SND_ / VOL_ / VolCntrl_ —— 結論碰巧一樣,但理由是錯的,
    而且換一個資料庫就要再補清單一次。

    `prefixes` 仍然保留:呼叫端要限定範圍時可以傳,預設不啟用。
    """
    vals = defaultdict(set)
    rels = defaultdict(set)
    used = defaultdict(int)

    for r in tree_rows:
        xml = r.get("ConditionalExecution") or ""
        spec = parse(str(xml)) if xml else None
        if not spec:
            continue
        for c in spec["conditions"]:
            name = (c.get("var") or "").strip()
            if not name:
                continue
            used[name] += 1
            rels[name].add(c.get("rel"))
            v = (c.get("val") or "").strip()
            if v:
                vals[name].add(v)

    out = []
    for name, n in used.items():
        if prefixes and not name.startswith(tuple(prefixes)):
            continue
        rset = rels[name]
        # 只被數值比較用到 = 量測過程算出來的,人設不了
        if rset and not (rset & _SETTABLE_RELS):
            continue
        vset = sorted(vals[name])
        if vset and (REL_EQ in rset or REL_NE in rset):
            kind = "choice"
        elif REL_IS_TRUE in rset or REL_IS_FALSE in rset:
            kind = "bool"
        else:
            kind = "number"
        out.append({
            "name": name,
            "kind": kind,
            "values": vset if kind == "choice" else [],
            "used_by": n,
            "relations": sorted(rset),
        })
    out.sort(key=lambda x: (-x["used_by"], x["name"]))
    return out


# ── 精靈 = 讀得到的腳本(準)+ 條件式反推(補洞)──────────────────────

def _items_of(frame):
    """一題 → 表單的變數列(給摘要、讀回、比對用)。"""
    if frame["type"] == "radio":
        return [{"name": frame["var"], "kind": "choice",
                 "values": [o["value"] for o in frame["options"]],
                 "labels": [o["label"] for o in frame["options"]],
                 "default": frame["default"]}]
    return [{"name": o["var"], "kind": "bool", "label": o["label"], "tip": o["tip"],
             "default": o["default"]} for o in frame["options"]]


def build_wizard(tree_rows, scripts=None, scopes_cfg=None, library=None):
    """這個專案的「DUT 屬性」表單。回 (groups, scopes)。

    tree_rows   整棵樹(要有 idTreeItem / Title / LeftNode / ConditionalExecution)
    scripts     scriptwiz.pick_sources 的結果 {row_id: {"file", "source"}}
    scopes_cfg  config 的 wizard_scopes {精靈標題: [變數前綴]} —— **只給讀不到
                表單、也讀不出寫了哪些變數的精靈用**(備援)
    library     {"files": 函式庫原始碼 {路徑: 原始碼}, "gui": library_gui_names 的結果}
                —— 自己畫視窗的腳本呼叫 HSL 才看得出它存了什麼;沒給就只看腳本本身

    groups 照樹狀順序:
      {"title": 題目, "wizard": 精靈的測項標題, "exact": True,
       "frame": scriptwiz 的那一題, "items": [...], "constants": {...}(只在第一題)}
      {"title": 測項標題, "wizard": ..., "exact": False, "from_script": True, "items": [...]}
          ← 自己畫視窗的腳本寫入的變數(scriptwiz.stored_variables)
      {"title": 精靈標題 / 其他, "wizard": ..., "exact": False, "items": [...]}
          ← 腳本讀不到時,從條件式反推(scan_variables)的變數
    scopes = {精靈的測項標題: [它管的變數名]}(按測項列上的「⋯」時只顯示這些)
    """
    from .scriptwiz import WAITS, frame_vars, gui_check, parse_wizard, stored_variables
    lib_files = (library or {}).get("files") or {}
    lib_gui = (library or {}).get("gui") or {}
    rows = sorted(tree_rows or [], key=lambda r: r.get("LeftNode") or 0)
    groups, scopes, covered, seen = [], {}, set(), set()
    for r in rows:
        rid = int(r["idTreeItem"])
        src = (scripts or {}).get(rid)
        w = parse_wizard(src["source"]) if src else None
        if not w:
            continue
        title = (r.get("Title") or "").strip()
        first = True
        for f in w["frames"]:
            key = (f["title"], tuple(frame_vars(f)))
            if key in seen:                       # 同一支精靈放在好幾個資料夾
                continue
            seen.add(key)
            g = {"title": f["title"], "wizard": title, "exact": True,
                 "frame": f, "items": _items_of(f)}
            if first and w["constants"]:
                g["constants"] = dict(w["constants"])
            first = False
            groups.append(g)
            covered.update(frame_vars(f))
            scopes.setdefault(title, []).extend(frame_vars(f))
        covered.update(w["constants"])

    scanned = scan_variables(rows)
    by_cond = {x["name"]: x for x in scanned}
    for r in rows:
        src = (scripts or {}).get(int(r["idTreeItem"]))
        title = (r.get("Title") or "").strip()
        # 讀得到表單的已經在上面;不一定開窗的(只有出錯才跳訊息)不是給人填的表單
        own = (src and title not in scopes and not parse_wizard(src["source"])
               and gui_check(src["source"], lib_gui)[0] == WAITS)
        names = [x for x in stored_variables(src["source"], lib_files)
                 if x["name"] not in covered] if own else []
        if names:
            items = [dict(by_cond[x["name"]]) if x["name"] in by_cond
                     else {"name": x["name"], "kind": x["kind"]} for x in names]
            groups.append({"title": title, "wizard": title, "exact": False,
                           "from_script": True, "items": items})
            scopes[title] = [x["name"] for x in items]
            covered.update(scopes[title])

    rest = [x for x in scanned if x["name"] not in covered]
    for title, prefixes in (scopes_cfg or {}).items():
        if title.startswith("_") or title in scopes or not isinstance(prefixes, list):
            continue
        picked = [x for x in rest if x["name"].startswith(tuple(prefixes))]
        if picked:
            groups.append({"title": title, "wizard": title, "exact": False, "items": picked})
            scopes[title] = [x["name"] for x in picked]
            rest = [x for x in rest if x not in picked]
    if rest:
        groups.append({"title": "Other variables the item conditions use",
                       "wizard": None, "exact": False, "items": rest})
    return groups, scopes


def wizard_items(groups):
    return [it for g in groups or [] for it in g.get("items") or []]


def _frames(groups):
    return [g["frame"] for g in groups or [] if g.get("exact") and g.get("frame")]


def _constants(groups):
    out = {}
    for g in groups or []:
        out.update(g.get("constants") or {})
    return out


# ── 計畫的 DUT 屬性 → ACQUA 變數 ─────────────────────────────
#
# 計畫存的是「精靈表單上填了什麼」。開跑前要把它變成 ACQUA 裡的變數,
# 而且**要跟按下官方精靈的 OK 一模一樣** —— 不然沒填的那幾個會沿用上一台
# 受測物留下的值,ACQUA 不會報錯。
#
#   讀得到表單的精靈(exact)   照 HSL 的規則算(scriptwiz.resolve):
#                               單選一定有值、勾選每格都寫、灰掉的整題刪掉、
#                               灰掉的單一選項回預設;再加上精靈固定會寫的值
#   讀不到表單的(反推的)     有填的照寫;勾選框沒勾寫 False(不存在的話
#                               ACQUA 會停下來問);選項沒選、ACQUA 有值 → 沿用
#                               並講出來;ACQUA 也沒有 → 不寫,開跑前的檢查
#                               會把要用到它的測項排除
#   量測產生的變數(MEASURED)  反推的那一類一律不碰。讀得到表單的照官方精靈
#                               (它也是直接蓋掉)
#   表單以外的(「其他變數」)  照寫

USER_DEFINED = 2        # EVariableState.USER_DEFINED,避免循環 import 在這裡寫死值
MEASURED = 1
#: dut_writes 的「計畫沒指定、沿用 ACQUA 的值」那種提示裡都有這段字;
#: 寫進 ACQUA 時這種提示用 warn 顯示(backend_base 靠它分辨)
KEEPS_ACQUA = "keeps ACQUA's current value"


def _truthy(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("", "0", "false", "no", "off", "none")


def norm_value(v):
    """比對用的正規化:讀回來的型別不一定跟寫進去的一樣(COM 會轉)。"""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return ("%g" % v)
    s = str(v).strip()
    try:
        return "%g" % float(s)
    except ValueError:
        low = s.lower()
        return low if low in ("true", "false") else s


def dut_writes(values, groups, current):
    """算出開跑前要對 ACQUA 做什麼。

    values   計畫的 DUT 屬性 {name: value}
    groups   build_wizard 的結果
    current  ACQUA 目前的變數 [{name, value, state}]

    回 (writes, deletes, notes):writes = {name: value} 要寫的;deletes = 要刪的
    (只列 ACQUA 裡真的有的);notes = 給人看的說明。
    """
    from .scriptwiz import resolve
    values = {k: v for k, v in (values or {}).items() if k and not k.startswith("_")}
    cur = {c["name"]: c for c in (current or [])}
    frames = _frames(groups)
    exact = {v for f in frames for v in ([f["var"]] if f["type"] == "radio"
                                         else [o["var"] for o in f["options"]])}
    r = resolve(frames, values)
    writes = dict(r["values"])
    writes.update(_constants(groups))
    deletes = [v for v in r["deleted"] if v in cur]
    notes = []
    for f in frames:
        if f["type"] == "radio" and f["var"] not in values and f["title"] not in r["grayed"]:
            notes.append("%s: not chosen in the plan → the wizard's default %r (as on a first run)"
                         % (f["var"], f["default"]))
    for name, was, now, why in r["changed"]:
        notes.append("%s: %s → %s (%s, the wizard does the same)"
                     % (name, was, "deleted" if now is None else repr(now), why))

    known = {it["name"]: it for g in groups or [] if not g.get("exact")
             for it in g.get("items") or []}
    for k, v in values.items():
        if k not in exact:
            writes[k] = v
    for name, it in known.items():
        if name in values or name in exact:
            continue
        c = cur.get(name)
        if c is not None and int(c.get("state") or 0) == MEASURED:
            continue
        if it["kind"] == "bool":
            if c is None:
                writes[name] = False             # 不存在 → ACQUA 會停下來問
            elif _truthy(c.get("value")):
                writes[name] = False
                notes.append("%s: not ticked in the plan → False (ACQUA had %r)"
                             % (name, c.get("value")))
        elif c is not None:
            notes.append("%s: not set in the plan, %s %r" % (name, KEEPS_ACQUA, c.get("value")))
    return writes, deletes, notes


def effective_vars(values, groups, current=None):
    """照這組 DUT 屬性開跑時,ACQUA 會有哪些變數(預測用,不碰 ACQUA)。"""
    writes, _deletes, _ = dut_writes(values, groups, current or [])
    from .scriptwiz import resolve
    gone = set(resolve(_frames(groups), values or {})["deleted"])
    out = {c["name"]: c.get("value") for c in (current or []) if c["name"] not in gone}
    out.update(writes)
    return out


def settable_names(groups):
    return {it["name"] for it in wizard_items(groups)}


def dut_mismatches(writes, readback, deletes=()):
    """寫完讀回來比對。回 [(name, 想要的, 讀到的)];空 = 全部照辦了。"""
    got = {r["name"]: r.get("value") for r in (readback or [])}
    bad = []
    for name, want in (writes or {}).items():
        if name not in got:
            bad.append((name, want, None))
        elif norm_value(got[name]) != norm_value(want):
            bad.append((name, want, got[name]))
    for name in deletes or ():
        if name in got:
            bad.append((name, "(deleted)", got[name]))
    return bad


def plan_dut_report(tree_rows, items, variables, scripts=None, scopes_cfg=None, library=None):
    """計畫編輯器要的東西:表單 + 照這組 DUT 屬性開跑時哪幾筆不會跑、為什麼。

    回 {"groups", "scopes",
        "not_for_dut": [{index, row_id, title, why}]   開跑時不送
        "defaults":    [{var, value}]                  單選題計畫沒選 → 用精靈預設
        "numbers":     {row_id: SMD 編號}}

    跟開跑時同一套規則(condeval.run_check),差別只在變數的來源:這裡用
    「照 HSL 規則算出來的值」,開跑時用寫進 ACQUA 之後讀回來的值。
    """
    from .condeval import run_check
    rows = []
    for row in tree_rows or []:
        r = dict(row)
        r["ConditionalExecution"] = (str(r["ConditionalExecution"])
                                     if r.get("ConditionalExecution") else "")
        rows.append(r)
    groups, scopes = build_wizard(rows, scripts, scopes_cfg, library)
    out = {"groups": groups, "scopes": scopes, "not_for_dut": [], "defaults": [],
           "numbers": {int(r["idTreeItem"]): int(r["Number"]) for r in rows
                       if r.get("Number") is not None}}
    values = variables or {}
    from .scriptwiz import resolve
    grayed = set(resolve(_frames(groups), values)["grayed"])
    out["defaults"] = [{"var": f["var"], "value": f["default"]} for f in _frames(groups)
                       if f["type"] == "radio" and f["var"] not in values
                       and f["title"] not in grayed]
    if not groups:
        return out
    index = {}
    for i, it in enumerate(items or []):
        try:
            index.setdefault(int(it.get("row_id")), i)
        except (TypeError, ValueError):
            continue
    chk = run_check(rows, list(index), effective_vars(values, groups),
                    settable=settable_names(groups))
    out["not_for_dut"] = [dict(x, index=index[x["row_id"]]) for x in chk["excluded"]]
    return out
