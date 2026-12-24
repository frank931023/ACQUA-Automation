# -*- coding: utf-8 -*-
"""量測期間的視窗監看器。

為什麼需要這個
──────────────
ACQUA 跑到某些測項會開視窗等人操作。依**在一筆量測裡的角色**分四種
(class 是 Delphi / Tcl / Win32 的視窗類別,跟介面語言無關):

    TfrmDocViewer   量測**前**   SMD 附的提示文件(「Delay measurement. The analysis
                                window length is 1100 ms.」這種),也是 Info 測項的內容。
                                按鈕 OK / Cancel —— **OK 才會量,Cancel 或關窗 = 取消這筆量測**
    TfrmResultView  量測**後**   「测试结果」結果摘要(Delay -1228.8 ms Ok …),按鈕「关闭」。
                                ACQUA 要等它關掉才發結果事件、才肯接下一筆
    TkTopLevel      隨時         Tcl/Tk 精靈:DUT & Measurement Wizard / BGN Wizard / Hardware options
    #32770          隨時         Win32 標準對話框:'Missing Associations'、ACQUA 自己的
                                'Access violation' 錯誤…… —— 不處理的話整批完全不動。
                                同一個 class 角色不同時用內文分辨(規則的 message):
                                「No measurements started because no relevant condition
                                evaluated True」= ACQUA 的條件擋下這一筆 → 按確定

2026-12-19 實機重測(ZoomRooms `7.1.1 Send path - delay`)踩到的:
    ・舊規則把 TfrmDocViewer 一律 WM_CLOSE(以為只有 Info 測項會開它)
      → ACQUA 回 "Measurement cancelled by user",那筆被記成 NoResult,
        log 還寫「這類測項通常不產生資料」。過夜跑等於安靜地丟資料。
    ・TfrmResultView 沒有規則 → 卡到單筆逾時(900 秒)。
    ・ACQUA 的按鈕是 Delphi 的 TButton,不是 Win32 的 Button,舊的
      找按鈕 / 按按鈕只認 Button → 網頁上看到的視窗沒有任何按鈕可按。

實測(2026-08-17 / 08-20)確認:**這些視窗開著的時候 `IsMeasuring` 是 True,
但一個 COM 事件都不會發。** 所以「等事件 + 逾時」的寫法永遠等不到東西 ——
那正是先前 Info 測項卡住 30 分鐘的成因。

必須從視窗這一側處理,COM 那一側看不到。

⚠️ 這個模組同時是**唯一的流程控制手段**
─────────────────────────────────────────
實測結論(2026-08-20,MS Teams v5 Rev05 SP2 - Speakerphone,1151 筆):

    OnFinishedSingleMeasurement 回傳 REDO_THIS(2)  → 沒有任何一筆重跑
    OnFinishedSingleMeasurement 回傳 CANCEL_ALL(3) → 照樣跑下一筆
    MeasurementEngine.CancelCalculation()          → 無效
    對 TfrmMeasState 送 WM_CLOSE                    → 無效
    TypeLib 全域搜尋 Cancel/Stop/Abort              → 只有 IPlayer/IRecorder 的 Stop()

也就是 **pywin32 的 ByRef 回傳完全沒有送達 ACQUA**,整批量測沒有程式化中止。
(舊註解說「已驗證 DO_NEXT 生效」是假陽性 —— DO_NEXT 就是預設行為,
 回不回傳結果一樣,那個測試分辨不出任何事。)

所以「暫停」的實作方式是:**停止關閉阻塞視窗**,量測就會停在下一個對話框
不再前進。已驗證兩次有效,而且停得很乾淨。要真正中止仍需在 ACQUA 視窗上操作
(例如 'Missing Associations' 的「取消」鈕 —— 實測 0.3 秒整批就停了)。

處理策略:照著角色做「人在旁邊會做的那一個動作」
────────────────────────────────────────────────
    量測前的提示   → 按 OK(確認,繼續量)。絕不關窗 —— 關窗就是取消
    量測後的結果   → 把內容記進 log(那是這筆的佐證),再關掉
    精靈 / 對話框  → **不自作主張**,推到 UI 問人。關掉精靈可能等於「取消」,
                     錯誤對話框代表 ACQUA 狀態可疑 —— 都該由人決定
    其他 ACQUA 視窗 → 量測中冒出來、沒有規則的 Tfrm* 一律問人(見最後一條規則)。
                     沒規則的視窗以前會讓那一筆安靜地卡到逾時

問人沒人回答 → 這一筆有問題,收掉繼續(無人值守)
──────────────────────────────────────────────
量測中跳出要人決定的視窗,本身就代表這一筆不該在全自動裡跑 —— 它有問題。
2026-12-23 實機:通道沒供電、沒接 USB 裝置 → 7.1.1 量到垃圾延遲 → 7.1.5 跳
「Delay < 0, can't compensate delay.」等人。以前的做法是一直等,等到單筆逾時
(900 秒)整批停下:過夜跑一個警告就毀掉整晚,而且 ACQUA 還卡著那個框。

現在:問人的視窗等 `ask_grace` 秒(有人在旁邊就在網頁上回答,跟以前一樣),
沒人回答就
    ① 把內容記進 log(收掉之後就看不到了)
    ② 按最不往前推的那顆:取消 > 關閉 > 確定(DISMISS_BUTTONS);都沒有就 WM_CLOSE。
       逐項送,所以「取消」只取消這一筆,不會連累後面的
    ③ 呼叫 on_give_up(info),後端記下「沒人回答,已自動按 X」
後端在視窗**一進待決清單**(on_change)就把這一筆標成有問題 —— 不管最後是網頁上
回答、在 ACQUA 被人關掉、還是這裡自動收的。結果照 ACQUA 的判定記,但跑完的摘要
會列出來(跟硬體條件不對一樣的待遇)。2026-12-23 實機第二輪:警告 23 秒就被人在
ACQUA 關掉,只看「自動收掉」的話那一筆就漏標了。
ask_grace=None 時不自動收(舊行為,只問人)。

只有一顆按鈕 → 沒得選,不等人(2026-12-24)
───────────────────────────────────────────
標準對話框(#32770)只有一顆按鈕(「确定」)時,沒有任何要人決定的事,等寬限只是
白等。2026-12-24 實機:沒接 DUT,「Delay < 0, can't compensate delay.」一晚跳二十幾次,
每次等滿 60 秒。現在:記內容 → 馬上按 → on_notice(info)。
**是不是問題看圖示**(dialog_icon):ⓘ 是通知(腳本的「Saved Delays」)不標;
⚠ / ✖ / 認不出來的都標成這一筆有問題。有兩顆以上按鈕(或不是標準對話框)的
照上面等寬限。網頁與 log 一律英文:標準字(确定 / 错误 / 警告…)經 english() 換掉,
按的仍是原文。

規則放在 config.json 的 blocking_windows,之後冒出新的對話框加一行即可。
按鈕可以給多個候選字(不同語言的 ACQUA),依序找第一個存在的。
"""
from __future__ import annotations

import fnmatch
import threading
import time

from .errors import best_effort

try:
    import win32api
    import win32con
    import win32gui
    import win32process
    _WIN32 = True
except ImportError:                                     # pragma: no cover
    _WIN32 = False


# 絕不關的視窗 —— 關掉會直接毀掉使用者的 ACQUA
NEVER_CLOSE = {
    "TFormApplicationMain",     # ACQUA 主視窗
    "TfrmMarkAnalyzer",         # ACQUAlyzer 主視窗
    "TApplication",             # Delphi 的隱形應用程式視窗
    "TfrmMeasState",            # 量測狀態視窗(關了會失去進度顯示)
}

DEFAULT_RULES = [
    {"class": "TfrmDocViewer", "title": "*", "action": "click",
     "button": ["OK", "确定", "確定"],
     "note": "instructions shown before the measurement - OK measures (closing it cancels)"},
    {"class": "TfrmResultView", "title": "*", "action": "close",
     "note": "result summary after the measurement - logged, then closed so ACQUA reports the result"},
    {"class": "TkTopLevel", "title": "*Wizard*", "action": "ask",
     "note": "interactive wizard - closing it may cancel, so ask first"},
    {"class": "TkTopLevel", "title": "*", "action": "ask",
     "note": "other Tcl/Tk dialog (e.g. Hardware options)"},
    # 用內文分辨角色(標題只是「错误」/ "Error",跟語系有關;這句 ACQUA 沒翻譯)。
    # 實測 2026-12-20:逐項送也會評估條件,條件說不跑就開這個框,只有一顆確定。
    {"class": "#32770", "title": "*", "message": "*no relevant condition evaluated True*",
     "action": "click", "button": ["OK", "确定", "確定"],
     "note": "ACQUA's conditions skipped this item (nothing measured). The pre-run check "
             "should have excluded it - pressed OK, recorded as no result, the batch continues"},
    # #32770 是 Windows 標準對話框 class。實測 StartMeasurements 一開始就會跳
    # 'Missing Associations'(量測物件沒有欄位關聯),按「取消」會整批中止。
    # 一律問人 —— 自動按「Ignore」等於默許用有問題的設定往下跑。
    {"class": "#32770", "title": "*", "action": "ask",
     "note": "standard Windows dialog - its text and buttons are reported"},
    # 最後一道網:沒有規則的 ACQUA 表單。主視窗那幾個在 NEVER_CLOSE,不會被問。
    {"class": "Tfrm*", "title": "*", "action": "ask",
     "note": "ACQUA window without a rule - asked; add a rule to blocking_windows"},
]

# ACQUA 的行程名(小寫比對)
ACQUA_EXE = {"acqua6.exe", "acqualyzer.exe", "acqua.exe"}

#: 按鈕的視窗類別。ACQUA 是 Delphi 寫的,它的按鈕是 TButton / TBitBtn,
#: 不是 Win32 的 Button —— 只認 Button 的話 ACQUA 的視窗一顆按鈕都找不到。
BUTTON_CLASSES = {"button", "tbutton", "tbitbtn"}
#: 放訊息文字的視窗類別。TRichEdit 是 TfrmResultView 的結果內容。
TEXT_CLASSES = {"static", "edit", "tedit", "tmemo", "trichedit",
                "richedit20w", "richedit50w", "tstatictext"}

#: 沒人回答的視窗要收掉時,依序找第一顆存在的按鈕(見模組說明「問人沒人回答」)。
#: 越前面越不往前推:取消 = 不照它的意思做,確定 = 只是「知道了」。
DISMISS_BUTTONS = ["Cancel", "取消", "Close", "关闭", "關閉", "OK", "确定", "確定"]


def acqua_pids():
    """目前 ACQUA 相關行程的 PID。抓不到就回空集合。

    直接用 Win32 列行程,不走 WMI:WMI 是 COM,偶爾在某條執行緒上丟例外,
    以前被吞掉變成「沒有 ACQUA」—— 開跑前的閘門就這樣靜靜放行。
    OpenProcess 只要 QUERY_LIMITED_INFORMATION,跨使用者也拿得到名稱。
    """
    if not _WIN32:
        return set()
    import ctypes
    import os
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    out = set()
    try:
        pids = win32process.EnumProcesses()
    except Exception:                                   # noqa: BLE001
        return out
    for pid in pids:
        h = k32.OpenProcess(0x1000, False, int(pid))     # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                if os.path.basename(buf.value).lower() in ACQUA_EXE:
                    out.add(int(pid))
        finally:
            k32.CloseHandle(h)
    return out


def list_windows(pids=None):
    """列出可見的頂層視窗。pids 給了就只回那些行程的。

    回傳 [{hwnd, pid, cls, title}]
    """
    if not _WIN32:
        return []
    found = []

    def cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd)
            cls = win32gui.GetClassName(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pids and pid not in pids:
                return True
            if not title and not cls.startswith(("Tfrm", "TForm", "TkTop")):
                return True
            found.append({"hwnd": hwnd, "pid": pid, "cls": cls, "title": title})
        except Exception:                               # noqa: BLE001
            pass
        return True

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:                                   # noqa: BLE001
        pass
    return found


def dialog_controls(hwnd):
    """列出對話框的子控制項。回傳 [{hwnd, cls, text}]。

    用來把 ACQUA 對話框的訊息與按鈕原封不動端到網頁上,
    讓人看到「ACQUA 到底在問什麼」,而不是只看到一個乾巴巴的視窗標題。
    """
    if not _WIN32:
        return []
    out = []

    def cb(h, _):
        try:
            cls = win32gui.GetClassName(h)
            out.append({"hwnd": h, "cls": cls, "text": _control_text(h, cls)})
        except Exception:                               # noqa: BLE001
            pass
        return True

    try:
        win32gui.EnumChildWindows(hwnd, cb, None)
    except Exception:                                   # noqa: BLE001
        pass
    return out


def _control_text(hwnd, cls):
    """控制項的文字。

    GetWindowText 對**別的行程**的視窗只回標題,不會去問文字框的內容 ——
    ACQUA 結果視窗(TRichEdit)用它讀永遠是空字串。文字類控制項改送
    WM_GETTEXT,而且用 SendMessageTimeout:ACQUA 沒回應時不能把監看器卡死。
    """
    if cls.lower() not in TEXT_CLASSES:
        return win32gui.GetWindowText(hwnd)
    import ctypes
    from ctypes import wintypes
    send = ctypes.windll.user32.SendMessageTimeoutW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    res = ctypes.c_size_t(0)
    flags, wait_ms = 0x0002, 500                        # SMTO_ABORTIFHUNG
    if not send(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0, flags, wait_ms, ctypes.byref(res)):
        return ""
    n = min(int(res.value), 8000)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    if not send(hwnd, win32con.WM_GETTEXT, n + 1, ctypes.cast(buf, ctypes.c_void_p).value,
                flags, wait_ms, ctypes.byref(res)):
        return ""
    return buf.value


def _is_button(cls):
    return cls.lower() in BUTTON_CLASSES


def dialog_buttons(hwnd):
    """對話框上的按鈕文字清單(Win32 Button 與 Delphi TButton / TBitBtn)。"""
    return [c["text"] for c in dialog_controls(hwnd)
            if _is_button(c["cls"]) and c["text"]]


def dialog_message(hwnd):
    """對話框的訊息文字(按鈕以外的文字控制項,串起來)。

    Windows 的 TaskDialog(ACQUA 的 'Access violation'、'Delay < 0, can't
    compensate delay.' 都是)把文字畫在 DirectUIHWND 裡,不是子控制項,
    要從無障礙介面(MSAA)讀 —— 不讀的話網頁上只看得到標題「警告」。
    """
    controls = dialog_controls(hwnd)
    parts = [c["text"].strip() for c in controls
             if c["cls"].lower() in TEXT_CLASSES and c["text"].strip()]
    for c in controls:
        if c["cls"] == "DirectUIHWND":
            parts += _accessible_texts(c["hwnd"])
    return "\n".join(parts)


#: MSAA 的 ROLE_SYSTEM_STATICTEXT;IAccessible 的 dispid(oleacc.h)
_ROLE_TEXT = 41
_DISPID_CHILDCOUNT, _DISPID_CHILD, _DISPID_NAME, _DISPID_ROLE = -5001, -5002, -5003, -5006


def _accessible_texts(hwnd):
    """視窗裡所有「靜態文字」元素的內容(MSAA)。讀不到回 []。不丟例外。"""
    try:
        import ctypes
        import uuid

        import pythoncom

        from .sqlcat import _ensure_com
        _ensure_com()

        iid = (ctypes.c_ubyte * 16).from_buffer_copy(
            uuid.UUID("{00020400-0000-0000-C000-000000000046}").bytes_le)   # IID_IDispatch
        ptr = ctypes.c_void_p()
        if ctypes.windll.oleacc.AccessibleObjectFromWindow(
                hwnd, ctypes.c_long(-4), ctypes.byref(iid), ctypes.byref(ptr)) or not ptr.value:
            return []                                                     # -4 = OBJID_CLIENT
        root = pythoncom.ObjectFromAddress(ptr.value, pythoncom.IID_IDispatch)
    except Exception:                                   # noqa: BLE001
        return []

    def get(obj, dispid, *args):
        try:
            return obj.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYGET, 1, *args)
        except Exception:                               # noqa: BLE001
            return None

    out = []

    def walk(obj, depth):
        n = get(obj, _DISPID_CHILDCOUNT)
        for i in range(1, (n if isinstance(n, int) else 0) + 1):
            child = get(obj, _DISPID_CHILD, i)
            if not hasattr(child, "Invoke"):
                continue
            name = get(child, _DISPID_NAME, 0)
            if get(child, _DISPID_ROLE, 0) == _ROLE_TEXT and name and str(name).strip():
                out.append(str(name).strip())
            if depth < 4:
                walk(child, depth + 1)

    walk(root, 0)
    return out


def _label(text):
    """按鈕字去掉快速鍵記號(&OK → OK)再比對。"""
    return str(text or "").replace("&", "").strip()


#: 對話框的標準字(標題、按鈕)跟著 Windows / ACQUA 的語系走 —— 中文 Windows 上
#: 是「确定」「错误」。網頁與 log 一律英文:認得的換成英文,不認得的(SMD 自己的
#: 文字,例如「Saved Delays」)原樣。按鈕的**原文**仍然拿來按,這裡只管顯示。
STD_WORDS = {
    "确定": "OK", "確定": "OK", "取消": "Cancel", "关闭": "Close", "關閉": "Close",
    "是": "Yes", "否": "No", "是(Y)": "Yes", "否(N)": "No", "重试": "Retry", "重試": "Retry",
    "忽略": "Ignore", "中止": "Abort", "帮助": "Help", "說明": "Help",
    "错误": "Error", "錯誤": "Error", "警告": "Warning", "提示": "Information",
    "信息": "Information", "資訊": "Information", "测试结果": "Test result",
    "測試結果": "Test result", "编辑校正变量": "Edit calibration variables",
}


def english(text):
    """標準對話框字 → 英文;其他原樣(只用來顯示)。"""
    s = str(text or "")
    return STD_WORDS.get(_label(s), s)


#: 標準訊息框的圖示在 imageres.dll 裡的資源編號。2026-12-24 本機實測:對自己開的
#: MessageBoxW(MB_ICONINFORMATION / WARNING / ERROR / QUESTION)逐一比對圖示像素,
#: 四種各自只對上一個(81 / 84 / 98 / 99)。user32 的 LoadIcon(IDI_*) 對不上 ——
#: 訊息框用的不是那一份。
_ICON_RES = {"info": 81, "warning": 84, "error": 98, "question": 99}
_icon_refs: dict = {}                                   # (寬, 高) → {像素摘要: 種類}


def _icon_digest(hicon):
    """((寬, 高), 彩色點陣的 md5)。GetIconInfo 給的兩張點陣圖要自己刪。"""
    import ctypes
    import hashlib
    ii = win32gui.GetIconInfo(hicon)
    mask, color = ii[3].Detach(), ii[4].Detach()
    try:
        bm = win32gui.GetObject(color)
        n = bm.bmWidthBytes * bm.bmHeight
        buf = ctypes.create_string_buffer(n)
        ctypes.windll.gdi32.GetBitmapBits(ctypes.c_void_p(color), n, buf)
        return (bm.bmWidth, bm.bmHeight), hashlib.md5(buf.raw).hexdigest()
    finally:
        for h in (mask, color):
            if h:
                win32gui.DeleteObject(h)


def _icon_refs_for(size):
    if size not in _icon_refs:
        refs = {}
        lib = win32api.LoadLibraryEx("imageres.dll", 0, 0x2)     # LOAD_LIBRARY_AS_DATAFILE
        for kind, rid in _ICON_RES.items():
            with best_effort("load the %s icon" % kind):
                ic = win32gui.LoadImage(lib, rid, win32con.IMAGE_ICON, size[0], size[1], 0)
                refs[_icon_digest(ic)[1]] = kind
                win32gui.DestroyIcon(ic)
        _icon_refs[size] = refs
    return _icon_refs[size]


def dialog_icon(hwnd):
    """訊息框的圖示:'info' / 'warning' / 'error' / 'question';沒有或認不出來回 ""。

    用來分「通知」(ⓘ,例如腳本的「Saved Delays」)跟「出事了」(⚠ / ✖)。
    認不出來(TaskDialog 把圖示畫在 DirectUIHWND 裡、別的 Windows 版本圖示不同)
    一律回 "" —— 呼叫端當成有問題,寧可多標不要漏標。
    """
    if not _WIN32:
        return ""
    try:
        for c in dialog_controls(hwnd):
            if c["cls"].lower() != "static":
                continue
            if win32gui.GetWindowLong(c["hwnd"], win32con.GWL_STYLE) & 0x1F != 0x3:   # SS_ICON
                continue
            _ok, hicon = win32gui.SendMessageTimeout(c["hwnd"], 0x0171, 0, 0,     # STM_GETICON
                                                     0x0002, 500)               # SMTO_ABORTIFHUNG
            if hicon:
                size, digest = _icon_digest(hicon)
                return _icon_refs_for(size).get(digest, "")
    except Exception:                                   # noqa: BLE001 — 認不出來 = ""
        return ""
    return ""


#: 按下按鈕後,等對話框消失最多幾秒(每 0.1 秒看一次)
CLICK_SETTLE_SEC = 1.5


def _gone(hwnd, within):
    """對話框在 within 秒內有沒有消失(關掉,或 Delphi 表單被隱藏)。"""
    deadline = time.monotonic() + within
    while True:
        try:
            if not (win32gui.IsWindow(hwnd) and win32gui.IsWindowVisible(hwnd)):
                return True
        except Exception:                               # noqa: BLE001 — 問不到就當它不在了
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def click_button(hwnd, text):
    """按下對話框上文字符合的按鈕。**對話框真的消失才回 True。**

    text 可以是一個字串(支援萬用字元)或候選清單 —— 清單依序找,
    按下**第一個存在的**。不同語言的 ACQUA 按鈕字不同,所以規則給多個候選。

    ⚠️ BM_CLICK 送到不在前景的對話框時可能**沒有任何效果**,SendMessage 照樣正常返回
       (Windows 文件也這樣寫)。2026-12-23 實機:過夜 ACQUA 不在前景,「Delay < 0」
       的「确定」按了沒反應,監看器卻以為按掉了,那一筆卡到逾時。所以按完要確認;
       沒消失就改用不靠前景的做法 —— 對對話框送 WM_COMMAND(BN_CLICKED,按鈕 hwnd),
       實測同一個框 0.5 秒就關了。兩種都不行回 False(呼叫端會改成問人)。
    """
    if not _WIN32:
        return False
    wants = [text] if isinstance(text, str) else list(text or [])
    buttons = [c for c in dialog_controls(hwnd) if _is_button(c["cls"]) and c["text"]]
    for want in wants:
        for c in buttons:
            have = _label(c["text"])
            if have == _label(want) or fnmatch.fnmatch(have, _label(want)):
                return _press(hwnd, c["hwnd"])
    return False


def _press(dialog, button):
    try:
        win32gui.SendMessage(button, win32con.BM_CLICK, 0, 0)
        if _gone(dialog, CLICK_SETTLE_SEC):
            return True
        cid = win32gui.GetDlgCtrlID(button)
        win32gui.PostMessage(dialog, win32con.WM_COMMAND,
                             (win32con.BN_CLICKED << 16) | (cid & 0xFFFF), button)
        return _gone(dialog, CLICK_SETTLE_SEC)
    except Exception:                                   # noqa: BLE001
        return False


def leftover_windows(rules=None):
    """ACQUA 現在有沒有開著、**需要處理**的視窗(符合規則、不是 ignore)。

    開跑前的閘門用:一個殘留的錯誤對話框代表 ACQUA 狀態可疑,
    帶著它開跑的結果不能信。抓不到 ACQUA 行程就回空 —— 不能退回掃全系統。
    回傳 [{hwnd, cls, title, buttons, message}]。
    """
    pids = acqua_pids()
    if not pids:
        return []
    out = []
    for win in list_windows(pids):
        if win["cls"] in NEVER_CLOSE:
            continue
        rule = match_rule(win, rules or DEFAULT_RULES)
        if not rule or rule.get("action") == "ignore":
            continue
        out.append(dict(win, buttons=dialog_buttons(win["hwnd"]),
                        message=dialog_message(win["hwnd"])[:300]))
    return out


def match_rule(win, rules):
    """找出第一條符合的規則。class、title、message 都支援萬用字元(不分大小寫)。

    message 是選用的:同一種對話框(#32770)角色不同時,只能靠內文分辨。
    內文要讀子控制項,所以只在規則真的有寫 message 時才讀,讀過就記在 win 上。
    """
    for r in rules:
        if not fnmatch.fnmatch(win["cls"], r.get("class", "*")):
            continue
        if not fnmatch.fnmatch(win["title"], r.get("title", "*")):
            continue
        if r.get("message"):
            if win.get("message") is None:
                win["message"] = dialog_message(win["hwnd"]) if win.get("hwnd") else ""
            if not fnmatch.fnmatch(win["message"].lower(), r["message"].lower()):
                continue
        return r
    return None


class WindowWatcher:
    """背景監看 ACQUA 的阻塞視窗。

        w = WindowWatcher(rules, log=print, on_change=cb)
        w.start()
        ...  量測進行中  ...
        w.stop()

    on_change(list)   待決清單有變動(多了、被回答、被別人關掉)時呼叫,
                      參數是目前還在等的視窗,最早的在前。可能同時有好幾個
                      (例如殘留的錯誤對話框 + 這一筆的提示),不能只記最後一個。
    ask_grace         問人的視窗等幾秒沒人回答就自己收掉(None = 一直等)
    on_give_up(info)  收掉之後呼叫;info 帶 title / message / pressed(按了哪顆,
                      "" = 送 WM_CLOSE)。在監看執行緒上呼叫 —— 不能碰 COM
    外部用 w.answer(hwnd, "close" / "click:<按鈕>" / "ignore") 回覆。
    on_notice(info)   只有一顆按鈕的標準對話框(沒得選 = 不用等人)按掉之後呼叫;
                      info 帶 icon('info' = 通知,其他 = 出事了)與 pressed
    dry_run=True 時只偵測與回報,絕不真的關視窗 —— 拿來驗規則用。
    """

    #: click 規則按不到按鈕時,重試多久才改成問人
    CLICK_RETRY_SEC = 3.0

    def __init__(self, rules=None, log=None, on_change=None,
                 poll=0.4, dry_run=False, restrict_to_acqua=True,
                 ask_grace=None, on_give_up=None, on_notice=None):
        self.rules = list(rules or DEFAULT_RULES)
        self.log = log or (lambda *_a, **_k: None)
        self.on_change = on_change
        self.poll = float(poll)
        self.dry_run = bool(dry_run)
        self.restrict = bool(restrict_to_acqua)
        self.ask_grace = None if ask_grace is None else float(ask_grace)
        self.on_give_up = on_give_up
        self.on_notice = on_notice

        self._stop = threading.Event()
        self._thread = None
        self._pids = set()
        self._handled = set()          # 已處理過的 hwnd,避免重複動作
        self._first_seen = {}          # click 規則:第一次看到的時間(重試用)
        self._lock = threading.Lock()

        # 目前正在等人回答的視窗 {hwnd: info}
        self.pending = {}
        # 統計
        self.closed = []
        self.asked = []
        self.gave_up = []              # 沒人回答、自己收掉的
        self.noticed = []              # 只有一顆按鈕、直接按掉的

    # ── 生命週期 ────────────────────────────────
    def start(self):
        if not _WIN32:
            self.log("[winwatch] pywin32 is missing - the window watcher is off", "warn")
            return self
        self._pids = acqua_pids() if self.restrict else set()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="winwatch")
        self._thread.start()
        self.log(f"[winwatch] started, {len(self.rules)} rules"
                 + (f", ACQUA processes {sorted(self._pids)}" if self._pids else "")
                 + (" (dry run - no window is touched)" if self.dry_run else ""))
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        self._thread = None
        return self

    def __enter__(self):
        return self.start()

    def __exit__(self, *_exc):
        self.stop()
        return False

    # ── 外部回覆 ────────────────────────────────
    def answer(self, hwnd, action):
        """UI 回覆某個待決視窗要怎麼處理。

            "close"              送 WM_CLOSE
            "click:<按鈕文字>"    按下對話框上的某顆按鈕(支援萬用字元)
            其他                  保留不動
        """
        with self._lock:
            info = self.pending.pop(int(hwnd), None)
        if not info:
            return False
        action = str(action or "")
        if action.startswith("click:"):
            label = action.split(":", 1)[1]
            ok = click_button(info["hwnd"], label)
            self.log(f"[winwatch] {'pressed' if ok else 'could not press'} {english(label)!r}"
                     f" on {english(info['title'])!r}", "info" if ok else "warn")
            if not ok:                      # 沒按到 = 視窗還在等,放回去
                with self._lock:
                    self.pending[int(hwnd)] = info
            self._changed()
            return ok
        if action == "close":
            self._close(info, why="closed from the web page")
            self._changed()
            return True
        self.log(f"[winwatch] left open: {english(info['title'])}")
        self._changed()
        return True

    def snapshot(self):
        """給 UI 用:目前有哪些視窗在擋,最早的在前。"""
        with self._lock:
            return sorted(self.pending.values(), key=lambda i: i.get("since", 0))

    # ── 內部 ────────────────────────────────────
    def _changed(self):
        if self.on_change:
            with best_effort("tell the web page a window is waiting"):
                self.on_change(self.snapshot())

    def _note_content(self, info):
        """動手之前把視窗內容記進 log —— 結果視窗的內容就是這一筆的佐證,
        關掉之後就再也看不到了。"""
        flat = _flat(dialog_message(info["hwnd"]))
        if flat:
            self.log(f"[winwatch]   text: {flat[:300]}")

    def _close(self, info, why=""):
        if info["cls"] in NEVER_CLOSE:
            self.log(f"[winwatch] refusing to close the main window {info['cls']}", "warn")
            return False
        if self.dry_run:
            self.log(f"[winwatch] (dry run) would close [{info['cls']}] {english(info['title'])!r}")
            self.closed.append(info)
            return True
        self._note_content(info)
        try:
            win32gui.PostMessage(info["hwnd"], win32con.WM_CLOSE, 0, 0)
            self.closed.append(info)
            self.log(f"[winwatch] closed [{info['cls']}] {english(info['title'])!r}"
                     + (f" - {why}" if why else ""))
            return True
        except Exception as exc:                        # noqa: BLE001
            self.log(f"[winwatch] could not close {english(info['title'])!r}: {exc}", "warn")
            return False

    def _click(self, win, rule):
        """規則指定要按的按鈕。按不到就改成問人 —— 不能默默放著讓它卡到逾時。"""
        label = rule.get("button") or ""
        shown = english(label if isinstance(label, str) else (label[0] if label else ""))
        if self.dry_run:
            self.log(f"[winwatch] (dry run) would press {shown!r} on [{win['cls']}] "
                     f"{english(win['title'])!r}")
            return True
        info = dict(win, rule=rule)
        self._note_content(info)
        ok = click_button(win["hwnd"], label) if label else False
        self.log(f"[winwatch] {'pressed' if ok else 'could not press'} {shown!r}"
                 f" on [{win['cls']}] {english(win['title'])!r}"
                 + (f" - {rule.get('note')}" if ok and rule.get("note") else ""),
                 "info" if ok else "warn")
        return ok

    def _loop(self):
        n = 0
        while not self._stop.is_set():
            try:
                # 定期重抓 PID —— ACQUA 可能中途才拉起 ACQUAlyzer 這類子程序
                if n % 25 == 0 and self.restrict:
                    fresh = acqua_pids()
                    if fresh and fresh != self._pids:
                        self._pids = fresh
                        self.log(f"[winwatch] ACQUA processes are now {sorted(fresh)}")
                self._scan()
            except Exception as exc:                    # noqa: BLE001
                self.log(f"[winwatch] scan failed: {exc}", "warn")
            n += 1
            self._stop.wait(self.poll)

    def _scan(self):
        # ⚠️ 限定 ACQUA 模式下抓不到行程時**什麼都不做**。
        #    不能退回掃全系統 —— TkTopLevel 是通用 Tcl/Tk class,
        #    誤關使用者自己的 Tk 工具會很難查。
        if self.restrict and not self._pids:
            if not getattr(self, "_warned_nopid", False):
                self._warned_nopid = True
                self.log("[winwatch] ACQUA process not found - doing nothing "
                         "(so no other program's window gets closed)", "warn")
            return
        self._warned_nopid = False

        alive = set()
        for win in list_windows(self._pids or None):
            alive.add(win["hwnd"])
            rule = match_rule(win, self.rules)
            if not rule:
                continue
            action = rule.get("action", "ask")
            if action == "ignore":
                continue
            if win["cls"] in NEVER_CLOSE:
                continue

            key = (win["hwnd"], win["cls"], win["title"])
            if action == "close":
                if key in self._handled:
                    continue
                self._handled.add(key)
                info = dict(win, rule=rule)
                self._close(info, why=rule.get("note", ""))

            elif action == "click":
                # 規則直接指定要按哪顆按鈕(給已知安全的對話框用)
                # 按不到時先重試:視窗剛出現時子控制項可能還沒建好。
                # 過了 CLICK_RETRY_SEC 還按不到,就改成問人 —— 不能讓它卡到逾時。
                if key in self._handled:
                    continue
                first = self._first_seen.setdefault(key, time.monotonic())
                if self._click(win, rule):
                    self._handled.add(key)
                elif time.monotonic() - first < self.CLICK_RETRY_SEC:
                    continue
                else:
                    action = "ask"

            if action == "ask":
                self._ask(win, rule, key)

        self._give_up_unanswered()

        # 視窗不見了(不管是誰關的)就從待決清單移除,而且**忘掉處理過它** ——
        # Delphi 的表單關掉只是隱藏,下一筆會用**同一個 hwnd** 再顯示一次。
        # 2026-12-19 實測:第 2 筆的 TfrmResultView 跟第 1 筆同一個 hwnd,
        # 還記著「處理過了」就永遠不會再關,那一筆卡到逾時。
        with self._lock:
            gone = [h for h in self.pending if h not in alive]
            for h in gone:
                self.pending.pop(h, None)
            self._handled = {k for k in self._handled if k[0] in alive}
            self._first_seen = {k: v for k, v in self._first_seen.items() if k[0] in alive}
        if gone:
            self._changed()

    def _ask(self, win, rule, key):
        """要人處理的視窗。只有一顆按鈕的標準對話框沒得選 → 直接按(_acknowledge);
        其他放進待決清單,等 ask_grace 秒沒人回答再收(_give_up_unanswered)。"""
        with self._lock:
            if win["hwnd"] in self.pending or key in self._handled:
                return
            self._handled.add(key)
        info = dict(win, rule=rule, since=time.time(),
                    buttons=dialog_buttons(win["hwnd"]),
                    message=dialog_message(win["hwnd"]))
        if win["cls"] == "#32770" and len(info["buttons"]) == 1 and self._acknowledge(info):
            return
        info["dismiss_with"] = _dismiss_pick(info["buttons"])
        info["grace"] = self.ask_grace
        with self._lock:
            self.pending[win["hwnd"]] = info
        self.asked.append(info)
        btn = ("  buttons: " + " / ".join(english(b) for b in info["buttons"])) \
            if info["buttons"] else ""
        wait = ("" if self.ask_grace is None else
                f" - closes itself in {self.ask_grace:.0f} s if nobody answers")
        self.log(f"[winwatch] ⏸ ACQUA is asking: [{win['cls']}] {english(win['title'])!r}"
                 f"{btn}{wait}", "warn")
        self._changed()

    def _acknowledge(self, info):
        """只有一顆按鈕 = 沒有要決定的事,等人沒有意義:記內容、馬上按掉、回報。

        2026-12-24 實機:沒接 DUT 時「Delay < 0, can't compensate delay.」一晚跳二十幾次,
        每次都等滿寬限才收,整批白等。問人只留給真的有選項的視窗。
        按不掉回 False —— 呼叫端改成一般的問人流程(有寬限、會再試)。
        """
        info["icon"] = dialog_icon(info["hwnd"])
        btn = info["buttons"][0]
        msg = _flat(info.get("message"))
        kind = {"info": "notice", "warning": "warning", "error": "error",
                "question": "question"}.get(info["icon"], "message")
        self.log(f"[winwatch] ACQUA {kind} [{info['cls']}] {english(info['title'])!r}"
                 f"{(': ' + msg[:200]) if msg else ''} - only one button, pressed "
                 f"{english(btn)!r}", "info" if info["icon"] == "info" else "warn")
        ok = True if self.dry_run else click_button(info["hwnd"], btn)
        if not ok:
            self.log(f"[winwatch] could not press {english(btn)!r} - asking instead", "warn")
            return False
        done = dict(info, pressed=btn)
        self.noticed.append(done)
        if self.on_notice:
            with best_effort("report a one-button window"):
                self.on_notice(done)
        return True

    def _give_up_unanswered(self):
        """問了 ask_grace 秒還沒人回答的視窗:記內容、收掉、回報(見模組說明)。"""
        if self.ask_grace is None:
            return
        now = time.time()
        with self._lock:
            stale = [i for i in self.pending.values()
                     if now - i.get("since", now) >= self.ask_grace]
            for info in stale:
                self.pending.pop(info["hwnd"], None)
        for info in stale:
            self._dismiss(info)
        with self._lock:
            # 忘掉「處理過」:要是還開著(收不掉),下一圈會重新問、再等一次寬限,
            # 而不是被當成已處理、安靜地擋到逾時
            gone = {i["hwnd"] for i in stale}
            self._handled = {k for k in self._handled if k[0] not in gone}
        if stale:
            self._changed()

    def _dismiss(self, info):
        msg = _flat(info.get("message"))
        self.log(f"[winwatch] ✗ nobody answered in {self.ask_grace:.0f} s [{info['cls']}] "
                 f"{english(info['title'])!r}{(': ' + msg[:200]) if msg else ''} - "
                 "flagging this item and closing the window", "warn")
        pick = _dismiss_pick(info.get("buttons"))
        if self.dry_run:
            self.log(f"[winwatch] (dry run) would press {english(pick) or 'WM_CLOSE'!r}")
            ok = True
        elif pick:
            ok = click_button(info["hwnd"], pick)
            self.log(f"[winwatch] {'pressed' if ok else 'could not press'} {english(pick)!r} "
                     f"on {english(info['title'])!r}", "info" if ok else "warn")
        else:
            ok = False
        if not ok and not self.dry_run:
            pick = ""
            self._close(info, why="nobody answered")
        done = dict(info, pressed=pick)
        self.gave_up.append(done)
        if self.on_give_up:
            with best_effort("report a window that nobody answered"):
                self.on_give_up(done)


def _flat(text):
    """多行訊息壓成一行(log 與摘要用)。"""
    return " | ".join(x.strip() for x in str(text or "").splitlines() if x.strip())


def _dismiss_pick(buttons):
    """沒人回答時要按哪顆:DISMISS_BUTTONS 裡第一顆存在的;都沒有回 ""(= WM_CLOSE)。"""
    have = [_label(b) for b in (buttons or [])]
    return next((b for b in DISMISS_BUTTONS if b in have), "")


# ── 自我測試:只看不關 ──────────────────────────────
if __name__ == "__main__":                              # pragma: no cover
    import sys
    # 主控台一定是 TextIOWrapper(有 reconfigure)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    print("=== ACQUA processes ===")
    pids = acqua_pids()
    print("   ", sorted(pids) or "(ACQUA not found)")

    print("\n=== Visible windows ===")
    for w in list_windows(pids or None):
        r = match_rule(w, DEFAULT_RULES)
        tag = ""
        if r:
            tag = f"  <- rule action={r['action']}"
            if w["cls"] in NEVER_CLOSE:
                tag += " (protected, never touched)"
        print("   [%-22s] %-46s%s" % (w["cls"], repr(w["title"])[:44], tag))

    print(f"\n=== dry-run watch for {secs} s (no window is touched) ===")
    w = WindowWatcher(log=lambda m, lv="info": print("   " + m), dry_run=True)
    with w:
        time.sleep(secs)
    print(f"\nwould close {len(w.closed)} · would ask {len(w.asked)} · one-button {len(w.noticed)}")
