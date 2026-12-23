"""自己畫視窗的腳本存了哪些變數(scriptwiz.stored_variables)與它們怎麼進 DUT 屬性表單。

假的函式庫照 HSL 4.2 的實際寫法(2026-12-23 從資料庫讀出來的):
    BGN Wizard   腳本呼叫 run_bgn_wizard_gui → BGNSettings(UserDict,類別常數 = 變數名,
                 存讀都用迴圈變數)+ 直接寫 Variables.GetItemOrAdd(BGNSettings.Software)
    wav 匯出     腳本自己的 tkinter 類別,變數名放在 self.xxx_var_name,
                 save_var 存、get_var_value(var_type=bool) 讀
"""
from acqua import scriptwiz
from acqua.scriptwiz import stored_variables
from acqua.wizard import build_wizard, dut_writes

HSL = {
    "MeasurementHandlings/BGN/BGNSettings.py": '''
from collections import UserDict
from ACQUAlyzer import Variables

class BGNSettings(UserDict):
    Control = 'BGNControl'
    Connection = 'BGNConnection'
    Software = 'BGNSoftware'
    Title = 'BGN connection settings'          # 不是識別字:不是變數名

    @classmethod
    def valid_keys(cls):
        return [cls.Control, cls.Connection, cls.Software]

    def save_bgn_settings(self):
        for key, value in self.items():
            var = Variables.GetItemOrAdd(key)
            var.Value = value

    def read_bgn_settings(self):
        for var_name in self.valid_keys():
            if Variables.Exists(var_name):
                self[var_name] = Variables.GetItem(var_name).Value
''',
    "MeasurementHandlings/BGN/BGNConnectionWizard.py": '''
import tkinter as tk
from ACQUAlyzer import Variables
from HSL.MeasurementHandlings.BGN import BGNSettings

class BGNConnectionWizard:
    def __init__(self, **kw):
        self.root = tk.Tk()

    def run(self):
        self.root.mainloop()
        return 'OK', {}

def _read_bgn_settings():
    settings = BGNSettings()
    settings.read_bgn_settings()
    return settings

def _save_bgn_settings(settings):
    for key, value in settings.items():
        Variables.GetItemOrAdd(key).Value = value

def run_bgn_wizard_gui(omit_3pass=False):
    if omit_3pass:
        Variables.GetItemOrAdd(BGNSettings.Software).Value = 'HAE'
    settings = _read_bgn_settings()
    state, results = BGNConnectionWizard(**settings).run()
    if state == 'OK':
        _save_bgn_settings(results)
''',
    "HelperTools/AcquaVariables.py": '''
def get_var_value(var_name, var_type=None):
    return None

def save_var(var_name, var_value, var_state):
    pass
''',
}

BGN_SCRIPT = '''
from HSL import run_bgn_wizard_gui

def main():
    run_bgn_wizard_gui()

main()
'''

WAV_SCRIPT = '''
from tkinter import *
from HSL import save_var, get_var_value

class WavExportGUI:
    def __init__(self):
        self.root = Tk()
        self.export_enable = BooleanVar()
        self.level = IntVar()
        self.wav_export_var_name = 'WAV_export'
        self.folder_var_name = 'WAV_export_folder_path'
        self.overwrite_var_name = 'WAV_export_file_overwrite'
        self.level_var_name = 'WAV_level'

    def save(self, folder, overwrite):
        save_var(self.wav_export_var_name, self.export_enable.get(), 2)
        save_var(self.folder_var_name, str(folder), 2)
        save_var(self.overwrite_var_name, overwrite, 2)
        save_var(self.level_var_name, self.level.get(), 2)
        save_var('Fixed_flag', True, 2)

    def load(self):
        get_var_value(self.overwrite_var_name, var_type=bool)
        get_var_value('DUT_connection_type', var_type=str)     # 只讀:別支腳本的

WavExportGUI().save('C:/x', False)
'''


def names(found):
    return [x["name"] for x in found]


def test_bgn_wizard_variables_are_found_through_the_library():
    got = stored_variables(BGN_SCRIPT, HSL)
    assert names(got) == ["BGNSoftware", "BGNControl", "BGNConnection"]
    assert all(x["kind"] == "text" for x in got)
    assert "BGN connection settings" not in names(got)


def test_without_the_library_nothing_is_found():
    assert stored_variables(BGN_SCRIPT) == []


def test_wav_export_variables_and_their_kinds():
    got = {x["name"]: x["kind"] for x in stored_variables(WAV_SCRIPT, HSL)}
    assert got == {"WAV_export": "bool",                    # BooleanVar().get()
                   "WAV_export_folder_path": "text",
                   "WAV_export_file_overwrite": "bool",     # 讀的時候 var_type=bool
                   "WAV_level": "number",                   # IntVar().get()
                   "Fixed_flag": "bool"}                    # 字面 True
    assert "DUT_connection_type" not in got                 # 只讀的不算


def test_unparseable_sources_are_skipped():
    assert stored_variables("def (:", HSL) == []
    assert names(stored_variables(BGN_SCRIPT, dict(HSL, broken="def (:"))) == [
        "BGNSoftware", "BGNControl", "BGNConnection"]


def test_module_constants_and_unresolvable_names():
    src = '''
from HSL import save_var
NAME = 'Module_var'
def f(x):
    save_var(NAME, 1, 2)
    save_var(x, 1, 2)                      # 函式參數、不在類別裡:解不出來就不算
    save_var(get_name(), 1, 2)
    save_var('not a name', 1, 2)
f('y')
'''
    assert names(stored_variables(src)) == ["Module_var"]


def test_self_attribute_without_a_literal_and_a_class_constant_via_self():
    src = '''
from HSL import save_var
class A:
    KEY = 'Class_var'
    def __init__(self, n):
        self.n = n
    def go(self):
        save_var(self.KEY, 1, 2)
        save_var(self.n, 1, 2)             # self.n 不是字面:拿類別常數(KEY)
A(1).go()
'''
    assert names(stored_variables(src)) == ["Class_var"]


def test_other_objects_variables_calls_are_not_acqua_variables():
    src = '''
class A:
    def go(self, store):
        store.GetItemOrAdd('Not_acqua')
        Variables.GetItemOrAdd('Acqua_var')
A().go(None)
'''
    assert names(stored_variables(src)) == ["Acqua_var"]


def test_reaching_a_huge_call_graph_stops(monkeypatch):
    monkeypatch.setattr(scriptwiz, "_MAX_UNITS", 1)
    assert stored_variables(BGN_SCRIPT, HSL) == []


# ── 進表單 ────────────────────────────────────────────

def _rows():
    cond = ('<ConditionalExecution><Conditions><Condition><Variable>BGNSoftware</Variable>'
            '<Relation>0</Relation><Value>HAE</Value></Condition><Condition>'
            '<Variable>BGNSoftware</Variable><Relation>0</Relation><Value>3PASS</Value>'
            '</Condition></Conditions></ConditionalExecution>')
    return [
        {"idTreeItem": 1, "Title": "BGN Wizard", "LeftNode": 1, "ConditionalExecution": ""},
        {"idTreeItem": 2, "Title": "Automatic export of recordings in .wav format",
         "LeftNode": 2, "ConditionalExecution": ""},
        {"idTreeItem": 3, "Title": "Load equipment delay values", "LeftNode": 3,
         "ConditionalExecution": ""},
        {"idTreeItem": 4, "Title": "BGN test", "LeftNode": 4, "ConditionalExecution": cond},
        {"idTreeItem": 5, "Title": "Plain calc", "LeftNode": 5, "ConditionalExecution": ""},
    ]


MAYBE_WINDOW = '''
from HSL import save_var
def main(show):
    save_var('D_SND_ADD_EQ', 0, 2)
    if show:
        MessageBox('done')
main(False)
'''


def _scripts():
    return {1: {"file": "bgn.py", "source": BGN_SCRIPT},
            2: {"file": "wav.py", "source": WAV_SCRIPT},
            3: {"file": "delay.py", "source": MAYBE_WINDOW},
            5: {"file": "calc.py", "source": "from HSL import save_var\nsave_var('Calc', 1, 2)\n"}}


def _lib():
    return {"files": HSL, "gui": scriptwiz.library_gui_names(HSL)}


def test_self_drawn_wizards_become_form_groups():
    groups, scopes = build_wizard(_rows(), _scripts(), {"BGN Wizard": ["BGN"]}, _lib())
    by = {g["title"]: g for g in groups}
    bgn = by["BGN Wizard"]
    assert bgn["from_script"] and not bgn["exact"] and bgn["wizard"] == "BGN Wizard"
    items = {it["name"]: it for it in bgn["items"]}
    # 條件式有提到的用條件式的選項;其餘是文字欄
    assert items["BGNSoftware"]["kind"] == "choice"
    assert set(items["BGNSoftware"]["values"]) == {"HAE", "3PASS"}
    assert items["BGNControl"] == {"name": "BGNControl", "kind": "text"}
    assert scopes["BGN Wizard"] == ["BGNSoftware", "BGNControl", "BGNConnection"]
    wav = by["Automatic export of recordings in .wav format"]
    assert [it["kind"] for it in wav["items"]][:3] == ["bool", "text", "bool"]
    # 不一定開窗的(延遲)、不開窗的(計算)不是表單
    assert "Load equipment delay values" not in by and "Plain calc" not in by
    # BGNSoftware 已經在 BGN Wizard 那組:不會再出現在「其他」
    assert not any(it["name"] == "BGNSoftware" for g in groups
                   if not g.get("from_script") for it in g["items"])


def test_without_the_library_the_config_fallback_still_works():
    groups, scopes = build_wizard(_rows(), _scripts(), {"BGN Wizard": ["BGN"]})
    by = {g["title"]: g for g in groups}
    assert not by["BGN Wizard"].get("from_script")          # 條件式反推那一條
    assert scopes["BGN Wizard"] == ["BGNSoftware"]


def test_text_fields_left_blank_keep_acquas_value():
    groups, _ = build_wizard(_rows(), _scripts(), {}, _lib())
    current = [{"name": "BGNControl", "value": "Automatic", "state": 2}]
    writes, _deletes, notes = dut_writes({"BGNConnection": "USB"}, groups, current)
    assert writes["BGNConnection"] == "USB"
    assert "BGNControl" not in writes
    assert any("BGNControl" in n and "Automatic" in n for n in notes)


def test_class_lookups_that_find_nothing():
    src = '''
from HSL import save_var
class K:
    A = 'K_var'
    K.extra = 'x'                          # 類別層級但不是單純名字的賦值
class Other:
    pass
def f():
    save_var(K.MISSING, 1, 2)              # 類別有、屬性沒有
    save_var(Other.A, 1, 2)                # 類別沒有這個常數
    save_var(K.A, 1, 2)
f()
'''
    assert names(stored_variables(src)) == ["K_var"]


def test_a_variable_read_before_it_is_written_is_still_listed_once():
    src = '''
from HSL import save_var, get_var_value
get_var_value('Flag', var_type=bool)
save_var('Flag', 1, 2)
save_var('Flag', 2, 2)
get_var_value('Only_read')
get_var_value('Flag', add_error_sentence='run the wizard')
get_var_value('Flag', var_type=some.module_type)
'''
    assert stored_variables(src) == [{"name": "Flag", "kind": "bool"}]
