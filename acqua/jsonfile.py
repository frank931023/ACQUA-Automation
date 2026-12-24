# -*- coding: utf-8 -*-
"""本地 JSON 檔的讀寫 —— 全專案只有這一份。

用在:計畫(plans/*.json)、prefs.json、mcc_settings.json、runs/current.json。

以前四個模組各寫一份,行為還不一樣(2026-12-23 盤點):
  ・三份用固定的 `xxx.tmp` 當暫存檔 —— 兩條執行緒同時存同一個檔會互相蓋掉暫存檔
    (testplans 連鎖都沒有)。這裡一律用 mkstemp 的唯一檔名。
  ・讀到壞掉的檔一律安靜地當成「沒有」—— 計畫只會顯示 Plan not found,
    沒有任何紀錄說檔案壞了。這裡「沒有檔案」照舊安靜(正常情況),
    「檔案壞了」會記一筆 warning(經 acqua.state.attach_logging 進網頁的日誌)。
  ・專案放在 OneDrive 底下:同步程式或防毒軟體短暫鎖住檔案時,Windows 的
    os.replace 會丟 PermissionError。這是可以安全重試的(暫存檔還在、目標沒動),
    所以有一個有限次數的重試(REPLACE_RETRIES)。
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time

log = logging.getLogger(__name__)

#: os.replace 被短暫鎖住時重試幾次、每次間隔幾秒(總共最多約 0.5 秒)
REPLACE_RETRIES = 5
REPLACE_WAIT = 0.1


def read(path: str, default=None):
    """讀 JSON。沒有檔案回 default;檔案壞了也回 default,但會記 warning。"""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        log.warning("cannot read %s (%s) - treating it as missing", path, exc)
        return default


def write_atomic(path: str, data) -> None:
    """原子寫入:先寫同資料夾的唯一暫存檔,再 replace。中途斷電不會留半個檔。

    寫不進去(磁碟滿、沒權限)丟 OSError —— 呼叫端要讓使用者知道沒存成功。
    """
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        _replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass                                    # 已經 replace 掉了,或從沒建成
        raise


def _replace(src: str, dst: str) -> None:
    for _attempt in range(REPLACE_RETRIES - 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(REPLACE_WAIT)
    os.replace(src, dst)                            # 最後一次:還是鎖著就讓例外出去
