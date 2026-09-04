from pathlib import Path


SKILL = Path(__file__).resolve().parents[1] / "skills/a-share-top10.md"


def test_current_skill_uses_only_frozen_k3_top40_scope_before_agents():
    text = SKILL.read_text(encoding="utf-8")
    assert "BerkshireK3AgentResearchScope.v1" in text
    assert "K3固定Top40成员逐股一致" in text
    assert "五个不可互相补偿的通道逐级排序" in text
    assert "Top40尾部可以未通过全部五阶段" in text
    assert "P3、K1" in text
    assert "自动买入门禁或最终排序" in text


def test_retired_sector_gate_language_is_not_in_current_skill():
    text = SKILL.read_text(encoding="utf-8")
    assert "强行业优先" not in text
    assert "混合行业\n至少需要两类标签" not in text
    assert "弱行业只有结构财务与防御标签同时成立时列为观察" not in text
    assert "研究范围目标11—30家" not in text
    assert "全部唯一S/M/D代表进入付费分批研究" not in text
    assert "其他S/M标签" not in text
    assert "历史S/M/D全集" not in text
    assert "BerkshireP3AgentResearchScope.v1" not in text
