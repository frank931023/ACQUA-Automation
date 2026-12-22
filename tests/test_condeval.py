"""ConditionalExecution 的語意(不用 ACQUA)。

    python -m pytest tests -q

標準答案是**測項標題**:標題寫「Premium」「up to 3.5m」的,應該在勾了那一項時跑、
沒勾時跳過。2026-12-22 用五個資料庫 776 筆對過 —— 696 筆 Premium、72 筆距離全部用
Relation 7,所以 7 = 為假(沒勾就跳過);6 = 為真。原本寫反,勾 3.5 m 反而跳過 3.5 m。
"""
from acqua.condeval import eval_node, run_check


def _xml(conds, match="0", action="1"):
    c = "".join("<Condition><Variable>%s</Variable><Relation>%s</Relation><Value>%s</Value>"
                "</Condition>" % x for x in conds)
    return ("<ConditionalExecution><Conditions>%s</Conditions><MatchConditions>%s"
            "</MatchConditions><Action>%s</Action><Disabled>false</Disabled>"
            "</ConditionalExecution>" % (c, match, action))


# SP2 #3627「Prep: Receive path - output level - Shared - up to 3.5m」原樣
SHARED_35 = _xml([("DUT_speakerphone_type", "0", "Personal"),
                  ("DUT_speaker_range_3.5m", "7", "")], match="1")
# SP2 #3624「… - Personal」
PERSONAL = _xml([("DUT_speakerphone_type", "0", "Shared")])


def test_ticked_range_runs_and_unticked_is_skipped():
    on = {"DUT_speakerphone_type": "Shared", "DUT_speaker_range_3.5m": True}
    off = {"DUT_speakerphone_type": "Shared", "DUT_speaker_range_3.5m": False}
    assert eval_node(SHARED_35, on)[0] is True
    assert eval_node(SHARED_35, off)[0] is False
    assert eval_node(SHARED_35, {"DUT_speakerphone_type": "Shared"})[0] is False   # 沒設 = 沒勾


def test_personal_skips_the_shared_ranges_even_if_ticked():
    v = {"DUT_speakerphone_type": "Personal", "DUT_speaker_range_3.5m": True}
    assert eval_node(SHARED_35, v)[0] is False
    assert eval_node(PERSONAL, v)[0] is True
    assert eval_node(PERSONAL, {"DUT_speakerphone_type": "Shared"})[0] is False


def test_premium_items_run_only_when_premium_is_required():
    premium = _xml([("DUT_premium_reqs", "7", "")])
    assert eval_node(premium, {"DUT_premium_reqs": True})[0] is True
    assert eval_node(premium, {"DUT_premium_reqs": False})[0] is False


def test_relation_6_skips_when_true():
    # DUT_is_deskphone 用 6 的都是「不是桌機」的測項:是桌機就跳過
    not_desk = _xml([("DUT_is_deskphone", "6", "")])
    assert eval_node(not_desk, {"DUT_is_deskphone": True})[0] is False
    assert eval_node(not_desk, {"DUT_is_deskphone": False})[0] is True


def test_run_check_reports_the_acqua_number():
    rows = [{"idTreeItem": 1, "LeftNode": 1, "RightNode": 2, "ItemType": "IType_SMD",
             "Title": "up to 3.5m", "Number": 42, "ConditionalExecution": SHARED_35}]
    out = run_check(rows, [1], {"DUT_speakerphone_type": "Personal",
                                "DUT_speaker_range_3.5m": True})
    assert out["excluded"][0]["number"] == 42
