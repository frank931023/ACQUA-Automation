"""腳本測項的原始碼 → 會不會開視窗、精靈問什麼、按 OK 會寫什麼(不用 ACQUA)。

    python -m pytest tests -q

官方 DUT 精靈用 repo 裡那份從資料庫解出來的副本(acqua_scripts/),
規則對照 HSL 4.2.1 HelperTools/UniversalQuestionnaire.py。
"""
import io
import os
import zipfile

from acqua import scriptwiz as sw

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OFFICIAL = open(os.path.join(HERE, "acqua_scripts", "gui_1_dut_meas_wizard.py"),
                encoding="utf-8").read()
W = sw.parse_wizard(OFFICIAL)
F = W["frames"]


def _zip(name, text):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, text)
    return b.getvalue()


# ── 會不會開視窗 ─────────────────────────────────────────
def test_questionnaire_is_a_window():
    assert "questions" in sw.gui_reason(OFFICIAL)


def test_tkinter_import_is_a_window():
    # 「Automatic export of recordings in .wav format」就是這樣(以前被標成會自己跑完)
    assert "tkinter" in sw.gui_reason("from tkinter import filedialog\nx = 1\n")


def test_win32_message_box_through_a_variable_is_a_window():
    # max_vol_msg.py:msg = ctypes.windll.user32.MessageBoxW; msg(...)
    src = "import ctypes\nmsg = ctypes.windll.user32.MessageBoxW\nmsg(0, 'a', 'b', 0)\n"
    assert "MessageBoxW" in sw.gui_reason(src)


def test_custom_gui_helper_is_a_window():
    assert "run_bgn_wizard_gui" in sw.gui_reason(
        "from HSL import run_bgn_wizard_gui\nrun_bgn_wizard_gui()\n")


def test_plain_script_is_not_a_window():
    src = "from HSL import save_var, get_var_value\nsave_var('D', get_var_value('X'), 2)\n"
    assert sw.gui_reason(src) == ""


# ── 從 BinData 取出來 ───────────────────────────────────
def test_pick_sources_follows_the_aqs_and_unzips():
    aqs = ("<?xml version=\"1.0\"?><AcquaScript><Language>Python</Language>"
           "<ExternalScriptFilename>b.py</ExternalScriptFilename></AcquaScript>")
    rows = [{"row_id": 7, "filename": "X.aqs", "blob": _zip("X.aqs", aqs)},
            {"row_id": 7, "filename": "a.py", "blob": _zip("a.py", "A = 1")},
            {"row_id": 7, "filename": "b.py", "blob": _zip("b.py", "B = 2")}]
    assert sw.pick_sources(rows) == {7: {"file": "b.py", "source": "B = 2"}}


# ── 精靈的題目 ──────────────────────────────────────────
def test_official_wizard_is_read_completely():
    assert [f["title"] for f in F][:2] == ["Measurements to be performed",
                                           "Miscellaneous DUT properties"]
    types = next(f for f in F if f["var"] == "DUT_speakerphone_type"
                 if f["type"] == "radio")
    # 條件式裡只看得到 Personal / Shared —— Both 只有原始碼裡有
    assert [o["value"] for o in types["options"]] == ["Personal", "Shared", "Both"]
    assert types["default"] == "Personal"
    assert W["constants"]["DUT_disable_warning_no_active_bt_connections"] is False


def test_grey_out_rules_are_turned_into_variable_conditions():
    pickup = next(f for f in F if f["title"].endswith("Pickup range"))
    assert pickup["gray"] == [{"var": "DUT_speakerphone_type", "in": ["Personal"]}]


# ── 按下 OK 會寫什麼 ────────────────────────────────────
def test_personal_deletes_the_ranges_even_if_ticked():
    r = sw.resolve(F, {"DUT_speakerphone_type": "Personal", "DUT_pickup_range_3.5m": True,
                       "DUT_connection_type": "USB"})
    assert "DUT_pickup_range_3.5m" in r["deleted"]
    assert "DUT_pickup_range_3.5m" not in r["values"]
    assert ("DUT_pickup_range_3.5m", True, None, "question greyed out") in r["changed"]


def test_shared_keeps_the_ranges_and_greys_out_desk_phone():
    r = sw.resolve(F, {"DUT_speakerphone_type": "Shared", "DUT_pickup_range_3.5m": True,
                       "DUT_is_deskphone": True, "DUT_connection_type": "USB"})
    assert r["values"]["DUT_pickup_range_3.5m"] is True
    assert r["values"]["DUT_pickup_range_1.5m"] is False      # 每一格都寫
    assert r["values"]["DUT_is_deskphone"] is False           # 單一選項灰掉 → 預設
    assert "DUT_labcore_bt_type" in r["deleted"]              # 不是藍牙 → 那題灰掉


def test_unanswered_radio_takes_the_default_position():
    r = sw.resolve(F, {})
    assert r["values"]["DUT_speakerphone_type"] == "Personal"
    assert r["values"]["DUT_connection_type"] == "USB"


def test_greyed_out_radio_option_moves_to_the_first_other_one():
    frames = [
        {"title": "A", "type": "radio", "var": "A", "default": "x",
         "options": [{"label": "x", "value": "x", "tip": ""},
                     {"label": "y", "value": "y", "tip": ""}], "gray": [], "gray_items": {}},
        {"title": "B", "type": "radio", "var": "B", "default": "p",
         "options": [{"label": "p", "value": "p", "tip": ""},
                     {"label": "q", "value": "q", "tip": ""}], "gray": [],
         "gray_items": {"q": [{"var": "A", "in": ["y"]}]}},
    ]
    r = sw.resolve(frames, {"A": "y", "B": "q"})
    assert r["values"]["B"] == "p"


# ── 跨資料庫才遇到的寫法(2026-12-21 全伺服器稽核 tools/audit_scripts.py)──────
def test_inline_script_inside_the_aqs_is_read():
    # ZoomRooms 的「switch devices」:程式碼直接寫在 .aqs 裡,沒有 .py 附檔
    aqs = ("<?xml version=\"1.0\"?><AcquaScript><Language>Python</Language>"
           "<Script>import os\nos.system('x &amp; y')\n</Script></AcquaScript>")
    got = sw.pick_sources([{"row_id": 1, "filename": "A.aqs", "blob": _zip("A.aqs", aqs)}])
    assert got[1]["source"] == "import os\nos.system('x & y')\n"
    assert sw.gui_check(got[1]["source"])[0] == sw.MAY        # 外部程式:看不到它做什麼


def test_question_dict_with_fstring_labels_and_a_named_variable_is_read():
    src = '''
from HSL import run_universal_questionnaire_gui
def main():
    name = 'VOL_control'
    conn = get()
    q = {'Frame Title': 'DUT volume control', 'VarName': name,
         'Options': [f'Automatic ({conn})', 'Manual'], 'Values': ['Automatic', 'Manual']}
    run_universal_questionnaire_gui(q)
'''
    f = sw.parse_wizard(src)["frames"][0]
    assert f["var"] == "VOL_control"
    assert [o["label"] for o in f["options"]] == ["Automatic ({conn})", "Manual"]


def test_question_on_every_branch_except_an_error_is_certain():
    # Set nominal DUT playback volume:USB / Bluetooth 都問,else 是 raise
    src = '''
from ACQUAlyzer import HelperFunctions
def main():
    if c == 'USB':
        v = HelperFunctions.NumberQueryEx('a', '', '', '', '%', 50, 0)
    elif c == 'Bluetooth':
        v = HelperFunctions.NumberQueryEx('a', '', '', '', '%', 50, 0)
    else:
        raise Exception('bad')
if __name__ == "__main__":
    main()
'''
    assert sw.gui_check(src)[0] == sw.WAITS


def test_question_on_only_one_branch_is_only_possible():
    src = "def main():\n    if many:\n        MessageBox('x')\nmain()\n"
    assert sw.gui_check(src)[0] == sw.MAY


def test_library_functions_are_graded_by_whether_they_always_ask():
    lib = sw.library_gui_names({"hsl.py": '''
def ask():
    return ChoiceQuery('pick', 'a|b')
def pick_device(devs):
    if len(devs) > 1:
        return ask()
    return devs[0]
def save_delays(create_report=False):
    pick_device([1])
'''})
    assert lib["ask"][0] == sw.WAITS
    assert lib["pick_device"][0] == sw.MAY and lib["save_delays"][0] == sw.MAY
    assert sw.gui_check("from HSL import save_delays\nsave_delays()\n", lib)[0] == sw.MAY
    assert sw.gui_check("from HSL import ask\nask()\n", lib)[0] == sw.WAITS
