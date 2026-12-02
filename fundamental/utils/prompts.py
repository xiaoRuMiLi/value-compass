"""提示词模板加载：prompts/*.md，供各分析场景复用与手工修改。"""

from __future__ import annotations

from pathlib import Path

from fundamental.utils import paths


def prompts_dir() -> Path:
    return paths.project_root() / "prompts"


# 只给"解读/判断"类场景追加通用判断准则；抽取、摘录、分类场景仍需逐字忠实原文。
_JUDGMENT_SCOPES = frozenset({
    "overview_narrative",
    "score_narrative",
    "valuation_narrative",
    "financial_trend_narrative",
    "balance_breakdown_narrative",
    "income_breakdown_narrative",
    "cashflow_breakdown_narrative",
    "metric_explanation",
    "research_interpret",
    "business_tree",
    "financial_forensics",
    "drift_current",
    "masters/_base",
    "peer_comparison",
    "rough_valuation",
    "cash_retention",
})


def load_prompt(name: str) -> str:
    """按名称读取 prompts/<name>.md；解读类场景追加共享的独立判断准则。"""

    path = prompts_dir() / f"{name}.md"
    if not path.exists():
        raise FileNotFoundError(f"缺少提示词模板: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if name in _JUDGMENT_SCOPES:
        judgment = prompts_dir() / "_judgment.md"
        if not judgment.exists():
            raise FileNotFoundError(f"缺少共享判断准则: {judgment}")
        text = f"{text}\n\n{judgment.read_text(encoding='utf-8').strip()}"
    return text
