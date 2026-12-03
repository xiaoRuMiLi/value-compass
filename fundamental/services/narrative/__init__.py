"""叙述生成门面：对外暴露六个生成入口。

内部按职责拆分：_common（格式化/提示词/缓存）、_data（补充数据加载）、
_overview / _score / _valuation / _masters / _valuation_params / _forensics
（事实构建、渲染与生成）。
"""

from __future__ import annotations

from ._adjusted_nav import estimate_revaluation_factors
from ._asset_value import estimate_asset_discounts
from ._balance_breakdown import generate_balance_breakdown_narrative
from ._financial_trend import generate_financial_trend_narrative
from ._statement_group_narrative import (
    generate_cashflow_breakdown_narrative,
    generate_income_breakdown_narrative,
)
from ._forensics import generate_financial_forensics
from ._masters import generate_masters_narrative
from ._metric_explanation import generate_metric_explanation, list_cached_explanations
from ._overview import generate_overview_narrative
from ._peer_comparison import generate_peer_comparison
from ._rough_valuation import generate_rough_valuation
from ._score import generate_score_narrative
from ._valuation import generate_valuation_narrative
from ._valuation_params import generate_valuation_params

__all__ = [
    "estimate_revaluation_factors",
    "estimate_asset_discounts",
    "generate_balance_breakdown_narrative",
    "generate_income_breakdown_narrative",
    "generate_cashflow_breakdown_narrative",
    "generate_financial_trend_narrative",
    "generate_financial_forensics",
    "generate_masters_narrative",
    "generate_metric_explanation",
    "list_cached_explanations",
    "generate_overview_narrative",
    "generate_peer_comparison",
    "generate_rough_valuation",
    "generate_score_narrative",
    "generate_valuation_narrative",
    "generate_valuation_params",
]
