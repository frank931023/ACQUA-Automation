# -*- coding: utf-8 -*-
"""擺位協調 —— Plan 裡的切換點 -> 叫 MCC 換擺位。

擺位從哪來
──────────
**只看 Plan。** 在 Plan 詳細頁,於某一筆 SMD 前面放一個切換點
「從這筆開始是擺位 Y」(存在 plans/<id>.json 那一筆的 `setup` 欄位)。
ACQUA 裡的標籤一律不讀 —— ACQUA 完全不知道擺位這回事。

    第一筆前面沒放      -> 不動,沿用目前(或上一個 Plan 結束時)的擺位
    切換點              -> 送 setup_id 給 MCC,輪詢到 done 才送這一筆
    MCC 拒絕 / 失敗     -> 序列暫停在這一筆前面,畫面顯示原因:
                             Retry  再送一次
                             Skip   不換了,這一段在目前位置量(每一筆都記成「擺位未套用」)
                             Stop   序列中止

**這邊不碰任何位置。** 會不會撞、有沒有歸位、到底在哪,都是 MCC 的事。

一批的生命週期
──────────────
    begin(switches)        /api/run 呼叫:{row_id: {id, name}},清掉上一輪的警告
    before_item(smd)       每一筆送出前(工作執行緒)。**絕不丟例外**
    answer(action)         網頁按了 Retry / Skip(Flask 執行緒)
    preflight(setups)      開跑前:每個用到的擺位都問一次 MCC

為什麼 Skip 之後每一筆都要記(計畫書防線 ⑤)
──────────────────────────────────────────
無人值守時沒有人看得到執行中的訊息。那一段的數據是在「不是指定的擺位」量的,
警告必須活到跑完的摘要、CSV 與報告旁的警告清單。
唯一的那份放在 state.setup_not_applied,這裡不另存。
"""
from __future__ import annotations

import threading
import time

RETRY, SKIP = "retry", "skip"


def switch_allowed(items, index) -> bool:
    """切換點能不能放在第 index 筆前面。

    同一個資料夾(path 相同)的相鄰測項常常是「錄音 -> 分析」,
    中間換擺位只會讓機構白動 —— 所以只能放在資料夾的邊界上。
    沒有 path 的舊計畫無從判斷,一律允許。
    """
    if index <= 0:
        return True
    if index >= len(items):
        return False
    here = (items[index] or {}).get("path") or ""
    before = (items[index - 1] or {}).get("path") or ""
    return not here or here != before


def switches_for_run(items, resolved) -> tuple:
    """Plan 的切換點 -> 這一輪的 row_id。回 ({row_id: {id, name}}, 警告清單)。

    resolved 是 resolve_items 的結果,每一筆帶 `src`(在 plan items 裡的位置)。

    掛著切換點的那一筆對不上時(別的資料庫沒有這一筆),切換點**往下移到
    下一筆對得上的** —— 丟掉的話,後面整段會在錯的位置量。
    """
    by_src = {}
    for r in resolved or []:
        if r.get("src") is not None:
            by_src.setdefault(int(r["src"]), int(r["row_id"]))
    out, notes, pending = {}, [], None
    for i, it in enumerate(items or []):
        sw = (it or {}).get("setup")
        if sw and sw.get("id"):
            if pending:
                notes.append("切換點「%s」所在的測項都對不上,被下一個切換點「%s」取代"
                             % (pending[1]["name"], sw.get("name") or sw["id"]))
            pending = (i, {"id": str(sw["id"]), "name": str(sw.get("name") or sw["id"])})
        if pending and i in by_src:
            if pending[0] != i:
                notes.append("第 %d 筆對不上,切換點「%s」移到第 %d 筆"
                             % (pending[0] + 1, pending[1]["name"], i + 1))
            out[by_src[i]] = pending[1]
            pending = None
    if pending:
        notes.append("切換點「%s」後面沒有任何對得上的測項,不會執行" % pending[1]["name"])
    return out, notes


class SetupCoordinator:
    """state    SharedState —— 寫 log、setup_not_applied、setup_hold
    bridge   CraneBridge;None 表示還沒接上(啟動後才接)
    """

    def __init__(self, state, *, bridge=None, move_timeout=900.0, poll_seconds=1.0):
        self.state = state
        self.bridge = bridge
        self.move_timeout = float(move_timeout)
        self.poll_seconds = float(poll_seconds)
        self._switch = {}           # 這一批 {row_id: {id, name}}
        self._skipping = None       # Skip 之後,這一段要的擺位名稱
        self._answer = None
        self._answered = threading.Event()

    # ── 一批的生命週期 ──────────────────────────────
    def begin(self, switches):
        """開跑前呼叫一次。switches = {row_id: {id, name}}。"""
        self._switch = {int(k): v for k, v in (switches or {}).items()}
        self._skipping = None
        self.state.set(setup_not_applied=[], setup_hold=None)  # 上一輪的不能跟到這一輪
        if self._switch:
            self.state.log("擺位:這一批有 %d 個切換點(%s)" % (
                len(self._switch),
                "、".join(v["name"] for v in self._switch.values())))

    def before_item(self, smd, idle=None):
        """每一筆送出前呼叫。**絕不丟例外**。"""
        rid, title = int(smd.get("row_id", 0) or 0), smd.get("title", "")
        try:
            sw = self._switch.get(rid)
            if sw:
                self._skipping = None
                self._apply(sw, rid, title, idle)
            elif self._skipping:
                self.note_not_applied(rid, title, self._skipping,
                                      "上一個切換點選了 Skip,在目前位置量")
        except Exception as exc:                            # noqa: BLE001
            self.note_not_applied(rid, title, (self._switch.get(rid) or {}).get("name", "?"),
                                  "擺位處理出錯:%s" % str(exc)[:80])

    def answer(self, action) -> bool:
        """網頁對「換擺位失敗」的回覆。沒有在等就回 False。"""
        if action not in (RETRY, SKIP):
            raise ValueError("action must be retry or skip")
        if not self.state.snapshot().get("setup_hold"):
            return False
        self._answer = action
        self._answered.set()
        return True

    def note_not_applied(self, row_id, title, wanted, reason):
        """記下「這一筆沒套用到指定擺位」(防線 ⑤)。"""
        rows = list(self.state.snapshot().get("setup_not_applied") or [])
        rows.append({"row_id": row_id, "title": title,
                     "wanted": wanted, "reason": reason})
        self.state.set(setup_not_applied=rows)
        self.state.log(f"    ⚠️ 擺位未套用:「{wanted}」—— {reason}", "warn")
        return len(rows)

    # ── 開跑前 ──────────────────────────────────────
    def preflight(self, setups) -> list:
        """setups = [{id, name, used_by: [...]}]。每個都問 MCC 一次,回加上 ok / error 的清單。"""
        out = []
        for s in setups:
            if self.bridge is None:
                ok, err = False, "Crane bridge is not initialised"
            else:
                ok, err = self.bridge.check(s["id"])
            out.append(dict(s, ok=bool(ok), error=err))
        return out

    # ── 內部 ───────────────────────────────────────
    def _cancelled(self):
        return bool(self.state.snapshot().get("cancel_requested"))

    def _apply(self, sw, rid, title, idle):
        while True:
            problem = self._move(sw, idle)
            if problem is None:
                return
            if self._cancelled():
                return                       # 這一筆不會送了,不用記
            action = self._hold(sw, rid, title, problem, idle)
            if action == RETRY:
                self.state.log(f"    ↻ 再試一次換到擺位「{sw['name']}」")
                continue
            if action == SKIP:
                self._skipping = sw["name"]
                self.note_not_applied(rid, title, sw["name"],
                                      "換擺位失敗,選了 Skip 在目前位置量:%s" % problem)
            return                           # Skip,或在等的時候按了 Stop

    def _hold(self, sw, rid, title, problem, idle):
        """暫停在這一筆前面,等網頁按 Retry / Skip(或 Stop)。"""
        self._answer = None
        self._answered.clear()
        self.state.set(setup_hold={"setup_id": sw["id"], "setup_name": sw["name"],
                                   "row_id": rid, "title": title,
                                   "reason": problem, "since": time.time()})
        self.state.log(f"⏸ 換擺位「{sw['name']}」失敗,序列暫停:{problem}", "warn")
        try:
            while not self._answered.wait(0.2):
                if self._cancelled():
                    return None
                if idle:
                    idle()
            return self._answer
        finally:
            self.state.set(setup_hold=None)

    def _move(self, sw, idle):
        """換到 sw。成功回 None,否則回原因。"""
        if self.bridge is None:
            return "沒有機構橋接"
        self.state.log(f"    換擺位「{sw['name']}」…")
        try:
            self.bridge.submit(sw["id"], label=sw["name"])
        except Exception as exc:                            # noqa: BLE001
            return str(exc)[:200]

        # 機構沒有中止指令,只能等 —— 但不能無限等。
        # ⚠️ 「還在動」一定要問 bridge.busy()。作業跑完不會被清掉,
        #    只是 state 變成 "done";看 job 有沒有值的話永遠等不到結束。
        #    2026-11-16 真機踩到:51 秒就到位,卻白等 900 秒再報逾時。
        deadline = time.time() + self.move_timeout
        while self.bridge.busy():
            if self._cancelled():
                return "序列中止(MCC 那邊的作業不會被中止,會自己走完)"
            if time.time() > deadline:
                return "等了 %d 秒還沒完成" % int(self.move_timeout)
            if idle:
                idle()
            time.sleep(self.poll_seconds)

        job = self.bridge.job() or {}
        if job.get("state") == "error":
            return "MCC 回報失敗:%s" % str(job.get("error") or "")[:200]
        if job.get("state") == "aborted":
            return "MCC 那邊中止了作業:%s" % str(job.get("error") or "")[:200]
        self.state.log(f"    已就位:「{sw['name']}」")
        return None
