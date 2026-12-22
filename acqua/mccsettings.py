# -*- coding: utf-8 -*-
"""⚙ 設定頁的資料:MCC 在哪裡、有哪些擺位名稱。

為什麼放在這裡(2026-12-23 使用者要求)
──────────────────────────────────────
以前 MCC 位址寫在 .env(ACQUA_SETUP_CONTROLLER),擺位清單從 MCC 的
GET /api/room/setups 抓。現在兩樣都在網頁的 ⚙ 設定頁自己填:
  ・MCC 的 IP / port / token —— 改完立刻生效,不用改檔、不用重開服務
  ・擺位名稱 —— 使用者自己加;計畫裡放切換點時,下拉選單只列這裡的

**擺位名稱就是擺位 ID。** 送給 MCC 的 setup_id 就是這個名稱,所以名稱有規則
(NAME_RULE):英文字母、數字、底線、連字號,1–32 字,字母或數字開頭,
大小寫不分(RR_2m3 與 rr_2M3 算同一個)。理由:
  ・它會原封不動出現在 JSON、網址、MCC 的指令與 log 裡 —— 沒有空白、
    引號、斜線、全形字,兩邊就不會因為跳脫或編碼對不上
  ・肉眼分不出的差別(尾巴多一個空白、全形 Ｒ)不會變成兩個不同的擺位
  ・大小寫不分,免得 MCC 那邊是 Windows / 不分大小寫的比對時對錯

檔案:mcc_settings.json(機器專屬,含 token,不進版控)
    {
      "mcc":    {"host": "192.168.1.50", "port": 5001, "token": ""},
      "setups": [{"name": "RR_2m3", "note": "reverberant room, 2.3 m"}]
    }
"""
from __future__ import annotations

import io
import ipaddress
import json
import os
import re
import threading
from urllib.parse import urlsplit

DEFAULT_PORT = 5001
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
NAME_RULE = ("letters, digits, _ and - only, 1-32 characters, starting with a letter or digit "
             "(no spaces); upper / lower case count as the same name")
_HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_NOTE_MAX = 120
_LOCK = threading.Lock()


def name_problem(name) -> str:
    """名稱不合規則時回原因(英文,直接顯示給使用者);合規則回空字串。"""
    n = str(name if name is not None else "")
    if not n.strip():
        return "Enter a name"
    if n != n.strip() or " " in n:
        return "No spaces: " + NAME_RULE
    if not NAME_RE.match(n):
        return "Not allowed: " + NAME_RULE
    return ""


def parse_host(text, port=None) -> tuple:
    """使用者打的位址 → (host, port)。接受 `192.168.1.50`、`192.168.1.50:5001`、
    `http://192.168.1.50:5001/`。空的回 ("", port)。不合法丟 ValueError。"""
    raw = str(text or "").strip()
    p = port
    if raw:
        u = urlsplit(raw if "://" in raw else "//" + raw)
        if u.scheme not in ("", "http"):
            raise ValueError("Only http:// is supported")
        if u.path not in ("", "/") or u.query or u.fragment:
            raise ValueError("Enter only the address (and port), without a path")
        try:
            host, url_port = u.hostname or "", u.port
        except ValueError as exc:                       # e.g. ":99999"
            raise ValueError("The port must be 1-65535") from exc
        if url_port is not None:
            p = url_port
        if not host:
            raise ValueError("Enter the MCC address, e.g. 192.168.1.50")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if not _HOST_RE.match(host):
                raise ValueError("%r is not an IP address or host name" % host) from None
    else:
        host = ""
    try:
        p = int(p if p not in (None, "") else DEFAULT_PORT)
    except (TypeError, ValueError):
        raise ValueError("The port must be a number") from None
    if not 1 <= p <= 65535:
        raise ValueError("The port must be 1-65535")
    return host, p


class MccSettings:
    def __init__(self, base_dir: str):
        self.path = os.path.join(base_dir, "mcc_settings.json")

    # ── 讀寫 ────────────────────────────────────────
    def load(self) -> dict:
        try:
            with io.open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:                                   # noqa: BLE001
            d = {}                                          # 沒有或壞掉 = 空的,不擋流程
        d = d if isinstance(d, dict) else {}
        m = d.get("mcc") if isinstance(d.get("mcc"), dict) else {}
        setups = [s for s in (d.get("setups") or [])
                  if isinstance(s, dict) and not name_problem(s.get("name"))]
        return {"mcc": {"host": str(m.get("host") or ""),
                        "port": int(m.get("port") or DEFAULT_PORT),
                        "token": str(m.get("token") or "")},
                "setups": [{"name": s["name"], "note": str(s.get("note") or "")[:_NOTE_MAX]}
                           for s in setups]}

    def _save(self, d: dict):
        """原子寫入。"""
        tmp = self.path + ".tmp"
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # ── MCC 連線 ────────────────────────────────────
    def base_url(self) -> str:
        """http://host:port;沒填位址回空字串(= 模擬機構)。"""
        m = self.load()["mcc"]
        return "http://%s:%d" % (m["host"], m["port"]) if m["host"] else ""

    def token(self) -> str:
        return self.load()["mcc"]["token"]

    def set_mcc(self, host, port=None, token=None) -> dict:
        """存 MCC 位址。token=None = 不動原本的;"" = 清掉。不合法丟 ValueError。"""
        h, p = parse_host(host, port)
        with _LOCK:
            d = self.load()
            d["mcc"]["host"], d["mcc"]["port"] = h, p
            if token is not None:
                t = str(token).strip()
                if len(t) > 200 or any(c.isspace() for c in t):
                    raise ValueError("The token cannot contain spaces (max 200 characters)")
                d["mcc"]["token"] = t
            self._save(d)
        return d["mcc"]

    # ── 擺位名稱 ────────────────────────────────────
    def setups(self) -> list:
        return self.load()["setups"]

    def find(self, name):
        """大小寫不分地找;回清單裡那一筆(正式寫法),找不到回 None。"""
        key = str(name or "").strip().lower()
        return next((s for s in self.setups() if s["name"].lower() == key), None)

    def add_setup(self, name, note="") -> dict:
        why = name_problem(name)
        if why:
            raise ValueError(why)
        with _LOCK:
            d = self.load()
            if any(s["name"].lower() == name.lower() for s in d["setups"]):
                raise ValueError("%s is already in the list" % name)
            entry = {"name": name, "note": str(note or "").strip()[:_NOTE_MAX]}
            d["setups"].append(entry)
            self._save(d)
        return entry

    def set_note(self, name, note) -> dict:
        with _LOCK:
            d = self.load()
            hit = next((s for s in d["setups"] if s["name"].lower() == str(name).lower()), None)
            if hit is None:
                raise KeyError(name)
            hit["note"] = str(note or "").strip()[:_NOTE_MAX]
            self._save(d)
        return hit

    def remove_setup(self, name) -> bool:
        with _LOCK:
            d = self.load()
            keep = [s for s in d["setups"] if s["name"].lower() != str(name).lower()]
            if len(keep) == len(d["setups"]):
                return False
            d["setups"] = keep
            self._save(d)
        return True
