"""单期指标解释：两阶段 agent + 代码算数，为公司财报中的指标波动给出可核对解释。

流程（services 编排，analysis 不参与）：
1. 代码按 symbol + 报告期 + scope + 指标键从原始服务**重建 facts**，不信任前端传来的数字；
   当期值、上期/去年同期、同比/环比、历史序列全部由代码算好，LLM 不得改写。
2. 当前页自行按需全读该期财报原文，按关注科目定向抽取要点与逐字引文，落 report_digest 表；
   后续同 (标的, 期次, 科目) 直接读库，不依赖体检页是否运行过。
3. 阶段一（agent 规划）：模型根据 facts 决定去财报里检索哪些关键词（含港股繁体口径）；
   模型不可用时用词表降级，不阻断。代码用这些关键词切证据段落作为补充。
4. 阶段二（解释生成）：模型结合 facts + 当期财报要点 + 关键词证据写解释，必须区分
   「公司原文说明」与「分析推断」，不得把波动写成财务造假定性结论。失败回退模板。

缓存按 symbol + 报告期 + scope + stmt_type + 指标键 分文件，并带 facts 指纹，
底层财报数据变化后自动失效；refresh=true 强制重算。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from fundamental.config import load_settings
from fundamental.models import ChatMessage
from fundamental.providers.llm.port import LlmConfigError, LlmError
from fundamental.services.financial_dashboard import build_financial_dashboard
from fundamental.services.llm import chat, chat_json, has_live_llm
from fundamental.services.narrative._evidence import retrieve_for_terms
from fundamental.storage import db, repository
from fundamental.utils import paths
from fundamental.utils.logging import get_logger
from fundamental.utils.prompts import load_prompt

from ._common import _NARRATIVE_VERSION, _max_tokens, _now, _write_cache

# 检索器按季度选文档后，旧缓存里的证据期次不可信；递增此值让旧缓存自动失效
# 4 = A 升级为全期次结构化利润桥（收入→毛利→费用→营业利润→税前→归母）+ D（通读结果复用）
_EVIDENCE_SCHEMA = 4

# A：营业利润以下逐科目事实，键名与 analysis.forensics._BELOW_ITEM_LABELS 对齐
_BELOW_ITEM_LABELS = {
    "other": "溢利其他项目（投资/处置/公允价值/减值等）",
    "associates": "应占联营公司溢利",
    "interest_income": "利息收入",
    "finance_cost": "融资成本",
    "tax": "税项",
}
# 历史遗留：体检层期次正则保留供旧测试引用；A 现已改为实时读取结构化科目
_PROFIT_PERIOD_RE = re.compile(r"^(20\d{2})-\d{2}-\d{2}\s+(年报|一季报|中报|三季报)$")
_DASH_LABEL_SUFFIX = {"年报": "年报", "一季报": "Q1", "中报": "Q2", "三季报": "Q3"}
# D：单条通读证据的原文上限与条数上限，控制阶段二上下文预算
_MINED_QUOTE_CHARS = 260
_MINED_EVIDENCE_LIMIT = 10

_logger = get_logger(__name__)

_ALLOWED_SCOPE = {"primary", "statement", "balance", "income", "cashflow", "fcf"}
_FALLBACK_TERMS = (
    "变动原因", "主要原因", "主要是", "管理层讨论与分析", "经营情况讨论与分析",
    "主要由於", "主要反映", "管理層討論與分析", "净利润", "营业收入",
    "资本开支", "购建长期资产",
)
_HISTORY_LIMIT = 8
_SNAPSHOT_LIMIT = 14


def _cache_key(symbol: str, period: str, scope: str, stmt_type: str, keys: list[str]) -> str:
    raw = "|".join([symbol, period, scope, stmt_type, ",".join(keys)])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _cache_path(symbol: str, period: str, scope: str, stmt_type: str, keys: list[str]) -> Path:
    directory = paths.cache_dir() / "narrative"
    directory.mkdir(parents=True, exist_ok=True)
    digest = _cache_key(symbol, period, scope, stmt_type, keys)
    return directory / f"metric_explanation_{symbol}_{digest}.json"


def _read_cache(path: Path, fingerprint: str, refresh: bool) -> dict[str, Any] | None:
    if refresh or not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if data.get("version") != _NARRATIVE_VERSION:
        return None
    if data.get("fingerprint") != fingerprint or not data.get("available"):
        return None
    return data


def _read_db_cache(cache_key: str, fingerprint: str, refresh: bool) -> dict[str, Any] | None:
    """优先从数据库表读缓存；文件缓存只在表中没有时回退。"""
    if refresh:
        return None
    conn = db.init_db()
    try:
        data = repository.get_metric_explanation(conn, cache_key)
    finally:
        conn.close()
    if not data or data.get("version") != _NARRATIVE_VERSION:
        return None
    if data.get("fingerprint") != fingerprint or not data.get("available"):
        return None
    return data


def _write_db_cache(cache_key: str, output: dict[str, Any]) -> None:
    summary = re.sub(r"\s+", " ", str(output.get("text") or "")).strip()[:240]
    try:
        conn = db.init_db()
        try:
            repository.save_metric_explanation(
                conn,
                cache_key=cache_key,
                symbol=str(output.get("symbol") or ""),
                period=str(output.get("period") or ""),
                scope=str(output.get("scope") or ""),
                stmt_type=str(output.get("stmt_type") or ""),
                keys=list(output.get("keys") or []),
                fingerprint=str(output.get("fingerprint") or ""),
                version=int(output.get("version") or 0),
                summary=summary,
                payload=output,
                generated_at=str(output.get("generated_at") or ""),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - 缓存落库失败不能阻断解释返回
        _logger.warning("指标解释缓存写入数据库失败 %s: %s", cache_key, exc)


def list_cached_explanations(symbol: str) -> list[dict[str, Any]]:
    """图表悬停用的缓存索引：仅返回当前版本且仍可用的记录。"""
    conn = db.init_db()
    try:
        rows = repository.list_metric_explanations(conn, symbol)
    finally:
        conn.close()
    return [
        row for row in rows
        if row.get("version") == _NARRATIVE_VERSION and row.get("summary")
    ]


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return round(result, 2) if result == result else None


def _change(current: float | None, previous: float | None) -> float | None:
    if current is None or previous in (None, 0):
        return None
    return round((current - previous) / abs(previous) * 100, 2)


def _items_and_labels(
    symbol: str, scope: str, stmt_type: str, period: str
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """返回 (同表科目, 对齐的报告期标签, 视图)。

    primary / statement 走 dashboard（period 形如 2026Q3 / 2025年报），
    balance / income / cashflow 走拆解视图（period 为 ISO 报告期末 或 2025年）；
    fcf 走现金流视图里的 fcf_history（单季或全年，数值已是亿元/元，scale=1）；
    由代码判断单季/年度，前端只传标签，不传数值。income/cashflow 默认单季口径。
    """
    if scope == "fcf":
        # 延迟导入，避免 services.cashflow_breakdown 与 narrative 包循环导入
        from fundamental.services.cashflow_breakdown import build_cashflow_view

        view = build_cashflow_view(symbol)
        fcf = view.get("fcf_history") or {}
        yearly = fcf.get("yearly") or {}
        src = yearly if period in (yearly.get("labels") or []) else fcf
        labels = list(src.get("labels") or [])
        items = [
            {"key": "自由现金流", "name": "自由现金流", "unit": "亿元", "scale": 1,
             "values": src.get("values") or []},
            {"key": "经营现金流", "name": "经营现金流", "unit": "亿元", "scale": 1,
             "values": src.get("ocf") or []},
            {"key": "期末股价", "name": "期末股价", "unit": "元（右轴）", "scale": 1,
             "values": src.get("price") or []},
        ]
        return items, labels, view

    if scope in ("income", "cashflow"):
        # 延迟导入，避免 services.*_breakdown 与 narrative 包模块级循环导入
        if scope == "income":
            from fundamental.services.income_breakdown import build_income_view as build_view
        else:
            from fundamental.services.cashflow_breakdown import build_cashflow_view as build_view

        view = build_view(symbol)
        if period in view["year_labels"]:
            labels = list(view["year_labels"])
            value_key = "yearly_values"
        else:
            labels = list(view["labels"])
            value_key = "single_values"
        items = []
        for section in view["sections"].values():
            for item in section["items"]:
                items.append({
                    "key": item["name"],
                    "name": item["name"],
                    "unit": "亿元",
                    "scale": 1e8,
                    "values": item[value_key],
                })
        return items, labels, view

    if scope in ("primary", "statement"):
        frequency = "annual" if "年报" in period else "quarter"
        view = build_financial_dashboard(symbol, frequency)
        labels = list(view["labels"])
        items = (
            list(view["primary"])
            if scope == "primary"
            else list(view["statements"].get(stmt_type, []))
        )
        return items, labels, view

    # 延迟导入，避免 services.balance_breakdown 与 narrative 包模块级循环导入
    from fundamental.services.balance_breakdown import build_balance_view

    view = build_balance_view(symbol)
    if period in view["year_labels"]:
        labels = list(view["year_labels"])
        items = []
        for section in view["sections"].values():
            for item in section["items"]:
                items.append(
                    {
                        "key": item["name"],
                        "name": item["name"],
                        "unit": "亿元",
                        "scale": 1e8,
                        "values": item["yearly_values"],
                    }
                )
    else:
        labels = list(view["labels"])
        items = []
        for section in view["sections"].values():
            for item in section["items"]:
                items.append(
                    {
                        "key": item["name"],
                        "name": item["name"],
                        "unit": "亿元",
                        "scale": 1e8,
                        "values": item["values"],
                    }
                )
    return items, labels, view


def _scaled_series(item: dict[str, Any]) -> list[float | None]:
    scale = float(item.get("scale") or 1.0) or 1.0
    return [_number(value / scale) if value is not None else None for value in item.get("values", [])]


def _selected_facts(
    items: list[dict[str, Any]], labels: list[str], keys: list[str], index: int
) -> list[dict[str, Any]]:
    """选中指标的当期/上期/去年同期值与近 N 期序列，全部代码计算。"""
    by_key = {str(item.get("key")): item for item in items}
    by_name = {str(item.get("name")): item for item in items}
    result: list[dict[str, Any]] = []
    for key in keys:
        item = by_key.get(key) or by_name.get(key)
        if item is None:
            continue
        series = _scaled_series(item)
        if index >= len(series):
            continue
        current = series[index]
        prior = series[index - 1] if index > 0 else None
        prior_label = labels[index - 1] if index > 0 else None
        year_ago_label = f"{int(period_year(labels[index])) - 1}{labels[index][4:]}"
        yoy_index = labels.index(year_ago_label) if year_ago_label in labels else None
        year_ago = series[yoy_index] if yoy_index is not None else None
        history = [
            {"报告期": labels[i], "数值": series[i]}
            for i in range(max(0, index - _HISTORY_LIMIT + 1), index + 1)
            if series[i] is not None
        ]
        result.append(
            {
                "指标": item.get("name") or key,
                "单位": item.get("unit") or "",
                "当期报告期": labels[index],
                "当期值": current,
                "上期值": prior,
                "上期报告期": prior_label,
                "环比%": _change(current, prior),
                "去年同期值": year_ago,
                "同比%": _change(current, year_ago),
                "历史序列": history,
            }
        )
    return result


def period_year(label: str) -> str:
    match = re.search(r"(20\d{2})", str(label))
    return match.group(1) if match else "0"


def _snapshot(
    items: list[dict[str, Any]], labels: list[str], index: int
) -> dict[str, Any]:
    """当期同表科目快照 + 近几期快照，供模型在需要时对照其他指标。

    只保留金额绝对值最大的若干科目，控制上下文；数值已换算为展示单位。
    """
    series_by_name: dict[str, list[float | None]] = {}
    unit_by_name: dict[str, str] = {}
    ranked: list[tuple[float, str, float | None]] = []
    for item in items:
        series = _scaled_series(item)
        name = str(item.get("name") or item.get("key") or "")
        if index >= len(series) or name in series_by_name:
            continue
        series_by_name[name] = series
        unit_by_name[name] = str(item.get("unit") or "")
        value = series[index]
        if value is not None:
            ranked.append((abs(value), name, value))
    ranked.sort(key=lambda row: -row[0])
    current = [
        {"科目": name, "数值": value, "单位": unit_by_name[name]}
        for _abs, name, value in ranked[:_SNAPSHOT_LIMIT]
    ]
    # 历史快照：近 3 期、同样本科目，总量受控
    names = [row[1] for row in ranked[: min(8, len(ranked))]]
    history: list[dict[str, Any]] = []
    for i in range(max(0, index - 2), index + 1):
        snap: dict[str, Any] = {"报告期": labels[i], "科目": {}}
        for name in names:
            series = series_by_name[name]
            if i < len(series) and series[i] is not None:
                snap["科目"][name] = series[i]
        history.append(snap)
    return {"当期同表科目": current, "历史同表科目": history}


# A：利润桥科目（科目代码, 展示名, 层级, 方向）。
# 方向 = +1 表示金额上升对利润有利，−1 表示金额上升是拖累；仅用于标注影响方向，不参与金额计算。
_BRIDGE_SPECS: tuple[tuple[str, str, str, int], ...] = (
    ("OPERATE_INCOME", "营运收入", "收入与毛利", 1),
    ("TOTAL_OPERATE_INCOME", "营业额", "收入与毛利", 1),
    ("OPERATE_COST", "营运支出", "收入与毛利", -1),
    ("GROSS_PROFIT", "毛利", "收入与毛利", 1),
    ("004010003", "销售及分销费用", "毛利以下费用", -1),
    ("004010004", "行政开支", "毛利以下费用", -1),
    ("RESEARCH_EXPENSE", "研发费用", "毛利以下费用", -1),
    ("004010002", "其他收益", "毛利以下其他", 1),
    ("004010999", "经营溢利", "经营利润", 1),
    ("004011997", "溢利其他项目（投资/处置/公允价值/减值等）", "营业利润以下", 1),
    ("004011202", "应占联营公司溢利", "营业利润以下", 1),
    ("004011203", "应占合营公司溢利", "营业利润以下", 1),
    ("004011200", "利息收入", "营业利润以下", 1),
    ("004011201", "融资成本", "营业利润以下", -1),
    ("TOTAL_PROFIT", "除税前溢利", "税项与归母", 1),
    ("004012001", "税项", "税项与归母", -1),
    ("004012999", "除税后溢利", "税项与归母", 1),
    ("004025001", "少数股东损益", "税项与归母", -1),
    ("004025002", "归母净利润", "税项与归母", 1),
)
_BRIDGE_CODES = tuple(spec[0] for spec in _BRIDGE_SPECS)
# item_code → 体检层 _BELOW_ITEM_LABELS 的语义键，保持「逐科目」旧字段兼容
_BELOW_CODE_TO_KEY = {
    "004011997": "other",
    "004011202": "associates",
    "004011200": "interest_income",
    "004011201": "finance_cost",
    "004012001": "tax",
}
# 「其他收益」与「溢利其他项目」在港财报里可能发生列报重分类，单独标注供人工核对
_RECLASS_PAIR = {"004010002", "004011997"}
# 这些是利润桥的结果层，不作为归因候选（否则「归母净利润 decreases」会被当成自己的原因）
_BRIDGE_RESULT_LABELS = {"除税后溢利", "归母净利润"}


# 报告期末（月-日）→ 库内 report_type。年报为 FY，中报为 H1。
_REPORT_TYPE_BY_MD = {"03-31": "Q1", "06-30": "H1", "09-30": "Q3", "12-31": "FY"}


def _period_to_db_keys(period: str) -> tuple[str, str, str, str] | None:
    """把期次标签转为 (本期报告日, report_type, 去年同期报告日, report_type)。

    兼容两套标签：
    - 仪表盘：「2022年报 / 2026Q3」
    - 拆解视图（balance/income/cashflow/fcf 弹窗）：ISO 报告期末「2026-09-30」或「2025年」

    否则利润结构逐科目会因解析失败恒为 null，即使库内科目齐全。
    """
    match = re.fullmatch(r"(20\d{2})年报", period)
    if match:
        year = int(match.group(1))
        return f"{year}-12-31", "FY", f"{year - 1}-12-31", "FY"
    match = re.fullmatch(r"(20\d{2})Q([1-3])", period)
    if match:
        year, quarter = int(match.group(1)), int(match.group(2))
        dates = {1: "03-31", 2: "06-30", 3: "09-30"}
        types = {1: "Q1", 2: "H1", 3: "Q3"}
        return f"{year}-{dates[quarter]}", types[quarter], f"{year - 1}-{dates[quarter]}", types[quarter]
    # 拆解视图：年度「2025年」
    match = re.fullmatch(r"(20\d{2})年", period)
    if match:
        year = int(match.group(1))
        return f"{year}-12-31", "FY", f"{year - 1}-12-31", "FY"
    # 拆解视图：ISO 报告期末「2026-09-30」，按真实报告期末映射 report_type
    match = re.fullmatch(r"(20\d{2})-(\d{2})-(\d{2})", period)
    if match:
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        md = f"{month:02d}-{day:02d}"
        report_type = _REPORT_TYPE_BY_MD.get(md)
        if report_type is None:
            return None
        return f"{year}-{md}", report_type, f"{year - 1}-{md}", report_type
    return None


def _statement_by_code(symbol: str, report_date: str, report_type: str) -> dict[str, float]:
    """取某期三大报表明细，按科目代码索引；缺数不补 0。"""
    from fundamental.utils.symbols import parse_symbol

    code, market = parse_symbol(symbol)
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if not stock_id:
            return {}
        placeholders = ",".join("?" for _ in _BRIDGE_CODES)
        rows = repository.fetch_all(
            conn,
            f"SELECT item_code,item_value FROM statement_items "
            f"WHERE stock_id=? AND report_date=? AND report_type=? AND item_code IN ({placeholders})",
            (stock_id, report_date, report_type, *_BRIDGE_CODES),
        )
    finally:
        conn.close()
    result: dict[str, float] = {}
    for row in rows:
        value = row["item_value"]
        if value is not None:
            result[str(row["item_code"])] = float(value)
    return result


def _profit_structure_facts(symbol: str, period: str, frequency: str | None = None) -> dict[str, Any] | None:
    """A：从结构化科目实时构建该期完整利润桥（收入→毛利→费用→营业利润→税前→归母）。

    不再依赖体检缓存的最近 12 期窗口——2022 年报等早期期次在数据库里科目齐全，
    旧实现只读缓存导致这些期次拿到 null。所有金额来自 statement_items，变化额由代码算，
    与体检层同报告期同比口径一致（Q1/H1/Q3/FY 不与全年混比）。缺失科目保留 None，绝不补 0。
    """
    keys = _period_to_db_keys(period)
    if keys is None:
        return None
    cur_date, cur_type, prev_date, prev_type = keys
    current = _statement_by_code(symbol, cur_date, cur_type)
    previous = _statement_by_code(symbol, prev_date, prev_type)
    if not current and not previous:
        return None

    def yi(value: float | None) -> float | None:
        return _number(value / 1e8) if value is not None else None

    bridge: list[dict[str, Any]] = []
    below_items: list[dict[str, Any]] = []
    for code, label, layer, direction in _BRIDGE_SPECS:
        cur, before = current.get(code), previous.get(code)
        if cur is None and before is None:
            continue
        change = cur - before if cur is not None and before is not None else None
        if layer == "营业利润以下" or code in _RECLASS_PAIR:
            impact = "数据缺失，无法判断" if change is None else (
                "对利润有利" if change * direction > 0 else
                "对利润不利" if change * direction < 0 else "无影响"
            )
        else:
            impact = "数据缺失，无法判断" if change is None else (
                "上升" if change > 0 else "下降" if change < 0 else "持平"
            )
        row = {
            "层级": layer,
            "科目": label,
            "本期": yi(cur),
            "同报告期上期": yi(before),
            "变化": yi(change),
            "影响": impact,
        }
        bridge.append(row)
        if code in _BELOW_CODE_TO_KEY:
            below_items.append({
                "科目": label, "本期": yi(cur), "同报告期上期": yi(before), "变化": yi(change),
            })

    # 营业利润以下合计 = 税前利润 − 经营溢利；两期都由代码计算，不靠模型推算
    op_cur, pretax_cur = current.get("004010999"), current.get("TOTAL_PROFIT")
    op_prev, pretax_prev = previous.get("004010999"), previous.get("TOTAL_PROFIT")
    below_cur = pretax_cur - op_cur if pretax_cur is not None and op_cur is not None else None
    below_prev = pretax_prev - op_prev if pretax_prev is not None and op_prev is not None else None

    # 关键变化按绝对金额排序：只列驱动科目，不把被解释的结果本身当成原因
    ranked = sorted(
        (
            row for row in bridge
            if row["变化"] is not None and row["科目"] not in _BRIDGE_RESULT_LABELS
        ),
        key=lambda row: -abs(float(row["变化"])),
    )[:6]
    unaligned = [
        {"科目": row["科目"], "本期": row["本期"], "同报告期上期": row["同报告期上期"]}
        for row in bridge if row["变化"] is None
    ]
    result: dict[str, Any] = {
        "口径": "同报告期同比累计口径（Q1/H1/Q3/FY 不与全年混比），金额单位亿元；"
                "科目取自结构化财报，变化额由代码计算，缺失科目不补 0",
        "报告期": period,
        "对比期": f"{int(period_year(period)) - 1}{period[4:]}",
        "营业利润": yi(op_cur),
        "税前利润": yi(pretax_cur),
        "营业利润以下合计": yi(below_cur),
        "上期营业利润以下合计": yi(below_prev),
        "利润桥": bridge,
        "关键变化": ranked,
        "逐科目": below_items,
    }
    if unaligned:
        result["未对齐科目"] = unaligned
    reclass_rows = [
        row for row in bridge
        if any(label in row["科目"] for label in ("其他收益", "溢利其他项目"))
    ]
    if len(reclass_rows) >= 2:
        detail = "；".join(
            f"{row['科目']} "
            f"{row['同报告期上期'] if row['同报告期上期'] is not None else '上期未单列'}"
            f" → {row['本期']} 亿元"
            for row in reclass_rows
        )
        result["核对提示"] = (
            f"「其他收益」与「溢利其他项目」可能存在列报重分类：{detail}；"
            "判断经营变化时需核对，不得直接认定经营恶化。"
        )
    return result


def _digest_focus(facts: dict[str, Any]) -> list[str]:
    """本次解释的关注科目：选中指标 + 利润桥里变化最大的科目。

    要点库按这个集合做 key，同一组科目复用同一份全读结果；变化大
    的科目才值得定向取证，避免把整张利润表都塞给抽取模型。
    """
    focus: list[str] = [str(item.get("指标") or "") for item in facts["选中指标"]]
    structure = facts.get("利润结构逐科目") or {}
    focus.extend(str(row.get("科目") or "") for row in (structure.get("关键变化") or [])[:4])
    focus.extend(str(row.get("科目") or "") for row in (structure.get("未对齐科目") or [])[:2])
    return [item for item in dict.fromkeys(focus) if item]


def _plan_keywords(facts: dict[str, Any]) -> tuple[list[str], str]:
    """阶段一：让模型决定检索词；失败按词表降级。"""
    names = [item["指标"] for item in facts["选中指标"]]
    fallback = list(dict.fromkeys(names + list(_FALLBACK_TERMS)))[:10]
    if not has_live_llm():
        return fallback, "fallback"
    payload = json.dumps(
        {
            "标的": facts["标的"],
            "报告期": facts["报告期"],
            "选中指标": [
                {"指标": item["指标"], "同比%": item["同比%"], "环比%": item["环比%"]}
                for item in facts["选中指标"]
            ],
            "当期同表科目": facts["当期同表科目"],
        },
        ensure_ascii=False,
        default=str,
    )
    try:
        raw = chat_json(
            [
                ChatMessage("system", load_prompt("metric_explanation_keywords")),
                ChatMessage("user", payload),
            ],
            max_tokens=_max_tokens("metric_explanation_keywords", 400),
        )
        if isinstance(raw, dict):
            words = raw.get("keywords")
            if isinstance(words, list):
                cleaned = [str(word).strip() for word in words if str(word).strip()][:10]
                if cleaned:
                    return cleaned, "llm"
    except Exception:  # noqa: BLE001 - 规划失败不影响解释主流程
        pass
    return fallback, "fallback"


def _template(facts: dict[str, Any], evidence: list[dict[str, str]]) -> str:
    parts: list[str] = []
    for item in facts["选中指标"]:
        parts.append(
            f"【{item.get('指标')}】{item.get('当期报告期')} {item.get('当期值')} {item.get('单位', '')}；"
            f"上期 {item.get('上期值')}（环比 {item.get('环比%')}%），"
            f"去年同期 {item.get('去年同期值')}（同比 {item.get('同比%')}%）。"
        )
    structure = facts.get("利润结构逐科目")
    if structure:
        notable = structure.get("关键变化") or []
        if notable:
            parts.append(
                f"利润桥（亿元，{structure.get('对比期', '上期')}→{structure.get('报告期', '本期')}，代码计算）："
                + "；".join(
                    f"{row['层级']}/{row['科目']} {row['同报告期上期']} → {row['本期']}"
                    f"（变化 {row['变化']}，{row.get('影响', '')}）"
                    for row in notable
                )
                + "。"
            )
        elif structure.get("逐科目"):
            parts.append(
                "利润结构逐科目（亿元，代码计算）：营业利润 "
                f"{structure.get('营业利润')}、税前利润 {structure.get('税前利润')}、"
                "营业利润以下合计 " + f"{structure.get('营业利润以下合计')}；逐科目："
                + "；".join(
                    f"{row['科目']} {row['同报告期上期']} → {row['本期']}（变化 {row['变化']}）"
                    for row in structure["逐科目"][:5]
                )
                + "。"
            )
    digest = facts.get("当期财报要点") or {}
    if digest.get("原文引文"):
        parts.append(
            "当期财报要点（本页全读原文、逐字核验）：" + "；".join(
                f"{row.get('报告期', '')}：{row['原文'][:120]}"
                for row in digest["原文引文"][:4]
            )
        )
    elif digest.get("reason"):
        parts.append(f"当期财报要点：{digest['reason']}")
    if evidence:
        parts.append(
            "财报原文相关段落：" + "；".join(
                f"{e['source']}（{e['period']}）：{e['text'][:160]}" for e in evidence
            )
        )
    else:
        parts.append("未检索到与该指标相关的财报原文段落，以上为数据层面的对照。")
    parts.append("如需判断波动原因，请结合公司管理层讨论与分析及财报附注人工核对。")
    return "\n\n".join(parts)


def _finalize(
    facts: dict[str, Any]
) -> tuple[str, str, list[str], str, list[dict[str, str]]]:
    """两阶段：模型定检索词 → 代码检索原文 → 模型解释。

    返回 (解释文本, source, 检索词, 检索词来源, 原文证据)。
    """
    keywords, keyword_source = _plan_keywords(facts)
    evidence = retrieve_for_terms(
        facts["标的"], keywords, facts["报告期"], max_snippets=5, max_chars=460
    )
    template = _template(facts, evidence)
    if not has_live_llm():
        return template, "template", keywords, keyword_source, evidence
    payload = json.dumps(
        {**facts, "财报原文证据": evidence}, ensure_ascii=False, indent=2, default=str
    )
    try:
        result = chat(
            [
                ChatMessage("system", load_prompt("metric_explanation")),
                ChatMessage("user", payload),
            ],
            max_tokens=_max_tokens("metric_explanation", 3200),
        )
        text = result.content.strip()
    except (LlmError, LlmConfigError):
        text = ""
    return (text, "llm", keywords, keyword_source, evidence) if text else (
        template, "template", keywords, keyword_source, evidence
    )


def generate_metric_explanation(
    symbol: str,
    period: str,
    scope: str,
    keys: list[str],
    *,
    stmt_type: str = "income",
    refresh: bool = False,
    cached_only: bool = False,
) -> dict[str, Any]:
    """生成某报告期、某组指标的解释；代码算数，模型只写文字。

    ``cached_only=True`` 只读取已缓存结果，绝不触发 LLM；供弹窗打开时秒显
    历史解释，用户仍可用「重新生成」强制走两阶段 agent。
    """
    scope = str(scope or "primary")
    if scope not in _ALLOWED_SCOPE:
        raise ValueError("scope 只支持 primary / statement / balance / income / cashflow / fcf")
    keys = [str(key).strip() for key in keys if str(key).strip()]
    if not period or not keys:
        raise ValueError("period 与 keys 不能为空")
    stmt_type = str(stmt_type or "income")

    items, labels, _view = _items_and_labels(symbol, scope, stmt_type, period)
    if period not in labels:
        return {
            "symbol": symbol,
            "period": period,
            "scope": scope,
            "available": False,
            "text": "该报告期不在当前指标序列中，请选择图中已有的财报周期。",
            "source": "template",
            "generated_at": _now(),
        }
    index = labels.index(period)
    selected = _selected_facts(items, labels, keys, index)
    if not selected:
        return {
            "symbol": symbol,
            "period": period,
            "scope": scope,
            "available": False,
            "text": "未找到对应的指标科目，请重新选择。",
            "source": "template",
            "generated_at": _now(),
        }
    if all(item["当期值"] is None for item in selected):
        return {
            "symbol": symbol,
            "period": period,
            "scope": scope,
            "available": False,
            "text": "所选指标在该报告期没有数值（财报未单列或尚未披露），无法生成解释。",
            "source": "template",
            "generated_at": _now(),
        }
    snapshot = _snapshot(items, labels, index)
    # A：从结构化科目实时构建的完整利润桥（全期次覆盖）；D：当期财报要点库。
    # 两者都只读、不新花钱；缺失时降级，不影响主流程。
    try:
        profit_structure = _profit_structure_facts(symbol, period)
    except Exception:  # noqa: BLE001 - 结构化科目不可读不阻断解释
        profit_structure = None
    facts: dict[str, Any] = {
        "标的": symbol,
        "报告期": period,
        "口径": scope,
        "选中指标": selected,
        **snapshot,
        "利润结构逐科目": profit_structure,
        "说明": "金额单位见各指标；同比/环比、历史序列均由代码从财报数据计算，请勿改写。"
                "利润结构逐科目是完整利润桥（收入→毛利→费用→营业利润→营业利润以下→税前→归母），"
                "本期/上期/变化额均由代码从结构化科目计算，可原样引用但不得改写；"
                "科目只列财报实际披露的项，缺失项不补 0。",
    }
    # D：当前页按需全读当期财报 → 按关注科目定向抽取 → 落库；不依赖体检页是否运行过。
    focus = _digest_focus(facts)
    try:
        from ._report_digest import ensure_report_digest

        digest = ensure_report_digest(symbol, period, focus, refresh=refresh)
    except Exception as exc:  # noqa: BLE001 - 要点库失败不阻断结构化事实主流程
        _logger.warning("当期财报要点生成失败 %s %s: %s", symbol, period, exc)
        digest = {
            "available": False, "cached": False, "reason": "财报要点抽取失败。",
            "报告期": period, "关注科目": focus, "要点": [], "原文引文": [],
        }
    facts["当期财报要点"] = digest
    facts["说明"] += " 当期财报要点由本页按需全读当期原文后按关注科目抽取、逐字核验并落库，可原样引用但不得改写。"

    # 全文审计：当期财报全文分段抽取的所有解释性内容（带立场标记，不利信息优先）。
    # 与三表分组解读共用同一份按 (标的,期次) 缓存的审计结果，不额外花钱；失败降级不阻断。
    try:
        from ._report_full_audit import ensure_full_audit
        from ._deep_facts import audit_brief

        audit_raw = ensure_full_audit(symbol, period, refresh=refresh)
        facts["全文审计"] = audit_brief(audit_raw, limit=20)
    except Exception as exc:  # noqa: BLE001 - 全文审计失败不阻断结构化事实主流程
        _logger.warning("单期解释全文审计失败 %s %s: %s", symbol, period, exc)
        facts["全文审计"] = {"available": False, "原因": "全文审计执行失败"}
    facts["说明"] += (
        " 「全文审计」是当期财报全文分段抽取的所有解释性内容，带立场标记"
        "（negative 不利 / forward 前瞻风险 / positive / neutral），不利信息已排前；"
        "它是发现公司未解释或选择性表述的线索，引用须注明来源与期次，不得把推断当公司原话。"
    )

    fingerprint = hashlib.sha1(
        json.dumps(
            {
                "labels": labels, "selected": selected, "evidence_schema": _EVIDENCE_SCHEMA,
                "profit_structure": profit_structure, "digest": digest,
                "full_audit": facts.get("全文审计"), "audit_schema": "metric-audit-v1",
            },
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")
    ).hexdigest()
    cache_key = _cache_key(symbol, period, scope, stmt_type, keys)
    cached = _read_db_cache(cache_key, fingerprint, refresh)
    if cached is None:
        # 兼容早期的文件缓存：命中后回填到表，之后只读表
        cached = _read_cache(_cache_path(symbol, period, scope, stmt_type, keys), fingerprint, refresh)
        if cached:
            _write_db_cache(cache_key, dict(cached, version=_NARRATIVE_VERSION))
    if cached:
        return dict(cached, cached=True)
    if cached_only:
        return {
            "symbol": symbol,
            "period": period,
            "scope": scope,
            "available": False,
            "cached": False,
            "text": "该组合尚无缓存解释，点击「生成解释」后才会调用模型。",
            "source": "none",
            "generated_at": _now(),
        }

    text, source, keywords, keyword_source, evidence = _finalize(facts)
    output: dict[str, Any] = {
        "symbol": symbol,
        "period": period,
        "scope": scope,
        "stmt_type": stmt_type,
        "keys": keys,
        "available": True,
        "指标": selected,
        "利润结构逐科目": profit_structure,
        "当期财报要点": digest,
        "财报原文证据": evidence,
        "检索词": keywords,
        "检索词来源": keyword_source,
        "text": text,
        "source": source,
        "cached": False,
        "generated_at": _now(),
        "fingerprint": fingerprint,
        "version": _NARRATIVE_VERSION,
    }
    _write_cache(_cache_path(symbol, period, scope, stmt_type, keys), output)
    _write_db_cache(cache_key, output)
    return output
