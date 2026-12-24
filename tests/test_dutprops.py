"""計畫的 DUT 屬性 → ACQUA 變數:寫什麼、刪什麼、不碰什麼、讀回來怎麼比(不用 ACQUA)。

    python -m pytest tests -q

測的是 acqua/wizard.py 本身,也用 mock 後端走一次 apply_dut_props 的完整路徑。
讀得到表單的精靈(照 HSL 規則)另見 tests/test_scriptwiz.py。
"""
from acqua import wizard as wz
from acqua.wizard import KEEPS_ACQUA
from acqua.backend_mock import MockBackend
from acqua.condeval import run_check
from acqua.state import SharedState

# 讀不到表單、從條件式反推的那一類(例如 BGN Wizard)
INFERRED = [{"title": "BGN Wizard", "wizard": "BGN Wizard", "exact": False, "items": [
    {"name": "BGNSoftware", "kind": "choice", "values": ["3PASS", "HAE"]},
    {"name": "BGN_premium", "kind": "bool", "values": []},
    {"name": "BGN_desk", "kind": "bool", "values": []},
]}]

# 讀得到表單的(一題單選 + 一題勾選;選 Personal 時整題勾選灰掉)
SRC = '''
from HSL import run_universal_questionnaire_gui, save_var
def main():
    q1 = {'Frame Title': 'Type', 'VarName': 'T', 'Options': ['Personal', 'Shared'],
          'Values': ['Personal', 'Shared']}
    q2 = {'Frame Title': 'Range', 'VarNamePerCheckBox': ['R1', 'R2'],
          'Options': ['1 m', '2 m'], 'CheckBoxesFlag': True,
          'GrayOutWholeFrame': {'Type': ['Personal']}}
    run_universal_questionnaire_gui(q1, q2)
    save_var('FIXED', False, 2)
'''
TREE_W = [{"idTreeItem": 9, "Title": "Wiz", "LeftNode": 1, "RightNode": 2,
           "ItemType": "IType_SMD", "ConditionalExecution": ""}]
EXACT, _ = wz.build_wizard(TREE_W, {9: {"file": "w.py", "source": SRC}})


def _cur(name, value, state=wz.USER_DEFINED):
    return {"name": name, "value": value, "state": state}


# ── 讀得到表單的精靈:跟按下官方精靈的 OK 一樣 ─────────────────
def test_exact_wizard_writes_every_answer_and_its_constants():
    w, d, _ = wz.dut_writes({"T": "Shared", "R2": True}, EXACT, [])
    assert w == {"T": "Shared", "R1": False, "R2": True, "FIXED": False}
    assert d == []


def test_exact_radio_left_unanswered_uses_the_wizard_default_and_says_so():
    w, _, notes = wz.dut_writes({"R1": True}, EXACT, [])
    assert w["T"] == "Personal"
    assert any("T" in n and "default" in n for n in notes)


def test_greyed_out_question_is_deleted_not_written():
    # Personal → Range 整題灰掉:官方精靈刪掉 R1/R2(就算計畫勾了 R2)
    w, d, notes = wz.dut_writes({"T": "Personal", "R2": True}, EXACT,
                                [_cur("R1", True), _cur("R2", True)])
    assert "R1" not in w and "R2" not in w
    assert sorted(d) == ["R1", "R2"]
    assert any("R2" in n for n in notes)


def test_delete_lists_only_what_acqua_actually_has():
    _, d, _ = wz.dut_writes({"T": "Personal"}, EXACT, [_cur("R1", False)])
    assert d == ["R1"]


def test_effective_vars_reflect_the_deletion():
    eff = wz.effective_vars({"T": "Personal", "R1": True}, EXACT, [_cur("R1", True)])
    assert "R1" not in eff and eff["T"] == "Personal"


# ── 反推的那一類 ─────────────────────────────────────────
def test_given_values_are_written_as_is():
    w, d, notes = wz.dut_writes({"BGNSoftware": "HAE", "BGN_premium": True}, INFERRED,
                                [_cur("BGN_desk", False)])
    assert w == {"BGNSoftware": "HAE", "BGN_premium": True}
    assert d == [] and notes == []


def test_unticked_box_that_does_not_exist_is_created_as_false():
    # 不存在的變數 → ACQUA 開「Variable ... does not exist」對話框停下來(實測)
    w, _, _ = wz.dut_writes({"BGNSoftware": "HAE"}, INFERRED, [])
    assert w["BGN_premium"] is False and w["BGN_desk"] is False


def test_unticked_box_that_acqua_still_has_true_is_turned_off():
    w, _, notes = wz.dut_writes({"BGNSoftware": "HAE"}, INFERRED, [_cur("BGN_premium", True)])
    assert w["BGN_premium"] is False
    assert any("BGN_premium" in n for n in notes)


def test_unset_choice_is_kept_but_reported():
    w, _, notes = wz.dut_writes({"BGN_premium": True}, INFERRED, [_cur("BGNSoftware", "HAE")])
    assert "BGNSoftware" not in w
    assert any(KEEPS_ACQUA in n and "HAE" in n for n in notes)


def test_measured_variables_are_never_touched():
    w, _, notes = wz.dut_writes({"BGNSoftware": "HAE"}, INFERRED,
                                [_cur("BGN_premium", True, wz.MEASURED)])
    assert "BGN_premium" not in w and not notes


def test_internal_keys_are_not_written():
    w, _, _ = wz.dut_writes({"_note": "x", "": 1, "A": "1"}, [], [])
    assert w == {"A": "1"}


def test_readback_comparison_tolerates_com_type_changes():
    writes = {"A": True, "B": "Personal", "C": "2.0", "D": False}
    back = [{"name": "A", "value": "True"}, {"name": "B", "value": "Personal"},
            {"name": "C", "value": 2}, {"name": "D", "value": 0.0 == 1}]
    assert wz.dut_mismatches(writes, back) == []


def test_readback_reports_missing_wrong_and_undeleted():
    bad = wz.dut_mismatches({"A": "Shared", "B": True},
                            [{"name": "A", "value": "Personal"}, {"name": "X", "value": 1}],
                            deletes=["X"])
    assert ("A", "Shared", "Personal") in bad
    assert ("B", True, None) in bad
    assert ("X", "(deleted)", 1) in bad


# ── 計畫編輯器:哪幾筆不會跑、為什麼 ────────────────────────
def _row(i, left, right, typ, title, cond="", number=None):
    return {"idTreeItem": i, "LeftNode": left, "RightNode": right, "ItemType": typ,
            "Title": title, "ConditionalExecution": cond, "Number": number}


def _cond(var, rel, val=""):
    return ("<ConditionalExecution><Conditions><Condition>"
            "<Variable>%s</Variable><Relation>%s</Relation><Value>%s</Value></Condition>"
            "</Conditions><MatchConditions>0</MatchConditions><Action>1</Action>"
            "<Disabled>false</Disabled></ConditionalExecution>" % (var, rel, val))


SKIP_IF_SHARED = _cond("T", 0, "Shared")
SKIP_IF_PERSONAL = _cond("T", 0, "Personal")
SKIP_IF_NO_R1 = _cond("R1", 7)          # 7 = 為假 / 沒設 → 跳過(見 tests/test_condeval.py)
TREE = [
    _row(1, 1, 30, "IType_MMD", "root"),
    _row(2, 2, 3, "IType_SMD", "Personal only", SKIP_IF_SHARED, 1),
    _row(3, 4, 5, "IType_SMD", "Always", "", 2),
    _row(4, 6, 11, "IType_MMD", "Shared folder", SKIP_IF_PERSONAL),
    _row(5, 7, 8, "IType_SMD", "1 m only", SKIP_IF_NO_R1, 3),
    _row(9, 20, 21, "IType_SMD", "Wiz", "", 4),
]
ITEMS = [{"row_id": 2, "title": "Personal only"}, {"row_id": 3, "title": "Always"},
         {"row_id": 5, "title": "1 m only"}]
SCRIPTS = {9: {"file": "w.py", "source": SRC}}


def test_plan_report_flags_items_that_are_not_for_this_dut():
    rep = wz.plan_dut_report(TREE, ITEMS, {"T": "Shared", "R1": True}, SCRIPTS)
    assert [x["row_id"] for x in rep["not_for_dut"]] == [2]
    assert rep["not_for_dut"][0]["index"] == 0
    assert rep["numbers"] == {2: 1, 3: 2, 5: 3, 9: 4}
    assert rep["groups"][0]["exact"] and rep["scopes"] == {"Wiz": ["T", "R1", "R2"]}


def test_parent_folder_decides_before_a_deleted_variable_is_looked_at():
    # Personal → R1 被刪掉;「1 m only」的條件要 R1,但上層 Shared 資料夾先擋掉了
    rep = wz.plan_dut_report(TREE, ITEMS, {"T": "Personal"}, SCRIPTS)
    why = {x["row_id"]: x["why"] for x in rep["not_for_dut"]}
    assert set(why) == {5} and "Shared folder" in why[5]


def test_plan_report_lists_radio_questions_left_to_the_default():
    rep = wz.plan_dut_report(TREE, ITEMS, {"R1": True}, SCRIPTS)
    assert rep["defaults"] == [{"var": "T", "value": "Personal"}]


# ── 完整路徑(mock 後端):寫進去、刪掉、讀回來、比對 ───────────
def test_apply_writes_deletes_and_verifies_through_the_backend():
    be = MockBackend(SharedState(), {})
    be.state.smds = [{"row_id": 1, "title": "DUT & Measurement Wizard"}]
    be._vars["DUT_pickup_range_3.5m"] = True                  # 上一台留下的
    out = be.apply_dut_props({"DUT_speakerphone_type": "Personal",
                              "DUT_connection_type": "USB"})
    assert be._vars["DUT_speakerphone_type"] == "Personal"
    assert "DUT_pickup_range_3.5m" not in be._vars            # Personal → 整題刪掉
    assert out["deleted"] == ["DUT_pickup_range_3.5m"]
    assert be._vars["DUT_premium_reqs"] is False              # 勾選題每格都寫


def test_empty_properties_change_nothing():
    be = MockBackend(SharedState(), {})
    be._vars["DUT_premium_reqs"] = True
    assert be.apply_dut_props({}) == {"written": {}, "deleted": [], "notes": []}
    assert be._vars["DUT_premium_reqs"] is True


# ── 開跑前的檢查:照 ACQUA 現在的變數,這批送出去會不會被條件擋下 ─────
NEEDS_HRT = _cond("HRT_available", 7)
NEEDS_LVL = ("<ConditionalExecution><Conditions><Condition>"
             "<Variable>Lvl_MAX</Variable><Relation>2</Relation><Value>70</Value></Condition>"
             "</Conditions><MatchConditions>0</MatchConditions><Action>1</Action>"
             "<Disabled>false</Disabled></ConditionalExecution>")
TREE2 = [
    _row(1, 1, 20, "IType_MMD", "root"),
    _row(2, 2, 3, "IType_SMD", "Personal only", SKIP_IF_SHARED),
    _row(3, 4, 5, "IType_SMD", "Always"),
    _row(4, 6, 11, "IType_MMD", "HATS folder", NEEDS_HRT),
    _row(5, 7, 8, "IType_SMD", "Under HATS folder"),
    _row(6, 12, 13, "IType_SMD", "Follow-up", NEEDS_LVL),
]


def test_items_the_conditions_exclude_are_reported():
    chk = run_check(TREE2, [2, 3], {"T": "Shared"})
    assert [x["row_id"] for x in chk["excluded"]] == [2]
    assert not chk["missing_settable"] and not chk["missing_measured"]


def test_missing_settable_variable_skips_the_item_instead_of_refusing_the_run():
    # ACQUA 評估上層 MMD 的條件,變數不存在就開對話框(實測 HRT_available)
    # → 這一筆不送(= 對話框按「跳过该测试」),其他照跑
    chk = run_check(TREE2, [3, 5], {}, settable={"HRT_available"})
    assert chk["missing_settable"] == {"HRT_available": ["Under HATS folder"]}
    assert [x["row_id"] for x in chk["excluded"]] == [5]
    assert "HRT_available" in chk["excluded"][0]["why"]


def test_missing_measured_value_is_only_a_warning_bucket():
    chk = run_check(TREE2, [6], {}, settable={"HRT_available"})
    assert chk["missing_measured"] == {"Lvl_MAX": ["Follow-up"]}
    assert not chk["missing_settable"] and not chk["excluded"]


def test_parent_folder_that_is_off_excludes_its_items():
    chk = run_check(TREE2, [5], {"HRT_available": False}, settable={"HRT_available"})
    assert [x["row_id"] for x in chk["excluded"]] == [5]
    assert not run_check(TREE2, [5], {"HRT_available": True},
                         settable={"HRT_available"})["excluded"]
    assert "HATS folder" in chk["excluded"][0]["why"]


# ── 從條件式反推變數(讀不到表單的精靈)的邊界 ───────────────────

def test_scan_classifies_variables_by_how_the_conditions_use_them():
    rows = [_row(1, 1, 2, "IType_SMD", "a", _cond("", 0, "x")),       # 沒有名字 → 不算
            _row(2, 3, 4, "IType_SMD", "b", _cond("Mode", 0, "A")),   # == 值 → 單選
            _row(3, 5, 6, "IType_SMD", "c", _cond("Gain", 0)),        # == 沒有值 → 數字
            _row(4, 7, 8, "IType_SMD", "d", _cond("Flag", 6)),        # 為真 → 勾選
            _row(5, 9, 10, "IType_SMD", "e", _cond("Lvl_MAX", 2, "3"))]  # 只有 >= → 量測算的
    kinds = {x["name"]: x["kind"] for x in wz.scan_variables(rows)}
    assert kinds == {"Mode": "choice", "Gain": "number", "Flag": "bool"}
    assert [x["name"] for x in wz.scan_variables(rows, prefixes=["Mo"])] == ["Mode"]


def test_same_wizard_in_two_folders_is_asked_once():
    tree = TREE_W + [dict(TREE_W[0], idTreeItem=10, LeftNode=3, RightNode=4)]
    groups, scopes = wz.build_wizard(tree, {9: {"file": "w.py", "source": SRC},
                                            10: {"file": "w.py", "source": SRC}})
    assert [g["title"] for g in groups] == ["Type", "Range"]


def test_configured_scope_groups_inferred_variables_and_the_rest_go_to_other():
    rows = [_row(1, 1, 2, "IType_SMD", "a", _cond("BGN_desk", 6)),
            _row(2, 3, 4, "IType_SMD", "b", _cond("HRT_on", 6))]
    groups, scopes = wz.build_wizard(rows, {}, {"_comment": "ignored", "BGN Wizard": ["BGN_"],
                                                "Broken": "not-a-list"})
    assert [(g["title"], [x["name"] for x in g["items"]]) for g in groups] == [
        ("BGN Wizard", ["BGN_desk"]),
        ("Other variables the item conditions use", ["HRT_on"])]
    assert scopes == {"BGN Wizard": ["BGN_desk"]}


def test_inferred_box_given_in_the_plan_is_written_as_given():
    writes, _, notes = wz.dut_writes({"BGN_premium": True}, INFERRED,
                                     [_cur("BGN_premium", False), _cur("BGNSoftware", "HAE")])
    assert writes["BGN_premium"] is True
    assert any("BGNSoftware" in n and KEEPS_ACQUA in n for n in notes)


def test_truthy_reads_acqua_strings_like_a_person_would():
    assert [wz._truthy(v) for v in ("1", "yes", "On", "0", "false", "", "none")] == [
        True, True, True, False, False, False, False]


def test_plan_report_without_any_wizard_and_with_junk_rows():
    rep = wz.plan_dut_report([_row(3, 1, 2, "IType_SMD", "Always")], ITEMS, {})
    assert rep["groups"] == [] and rep["not_for_dut"] == []
    rep = wz.plan_dut_report(TREE, [{"row_id": "x"}, {"row_id": None}] + ITEMS,
                             {"T": "Shared", "R1": True}, SCRIPTS)
    assert [x["index"] for x in rep["not_for_dut"]] == [2]


def test_unset_choice_that_acqua_does_not_have_is_left_alone():
    writes, _, notes = wz.dut_writes({}, INFERRED, [])
    assert "BGNSoftware" not in writes and not any("BGNSoftware" in n for n in notes)
    assert writes["BGN_premium"] is False                 # 勾選題不存在 → 建成 False(既有規則)
