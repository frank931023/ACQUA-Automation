# -*- coding: utf-8 -*-
"""品質檢查的單一入口 —— 本機能安全執行的檢查全部跑一遍。

    .venv\\Scripts\\python.exe tools\\quality.py           全部
    .venv\\Scripts\\python.exe tools\\quality.py --fast    跳過覆蓋率(只跑測試)

不需要 ACQUA、不需要 MCC、不碰專案資料夾裡真的資料(測試用暫存資料夾,見 tests/conftest.py)。
**不會**操作任何實體設備。實機驗證另外用 tools/test_sop.py(見 TESTING.md)。

步驟(任何一步失敗,最後結束碼就是 1):
  1. build      每個 .py 都編譯得過;每個網頁模板 Jinja 解析得過;網頁裡的 JS 語法正確(有 node 才檢查)
  2. deps       pip check(相依沒有衝突)+ requirements*.txt 釘的版本跟裝的一樣
  3. lint       ruff(規則在 pyproject.toml)
  4. types      mypy
  5. invariants tools/check_ui.py、tools/check_context.py(畫面與流程的機械化盤點)
  6. tests      pytest(含覆蓋率報告:reports/coverage/index.html)
  7. coverage   不含硬體轉接層的覆蓋率不得低於 COVERAGE_FLOOR(防退化)
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

#: 只能對真機跑的轉接層(COM / Win32 / SQL Server / labCORE)。覆蓋率分開算,理由見 TESTING.md。
HARDWARE_ADAPTERS = ["acqua/backend_com.py", "acqua/sqlcat.py", "acqua/labcore.py",
                     "acqua/winwatch.py"]
#: 不含硬體轉接層的覆蓋率下限(line + branch)。只准往上調 —— 這是防退化的閘。
COVERAGE_FLOOR = 85

results = []


def step(name):
    def deco(fn):
        def run(*a):
            t0 = time.time()
            print(f"\n── {name} " + "─" * max(0, 60 - len(name)), flush=True)
            try:
                ok, note = fn(*a)
            except Exception as exc:                        # noqa: BLE001 — 一步壞掉不能擋住其他步
                ok, note = False, f"{type(exc).__name__}: {exc}"
            results.append((name, ok, note, time.time() - t0))
            print(("   OK  " if ok else "   FAIL ") + note, flush=True)
            return ok
        return run
    return deco


def sh(*cmd, show=True):
    p = subprocess.run(list(cmd), cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", check=False)
    out = (p.stdout or "") + (p.stderr or "")
    if show and out.strip():
        print("\n".join("   | " + ln for ln in out.rstrip().splitlines()[-40:]))
    return p.returncode, out


@step("1. build")
def build():
    code, _ = sh(PY, "-m", "compileall", "-q", "app.py", "acqua", "tools", "tests")
    if code:
        return False, "Python 編譯失敗"
    sys.path.insert(0, ROOT)
    from jinja2 import Environment, FileSystemLoader
    env = Environment(loader=FileSystemLoader(os.path.join(ROOT, "templates")))
    pages = sorted(f for f in os.listdir(os.path.join(ROOT, "templates")) if f.endswith(".html"))
    for f in pages:
        env.get_template(f)                                 # 解析不過會丟 TemplateSyntaxError
    node = shutil.which("node")
    if not node:
        return True, f"{len(pages)} 個模板解析通過;沒有 node,JS 語法未檢查"
    bad = []
    with tempfile.TemporaryDirectory() as tmp:
        for f in pages:
            with open(os.path.join(ROOT, "templates", f), encoding="utf-8") as fh:
                js = "\n".join(re.findall(r"<script>(.*?)</script>", fh.read(), re.S))
            if not js.strip():
                continue
            # Jinja 標記在瀏覽器拿到前就被換掉;語法檢查時換成 null
            js = re.sub(r"\{\{.*?\}\}", "null", js)
            path = os.path.join(tmp, f + ".js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(js)
            c, out = sh(node, "--check", path, show=False)
            if c:
                bad.append(f"{f}: {out.strip().splitlines()[-1] if out.strip() else '?'}")
    if bad:
        return False, "JS 語法錯誤:" + "; ".join(bad)
    return True, f"{len(pages)} 個模板解析通過、JS 語法正確"


@step("2. deps")
def deps():
    code, out = sh(PY, "-m", "pip", "check")
    if code:
        return False, "pip check 有衝突"
    _, frozen = sh(PY, "-m", "pip", "freeze", show=False)
    have = {}
    for ln in frozen.splitlines():
        if "==" in ln:
            k, v = ln.split("==", 1)
            have[k.strip().lower().replace("_", "-")] = v.strip()
    wrong = []
    for req in ("requirements.txt", "requirements-dev.txt"):
        with open(os.path.join(ROOT, req), encoding="utf-8") as fh:
            for ln in fh:
                m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;#]+)", ln.strip())
                if m:
                    k = m.group(1).lower().replace("_", "-")
                    if have.get(k) != m.group(2):
                        wrong.append(f"{m.group(1)} 要 {m.group(2)},裝的是 {have.get(k) or '沒裝'}")
    if wrong:
        return False, "版本跟 requirements 不符:" + "; ".join(wrong)
    return True, "沒有衝突,釘的版本都對"


@step("3. lint")
def lint():
    code, _ = sh(PY, "-m", "ruff", "check", "--no-cache", "app.py", "acqua", "tools", "tests")
    return code == 0, "ruff 無錯誤" if code == 0 else "ruff 有錯誤(見上)"


@step("4. types")
def types():
    code, out = sh(PY, "-m", "mypy")
    return code == 0, out.strip().splitlines()[-1] if out.strip() else "?"


@step("5. invariants")
def invariants():
    notes = []
    ok = True
    for tool in ("tools/check_ui.py", "tools/check_context.py"):
        code, out = sh(PY, tool, show=False)
        last = [ln for ln in out.splitlines() if "結論" in ln]
        notes.append(f"{os.path.basename(tool)}: {last[-1].strip() if last else '?'}")
        if code or not last or "全部通過" not in last[-1]:
            ok = False
            print(out[-3000:])
    return ok, " ・ ".join(notes)


@step("6. tests")
def tests(with_coverage):
    if not with_coverage:
        code, out = sh(PY, "-m", "pytest")
    else:
        sh(PY, "-m", "coverage", "erase", show=False)
        code, out = sh(PY, "-m", "coverage", "run", "-m", "pytest")
        sh(PY, "-m", "coverage", "html", "-q", "-d", os.path.join("reports", "coverage"), show=False)
    last = [ln for ln in out.splitlines() if re.search(r"\d+ (passed|failed)", ln)]
    return code == 0, last[-1].strip() if last else "沒有測試結果"


@step("7. coverage")
def coverage():
    _, total = sh(PY, "-m", "coverage", "report", show=False)
    _, core = sh(PY, "-m", "coverage", "report", "--omit=" + ",".join(HARDWARE_ADAPTERS), show=False)

    def pct(text):
        m = re.search(r"^TOTAL.*?(\d+)%\s*$", text, re.M)
        return int(m.group(1)) if m else 0
    t, c = pct(total), pct(core)
    print("\n".join("   | " + ln for ln in core.strip().splitlines()))
    note = f"不含硬體轉接層 {c}%(下限 {COVERAGE_FLOOR}%)・ 含全部 {t}% ・ 明細 reports/coverage/index.html"
    return c >= COVERAGE_FLOOR, note


def main():
    ap = argparse.ArgumentParser(description="品質檢查(本機、安全、不碰設備)")
    ap.add_argument("--fast", action="store_true", help="跳過覆蓋率")
    args = ap.parse_args()
    build()
    deps()
    lint()
    types()
    invariants()
    tests(not args.fast)
    if not args.fast:
        coverage()
    print("\n══ 結果 " + "═" * 54)
    for name, ok, note, dt in results:
        print(f"   {'✓' if ok else '✗'} {name:<14} {dt:5.1f}s  {note}")
    failed = [n for n, ok, _, _ in results if not ok]
    print("\n" + ("全部通過" if not failed else "未通過:" + "、".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(main())
