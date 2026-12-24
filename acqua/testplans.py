# -*- coding: utf-8 -*-
"""測試計畫(使用者口中的「Project」)的本地儲存。

一個測試計畫 = 「這一批要跑哪些測項 + 當時的 DUT 設定」。

存在本地資料夾,**不寫回 ACQUA 資料庫** —— 這樣:
  ・不會弄髒別人的測項庫
  ・可以隨時刪掉重來
  ・之後要跑同一批,直接叫出來就好

檔案長這樣(plans/<id>.json):

    {
      "id": "20260821-143052-a3f1",
      "title": "Kong 第一輪",
      "description": "個人空間 USB,含 Premium",
      "created": "2026-08-21T14:30:52",
      "database": "...", "project": "...", "measurement_object": "...",
      "hardware_setting": "BK+GRAS Mouth_2talker_v5_HRPF off_251028",
      "variables": {"DUT_speakerphone_type": "Personal", ...},
      "items": [{"row_id": 3579, "title": "...", "path": "..."},
                {"row_id": 3580, "title": "...", "path": "...",
                 "setup": {"id": "<MCC 的擺位 id>", "name": "RR-1.5m"}},   ← 切換點
                ...],
      "manual_excluded": [...],
      "hardware": {"<資料夾路徑>": "<硬體設定名稱>", ...}       ← 以 MMD 為單位
    }

hardware = 每個資料夾(MMD)用哪組硬體設定,子資料夾沒指定就繼承上層;
跑到那個資料夾的第一筆之前切(規則見 acqua/hwplan.py)。

切換點(item 上的 `setup`)= 「從這一筆開始是這個擺位」。存 MCC 的 id,
名字只是顯示用 —— 在 MCC 改名不會讓切換點失效。見 acqua/setupcoord.py。

variables = DUT 屬性(ACQUA 精靈的答案)。開跑前 /api/run 會寫進 ACQUA
並讀回比對(規則見 acqua/wizard.py 的 dut_writes)。空的 = 不動 ACQUA 的變數。

「暫存」與「正式儲存」是同一件事 —— 一律先寫檔再說,免得按了開始才發現
剛剛選的東西沒留下來。差別只在 title 有沒有填。
"""
from __future__ import annotations

import functools
import os
import re
import threading
import time
from datetime import datetime

from . import jsonfile
from .errors import InvalidInput, NotFound

#: 計畫檔的讀-改-寫(save / set_switches / set_hardware)要整段鎖住 ——
#: 序列頁與測試頁可能同時存同一個計畫。
_LOCK = threading.RLock()


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return wrapper

_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def source_of(snap) -> dict:
    """從目前狀態記下「這批測項是在哪裡挑的」。

    ・ctx        判斷能不能直接用 row_id(同專案才行)
    ・database   跨庫執行時知道要切到哪裡
    ・指紋       判斷專案樹在存檔之後有沒有被動過 ——
                 測項的序號是依樹狀順序算的,樹一改就整組位移,
                 而位移之後身分鍵**仍然對得上**,只是對到別的測項。
                 沒有這個獨立證據就察覺不到。
    """
    from .sqlcat import fingerprint_of
    return {
        "server": snap.get("server"), "database": snap.get("database"),
        "group": snap.get("open_group"), "project": snap.get("open_project"),
        "measurement_object": snap.get("measurement_object"),
        "ctx": snap.get("ctx"),
        "tree_fingerprint": fingerprint_of(snap.get("smds") or []),
    }


def switches_of(items) -> list:
    """[{index, id, name}]:這個計畫的切換點,照順序。"""
    return [{"index": i, "id": it["setup"].get("id"), "name": it["setup"].get("name")}
            for i, it in enumerate(items or [])
            if isinstance(it, dict) and isinstance(it.get("setup"), dict)
            and it["setup"].get("id")]


def carry_switches(old_items, new_items) -> list:
    """重新存同一個計畫時,把舊的切換點帶到新的 items 上。

    主頁重新勾選再存檔時,送來的 items 沒有 `setup` —— 不帶過來的話,
    在詳細頁放好的切換點會安靜地消失。用 (row_id, title) 對,對不上的就丟掉。
    """
    old = {(it.get("row_id"), it.get("title")): it["setup"]
           for it in (old_items or [])
           if isinstance(it, dict) and isinstance(it.get("setup"), dict)}
    out = []
    for raw in new_items or []:
        it = dict(raw) if isinstance(raw, dict) else {"row_id": raw}
        sw = old.get((it.get("row_id"), it.get("title")))
        if sw and "setup" not in it:
            it["setup"] = sw
        out.append(it)
    return out


class TestPlans:
    def __init__(self, base_dir: str):
        self.dir = os.path.join(base_dir, "plans")
        os.makedirs(self.dir, exist_ok=True)

    # ── 內部 ────────────────────────────────────────
    def _path(self, plan_id: str) -> str:
        safe = _SAFE.sub("_", str(plan_id))
        return os.path.join(self.dir, f"{safe}.json")

    @staticmethod
    def _new_id() -> str:
        return datetime.now().strftime("%Y%m%d-%H%M%S-") + f"{int(time.time() * 1000) % 0xFFFF:04x}"

    def _write(self, data: dict):
        """原子寫入(acqua/jsonfile.py)。"""
        path = self._path(data["id"])
        jsonfile.write_atomic(path, data)
        return path

    # ── 對外 ────────────────────────────────────────
    @_locked
    def save(self, *, title="", description="", items=None, variables=None,
             plan_id=None, **meta) -> dict:
        """新增或更新一個測試計畫。plan_id 給了就是更新。"""
        items = list(items or [])
        now = datetime.now().isoformat(timespec="seconds")

        data = None
        if plan_id:
            data = self.load(plan_id)
        if data is None:
            data = {"id": plan_id or self._new_id(), "created": now}

        data.update({
            "title": (title or "").strip() or "(untitled)",
            "description": (description or "").strip(),
            "updated": now,
            "items": items,
            "count": len(items),
            "variables": dict(variables or {}),
        })
        for k, v in meta.items():
            if v is not None:
                data[k] = v
        self._write(data)
        return data

    @staticmethod
    def _migrate(d: dict) -> dict:
        """把舊格式補成新格式。

        舊檔把 database / project 攤在最上層,而且測項只有 row_id + title。
        缺路徑就沒辦法跨庫對應 —— 但至少用名稱還能對,所以不丟掉舊檔,
        只是把欄位搬到 source 底下,讓後面的程式只需要認一種形狀。
        呼叫端保證 d 是 dict(load / list 讀到不是 dict 的檔就當作沒有)。
        """
        # 用 falsy 判斷而不是「有沒有這個鍵」—— 實測有計畫檔存成
        # "source": null,那種情況一樣要從舊的扁平欄位補回來。
        if not d.get("source"):
            d["source"] = {
                "server": d.get("server"), "database": d.get("database"),
                "group": d.get("project_group"), "project": d.get("project"),
                "measurement_object": d.get("measurement_object"),
                "ctx": d.get("ctx"),
            }
        # 很舊的計畫檔(2026-11 以前)在最上層帶一個整個計畫共用的 setup,
        # 指的是本地 setups/ 的擺位 —— 那套已經拿掉了,id 對不上 MCC。
        # 丟掉,下次存檔就自然消失。現在的切換點在每一筆 item 的 `setup` 上。
        d.pop("setup", None)
        d["items"] = [dict(x) if isinstance(x, dict) else {"row_id": x}
                      for x in (d.get("items") or [])]
        return d

    def load(self, plan_id: str):
        d = jsonfile.read(self._path(plan_id))             # 壞掉的檔會記 warning
        return self._migrate(d) if isinstance(d, dict) else None

    def list(self) -> list:
        """所有測試計畫,最新的排前面。只回摘要,不含完整 items。"""
        out = []
        for name in os.listdir(self.dir):
            if not name.endswith(".json"):
                continue
            d = jsonfile.read(os.path.join(self.dir, name))  # 壞掉的檔會記 warning
            if not isinstance(d, dict):
                continue
            d = self._migrate(d)
            src = d.get("source") or {}
            out.append({
                "id": d.get("id", name[:-5]),
                "source": src,
                "title": d.get("title", ""),
                "description": d.get("description", ""),
                "created": d.get("created", ""),
                "updated": d.get("updated", ""),
                "count": d.get("count", len(d.get("items") or [])),
                # 切換點摘要 —— 序列頁要在按 Run 之前講出「這一步會換到哪」
                "switches": switches_of(d.get("items") or []),
                # DUT 屬性(精靈的答案)—— 卡片上要講出「這個計畫是給哪種受測物的」,
                # 沒填的也要看得出來(開跑時 ACQUA 會沿用舊值)
                "variables": d.get("variables") or {},
                # 以 MMD 為單位的硬體設定 —— 卡片上要講「這一步會用哪幾組」
                "hardware": d.get("hardware") or {},
                # 這三個保留扁平欄位 —— 舊頁面與舊計畫檔都還在讀
                "project": src.get("project") or "",
                "database": src.get("database") or "",
                "ctx": src.get("ctx") or "",
            })
        out.sort(key=lambda x: x.get("updated") or x.get("created") or "", reverse=True)
        return out

    @_locked
    def set_switches(self, plan_id: str, switches) -> dict:
        """整份換掉這個計畫的切換點。switches = [{index, setup_id, setup_name}]。

        index 超出範圍丟 ValueError。能不能放在那裡(資料夾邊界)由呼叫端先檢查。
        只動 items 的 `setup`,其他欄位與 updated 以外的東西都不碰。
        """
        d = self.load(plan_id)
        if d is None:
            raise NotFound("Plan %s not found" % plan_id)
        from .mccsettings import name_problem
        items = d.get("items") or []
        if not isinstance(switches, list):
            raise InvalidInput("switches must be a list")
        wanted = {}
        for sw in switches:
            if not isinstance(sw, dict):
                raise InvalidInput("each switch must be an object {index, setup_id}")
            raw = sw.get("index")
            try:
                i = int(raw if raw is not None else "")
            except (TypeError, ValueError):
                raise InvalidInput("index must be a number") from None
            if not 0 <= i < len(items):
                raise InvalidInput("index %d is outside the plan (0 … %d)" % (i, len(items) - 1))
            sid = str(sw.get("setup_id") or "").strip()
            if not sid:
                raise InvalidInput("setup_id is required (index %d)" % i)
            why = name_problem(sid)                 # 跟 ⚙ 設定頁同一條規則
            if why:
                raise InvalidInput("setup_id %r: %s" % (sid, why))
            wanted[i] = {"id": sid, "name": str(sw.get("setup_name") or sid).strip()[:120]}
        for i, it in enumerate(items):
            if i in wanted:
                it["setup"] = wanted[i]
            else:
                it.pop("setup", None)
        d["items"] = items
        d["updated"] = datetime.now().isoformat(timespec="seconds")
        self._write(d)
        return d

    @_locked
    def set_hardware(self, plan_id: str, mapping) -> dict:
        """整份換掉這個計畫「資料夾 → 硬體設定」的對照。只動 hardware 與 updated。"""
        from .hwplan import clean
        d = self.load(plan_id)
        if d is None:
            raise NotFound("Plan %s not found" % plan_id)
        d["hardware"] = clean(mapping)
        d["updated"] = datetime.now().isoformat(timespec="seconds")
        self._write(d)
        return d

    @_locked
    def delete(self, plan_id: str) -> bool:
        path = self._path(plan_id)
        if os.path.exists(path):
            os.remove(path)
            return True
        return False
