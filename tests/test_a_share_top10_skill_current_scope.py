from pathlib import Path


SKILL = Path(__file__).resolve().parents[1] / "skills/a-share-top10.md"


def test_current_skill_keeps_all_unique_smd_representatives_as_research_evidence():
    text = SKILL.read_text(encoding="utf-8")
    assert "全部唯一S/M/D代表进入付费分批研究" in text
    assert "行业强弱" in text and "不得删除弱行业代表" in text
    assert "形成“强配/观察”门禁" in text


def test_retired_sector_gate_language_is_not_in_current_skill():
    text = SKILL.read_text(encoding="utf-8")
    assert "强行业优先" not in text
    assert "混合行业\n至少需要两类标签" not in text
    assert "弱行业只有结构财务与防御标签同时成立时列为观察" not in text
    assert "研究范围目标11—30家" not in text
