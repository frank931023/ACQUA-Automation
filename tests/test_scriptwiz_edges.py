"""scriptwiz 的邊界:BinData 解包、附檔挑選、函式庫的擴散、語法錯的退路、外部程式。"""
import io
import zipfile

import pytest

from acqua import scriptwiz as sw


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


# ── 解包 ───────────────────────────────────────────

@pytest.mark.parametrize("blob,want", [
    (None, ""),
    (b"plain text", "plain text"),
    ("caf\u00e9".encode("cp1252"), "caf\u00e9"),            # 不是 UTF-8 → cp1252
    (b"\xef\xbb\xbfprint(1)", "print(1)"),                   # UTF-8 BOM
    (b"PK\x03\x04broken", "PK\x03\x04broken"),              # 看起來像 zip 但壞了 → 原樣
])
def test_unpack(blob, want):
    assert sw.unpack(blob) == want


def test_unpack_reads_the_single_file_inside_a_zip():
    assert sw.unpack(_zip({"x.py": "import os\n"})) == "import os\n"


def test_library_files_handles_nested_zip_and_junk():
    inner = _zip({"HSL/a.py": "def f(): pass\n", "HSL/readme.txt": "x"})
    assert sw.library_files(_zip({"HSL_4.2.1.zip": inner})) == {"HSL/a.py": "def f(): pass\n"}
    assert sw.library_files(None) == {} and sw.library_files(b"not a zip") == {}


def test_pick_sources_rules():
    rows = [
        # 指名的 .py 不在 → 只有一支 .py 時拿那支
        {"row_id": 1, "filename": "m.aqs",
         "blob": b"<ExternalScriptFilename>gone.py</ExternalScriptFilename>"},
        {"row_id": 1, "filename": "only.py", "blob": b"x = 1"},
        # 兩支 .py、沒指名 → 不猜
        {"row_id": 2, "filename": "a.py", "blob": b"a"},
        {"row_id": 2, "filename": "b.py", "blob": b"b"},
        # 沒有 .py,程式寫在 .aqs 裡(HTML 跳脫)
        {"row_id": 3, "filename": "s.aqs", "blob": b"<Script>if a &lt; b: pass</Script>"},
    ]
    got = sw.pick_sources(rows)
    assert got[1] == {"file": "only.py", "source": "x = 1"}
    assert 2 not in got
    assert got[3]["source"] == "if a < b: pass" and got[3]["file"].endswith("(inline)")


# ── 會不會開視窗 ──────────────────────────────────────

LIB = {
    "HSL/ui.py": (
        "import tkinter\n"
        "def ask_user():\n    tkinter.Tk()\n"
        "def maybe_ask(x):\n    if x:\n        ask_user()\n"
        "def chain():\n    ask_user()\n"                       # 擴散:chain → ask_user
        "class Wizard:\n    def __init__(self):\n        ask_user()\n"
        "class Tool:\n    def run(self):\n        ask_user()\n"
    ),
    "HSL/broken.py": "def (:\n",                                  # 語法錯的檔跳過
}


def test_library_propagation_and_class_grading():
    lib = sw.library_gui_names(LIB)
    assert lib["ask_user"][0] == sw.WAITS and lib["chain"][0] == sw.WAITS
    assert lib["maybe_ask"][0] == sw.MAY                         # 只在 if 裡
    assert lib["Wizard"][0] == sw.WAITS                          # __init__ 一定會開
    assert lib["Tool"][0] == sw.MAY and lib["Tool.run"][0] == sw.WAITS


@pytest.mark.parametrize("source,level", [
    ("from HSL.ui import chain\nchain()\n", sw.WAITS),
    ("from HSL.ui import chain as c\nc()\n", sw.WAITS),               # 別名
    ("from HSL.ui import maybe_ask\nmaybe_ask(1)\n", sw.MAY),
    ("from HSL.ui import Tool\nTool().run()\n", sw.WAITS),
    ("def helper():\n    from HSL.ui import ask_user\n    ask_user()\nhelper()\n", sw.WAITS),
    ("chain()\n", ""),                                                # 沒 import 的同名函式不算
    ("", ""),
])
def test_scripts_using_the_library(source, level):
    assert sw.gui_check(source, sw.library_gui_names(LIB))[0] == level


def test_syntax_error_falls_back_to_text_search_and_errs_on_the_safe_side():
    assert sw.gui_check("import tkinter\ndef (:\n")[0] == sw.WAITS
    assert sw.gui_check("x = = 1\n") == ("", "")
    assert sw.gui_reason("from tkinter import messagebox\n").startswith("imports tkinter")
    assert sw.gui_reason("print('hi')\n") == ""


def test_external_programs_are_flagged_as_unknown():
    level, why = sw.gui_check("import subprocess\nsubprocess.run(['tool.exe'])\n")
    assert level and "external program" in why


# ── 解包的剩下兩種 ─────────────────────────────────

def test_unpack_bytes_that_are_neither_utf8_nor_cp1252_are_not_lost():
    assert sw.unpack(b"ok\x81") == "ok\ufffd"                 # 0x81 在 cp1252 也沒定義


def test_unpack_an_empty_zip_keeps_the_raw_bytes():
    raw = _zip({})
    assert sw.unpack(raw) == raw.decode("cp1252")


def test_library_zip_with_several_entries_is_read_directly():
    files = sw.library_files(_zip({"a.py": "x = 1\n", "b.zip": b"junk"}))
    assert files == {"a.py": "x = 1\n"}


# ── 一定會問 vs. 可能會問:每一種敘述 ────────────────────
STMT_LIB = {"ask": (sw.WAITS, "asks"), "maybe": (sw.MAY, "maybe asks"),
            "Wiz.run": (sw.WAITS, "Wiz.run asks")}


@pytest.mark.parametrize("body, level", [
    ("if ask():\n    pass", sw.WAITS),                       # 條件本身就會問
    ("for x in ask():\n    pass", sw.WAITS),                 # for 的來源會問
    ("for x in range(3):\n    ask()", sw.WAITS),
    ("with open('f'):\n    ask()", sw.WAITS),
    ("try:\n    ask()\nexcept Exception:\n    pass", sw.WAITS),
    ("try:\n    pass\nfinally:\n    ask()", sw.WAITS),
    ("while ask():\n    pass", sw.WAITS),
    ("while True:\n    ask()", sw.MAY),                      # 迴圈本體不算一定
    ("for x in range(3):\n    raise ValueError()", ""),      # 一定 raise ≠ 一定問
    ("try:\n    raise ValueError()\nexcept Exception:\n    pass", ""),
    ("Wiz().run()", sw.WAITS),                               # Cls(...).method()
    ("Other().run()", ""),
    ("handlers[0]()", ""),                                   # 叫的不是名字也不是屬性
])
def test_every_statement_kind_is_graded(body, level):
    src = "from HSL import ask, maybe, Wiz\n" + body + "\n"
    assert sw.gui_check(src, STMT_LIB)[0] == level


def test_plain_import_of_a_window_toolkit_waits():
    assert sw.gui_check("import tkinter\n")[0] == sw.WAITS


def test_library_window_toolkit_names_and_own_methods_propagate():
    lib = sw.library_gui_names({
        "a.py": "from tkinter import Canvas\nimport tkinter.filedialog as fd\nimport os\n"
                "def make():\n    Canvas()\n"
                "def pick():\n    fd.askopenfilename()\n",
        "b.py": "class Panel:\n"
                "    def show(self):\n        self._draw()\n"
                "    def _draw(self):\n        run_panel_gui()\n",
    })
    assert lib["make"] == (sw.WAITS, "uses Canvas (opens a window)")
    assert lib["pick"][0] == sw.WAITS
    assert lib["Panel.show"] == (sw.WAITS, "calls self._draw → calls run_panel_gui() (opens a window)")


# ── questionnaire 讀不懂的題目:丟掉,不硬猜 ───────────────────

def _wizard(*frames, extra=""):
    args = ", ".join(frames)
    return "from HSL import run_universal_questionnaire_gui\n%srun_universal_questionnaire_gui(%s)\n" % (
        extra, args)


RADIO = "{'Frame Title': 'T', 'VarName': 'T', 'Options': ['A', 'B']}"


@pytest.mark.parametrize("frame", [
    "{'Frame Title': 'X'}",                                                     # 沒有選項
    "{'Frame Title': 'X', 'Options': ['a'], 'CheckBoxesFlag': True}",           # 勾選題沒有變數名
    "{'Frame Title': 'X', 'Options': ['a', 'b']}",                              # 單選題沒有變數名
    "{'Frame Title': 'X', 'VarName': 'X', 'Options': ['a', 'b'], 'Values': [1]}",  # 值數量不對
    "{'Frame Title': 'X', 'VarName': 'X', 'Options': [unknown_name]}",          # 不是字面值
])
def test_frames_that_cannot_be_read_are_dropped(frame):
    w = sw.parse_wizard(_wizard(RADIO, frame))
    assert [f["title"] for f in w["frames"]] == ["T"]


def test_no_readable_frame_or_broken_source_is_not_a_wizard():
    assert sw.parse_wizard(_wizard("{'Frame Title': 'X'}")) is None
    assert sw.parse_wizard("def broken(:\n") is None


def test_constants_fstrings_and_assignment_forms():
    src = ("from HSL import run_universal_questionnaire_gui, save_var\n"
           "conn = 'USB'\n"
           "a = b = 'twice'\n"
           "obj.attr = 1\n"
           "x, y = 1, 2\n"
           "q = {'Frame Title': f'Volume {conn}', 'VarName': 'V', 'Options': [conn, 'BT']}\n"
           "run_universal_questionnaire_gui(q)\n"
           "save_var('MODE', conn, 2)\n"
           "save_var(name_from_elsewhere, 1, 2)\n")
    w = sw.parse_wizard(src)
    f = w["frames"][0]
    assert f["title"] == "Volume {conn}" and [o["label"] for o in f["options"]] == ["USB", "BT"]
    assert w["constants"] == {"MODE": "USB"}


def test_grey_out_rules_for_radio_triggers_and_unknown_labels():
    src = _wizard(
        "{'Frame Title': 'Type', 'VarName': 'T', 'Options': ['Personal', 'Shared']}",
        "{'Frame Title': 'Range', 'VarNamePerCheckBox': ['R1', 'R2'], 'Options': ['1 m', '2 m'],"
        " 'CheckBoxesFlag': True, 'GrayOutWholeFrame': {'Type': 'Personal', 'Nope': 'x'},"
        " 'GrayOutSingleRadioButtonOrCheckBox': {'2 m': {'Range': ['1 m']}, 'ghost': {'Type': 'Shared'},"
        " '1 m': {'Type': 'Unknown label'}}}")
    w = sw.parse_wizard(src)
    rng = w["frames"][1]
    assert rng["gray"] == [{"var": "T", "in": ["Personal"]}]
    assert rng["gray_items"] == {"R2": [{"var": "R1", "in": [True]}]}
    r = sw.resolve(w["frames"], {"T": "Shared", "R1": True, "R2": True})
    assert r["values"]["R2"] is False and ("R2", True, False, "option greyed out") in r["changed"]


def test_statement_list_helper_for_a_node_without_a_parent():
    import ast
    stmt = ast.parse("x = 1").body[0]
    assert sw._stmt_list_of(stmt, {}) == []


@pytest.mark.parametrize("body", [
    "if maybe():\n    pass",
    "for x in maybe():\n    pass",
    "while maybe():\n    pass",
])
def test_a_maybe_in_a_condition_is_only_maybe(body):
    src = "from HSL import ask, maybe, Wiz\n" + body + "\n"
    assert sw.gui_check(src, STMT_LIB)[0] == sw.MAY


def test_class_attributes_and_quiet_local_helpers_are_not_windows():
    lib = sw.library_gui_names({"a.py": "class C:\n    size = 3\n"
                                        "    def ask(self):\n        run_c_gui()\n"})
    assert lib["C"][0] == sw.MAY and lib["C.ask"][0] == sw.WAITS
    assert sw.gui_check("def helper():\n    return 1\nhelper()\n") == ("", "")


def test_library_propagation_stops_after_twenty_levels():
    """擴散最多 20 輪(防止病態的函式庫跑不完)—— 每輪往上傳一層,所以從開視窗的
    f22 往上只傳到 f3(20 層);再上面的不標。真實的 HSL 呼叫鏈只有幾層。"""
    depth = 22
    src = "".join("def f%d():\n    f%d()\n" % (i, i + 1) for i in range(depth))
    src += "def f%d():\n    run_x_gui()\n" % depth
    lib = sw.library_gui_names({"chain.py": src})
    assert "f%d" % depth in lib and "f3" in lib and "f2" not in lib


def test_questionnaire_arguments_that_are_not_readable_dicts_are_skipped():
    src = ("from HSL import run_universal_questionnaire_gui\n"
           "obj.q = {'Frame Title': 'Z', 'VarName': 'Z', 'Options': ['a']}\n"
           "q = %s\n"
           "run_universal_questionnaire_gui(q, make_frame(), never_assigned)\n" % RADIO)
    assert [f["title"] for f in sw.parse_wizard(src)["frames"]] == ["T"]


def _two_radios(x_gray, y_gray):
    return sw.parse_wizard(_wizard(
        "{'Frame Title': 'X', 'VarName': 'X', 'Options': ['a', 'b'],"
        " 'GrayOutSingleRadioButtonOrCheckBox': %s}" % x_gray,
        "{'Frame Title': 'Y', 'VarName': 'Y', 'Options': ['c', 'd'],"
        " 'GrayOutSingleRadioButtonOrCheckBox': %s}" % y_gray))["frames"]


def test_forms_that_grey_each_other_forever_stop_after_eight_rounds():
    frames = _two_radios("{'a': {'Y': 'c'}, 'b': {'Y': 'd'}}",
                         "{'c': {'X': 'b'}, 'd': {'X': 'a'}}")
    r = sw.resolve(frames, {"X": "a", "Y": "c"})              # 不會卡住
    assert set(r["values"]) == {"X", "Y"}


def test_a_greyed_only_option_stays_selected():
    frames = sw.parse_wizard(_wizard(
        "{'Frame Title': 'X', 'VarName': 'X', 'Options': ['only'],"
        " 'GrayOutSingleRadioButtonOrCheckBox': {'only': {'Y': 'c'}}}",
        "{'Frame Title': 'Y', 'VarName': 'Y', 'Options': ['c', 'd']}"))["frames"]
    assert sw.resolve(frames, {"Y": "c"})["values"]["X"] == "only"
