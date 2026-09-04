from pathlib import Path


SKILL = Path(__file__).resolve().parents[1] / "skills/a-share-top10.md"


def test_current_skill_uses_only_unchanged_p3_scope_before_agents():
    text = SKILL.read_text(encoding="utf-8")
    assert "BerkshireP3AgentResearchScope.v1" in text
    assert "全部P3代表进入付费分批研究" in text
    assert "不经过V2、不与S/M代表合并" in text
    assert "下行捕获率不高于0.80" in text
    assert "未硬性要求252个真实成交观测" in text
    assert "形成“强配/观察”门禁" in text


def test_retired_sector_gate_language_is_not_in_current_skill():
    text = SKILL.read_text(encoding="utf-8")
    assert "强行业优先" not in text
    assert "混合行业\n至少需要两类标签" not in text
    assert "弱行业只有结构财务与防御标签同时成立时列为观察" not in text
    assert "研究范围目标11—30家" not in text
    assert "全部唯一S/M/D代表进入付费分批研究" not in text
    assert "其他S/M标签" not in text
    assert "历史S/M/D全集" not in text
