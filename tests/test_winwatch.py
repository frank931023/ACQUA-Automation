"""視窗監看器:規則怎麼對、按鈕怎麼找、按不到時怎麼辦(不用 ACQUA)。

    python -m pytest tests -q

Win32 的部分(列視窗、列子控制項、送訊息)用 monkeypatch 換掉,
測的是 acqua/winwatch.py 本身的決策,不是另寫一份規則來比對。
"""
import io
import json
import os

import pytest

from acqua import winwatch as w

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _rules_from(name):
    with io.open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        return json.load(fh)["blocking_windows"]


@pytest.fixture(params=["DEFAULT_RULES", "config.example.json"])
def rules(request):
    """內建規則與範本設定要給出同樣的決策 —— 兩份走鐘就是在製造兩種行為。"""
    return w.DEFAULT_RULES if request.param == "DEFAULT_RULES" else _rules_from(request.param)


def _action(rules, cls, title="x"):
    r = w.match_rule({"cls": cls, "title": title}, rules)
    return r and r["action"]


def test_prompt_before_measuring_is_confirmed_not_closed(rules):
    # 關掉 TfrmDocViewer = ACQUA 取消這筆量測(2026-12-19 實測)
    r = w.match_rule({"cls": "TfrmDocViewer", "title": "7.1.1 Send path - delay"}, rules)
    assert r["action"] == "click"
    assert "OK" in r["button"]


def test_result_view_is_closed(rules):
    assert _action(rules, "TfrmResultView", "测试结果") == "close"


def test_dialogs_and_wizards_go_to_a_human(rules):
    assert _action(rules, "#32770", "错误") == "ask"
    assert _action(rules, "TkTopLevel", "DUT & Measurement Wizard") == "ask"


def test_condition_refusal_is_confirmed_other_dialogs_are_asked(rules):
    # 逐項送時 ACQUA 也評估條件;條件說不跑就開這個框(2026-12-20 實測)
    refused = {"cls": "#32770", "title": "错误", "hwnd": 0,
               "message": "No measurements started because no relevant condition "
                          "evaluated True."}
    r = w.match_rule(refused, rules)
    assert r["action"] == "click" and "确定" in r["button"]
    other = {"cls": "#32770", "title": "错误", "hwnd": 0, "message": "Access violation"}
    assert w.match_rule(other, rules)["action"] == "ask"
    # 變數不存在的那個框要人決定(開跑前的檢查本來就該擋掉它)
    missing = {"cls": "#32770", "title": "执行条件", "hwnd": 0,
               "message": 'Variable "HRT_available" does not exist.'}
    assert w.match_rule(missing, rules)["action"] == "ask"


def test_message_is_only_read_when_a_rule_needs_it(monkeypatch):
    reads = []
    monkeypatch.setattr(w, "dialog_message", lambda h: reads.append(h) or "")
    w.match_rule({"cls": "TfrmDocViewer", "title": "x", "hwnd": 5}, w.DEFAULT_RULES)
    assert reads == []
    w.match_rule({"cls": "#32770", "title": "x", "hwnd": 6}, w.DEFAULT_RULES)
    assert reads == [6]


def test_unknown_acqua_form_is_asked_not_ignored(rules):
    # 沒規則的視窗以前會讓那一筆安靜地卡到逾時
    assert _action(rules, "TfrmSomethingNew") == "ask"


def test_main_windows_are_never_touched():
    for cls in ("TFormApplicationMain", "TfrmMarkAnalyzer", "TfrmMeasState"):
        assert cls in w.NEVER_CLOSE


# ── 按鈕 ────────────────────────────────────────────
def _controls(monkeypatch, controls, clicked, closes_on=("BM_CLICK",)):
    """假 Win32。closes_on:哪一種按法會讓對話框消失(BM_CLICK / WM_COMMAND)。"""
    monkeypatch.setattr(w, "_WIN32", True)
    monkeypatch.setattr(w, "dialog_controls", lambda _h: controls)
    monkeypatch.setattr(w, "CLICK_SETTLE_SEC", 0)
    shown = {"v": True}

    class _G:
        @staticmethod
        def SendMessage(h, *_a):
            clicked.append(h)
            if "BM_CLICK" in closes_on:
                shown["v"] = False

        @staticmethod
        def PostMessage(dialog, msg, wparam, lparam):
            clicked.append(("WM_COMMAND", wparam & 0xFFFF, lparam))
            if "WM_COMMAND" in closes_on:
                shown["v"] = False

        @staticmethod
        def GetDlgCtrlID(h):
            return 100 + h

        @staticmethod
        def IsWindow(_h):
            return True

        @staticmethod
        def IsWindowVisible(_h):
            return shown["v"]

    class _C:
        BM_CLICK = 0xF5
        WM_COMMAND = 0x111
        BN_CLICKED = 0

    monkeypatch.setattr(w, "win32gui", _G, raising=False)
    monkeypatch.setattr(w, "win32con", _C, raising=False)


def test_delphi_buttons_are_found_and_clicked(monkeypatch):
    clicked = []
    _controls(monkeypatch, [
        {"hwnd": 1, "cls": "TButton", "text": "Cancel"},
        {"hwnd": 2, "cls": "TButton", "text": "OK"},
        {"hwnd": 3, "cls": "TRichEdit", "text": "Delay measurement."},
    ], clicked)
    assert w.dialog_buttons(0) == ["Cancel", "OK"]
    assert w.dialog_message(0) == "Delay measurement."
    assert w.click_button(0, ["OK", "确定"]) is True
    assert clicked == [2]


def test_candidates_are_tried_in_order_and_accelerators_ignored(monkeypatch):
    clicked = []
    _controls(monkeypatch, [{"hwnd": 7, "cls": "Button", "text": "&确定"}], clicked)
    assert w.click_button(0, ["OK", "确定"]) is True
    assert clicked == [7]


def test_click_that_does_nothing_falls_back_to_wm_command(monkeypatch):
    # 2026-12-23 實機:對話框不在前景,BM_CLICK 沒效果但照樣正常返回
    clicked = []
    _controls(monkeypatch, [{"hwnd": 5, "cls": "Button", "text": "确定"}], clicked,
              closes_on=("WM_COMMAND",))
    assert w.click_button(0, "确定") is True
    assert clicked == [5, ("WM_COMMAND", 105, 5)]


def test_click_is_only_reported_when_the_dialog_really_went_away(monkeypatch):
    clicked = []
    _controls(monkeypatch, [{"hwnd": 5, "cls": "Button", "text": "确定"}], clicked,
              closes_on=())
    assert w.click_button(0, "确定") is False         # 以前回 True,那一筆卡到逾時


def test_click_survives_win32_errors(monkeypatch):
    clicked = []
    _controls(monkeypatch, [{"hwnd": 5, "cls": "Button", "text": "OK"}], clicked)

    def boom(*_a):
        raise OSError("access denied")

    monkeypatch.setattr(w.win32gui, "SendMessage", boom)
    assert w.click_button(0, "OK") is False


def test_window_that_cannot_be_asked_about_counts_as_gone(monkeypatch):
    clicked = []
    _controls(monkeypatch, [], clicked)

    def boom(_h):
        raise OSError("invalid handle")

    monkeypatch.setattr(w.win32gui, "IsWindow", boom)
    assert w._gone(1, 0) is True


def test_no_matching_button_clicks_nothing(monkeypatch):
    clicked = []
    _controls(monkeypatch, [{"hwnd": 1, "cls": "TButton", "text": "Cancel"}], clicked)
    assert w.click_button(0, ["OK"]) is False
    assert clicked == []


# ── 掃描:按不到就改成問人,而且看得到所有在等的視窗 ─────────────
def _watcher(monkeypatch, windows, click_ok):
    monkeypatch.setattr(w, "list_windows", lambda _p=None: list(windows))
    monkeypatch.setattr(w, "dialog_buttons", lambda _h: [])
    monkeypatch.setattr(w, "dialog_message", lambda _h: "")
    monkeypatch.setattr(w, "click_button", lambda _h, _t: click_ok)
    changes = []
    ww = w.WindowWatcher(on_change=changes.append, restrict_to_acqua=False)
    return ww, changes


def test_click_that_cannot_find_its_button_escalates_to_ask(monkeypatch):
    win = {"hwnd": 10, "pid": 1, "cls": "TfrmDocViewer", "title": "note"}
    ww, changes = _watcher(monkeypatch, [win], click_ok=False)
    ww._scan()
    assert not ww.pending                       # 先重試:子控制項可能還沒建好
    ww.CLICK_RETRY_SEC = 0
    ww._scan()
    assert 10 in ww.pending                     # 過了重試時間 → 問人,不卡到逾時
    assert changes and changes[-1][0]["hwnd"] == 10


def test_click_that_works_is_not_asked(monkeypatch):
    win = {"hwnd": 11, "pid": 1, "cls": "TfrmDocViewer", "title": "note"}
    ww, changes = _watcher(monkeypatch, [win], click_ok=True)
    ww._scan()
    ww._scan()
    assert not ww.pending and not changes


def test_reused_window_is_handled_again_after_it_was_hidden(monkeypatch):
    # Delphi 的表單關掉只是隱藏,下一筆用同一個 hwnd 再顯示(2026-12-19 實測)
    win = {"hwnd": 30, "pid": 1, "cls": "TfrmResultView", "title": "测试结果"}
    wins = [win]
    ww, _ = _watcher(monkeypatch, wins, click_ok=True)
    ww.dry_run = True
    ww._scan()
    ww._scan()                                  # 還開著:不重複關
    assert len(ww.closed) == 1
    wins.clear()
    ww._scan()                                  # 被隱藏了
    wins.append(win)
    ww._scan()                                  # 同一個 hwnd 又出現 → 要再關一次
    assert len(ww.closed) == 2


def test_several_waiting_windows_are_all_reported_oldest_first(monkeypatch):
    wins = [{"hwnd": 20, "pid": 1, "cls": "#32770", "title": "错误"}]
    ww, changes = _watcher(monkeypatch, wins, click_ok=True)
    ww._scan()
    wins.append({"hwnd": 21, "pid": 1, "cls": "TkTopLevel", "title": "BGN Wizard"})
    ww._scan()
    assert [x["hwnd"] for x in changes[-1]] == [20, 21]
    wins.pop(0)                                 # 錯誤對話框被別人關掉
    ww._scan()
    assert [x["hwnd"] for x in changes[-1]] == [21]


# ── 問人沒人回答:收掉、回報、整批繼續(無人值守)───────────────
def _unanswered(monkeypatch, buttons, click_ok=True, grace=0.0):
    """一個 #32770(規則是 ask)的視窗。since 往前調,模擬已經等過寬限。"""
    win = {"hwnd": 40, "pid": 1, "cls": "#32770", "title": "警告"}
    monkeypatch.setattr(w, "list_windows", lambda _p=None: [dict(win)])
    monkeypatch.setattr(w, "dialog_buttons", lambda _h: list(buttons))
    monkeypatch.setattr(w, "dialog_message", lambda _h: "Delay < 0,\ncan't compensate delay.")
    pressed, closed, gave = [], [], []
    monkeypatch.setattr(w, "click_button",
                        lambda _h, t: pressed.append(t) or click_ok)
    ww = w.WindowWatcher(restrict_to_acqua=False, ask_grace=grace,
                         on_give_up=gave.append)
    monkeypatch.setattr(ww, "_close", lambda info, why="": closed.append(info) or True)
    return ww, pressed, closed, gave


@pytest.mark.parametrize("buttons, want", [
    (["&确定", "Help"], "确定"),                 # 沒有取消 / 關閉:「知道了」
    (["Ignore", "Cancel"], "Cancel"),           # 有取消就取消,不默許有問題的設定
    (["Range", "確定", "取消", "套用(A)"], "取消"),  # Diagram 這種設定框:不改任何東西
])
def test_unanswered_window_is_dismissed_with_the_least_committal_button(
        monkeypatch, buttons, want):
    ww, pressed, closed, gave = _unanswered(monkeypatch, buttons)
    ww._scan()                                  # 先問人(asked),寬限 0 秒 → 同一圈就收掉
    assert len(ww.asked) == 1
    assert pressed == [want] and not closed
    assert not ww.pending and len(ww.gave_up) == 1
    assert gave[0]["pressed"] == want and "Delay < 0" in gave[0]["message"]


def test_unanswered_window_without_a_usable_button_is_closed(monkeypatch):
    ww, pressed, closed, gave = _unanswered(monkeypatch, ["Range", "Flip"])
    ww._scan()
    assert pressed == [] and len(closed) == 1 and gave[0]["pressed"] == ""


def test_button_that_cannot_be_pressed_falls_back_to_close(monkeypatch):
    ww, pressed, closed, gave = _unanswered(monkeypatch, ["OK", "Help"], click_ok=False)
    ww._scan()
    assert pressed == ["OK"] and len(closed) == 1 and gave[0]["pressed"] == ""


def test_window_is_not_dismissed_inside_the_grace_period(monkeypatch):
    ww, pressed, closed, gave = _unanswered(monkeypatch, ["OK", "Help"], grace=3600)
    ww._scan()
    ww._scan()
    assert 40 in ww.pending and not pressed and not gave
    # 畫面倒數用:幾秒後自己收、會按哪顆
    assert ww.pending[40]["grace"] == 3600 and ww.pending[40]["dismiss_with"] == "OK"


def test_window_that_stays_open_after_being_dismissed_is_asked_again(monkeypatch):
    # 收不掉(按不到、WM_CLOSE 也沒用)的不能被當成「處理過了」安靜地擋到逾時
    ww, pressed, closed, gave = _unanswered(monkeypatch, ["OK"], click_ok=False)
    ww._scan()                                  # 問 → 寬限 0 → 收(收不掉)
    assert len(gave) == 1 and not ww.pending
    ww._scan()                                  # 還開著 → 重新問、再收一次
    assert len(ww.asked) == 2 and len(gave) == 2


def test_without_a_grace_period_it_waits_for_a_human_forever(monkeypatch):
    ww, pressed, closed, gave = _unanswered(monkeypatch, ["OK", "Help"], grace=None)
    ww.ask_grace = None
    ww._scan()
    ww.pending[40]["since"] -= 10 ** 6
    ww._scan()
    assert 40 in ww.pending and not pressed and not gave


def test_dry_run_dismisses_nothing_but_still_reports(monkeypatch):
    ww, pressed, closed, gave = _unanswered(monkeypatch, ["OK", "Help"])
    ww.dry_run = True
    ww._scan()
    assert not pressed and not closed and gave[0]["pressed"] == "OK"


def test_a_broken_give_up_callback_does_not_stop_the_watcher(monkeypatch):
    ww, pressed, _closed, _gave = _unanswered(monkeypatch, ["OK", "Help"])

    def boom(_info):
        raise RuntimeError("callback broke")

    ww.on_give_up = boom
    ww._scan()                                  # 不丟例外
    assert pressed == ["OK"] and not ww.pending


# ── 只有一顆按鈕:沒得選,馬上按(2026-12-24)──────────────────────
def _one_button(monkeypatch, icon="", click_ok=True, cls="#32770"):
    win = {"hwnd": 50, "pid": 1, "cls": cls, "title": "警告"}
    monkeypatch.setattr(w, "list_windows", lambda _p=None: [dict(win)])
    monkeypatch.setattr(w, "dialog_buttons", lambda _h: ["确定"])
    monkeypatch.setattr(w, "dialog_message", lambda _h: "Delay < 0, can't compensate delay.")
    monkeypatch.setattr(w, "dialog_icon", lambda _h: icon)
    pressed, notices, changes, logged = [], [], [], []
    monkeypatch.setattr(w, "click_button", lambda _h, t: pressed.append(t) or click_ok)
    ww = w.WindowWatcher(restrict_to_acqua=False, ask_grace=15, on_notice=notices.append,
                         on_change=changes.append, log=lambda m, lv="info": logged.append((lv, m)))
    return ww, pressed, notices, changes, logged


@pytest.mark.parametrize("icon, level", [("warning", "warn"), ("info", "info"), ("", "warn")])
def test_one_button_dialog_is_pressed_at_once_and_reported(monkeypatch, icon, level):
    # 一晚跳二十幾次「Delay < 0」,每次等滿寬限才收 —— 只有「确定」可按,沒有要等的
    ww, pressed, notices, changes, logged = _one_button(monkeypatch, icon)
    ww._scan()
    assert pressed == ["确定"] and not ww.pending and not ww.asked and not changes
    assert notices[0]["icon"] == icon and notices[0]["pressed"] == "确定"
    line = next(m for lv, m in logged if "only one button" in m)
    assert "'Warning'" in line and "'OK'" in line and "Delay < 0" in line   # 英文
    assert next(lv for lv, m in logged if "only one button" in m) == level
    ww._scan()                                  # 同一個還開著:不重複按
    assert pressed == ["确定"]


def test_one_button_dialog_that_cannot_be_pressed_is_asked_instead(monkeypatch):
    ww, pressed, notices, changes, _ = _one_button(monkeypatch, click_ok=False)
    ww._scan()
    assert pressed == ["确定"] and 50 in ww.pending and not notices
    assert changes and changes[-1][0]["dismiss_with"] == "确定"


def test_one_button_rule_is_only_for_standard_dialogs(monkeypatch):
    # Delphi 表單一顆按鈕可能還有輸入欄 —— 照一般的問人流程(有寬限)
    ww, pressed, notices, _changes, _ = _one_button(monkeypatch, cls="TfrmSomething")
    ww._scan()
    assert not pressed and 50 in ww.pending and not notices


def test_one_button_dry_run_and_a_broken_notice_callback(monkeypatch):
    ww, pressed, notices, _changes, _ = _one_button(monkeypatch)
    ww.dry_run = True

    def boom(_info):
        raise RuntimeError("callback broke")

    ww.on_notice = boom
    ww._scan()                                  # 不丟例外
    assert not pressed and len(ww.noticed) == 1


def test_standard_words_are_shown_in_english():
    assert w.english("确定") == "OK" and w.english("&取消") == "Cancel"
    assert w.english("错误") == "Error" and w.english("警告") == "Warning"
    assert w.english("Saved Delays") == "Saved Delays" and w.english(None) == ""


# ── 圖示:ⓘ 是通知,⚠ / ✖ 是出事了 ──────────────────────────────
needs_win32 = pytest.mark.skipif(not w._WIN32, reason="needs pywin32")


def _icon_dialog(monkeypatch, hicon, style=0x3):
    monkeypatch.setattr(w, "dialog_controls", lambda _h: [
        {"hwnd": 1, "cls": "Button", "text": "OK"}, {"hwnd": 2, "cls": "Static", "text": ""}])
    monkeypatch.setattr(w.win32gui, "GetWindowLong", lambda _h, _i: style)
    monkeypatch.setattr(w.win32gui, "SendMessageTimeout", lambda *_a: (1, hicon))


@needs_win32
@pytest.mark.parametrize("kind", ["info", "warning", "error", "question"])
def test_message_box_icons_are_told_apart(monkeypatch, kind):
    # 參考圖示從 imageres.dll 讀(2026-12-24 本機對真的 MessageBoxW 逐一比對過)
    import win32api
    import win32con
    import win32gui
    lib = win32api.LoadLibraryEx("imageres.dll", 0, 0x2)
    hicon = win32gui.LoadImage(lib, w._ICON_RES[kind], win32con.IMAGE_ICON, 32, 32, 0)
    _icon_dialog(monkeypatch, hicon)
    assert w.dialog_icon(0) == kind


@needs_win32
def test_unknown_or_missing_icons_count_as_not_a_notice(monkeypatch):
    import win32gui
    _icon_dialog(monkeypatch, win32gui.LoadIcon(0, 32512))      # IDI_APPLICATION:不是訊息框圖示
    assert w.dialog_icon(0) == ""
    _icon_dialog(monkeypatch, 0)                                # 沒有圖示
    assert w.dialog_icon(0) == ""
    _icon_dialog(monkeypatch, 123, style=0x0)                   # 不是 SS_ICON 的 Static
    assert w.dialog_icon(0) == ""
    _icon_dialog(monkeypatch, 987654)                           # 無效的 handle
    assert w.dialog_icon(0) == ""
