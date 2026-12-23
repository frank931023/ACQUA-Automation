# -*- coding: utf-8 -*-
"""硬體設定(Hardware configuration)以 MMD 為單位 —— 哪個資料夾用哪組、什麼時候切。

為什麼要有這個(2026-12-22)
──────────────────────────
同一個專案裡,不同資料夾常要不同的接線(USB / 耳機 / 第二支嘴…)。ACQUA 本身
允許**每個 MMD 各自指定**硬體設定(acqua.MMDSettings 的 Hardware_Configuration_Setting),
但 COM **沒有**「指定某個 MMD 用哪組」的介面 —— 只能切**整體**的那一組
(MeasurementEngine.HardwareConfig.Settings.ActiveSetting)。

所以做法是:計畫裡記「資料夾 → 硬體設定」,逐項跑的時候,跨進一個要換的資料夾
之前切整體的那一組。效果等同每個 MMD 各自指定。

✅ 實機驗證(SP2,2026-12-22):切換 < 1 秒、讀回名稱正確;labCORE 的實際接線
   跟著變(7 → 6 → 5 條),切回來接線與原本完全相同。

規則
────
・**資料夾 = MMD**,用路徑(「A / B / C」)當 key —— 跟測項的 path 同一種寫法,
  跨資料庫也對得回來(row_id 跨庫一定不同)。
・**往下繼承**:子資料夾沒指定就用最近的上層;都沒指定 = 不動(沿用當下那一組)。
・**ACQUA 裡那個資料夾自己指定了硬體設定**的,ACQUA 會用它自己的(執行時
  UseMMDSettings=True)—— 我們切整體的沒有效果,所以那些不切、在畫面上講清楚。
・只在「要的跟現在的不一樣」時才切,一批裡切幾次就是幾次,不會每筆都切。
"""
from __future__ import annotations

from .errors import InvalidInput

SEP = " / "


def ancestors(path: str) -> list:
    """「A / B / C」→ ["A / B / C", "A / B", "A"](由近到遠)。"""
    segs = [s for s in str(path or "").split(SEP) if s != ""]
    return [SEP.join(segs[:n]) for n in range(len(segs), 0, -1)]


def nearest(path: str, mapping: dict):
    """這個路徑由哪一層的指定管:(那一層的路徑, 值)。都沒有回 (None, None)。"""
    for p in ancestors(path):
        if p in (mapping or {}):
            return p, mapping[p]
    return None, None


def wanted_for(path: str, mapping: dict):
    """這個資料夾底下的測項要用哪一組硬體設定。沒指定回 None。"""
    return nearest(path, mapping)[1]


def clean(mapping) -> dict:
    """把送來的 {路徑: 名稱} 整理乾淨:去空白、丟掉空的。不合法丟 ValueError。"""
    if mapping is None:
        return {}
    if not isinstance(mapping, dict):
        raise InvalidInput("hardware must be an object {folder path: setting name}")
    out = {}
    for k, v in mapping.items():
        p, n = str(k or "").strip(), str(v or "").strip()
        if p and n:
            out[p] = n[:200]
    return out


def switch_points(targets, mapping: dict, acqua_own=None) -> tuple:
    """照執行順序,哪幾筆送出前要切硬體設定。

    targets   = 這一批真的會送的測項 [{row_id, path, title}],照順序
    mapping   = 計畫的 {資料夾路徑: 硬體設定名稱}
    acqua_own = ACQUA 裡資料夾自己指定的 {資料夾路徑: 名稱}(這些我們切了也沒用)

    回 (switches, ignored)
        switches = {row_id: 名稱}   這一筆送出前切到這一組
        ignored  = [{path, wanted, acqua}]  ACQUA 用資料夾自己的設定、我們的指定無效
    """
    switches, ignored, seen_ignored = {}, [], set()
    current = None                          # 這一批裡「我們最後切到的」
    for s in targets or []:
        path = s.get("path") or ""
        want = wanted_for(path, mapping)
        if want is None:
            continue
        own_at, own = nearest(path, acqua_own or {})
        if own is not None:
            key = (own_at, want)
            if key not in seen_ignored:
                seen_ignored.add(key)
                ignored.append({"path": own_at, "wanted": want, "acqua": own})
            continue
        if want != current:
            switches[int(s["row_id"])] = want
            current = want
    return switches, ignored


def unknown_names(mapping: dict, available) -> list:
    """計畫指定、但 ACQUA 裡沒有的硬體設定名稱(開跑前就要擋下來)。"""
    have = {str(x) for x in (available or [])}
    return sorted({v for v in (mapping or {}).values() if v not in have})
