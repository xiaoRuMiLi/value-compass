"""当期财报全文审计：分段无差别抽取所有解释性内容，供三表分组解读共享。

与 _report_digest（按 focus 定向抽）互补：
* digest 回答「关注科目公司怎么说」；
* 本模块回答「整份财报里到底说了什么，尤其是被淡化的不利信息」。

同一 (标的, 期次) 全表共用一份审计结果，三个表的解读都消费它，
避免每个表各抽一遍、口径不一致。原文指纹变化或审计版本升级自动重读。
"""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from fundamental.models import ChatMessage
from fundamental.services.llm import chat_json, has_live_llm
from fundamental.storage import db, repository
from fundamental.utils.logging import get_logger
from fundamental.utils.prompts import load_prompt

from ._common import _max_tokens, _now
from ._quality import excerpt_quality
from ._report_digest import _doc_fingerprint, _select_documents
from ._report_mining import _quote_verified, split_report

_logger = get_logger(__name__)

_AUDIT_VERSION = 1
_JSON_RETRY = "上次输出不是合法 JSON 对象。只输出一个 JSON 对象，不要任何解释文字。"
_MAX_WORKERS = 6
_MAX_EXCERPTS = 40  # 全文审计允许更多条目：宁可上下文长一点，也不漏掉不利信息
_MAX_SUMMARIES = 20
_EXCERPT_CHARS = 500
_STANCES = {"positive", "negative", "neutral", "forward"}


def _map_segment(
    segment: dict[str, str], meta: dict[str, str], system: str
) -> dict[str, Any]:
    """单段全量抽取；失败显式记账，不静默当成无发现。"""
    payload = {
        "section": segment["section"], "text": segment["text"], "document": meta,
    }
    empty: dict[str, Any] = {
        "summary": "", "excerpts": [], "section": segment["section"], **meta,
    }
    messages = [
        ChatMessage("system", system),
        ChatMessage("user", json.dumps(payload, ensure_ascii=False)),
    ]
    try:
        try:
            raw = chat_json(messages, max_tokens=_max_tokens("report_full_audit", 2400))
        except Exception:  # noqa: BLE001 - 与 digest 一致，重试一次
            raw = chat_json(
                messages + [ChatMessage("user", _JSON_RETRY)],
                temperature=0,
                max_tokens=_max_tokens("report_full_audit", 2400),
            )
        if not isinstance(raw, dict):
            raise ValueError("返回内容不是 JSON 对象")

        excerpts: list[dict[str, str]] = []
        for item in (raw.get("excerpts") or [])[:12]:
            if not isinstance(item, dict):
                continue
            quote = str(item.get("quote") or "").strip()
            if not quote:
                continue
            stance = str(item.get("stance") or "neutral").strip().lower()
            excerpts.append({
                "原文": quote[:_EXCERPT_CHARS],
                "章节": str(item.get("section") or segment["section"])[:60],
                "科目": str(item.get("topic") or "")[:60],
                "立场": stance if stance in _STANCES else "neutral",
                "说明": str(item.get("why") or "")[:80],
                "报告期": meta.get("report_label", ""),
                "来源": meta.get("source", ""),
            })
        return {
            "summary": str(raw.get("summary") or "").strip()[:350],
            "excerpts": excerpts,
            "section": segment["section"],
            **meta,
        }
    except Exception as exc:  # noqa: BLE001
        _logger.warning("财报全文审计分段抽取失败 %s: %s", segment["section"], exc)
        return {**empty, "parse_failed": True, "failure": str(exc)[:160]}


def _dedup(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for row in rows:
        value = str(row.get(key) or "").strip()
        if not value or value[:80] in seen:
            continue
        seen.add(value[:80])
        result.append(row)
    return result


def ensure_full_audit(
    symbol: str,
    period: str,
    *,
    refresh: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """确保该 (标的, 期次) 有全文审计结果，返回给三表解读共享。

    用 report_digest 表存储，focus_key 用固定的 "__full_audit__"，
    version 与本模块版本绑定；原文指纹或版本变化都会重读。
    """
    fkey = hashlib.sha1(b"__full_audit__").hexdigest()[:10]
    conn = db.init_db(db_path)
    try:
        cached = repository.get_report_digest(conn, symbol, period, fkey)
    finally:
        conn.close()

    selected = _select_documents(symbol, period, db_path)
    if not selected:
        return {
            "available": False, "reason": "该报告期财报原文未归档，无法全文审计。",
            "报告期": period, "要点": [], "原文摘录": [], "分段数": 0,
        }

    fingerprint = _doc_fingerprint([(path, raw) for _, path, raw in selected])
    if (
        cached and not refresh
        and cached["version"] == _AUDIT_VERSION
        and cached["doc_fingerprint"] == fingerprint
    ):
        return dict(cached["payload"], cached=True, available=True)

    if not has_live_llm():
        return {
            "available": False, "reason": "模型不可用，无法全文审计。",
            "报告期": period, "要点": [], "原文摘录": [], "分段数": 0,
        }

    try:
        system = load_prompt("report_full_audit")
    except FileNotFoundError:
        return {
            "available": False, "reason": "全文审计提示词缺失。",
            "报告期": period, "要点": [], "原文摘录": [], "分段数": 0,
        }

    tagged: list[tuple[dict[str, str], dict[str, str]]] = []
    for doc, path, raw in selected:
        meta = {
            "source": str(doc.get("title") or path.name),
            "period": str(doc.get("period") or ""),
            "report_label": str(doc.get("period") or "")
            + ("年报" if doc.get("doc_type") == "annual_report" else ""),
            "doc_type": str(doc.get("doc_type") or ""),
        }
        for segment in split_report(raw):
            tagged.append((segment, meta))
    if not tagged:
        return {
            "available": False, "reason": "当期财报原文为空或无法分段。",
            "报告期": period, "要点": [], "原文摘录": [], "分段数": 0,
        }

    results: list[dict[str, Any]] = []
    workers = max(1, min(_MAX_WORKERS, len(tagged)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_map_segment, seg, meta, system) for seg, meta in tagged]
        for future in as_completed(futures):
            results.append(future.result())

    # 逐字核验：改写/编造的引文一律剔除。
    raw_texts = [raw for _, _, raw in selected]
    excerpts: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for res in results:
        for item in res.get("excerpts") or []:
            quote = str(item.get("原文") or "")
            if not any(_quote_verified(quote, raw) for raw in raw_texts):
                _logger.warning("全文审计引文未通过逐字核验，已剔除：%s", quote[:40])
                continue
            excerpts.append(item)
        summary = str(res.get("summary") or "").strip()
        if summary:
            summaries.append({
                "报告期": str(res.get("report_label") or ""),
                "章节": str(res.get("section") or ""),
                "内容": summary,
            })
    excerpts = _dedup(excerpts, "原文")
    # 不利/前瞻内容优先，再按信息密度；纯数字行沉底。
    stance_rank = {"negative": 0, "forward": 1, "positive": 2, "neutral": 3}
    excerpts.sort(
        key=lambda row: (
            stance_rank.get(str(row.get("立场") or "neutral"), 4),
            -excerpt_quality(str(row.get("原文") or "")),
        )
    )
    excerpts = excerpts[:_MAX_EXCERPTS]
    summaries = _dedup(summaries, "内容")[:_MAX_SUMMARIES]

    payload: dict[str, Any] = {
        "报告期": period,
        "要点": summaries,
        "原文摘录": excerpts,
        "分段数": len(tagged),
        "失败分段数": sum(1 for res in results if res.get("parse_failed")),
        "立场分布": {
            stance: sum(1 for row in excerpts if row.get("立场") == stance)
            for stance in ("negative", "forward", "positive", "neutral")
        },
        "来源": [str(doc.get("title") or path.name) for doc, path, _ in selected],
        "生成时间": _now(),
    }
    conn = db.init_db(db_path)
    try:
        repository.save_report_digest(
            conn,
            symbol=symbol,
            period=period,
            focus_key=fkey,
            doc_fingerprint=fingerprint,
            version=_AUDIT_VERSION,
            payload=payload,
            summary="；".join(row["内容"][:80] for row in summaries[:3]),
            segment_count=len(tagged),
            failed_segments=payload["失败分段数"],
            generated_at=payload["生成时间"],
        )
        conn.commit()
    finally:
        conn.close()
    return dict(payload, cached=False, available=True)
