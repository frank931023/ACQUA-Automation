# -*- coding: utf-8 -*-
"""換資料庫之前先跑這支:這個庫的每個專案,我們讀不讀得懂?

為什麼要有這支(2026-12-21)
──────────────────────────
「哪些測項會開視窗等人」「精靈問什麼、按 OK 寫什麼」「條件式怎麼算」三件事,
服務都是**讀資料庫自己判斷**,不靠寫死的名單。但「讀得懂」是有前提的 ——
這支把前提一條一條對每個專案驗一遍,讀不懂的地方明確列出來,而不是讓服務
安靜地猜。用的是跟服務**同一套**程式碼(acqua/scriptwiz、wizard、condeval),
不是另寫一份規則。

會檢查
──────
  腳本    ・腳本型測項讀不讀得到原始碼(讀不到 → 只能退回 config 的標題清單)
          ・原始碼有沒有語法錯(有 → 一律當成會等人)
          ・專案有沒有帶函式庫(HSL);沒有 → 呼叫它的函式會不會開視窗無從判斷
  精靈    ・會問問題的腳本,題目讀不讀得出來(讀不出來 → 只能從條件式反推)
  條件式  ・Relation / Action / MatchConditions 有沒有出現我們不認得的值
          ・有沒有 <Disabled>true</Disabled>(語意是推的)
          ・有沒有變數只能從條件式反推(沒有任何讀得到的精靈會問它)

結果分三級:✗ 需要處理(服務會判斷錯)・ ⚠ 要知道(服務會退回保守做法)・ 資訊

用法(不需要 ACQUA,只連 SQL)
────
    python tools/audit_scripts.py                 伺服器上所有 ACQUA 資料庫
    python tools/audit_scripts.py --db 51_MS_Teams_Rev05_SP3
    python tools/audit_scripts.py --verbose       每個會等人的測項都列出來

結束碼:有 ✗ 回 1,否則 0。
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter

_TOOLS = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(_TOOLS)]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pythoncom                                               # noqa: E402

from acqua import scriptwiz as sw                              # noqa: E402
from acqua.condeval import parse                               # noqa: E402
from acqua.env import load_config                              # noqa: E402
from acqua.sqlcat import SqlCatalog, list_databases            # noqa: E402
from acqua.state import SharedState                            # noqa: E402
from acqua.wizard import build_wizard                          # noqa: E402

#: condeval 認得的值(語意見 acqua/condeval.py 的說明)
KNOWN_REL = {"0", "1", "2", "3", "4", "5", "6", "7"}
KNOWN_ACTION = {"0", "1"}
KNOWN_MATCH = {"0", "1"}


def audit_project(cat, pid, title, cfg, verbose):
    """回 (問題清單 [(級別, 訊息)], 摘要字串)。"""
    issues = []
    rows = cat.tree(project_id=pid)
    for r in rows:
        r["ConditionalExecution"] = str(r["ConditionalExecution"] or "")
    smds = [r for r in rows if r["ItemType"] == "IType_SMD"]
    num = {int(r["idTreeItem"]): r.get("Number") for r in smds}
    titles = {int(r["idTreeItem"]): (r["Title"] or "").strip() for r in rows}

    scripts = sw.pick_sources(cat.smd_scripts(project_id=pid))
    files, libs = {}, []
    for z in cat.project_libraries(project_id=pid):
        got = sw.library_files(z.get("blob"))
        if got:
            libs.append(str(z["filename"]).strip())
            files.update(got)
    lib = sw.library_gui_names(files)

    # ── 腳本 ──
    script_types = {int(x) for x in (cfg.get("manual_items") or {}).get("script_smd_types") or []}
    no_src = [r for r in smds if int(r.get("SMDType") or -1) in script_types
              and int(r["idTreeItem"]) not in scripts]
    if no_src:
        issues.append(("⚠", "%d 個腳本型測項讀不到原始碼 → 改用 config 的標題清單判斷,例如 %s"
                       % (len(no_src), ", ".join("%s %s" % (r.get("Number"), r["Title"].strip())
                                                 for r in no_src[:3]))))
    uses_hsl = any("HSL" in x["source"] for x in scripts.values())
    if uses_hsl and not files:
        issues.append(("⚠", "腳本 import HSL,但專案沒有帶函式庫 zip → 只能看函式名稱判斷"
                            "會不會開視窗(漏判的會在過夜時停住)"))
    waits, may, broken = [], [], []
    for rid, x in scripts.items():
        try:
            compile(x["source"], x["file"], "exec")
        except SyntaxError as exc:
            broken.append("%s %s(%s)" % (num.get(rid), titles.get(rid), exc.msg))
        level, why = sw.gui_check(x["source"], lib)
        if level == sw.WAITS:
            waits.append((num.get(rid) or 0, rid, why))
        elif level == sw.MAY:
            may.append(rid)
    if broken:
        issues.append(("⚠", "%d 支腳本有語法錯,一律當成會等人:%s" % (len(broken), "; ".join(broken[:3]))))

    # ── 精靈 ──
    groups, scopes = build_wizard(rows, scripts, cfg.get("wizard_scopes") or {})
    exact = Counter(g["wizard"] for g in groups if g.get("exact"))
    for n, rid, why in waits:
        if sw.QUESTIONNAIRE in why and titles.get(rid) not in exact:
            issues.append(("✗", "SMD %s「%s」是問卷,但題目讀不出來 → 表單只能從條件式反推"
                           % (n, titles.get(rid))))
    inferred = [it["name"] for g in groups if not g.get("exact") for it in g.get("items") or []]

    # ── 條件式 ──
    rel, act, match, disabled, n_cond = Counter(), Counter(), Counter(), 0, 0
    for r in rows:
        spec = parse(r["ConditionalExecution"])
        if not spec:
            continue
        n_cond += 1
        disabled += spec["disabled"]
        act[spec["action"]] += 1
        match[spec["match"]] += 1
        for c in spec["conditions"]:
            rel[c["rel"]] += 1
    for name, cnt, known in (("Relation", rel, KNOWN_REL), ("Action", act, KNOWN_ACTION),
                             ("MatchConditions", match, KNOWN_MATCH)):
        bad = {k: v for k, v in cnt.items() if k not in known}
        if bad:
            issues.append(("✗", "條件式出現不認得的 %s:%s → 預測會不準,要先補 condeval"
                           % (name, bad)))
    if disabled:
        issues.append(("⚠", "%d 個條件式是 <Disabled>true</Disabled>(當成沒有條件 —— 語意是推的)"
                       % disabled))

    # ── config 的標題清單 vs 原始碼 ──
    listed = {str(t).strip() for t in (cfg.get("manual_items") or {}).get("titles") or []}
    by_src = {titles.get(rid) for _, rid, _ in waits}
    for t in sorted(listed & set(titles.values())):
        rids = [rid for rid in scripts if titles.get(rid) == t]
        if rids and t not in by_src:
            issues.append(("資訊", "config 列為需人工的「%s」,原始碼裡沒有一定會開的視窗 → 會照常跑" % t))

    summary = ("%d 測項 ・ %d 支腳本(%d 一定會等人、%d 特殊情況才問)・ 函式庫 %s\n"
               "      精靈:%s\n"
               "      條件式 %d 個;只能反推的變數 %d 個%s"
               % (len(smds), len(scripts), len(waits), len(may), ", ".join(libs) or "無",
                  "、".join("%s(%d 題)" % kv for kv in exact.items()) or "沒有讀得到的",
                  n_cond, len(inferred),
                  (":" + ", ".join(inferred[:6]) + (" …" if len(inferred) > 6 else ""))
                  if inferred else ""))
    if verbose and waits:
        summary += "\n      一定會等人:\n" + "\n".join(
            "        %4s #%-6s %-50s %s" % (n, rid, (titles.get(rid) or "")[:50], why[:70])
            for n, rid, why in sorted(waits))
    return issues, summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", action="append", help="只查這個資料庫(可重複)")
    ap.add_argument("--server")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    pythoncom.CoInitialize()
    cfg = load_config(os.path.dirname(_TOOLS))
    server = args.server or (cfg.get("database") or {}).get("server", "")
    dbs = args.db or [d["name"] for d in list_databases(server) if d.get("is_acqua")]
    worst = 0
    for db in dbs:
        print("\n══ %s / %s" % (server, db))
        cat = SqlCatalog(SharedState())
        if not cat.connect(server, db):
            print("   ✗ 連不上")
            worst = 1
            continue
        for p in cat.query("SELECT idProject, Title FROM acqua.Projects ORDER BY idProject"):
            pid, title = int(p["idProject"]), (p["Title"] or "").strip()
            try:
                issues, summary = audit_project(cat, pid, title, cfg, args.verbose)
            except Exception as exc:                        # noqa: BLE001
                issues, summary = [("✗", "檢查本身失敗:%s" % exc)], ""
            print("  ▸ [%d] %s\n      %s" % (pid, title, summary))
            for level, msg in issues:
                print("      %s %s" % (level, msg))
                if level == "✗":
                    worst = 1
    print("\n%s" % ("有需要處理的項目(✗)" if worst else "全部讀得懂(沒有 ✗)"))
    return worst


if __name__ == "__main__":
    sys.exit(main())
