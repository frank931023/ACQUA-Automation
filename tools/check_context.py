# -*- coding: utf-8 -*-
"""上下文一致性檢查 —— 確保「換資料庫/換專案」不會留下舊資料。

背景
────
2026-08-21:使用者換了資料庫,SQL 目錄還連在舊那顆,於是載回舊庫的 309 筆
測項,而 ACQUA 開的是另一個庫的 1477 筆。兩庫的 idTreeItem 必然重疊 ——
送進 StartSingleMeasurement 不會報錯,只會安靜地跑到別的測項。

當時是「補一個呼叫點」。這支程式的目的是讓那件事不能再靠人記得:
把規則寫在 acqua/context.py,由這裡檢查程式碼有沒有照著做。

用法:  python tools/check_context.py       (回傳碼 0 = 通過)
"""
from __future__ import annotations

import io
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from acqua import context as C            # noqa: E402
from acqua.state import SharedState       # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
fails = []


def check(name, ok, detail=""):
    print("   %-46s %s%s" % (name, "OK" if ok else "!! 失敗",
                             ("  " + detail) if detail and not ok else ""))
    if not ok:
        fails.append(name)


def read(rel):
    return io.open(os.path.join(ROOT, rel), encoding="utf-8").read()


print("=== 1. 狀態欄位都分類過了嗎 ===")
snap = SharedState().snapshot()
missing = C.check_coverage(snap.keys())
check("snapshot 的每個欄位都有歸類", not missing,
      "未歸類:" + ", ".join(missing))

st = SharedState()
ghost = [f for f in C.DATABASE_SCOPED if not hasattr(st, f)]
check("列為上下文的欄位都真的存在", not ghost, "找不到:" + ", ".join(ghost))

print("\n=== 2. 後端有照規則作廢嗎 ===")
be = read("acqua/backend_com.py")

def fn_body(src, name):
    """粗略取出某個方法的內容 —— 到下一個同縮排的 def 為止。"""
    m = re.search(r"\n    def %s\(" % re.escape(name), src)
    if not m:
        return ""
    rest = src[m.end():]
    nxt = re.search(r"\n    def ", rest)
    return rest[:nxt.start()] if nxt else rest

base = read("acqua/backend_base.py")
check("作廢只有一份(backend_base._reset_context 照 context.py 的名單清)",
      "clear_values(" in fn_body(base, "_reset_context")
      and "_drop_context_objects(" in fn_body(base, "_reset_context"))
for label, src in (("com", be), ("mock", read("acqua/backend_mock.py"))):
    check("[%s] 沒有自己另寫一份作廢" % label, "\n    def _reset_context(" not in src)
    check("[%s] connect() 換庫會作廢" % label, "_reset_context(" in fn_body(src, "connect"))
    check("[%s] open_project() 換專案會作廢" % label,
          "_reset_context(" in fn_body(src, "open_project"))
    check("[%s] connect() 會重算 ctx" % label, "_update_context(" in fn_body(src, "connect"))
    check("[%s] open_project() 會重算 ctx" % label,
          "_update_context(" in fn_body(src, "open_project"))
check("[com] 換庫時丟掉 SQL 目錄",
      "self.sql = None" in fn_body(be, "_drop_context_objects"))

print("\n=== 3. 開跑前的最後一道閘 ===")
check("開跑前(_begin_batch)驗證測項歸屬",
      "_assert_rows_in_project(" in fn_body(be, "_begin_batch"))
check("_assert_rows_in_project 用 rProject 過濾",
      "rProject" in fn_body(be, "_assert_rows_in_project"))

print("\n=== 4. 前端有跟著作廢嗎 ===")
idx = read("templates/index.html")
check("index 用 s.ctx 當快取 key", "s.ctx !== ctxKey" in idx)
check("ctx 變動時清空勾選", re.search(r"s\.ctx !== ctxKey[\s\S]{0,260}selected\.clear\(\)", idx) is not None)
check("ctx 變動時清空結果對照", re.search(r"s\.ctx !== ctxKey[\s\S]{0,260}resultMap = \{\}", idx) is not None)
# DUT 屬性與精靈選項繫在專案上(別的專案的變數可能完全不同),resetDut() 一次清掉
check("ctx 變動時清空 DUT 屬性與精靈選項",
      re.search(r"s\.ctx !== ctxKey[\s\S]{0,260}resetDut\(\)", idx) is not None
      and re.search(r"function resetDut\(\) \{[\s\S]{0,80}dutProps = \{\}; wizGroups = null", idx) is not None)

pl = read("templates/plans.html")
# 計畫現在可以跨資料庫執行 —— 不是「對不上就擋」,而是「先切過去再對應」。
# 保證沒有變:送去執行的 row_ids 一定屬於當下這個上下文。
check("存計畫時記下來源(含 ctx)", "source=source_of(s)" in read("app.py")
      and '"ctx": snap.get("ctx")' in read("acqua/testplans.py"))
check("計畫執行前先切到它自己的位置", '"/api/plans/<plan_id>/prepare"' in read("app.py"))
check("跨庫時用路徑+名稱重新對應,不沿用 row_id",
      "def resolve_items" in read("acqua/backend_com.py")
      and "by_key.get((path, title))" in read("acqua/backend_com.py"))
check("對應不到的明白回報,不猜", '"missing": missing' in read("acqua/backend_com.py")
      and '"ambiguous": ambiguous' in read("acqua/backend_com.py"))

print()
print("=== 4b. 開跑時有聲明上下文嗎 ===")
# 存在性檢查擋不住跨庫重疊:實測同一個 idTreeItem 在兩個庫都存在,
# 指的卻是完全不同的測項。所以呼叫端必須聲明 ctx,由伺服器比對。
# 2026-12-22 起測試執行頁不再送出執行(只存計畫),執行一律在序列頁
check("測試執行頁不再自己送出執行", "/acqua/api/run'" not in idx)
check("plans 送出 row_ids 時帶 prepare 回來的 ctx", "ctx: prep.ctx" in pl)
check("run 路由比對 ctx", "want_ctx != cur_ctx" in read("app.py"))

print("\n=== 5. 換頁不該中斷測試 ===")
# 攔截邏輯本身抽到 _leaveguard.html(兩頁本來各有一份一樣的),
# 頁面只負責回答「現在忙不忙」。所以要分兩邊檢查:
#   共用片段裡有攔截邏輯,而且每一頁都有掛上去 + 給了 __isBusy。
_guard = read("templates/_leaveguard.html")
check("共用片段實作了站內換頁不攔截", "leavingInternally" in _guard)
check("共用片段會問頁面忙不忙", "__isBusy" in _guard)
for f in ("templates/index.html", "templates/plans.html"):
    src = read(f)
    base = os.path.basename(f)
    check("%s 掛了離站守衛" % base, "_leaveguard.html' %}" in src)
    check("%s 有給 __isBusy" % base, "window.__isBusy" in src)
    check("%s 沒有殘留錯誤說法(會卡住)" % base, "會讓 ACQUA 卡住" not in src)

print("=== 6. 路由送出的命令都註冊了嗎 ===")
# check_rows 曾經漏註冊 —— 症狀是「連正確的測項也被擋下」,而且錯誤訊息
# (未知的命令)看起來很像驗證生效,非常容易誤判成閘門正常。
wk = read("acqua/worker.py")
known = set(re.findall(r'^\s*"([a-z_]+)": lambda', wk, re.M))
used = set(re.findall(r'(?:worker\.submit|_cmd)\(\s*"([a-z_]+)"', read("app.py")))
unreg = sorted(used - known)
check("app.py 用到的命令都在 worker 命令表裡", not unreg,
      "未註冊:" + ", ".join(unreg))

# 兩個 backend 介面要一致,不然切到模擬模式就炸
mock = read("acqua/backend_mock.py")
com = read("acqua/backend_com.py")
need = [m for m in ("check_rows", "run_smds", "list_smds")
        if ("def %s(" % m) in com and ("def %s(" % m) not in mock]
check("mock 後端有實作同樣的介面", not need, "缺少:" + ", ".join(need))


print("=== 7. 換庫的使用體驗 / 報告另存 ===")
ap = read("app.py")
check("換庫後有接回上次狀態的路由", '"/api/restore"' in ap)
check("開專案會被記住", "prefs.remember" in ap)
check("前端連線後會呼叫 restore", "/acqua/api/restore" in idx)
check("報告另存路由存在", '"/api/report/save"' in ap)
check("另存只接受 reports/ 底下的來源",
      "src.startswith(stage" in ap)
check("同名會先問再覆蓋", "exists=True" in ap and 'body.get("overwrite")' in ap)
check("序列頁會把報告存到指定位置", "/acqua/api/report/save" in pl)
check("記住上次的報告資料夾", "set_report_dir" in ap)


print("=== 8. 批次命名 / 執行紀錄 / 清除殘留 ===")
ap = read("app.py")
be = read("acqua/backend_com.py")
cs = read("acqua/constants.py")

# 逐項執行的流程只有一份(backend_base.run_smds),兩個後端只實作鉤子
SIG = "def run_smds(self, row_ids, comment=None, hardware=None)"
_base = read("acqua/backend_base.py")
check("run_smds 收得到批次名稱與硬體設定切換點", SIG in _base)
check("run 路由把名稱傳下去", 'comment=comment' in ap)
check("兩個後端都不另寫執行迴圈(只實作 _begin_batch / _measure_one)",
      all("def run_smds" not in read(f) and "def _measure_one" in read(f)
          and "def _begin_batch" in read(f)
          for f in ("acqua/backend_com.py", "acqua/backend_mock.py")))
check("run 路由照計畫算好硬體設定切換點再傳下去",
      "hwplan.switch_points(" in ap and "hardware=hw_switches" in ap)
check("序列頁開跑時帶計畫的硬體設定", "switches, variables, hardware}" in pl)
check("共用流程在每一筆前切硬體設定、跑完切回",
      "self.apply_hardware(smd)" in fn_body(_base, "run_smds")
      and "self.finish_hardware()" in fn_body(_base, "run_smds"))
check("序列頁開跑時帶批次名稱", 'id="seq-name"' in pl and "comment, switches" in pl)
check("runlog 記下批次名稱", '"comment": comment' in read("acqua/runlog.py"))

# 結果要帶數值狀態碼 —— 只存名稱字串沒辦法穩定分組統計
check("結果帶 code 欄位", '"code": (int(code)' in read("acqua/state.py"))
check("ACQUA 回報的狀態碼有記下", 'self._record(rid, title, status, "event")' in be)
check("我們自標的狀態用負數(不跟 0-8 撞號)",
      "NO_RESULT = -1" in cs and "EXCEPTION = -3" in cs)
check("狀態碼字典由後端提供", '"/api/status-codes"' in ap)
check("字典的 passing 跟實際記錄一致",
      "(not EMEResult.is_ours(c)) and c in EMEResult.PASSING" in ap)
from acqua.constants import EMEResult as _EME                 # noqa: E402
check("NoResult 不再算通過",
      not _EME.is_pass(_EME.NO_RESULT) and "EMEResult.NO_RESULT, \"ours\")" in be)
# 所有結果(事件、資料庫、自標)都走同一支 _record,它同時寫 state 與 runlog
check("自標狀態也寫進 runlog(不再只寫 state)",
      be.count("self.state.add_result(") == 1 and "rl.record(rec)" in be)
check("沒收到事件時先查資料庫再記 NoResult",
      "_db_result_after(" in be and '"sql")' in be)
_rec = read("templates/_records.html")
check("序列頁有執行紀錄視窗(共用 _records)", 'id="recov"' in _rec and "renderRecords" in _rec
      and "{% include '_records.html' %}" in pl)
check("紀錄可按狀態碼展開看是哪些 SMD", "rcGroups(" in _rec and "rc-items" in _rec)

check("清除殘留路由存在", '"/api/clear-run"' in ap)
check("能分辨真忙與殘留旗標", "def busy(self)" in read("acqua/worker.py"))
check("清除不動 ACQUA 資料庫", "不會動 ACQUA 資料庫" in ap)
check("清除殘留放在側邊欄的 drawer",
      'id="drw-clear"' in read("templates/_nav.html")
      and "/acqua/api/clear-run" in read("templates/_nav.html"))

# 三個點只該出現在讀得到題目的精靈上 —— 其他測項(包括只會開訊息框的)沒有東西可設定
check("三個點只給有題目的精靈",
      "${wiz ? `<button class=" + chr(34) + "dots" + chr(34) in idx
      and "s.kind === 'manual' && (wizScopes[s.title] || []).length" in idx)


print("=== 9. 跨資料庫執行序列 ===")
ap = read("app.py")
pl2 = read("templates/plans.html")
tp = read("acqua/testplans.py")

check("計畫存 source(庫/專案/MO/ctx)", "def source_of(snap)" in tp)
# 計畫不再帶擺位(2026-11-17):擺位改由每個測項在 ACQUA 裡的 Setup 標籤
# 決定。兩個來源會打架 —— 計畫說 A、標籤說 B,機構會先移 A 再移 B。
check("計畫不再帶擺位", "def new_setup(" not in tp and 'd.pop("setup", None)' in tp)
check("舊格式計畫會被補成新格式", "def _migrate(d: dict)" in tp)
check("存計畫時帶路徑(跨庫才對得回來)", "path: s.path" in idx)
check("prepare 會切庫 / 開專案 / 選 MO / 載入 / 對應",
      all(k in ap for k in ('Switch to {where}', 'Open project {proj}',
                            'Select DUT {mo}', '"Load items"', '"resolve_items"')))
check("序列頁沒有每個計畫配擺位的編輯", 'id="setupov"' not in pl2
      and 'id="nosetupov"' not in pl2)
check("序列頁會標出要切換資料庫", "switch to ${esc(s.database)}" in pl2)
# 那段是寫死的 5 秒假動作,從來沒移動過任何東西 —— 真的移動在
# 每一筆送出前的 before_item 鉤子(看 Plan 的切換點)。
check("步驟之間沒有假的移動階段", "movingToSetup(" not in pl2)
check("序列每一步看得到會換到哪些擺位", "switchBrief(p, prevSetup)" in pl2)
check("序列存在瀏覽器,重整不會不見", "acqua.sequence" in pl2)
check("對應不到會問過使用者才繼續", "item(s) unmatched" in pl2)


print("\n" + ("結論:全部通過" if not fails
              else "結論:%d 項未通過 —— %s" % (len(fails), "、".join(fails))))
sys.exit(1 if fails else 0)
