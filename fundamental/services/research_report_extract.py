"""第二条研究数据链路：LLM 从归档财报原文中抽取产品/生意/竞争/行业事实。

与「互联网结构化采集」（collect_research.py）并行，二者分 topic 存储、互不覆盖：
- 外部源 → topic=business_model 等，值来自第三方，带 URL/级别。
- 本链路 → topic=report_extracted，值来自公司财报原文，每条带逐字引文 + 可信度。

可靠性设计（对齐项目铁律）：
1. 引文逐字核验：模型给的 quote 必须能在归档原文中忽略空白后原样定位，否则剔除。
2. claim 数字校验：claim 中出现的阿拉伯数字若不在 quote 中，剔除（防幻觉造数）。
3. 不入假 0：抽不到就返回空，不写占位值。
4. 可复算缓存：按「版本 + 文档指纹 + 分段数」失效；失败降级为空结构，不阻断研究页。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fundamental.config import load_settings
from fundamental.models import ChatMessage
from fundamental.services.llm import chat_json, has_live_llm
from fundamental.services.narrative._report_mining import _quote_verified, split_report
from fundamental.utils import paths
from fundamental.utils.logging import get_logger
from fundamental.utils.prompts import load_prompt

_logger = get_logger(__name__)

_VERSION = 1
_TOPIC = "report_extracted"
_ALLOWED_DIMENSIONS = {
    "business_model", "product_mix", "ecosystem", "channel", "tech_patent",
    "competition", "industry_trend", "policy", "geography",
}
_CONFIDENCE_RANK = {"high": 3, "medium-high": 2, "medium": 1}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _archive_docs(symbol: str) -> list[dict[str, Any]]:
    """从 documents 表取该标的已归档、有 txt 的年报。

    产品/生意/竞争/行业的事实几乎都在年报的管理层讨论与分析（MD&A）里，
    季报主要是财务附注，抽不到产业信息。因此只取 annual_report，按报告期倒序。
    """
    from fundamental.storage import db, repository
    from fundamental.utils.symbols import parse_symbol

    code, market = parse_symbol(symbol)
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            return []
        rows = repository.fetch_all(
            conn,
            "SELECT id, doc_type, period, title, source_url, local_path "
            "FROM documents WHERE stock_id = ? AND doc_type = 'annual_report' "
            "ORDER BY period DESC, id DESC",
            (stock_id,),
        )
    finally:
        conn.close()

    out: list[dict[str, Any]] = []
    for row in rows:
        local = row["local_path"]
        if not local:
            continue
        txt = Path(local).with_suffix(".txt")
        if not txt.is_file():
            continue
        out.append({
            "doc_id": row["id"], "doc_type": row["doc_type"],
            "period": row["period"], "title": row["title"],
            "source_url": row["source_url"] or "", "txt_path": txt,
        })
    return out


def _fingerprint(docs: list[dict[str, Any]]) -> str:
    import hashlib
    parts = [f"{d['doc_id']}:{d['txt_path'].stat().st_size}" for d in docs]
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _cache_path(code: str) -> Path:
    directory = paths.cache_dir() / "research_report_extract"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{code}.json"


def _claim_numbers_in_quote(claim: str, quote: str) -> bool:
    """claim 里的阿拉伯数字必须都能在 quote 中找到，否则视为模型造数。"""
    numbers = re.findall(r"\d[\d,.]*", claim or "")
    if not numbers:
        return True
    quote_flat = re.sub(r"\s+", "", quote or "")
    for number in numbers:
        # 允许千分位差异：去掉逗号后比较
        if number.replace(",", "") not in quote_flat.replace(",", ""):
            return False
    return True


def _extract_one_segment(segment: dict[str, str], doc: dict[str, Any], symbol: str) -> list[dict[str, Any]]:
    """对单段调用 LLM 抽取；返回经核验的事实列表。"""
    system = load_prompt("research_report_extract")
    header = (
        f"公司：{symbol}\n"
        f"报告期：{doc['period']}\n"
        f"报告类型：{doc['doc_type']}\n"
        f"报告标题：{doc['title']}\n"
        f"来源章节：{segment.get('section', '')}\n"
    )
    messages = [
        ChatMessage("system", system),
        ChatMessage("user", header + "\n【原文分段】\n" + segment["text"]),
    ]
    try:
        # 年报段落抽取常返回 10+ 条带引文事实，输出可达 7~8k 字符；
        # max_tokens 太小会截断 JSON 导致整段作废，给足预算（见 ERR 兜底）。
        result = chat_json(messages, temperature=0.1, max_tokens=4096)
    except Exception as exc:  # LlmError / LlmConfigError / 网络异常统一降级
        _logger.warning("研报抽取 LLM 调用失败（doc=%s seg=%s）: %s",
                        doc["doc_id"], segment["index"], exc)
        return []

    if not isinstance(result, dict):
        return []
    raw_facts = result.get("facts")
    if not isinstance(raw_facts, list):
        return []

    accepted: list[dict[str, Any]] = []
    for item in raw_facts:
        if not isinstance(item, dict):
            continue
        dimension = str(item.get("dimension", "")).strip()
        claim = str(item.get("claim", "")).strip()
        quote = str(item.get("quote", "")).strip()
        confidence = str(item.get("confidence", "medium")).strip().lower()
        if confidence not in _CONFIDENCE_RANK:
            confidence = "medium"
        if dimension not in _ALLOWED_DIMENSIONS or not claim or not quote:
            continue
        # 闸 1：引文逐字核验（忽略空白）
        if not _quote_verified(quote, segment["text"]):
            _logger.info("剔除未核验引文（doc=%s seg=%s dim=%s）",
                         doc["doc_id"], segment["index"], dimension)
            continue
        # 闸 2：claim 数字必须来自引文
        if not _claim_numbers_in_quote(claim, quote):
            _logger.info("剔除 claim 数字不在引文（doc=%s dim=%s）", doc["doc_id"], dimension)
            continue
        accepted.append({
            "dimension": dimension,
            "claim": claim,
            "quote": quote,
            "confidence": confidence,
            "reason": str(item.get("reason", "")).strip(),
            "period": doc["period"],
            "doc_type": doc["doc_type"],
            "doc_title": doc["title"],
            "source_url": doc["source_url"],
            "section": segment.get("section", ""),
        })
    return accepted


def extract_report_facts(
    symbol: str,
    *,
    max_docs: int = 3,
    segment_chars: int = 12000,
    force: bool = False,
) -> dict[str, Any]:
    """主入口：从最近 N 份归档年报抽取事实，返回可落盘的结果字典。

    max_docs 默认 3（最近 3 个报告期），足够覆盖产品/竞争/趋势的演变，
    同时控制 LLM 调用量与上下文预算。
    """
    code, _market = symbol.split(".")[0], symbol.split(".")[-1]
    docs = _archive_docs(symbol)[:max_docs]
    result: dict[str, Any] = {
        "topic": _TOPIC,
        "symbol": symbol,
        "captured_at": _now(),
        "version": _VERSION,
        "method": "LLM 从归档财报原文抽取 + 逐字引文核验 + claim 数字校验",
        "docs": [{"period": d["period"], "title": d["title"], "doc_type": d["doc_type"]} for d in docs],
        "facts": [],
        "available": False,
    }
    if not docs:
        result["note"] = "该标的暂无归档财报原文，无法抽取。先用 agent 归档年报后再运行。"
        return result
    if not has_live_llm():
        result["note"] = "当前为 mock/离线模型，未做真实抽取；配置 LLM 后重跑。"
        return result

    cache = _cache_path(code)
    fingerprint = _fingerprint(docs)
    if not force and cache.exists():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            if cached.get("version") == _VERSION and cached.get("fingerprint") == fingerprint:
                cached["from_cache"] = True
                return cached
        except (OSError, json.JSONDecodeError):
            pass

    all_facts: list[dict[str, Any]] = []
    for doc in docs:
        raw = doc["txt_path"].read_text(encoding="utf-8", errors="ignore")
        segments = split_report(raw, segment_chars)
        for segment in segments:
            # 跳过纯表格/目录类无正文分段，节省调用
            if len(re.sub(r"\s+", "", segment["text"])) < 120:
                continue
            all_facts.extend(_extract_one_segment(segment, doc, symbol))

    # 去重：同 dimension + claim 只保留可信度最高的一条
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    for fact in all_facts:
        key = (fact["dimension"], re.sub(r"\s+", "", fact["claim"]))
        if key not in dedup or _CONFIDENCE_RANK[fact["confidence"]] > _CONFIDENCE_RANK[dedup[key]["confidence"]]:
            dedup[key] = fact
    facts = sorted(dedup.values(), key=lambda f: (f["period"], f["dimension"]), reverse=True)

    result["facts"] = facts
    result["available"] = True
    result["fingerprint"] = fingerprint
    result["counts"] = {
        dim: sum(1 for f in facts if f["dimension"] == dim)
        for dim in sorted(_ALLOWED_DIMENSIONS)
    }
    cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def load_cached(symbol: str) -> dict[str, Any] | None:
    """研究页读取已抽取结果（不触发 LLM）；无缓存返回 None。"""
    code = symbol.split(".")[0]
    cache = _cache_path(code)
    if not cache.exists():
        return None
    try:
        return json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
