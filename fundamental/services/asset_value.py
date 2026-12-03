"""对比页资产法每股价值取数编排：DB → 纯计算 → LLM 定参 → 前端 payload。

本层不产生投资结论：资产金额、股本、现价全部来自库内；LLM 只给各类资产的计入系数。
金额单位统一为元，前端再按需换算成亿元。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fundamental.analysis.graham_asset import BUCKET_LABELS, evaluate_graham_asset
from fundamental.config import load_settings
from fundamental.services.balance_breakdown import build_balance_view
from fundamental.services.fx import hkd_to_cny
from fundamental.services.narrative import estimate_asset_discounts
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

# 资产科目匹配名（按 build_balance_view 的展示名）；同组多科目相加。
_ASSET_NAMES: dict[str, tuple[str, ...]] = {
    "cash": ("现金及等价物", "现金及现金等价物", "货币资金"),
    "listed_equity": (
        "交易性金融资产（流动）", "指定以公允价值记账之金融资产（流动）",
        "指定以公允价值记账之金融资产（非流动）", "其他非流动金融资产", "可供出售投资",
    ),
    "associates_jv": ("联营公司权益", "合营公司权益", "长期股权投资"),
    "inventory": ("存货",),
    "fixed_assets": ("物业厂房及设备", "固定资产", "投资物业"),
}
_TOTAL_NAMES = {
    "total_assets": "总资产",
    "total_liabilities": "总负债",
    "minority_equity": "少数股东权益",
}


def _latest(values: Any) -> float | None:
    if not isinstance(values, (list, tuple)):
        return None
    for value in reversed(values):
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
    return None


def _stock_id(conn: Any, symbol: str) -> int | None:
    try:
        code, market = parse_symbol(symbol)
    except ValueError:
        return None
    return repository.get_stock_id(conn, code, market)


def _report_currency(conn: Any, stock_id: int, market: str) -> str:
    """按已抽取事实的实际列报币种判断（港股财报常以 CNY 列报，不能按上市地推断）。"""

    try:
        rows = repository.fetch_all(
            conn,
            "SELECT currency, COUNT(*) AS n FROM extracted_financial_items "
            "WHERE stock_id = ? AND currency IS NOT NULL GROUP BY currency ORDER BY n DESC",
            (stock_id,),
        )
    except Exception:  # noqa: BLE001 - 表结构变更时回退上市地口径
        rows = []
    rows = [dict(row) for row in rows]
    if rows and rows[0].get("currency"):
        return str(rows[0]["currency"])
    return "HKD" if market == "HK" else "CNY"


def _quote(conn: Any, stock_id: int) -> dict[str, Any]:
    row = repository.fetch_one(
        conn,
        "SELECT price, market_cap, fetched_at FROM snapshots "
        "WHERE stock_id = ? AND price IS NOT NULL ORDER BY fetched_at DESC LIMIT 1",
        (stock_id,),
    )
    if not row:
        row = repository.fetch_one(
            conn,
            "SELECT price, total_market_cap AS market_cap, trade_date AS fetched_at "
            "FROM valuations WHERE stock_id = ? AND price IS NOT NULL "
            "ORDER BY trade_date DESC LIMIT 1",
            (stock_id,),
        )
    return dict(row) if row else {}


def _shares(conn: Any, stock_id: int, price: float | None, market_cap: float | None) -> float | None:
    if price and market_cap and price > 0:
        return market_cap / price
    try:
        row = repository.fetch_one(
            conn, "SELECT total_shares FROM company_profile WHERE stock_id = ?", (stock_id,)
        )
    except Exception:  # noqa: BLE001 - profile 表可能不存在
        row = None
    if row and row.get("total_shares"):
        return float(row["total_shares"])
    return None


def _extract_assets(view: dict[str, Any]) -> dict[str, float | None]:
    latest: dict[str, float | None] = {}
    for section in (view.get("sections") or {}).values():
        for item in section.get("items") or []:
            name = str(item.get("name") or "")
            value = item.get("latest")
            if value is None and isinstance(item.get("values"), (list, tuple)):
                value = _latest(item["values"])
            if value is None:
                continue
            for key, names in _ASSET_NAMES.items():
                if name not in names:
                    continue
                latest[key] = (latest.get(key) or 0.0) + float(value)
                break
    totals = {
        t.get("name"): _latest(t.get("values"))
        for t in (view.get("totals") or [])
    }
    return {**latest, **{key: totals.get(name) for key, name in _TOTAL_NAMES.items()}}


def build_asset_value(symbols: list[str], refresh: bool = False) -> dict[str, Any]:
    """构建多标的资产法每股价值 payload。"""

    unique = list(dict.fromkeys(s.strip() for s in symbols if s and s.strip()))
    if not unique:
        return {"available": False, "symbols": [], "items": {}, "notes": ["未选择任何标的。"]}

    conn = db.init_db()
    notes: list[str] = []
    items: dict[str, Any] = {}
    known_names: dict[str, str] = {}
    facts_for_llm: dict[str, Any] = {}
    try:
        for symbol in unique:
            stock_id = _stock_id(conn, symbol)
            if stock_id is None:
                notes.append(f"{symbol}：库内无此标的，已跳过。")
                continue
            stock = repository.fetch_one(
                conn, "SELECT name, market FROM stocks WHERE id = ?", (stock_id,)
            )
            name = str((stock["name"] if stock else symbol) or symbol).replace(" ", "")
            known_names[symbol] = name
            market = str((stock["market"] if stock else "") or "")
            report_ccy = _report_currency(conn, stock_id, market)
            quote = _quote(conn, stock_id)
            price = quote.get("price")
            market_cap = quote.get("market_cap")
            shares = _shares(conn, stock_id, price, market_cap)

            try:
                view = build_balance_view(symbol)
            except Exception as exc:  # noqa: BLE001 - 单标的缺数不影响整页
                notes.append(f"{symbol}：资产负债表拆解失败（{type(exc).__name__}），资产法留空。")
                continue
            values = _extract_assets(view)
            period = str(
                view.get("current_period") or view.get("报告期") or ""
            )
            facts_for_llm[symbol] = {
                "name": name,
                "period": period,
                "assets_yi": {
                    BUCKET_LABELS[key]: round(values[key] / 1e8, 2)
                    for key in ("cash", "listed_equity", "associates_jv", "inventory", "fixed_assets")
                    if values.get(key) is not None
                },
            }

            # 港股行情 HKD、财报 CNY：把现价折算到财报币种后再算溢价，股本不受影响。
            price_in_report_ccy = price
            fx: dict[str, Any] | None = None
            if price is not None and market == "HK" and report_ccy == "CNY":
                fx = hkd_to_cny()
                if fx.get("rate"):
                    price_in_report_ccy = price * float(fx["rate"])

            assets = {
                key: values.get(key)
                for key in ("cash", "listed_equity", "associates_jv", "inventory", "fixed_assets")
            }
            computed = evaluate_graham_asset(
                assets=assets,
                total_assets=values.get("total_assets"),
                total_liabilities=values.get("total_liabilities"),
                minority_equity=values.get("minority_equity"),
                shares=shares,
                price=price_in_report_ccy,
                report_period=period,
                currency=report_ccy,
            )
            items[symbol] = {
                "name": name,
                "period": period,
                "currency": report_ccy,
                "quote_currency": "HKD" if market == "HK" else "CNY",
                "quote_time": quote.get("fetched_at"),
                "price": price,
                "price_in_report_ccy": price_in_report_ccy,
                "shares": shares,
                "fx": fx,
                "assets": assets,
                "values": values,
                "computed": computed,
            }
    finally:
        conn.close()

    discounts = estimate_asset_discounts(facts_for_llm, refresh=refresh)
    try:
        band = float(load_settings().get("valuation.asset_value.scenario_band", 0.10))
    except (TypeError, ValueError):
        band = 0.10

    for symbol, item in items.items():
        entry = discounts.get(symbol) or {}
        values = item["values"]
        item["discounts"] = entry
        item["computed"] = evaluate_graham_asset(
            assets=item["assets"],
            total_assets=values.get("total_assets"),
            total_liabilities=values.get("total_liabilities"),
            minority_equity=values.get("minority_equity"),
            shares=item["shares"],
            price=item["price_in_report_ccy"],
            retention=entry.get("rates"),
            scenario_band=band,
            report_period=item["period"],
            currency=item["currency"],
        )

    notes.append(
        "每股资产价值 =（现金 + 上市股权×系数 + 联营合营×系数 + 存货×系数 + 固定资产×系数 "
        "+ 其他资产残差×系数 − 总负债 − 少数股东权益）/ 总股本；这是调整后净资产（烟蒂式资产下限），"
        "不是 DCF 内在价值，不为成长付钱。"
    )
    notes.append("系数由 LLM 按资产质地给定、代码钳制到配置边界；模型不可用时回退代码默认值并标注来源。")
    notes.append("其他资产为官方总资产减去已取明细后的残差，折前账面合计恒等于总资产；缺失科目并入残差按更重折扣处理。")
    notes.append("负债与少数股东权益按账面刚性扣减、不打折；股本由市值÷现价反推，可能与最新公告股本有差异。")

    return {
        "available": bool(items),
        "symbols": list(items),
        "known_names": known_names,
        "items": items,
        "notes": notes,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
