# -*- coding: utf-8 -*-
"""實機 SOP 驗證:對**目前開著的專案**真的跑幾筆,檢查整條流程的不變條件。

為什麼要有這支
──────────────
單元測試證明的是「程式照我們以為的方式動」;這支證明的是「ACQUA 也照我們
以為的方式動」。2026-12-19 實機重測就抓到三件單元測試永遠抓不到的事:

    ・ACQUA 在**一般量測**前也會開 TfrmDocViewer(量測提示),舊規則把它關掉
      = 取消量測,結果被記成 NoResult,看起來像「這類測項不產生資料」
    ・量測後的 TfrmResultView 沒規則 → 每一筆卡滿 900 秒
    ・接線用到 USB 但沒接 USB 裝置,Correlation 0 %,ACQUA 照樣判 OK

所以這支不看「PASS 幾筆」—— 那是受測物的事 —— 而是看流程本身:

    ① 開跑前 ACQUA 是乾淨的(沒有殘留的對話框)
    ② 每一筆都有**恰好一筆**結果,而且沒有一筆是逾時
    ③ 我們沒有自己把量測取消掉(log 裡不能有我們沒要求的 "cancelled by user")
    ④ 我們記的判定 = ACQUA 存進資料庫的判定(事件與資料庫一致)
    ⑤ 跑完 ACQUA 沒有留下任何在等人的視窗
    ⑥ 量測條件有問題的筆數(供電 / USB),以及量測中 ACQUA 跳出要人處理、
      沒人回答被自動收掉的視窗 —— 只報告,那是這幾筆的問題不是流程錯
      (流程要做到的是:收掉、標記、整批繼續 —— 由 ② ⑤ 驗)
    ⑦ 逐項跑出來的結果出得了 Word 報告(--no-report 可略過)

測項怎麼挑:專案樹裡**第一個**有可自動執行測項的資料夾,取前 N 筆
(排除需人工的、腳本,與只顯示說明文件的 Info —— 它們不量訊號、ACQUA 不存結果)。不綁任何資料庫、專案或 row_id。

用法(服務要先起來,用 com 後端,而且已經開好專案與 DUT)
────
    python tools/test_sop.py            跑 3 筆
    python tools/test_sop.py --n 5      跑 5 筆
    python tools/test_sop.py --folder "Basic Test"   挑路徑含這段字的資料夾

⚠️ 會真的量測(喇叭會出聲),結果會寫進 ACQUA 資料庫,run 名稱是 sop-check。
"""
from __future__ import annotations

import argparse
import os
import sys
import time

_TOOLS = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [_TOOLS, os.path.dirname(_TOOLS)]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_client import call, pick, status             # noqa: E402
from acqua.constants import EMEResult                  # noqa: E402
from acqua.env import load_config                      # noqa: E402
from acqua.winwatch import DEFAULT_RULES               # noqa: E402
from acqua.winwatch import leftover_windows as _left   # noqa: E402


def leftover_windows():
    """ACQUA 現在開著、需要處理的視窗 —— 用跟服務同一份規則判斷。"""
    cfg = load_config(os.path.dirname(_TOOLS))
    return _left(cfg.get("blocking_windows") or DEFAULT_RULES)

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print("   %-46s %s%s" % (name, "OK" if ok else "!! 失敗",
                             ("  " + detail) if detail else ""))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--folder", default="")
    ap.add_argument("--max-wait", type=int, default=3600, help="整批最多等幾秒")
    ap.add_argument("--no-report", action="store_true", help="不檢查 Word 報告(⑦)")
    args = ap.parse_args()

    s = status()
    if s.get("backend") != "com":
        print("要接真的 ACQUA(--backend com)才有意義")
        return 1
    if not (s.get("open_project") and s.get("measurement_object")):
        print("請先在網頁上開好專案與 DUT")
        return 1
    if s.get("running"):
        print("已經有一批在跑")
        return 1

    items = pick(s.get("smds") or [], args.n, args.folder)
    if not items:
        print("這個專案找不到可自動執行的測項")
        return 1
    print("\n專案 %s / DUT %s" % (s["open_project"], s["measurement_object"]))
    print("資料夾 %s" % items[0]["path"])
    for x in items:
        print("   #%s %s" % (x["row_id"], x["title"]))
    want = [x["row_id"] for x in items]

    print("\n=== 跑 ===")
    seq0 = s.get("seq") or 0
    code, body, _ = call("/acqua/api/run", {"row_ids": want, "ctx": s["ctx"],
                                            "comment": "sop-check"})
    if not check("① 開跑前 ACQUA 是乾淨的,而且送得出去", code == 200 and body.get("ok"),
                 "" if code == 200 else "HTTP %s %s" % (code, body.get("error", ""))):
        return 1

    t0 = time.time()
    while time.time() - t0 < args.max_wait:
        s = status()
        if not s.get("running"):
            break
        time.sleep(3)
    dt = time.time() - t0
    check("整批有結束", not s.get("running"), "%.0f 秒" % dt)

    _, ev, _ = call("/acqua/api/events?since=%d" % seq0)
    logs = [e.get("text", "") for e in (ev.get("events") or []) if e.get("kind") == "log"]

    print("\n=== 流程的不變條件 ===")
    res = s.get("results") or []
    by_row = {}
    for r in res:
        by_row.setdefault(r["row_id"], []).append(r)
    check("② 每一筆恰好一筆結果",
          sorted(by_row) == sorted(want) and all(len(v) == 1 for v in by_row.values()),
          "%d 筆結果 / %d 筆送出" % (len(res), len(want)))
    # 比對 _wait_item 的逾時訊息本身 —— 規則說明裡也有「逾時」兩個字
    timeouts = [t for t in logs if t.strip().startswith("✗ 等待") and "逾時" in t]
    check("② 沒有一筆是逾時", not timeouts, timeouts[0].strip()[:80] if timeouts else "")
    cancelled = [t for t in logs if "cancelled by user" in t.lower()]
    check("③ 沒有自己把量測取消掉", not cancelled, cancelled[0][:80] if cancelled else "")

    _, vals, _ = call("/acqua/api/values", {"latest_only": True, "row_ids": want})
    db = {v["smd_row_id"]: v for v in ((vals or {}).get("result") or [])}
    mismatch = []
    for r in res:
        if r.get("code") is None or r["code"] < 0:
            continue                                 # 自標的沒有資料庫可比
        d = db.get(r["row_id"])
        if d is None and r["code"] == EMEResult.MEAS_DONE:
            continue                                 # 沒有判定的 Done:ACQUA 本來就不存
        if d is None or bool(d["passed"]) != bool(r["passed"]):
            mismatch.append("#%s 我們 %s / 資料庫 %s" % (
                r["row_id"], r["status"], d and d["status_name"]))
    check("④ 我們的判定 = ACQUA 資料庫的判定", not mismatch, "; ".join(mismatch))

    # 直接看 ACQUA,不看服務狀態:批次停下時服務會清掉畫面上的「等人回答」,
    # 但 ACQUA 那邊的視窗可能還開著(下一批會被開跑閘門擋下)。
    left = leftover_windows()
    check("⑤ 跑完 ACQUA 沒有留下要處理的視窗", not left,
          "; ".join("[%s] %s %s" % (w["cls"], w["title"], w.get("message", "")[:60])
                    for w in left))

    print("\n=== 結果(受測物的事,只列出來)===")
    for r in res:
        print("   #%-6s %-14s %-6s %s%s%s" % (
            r["row_id"], r["status"], r.get("source", ""), r["title"],
            ("\n           ⚠️ " + r["hw_warn"]) if r.get("hw_warn") else "",
            ("\n           ▣ " + r["window_warn"]) if r.get("window_warn") else ""))
    hw = sum(1 for r in res if r.get("hw_warn"))
    if hw:
        print("\n   ⑥ %d 筆量測時硬體條件不對 —— 現場要處理(供電 / USB 裝置),"
              "這幾筆的 PASS 不能信" % hw)
    win = sum(1 for r in res if r.get("window_warn"))
    if win:
        print("\n   ⑥ %d 筆量測中 ACQUA 跳出要人處理的視窗(沒人回答,已自動收掉)"
              "—— 這幾筆有問題" % win)

    # ⑦ 報告是 ACQUA 從資料庫裡這個 DUT 的結果產的 —— 跟逐項或整批跑無關,
    #    但要實際產一次才算數(Word 會被 ACQUA 叫起來,可能要一兩分鐘)
    if not args.no_report:
        print("\n=== 報告 ===")
        code, rep, dt = call("/acqua/api/report", {}, timeout=960)
        size = (rep or {}).get("size", 0) if isinstance(rep, dict) else 0
        check("⑦ 產得出 Word 報告", code == 200 and size > 0,
              "%s ・ %s bytes ・ %.0f 秒" % ((rep or {}).get("result") or rep, size, dt)
              if isinstance(rep, dict) else str(rep)[:120])

    bad = [n for n, ok in RESULTS if not ok]
    print("\n%d / %d 通過" % (len(RESULTS) - len(bad), len(RESULTS)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
