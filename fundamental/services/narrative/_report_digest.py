"""当期财报要点库：指标解释页按需全读财报 → 按科目定向抽取 → 落库复用。

与体检页的通读缓存完全解耦：本模块自己从 documents 表选当期原文、自己分段、
自己调模型抽取，结果写进 report_digest 表。后续同一 (标的, 期次, 关注科目)
直接读库，不要求体检页运行过，也不要求任何文件缓存存在。

原文更新（路径/大小/修改时间变化）或关注科目变化会让指纹失效并重读；
原文未归档时如实返回 unavailable，不拿其他期次顶替，不臆造引文。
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
from fundamental.utils import paths
from fundamental.utils.logging import get_logger
from fundamental.utils.pdf import is_garbled_text
from fundamental.utils.prompts import load_prompt

from ._common import _max_tokens, _now
from ._evidence import (
    _doc_period_key,
    _load_documents,
    _pick_documents,
    _target_period_key,
    _text_path,
)
from ._quality import excerpt_quality, is_numeric_quote
from ._report_mining import _quote_verified, split_report

_logger = get_logger(__name__)

# 抽取口径升级时递增，让旧要点自动重读
# v2: 引文按信息密度排序，公司原因说明优先于裸数字表格行
_DIGEST_VERSION = 2
_DIGEST_QUOTE_CHARS = 320
_DIGEST_SUMMARY_CHARS = 320
_MAX_EXCERPTS = 12
_MAX_SUMMARIES = 10
_MAX_WORKERS = 6
_JSON_RETRY = "上次输出不是合法 JSON 对象。只输出一个 JSON 对象，不要任何解释文字。"


def focus_key(focus: list[str]) -> str:
    """关注科目集合的指纹；顺序无关，同一组科目复用同一份要点。"""
    normalized = sorted({str(item).strip() for item in focus if str(item).strip()})
    raw = json.dumps(normalized, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def _doc_fingerprint(items: list[tuple[Path, str]]) -> str:
    """原文指纹：路径 + 大小 + 修改时间 + 正文摘要，任一变化都要重读。"""
    parts: list[list[Any]] = []
    for path, text in items:
        try:
            stat = path.stat()
            meta = [stat.st_size, stat.st_mtime_ns]
        except OSError:
            meta = [0, 0]
        parts.append([str(path), *meta, len(text), text[:800]])
    blob = json.dumps(parts, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _select_documents(symbol: str, period: str, db_path: Path | None) -> list[tuple[dict[str, Any], Path, str]]:
    """自行选取与该报告期同期的原文；不读任何体检页缓存。"""
    docs = _load_documents(symbol, db_path)
    if not docs:
        return []
    target_year, target_quarter = _target_period_key(period)
    year = str(target_year) if target_year else None
    selected: list[tuple[dict[str, Any], Path, str]] = []
    for doc in _pick_documents(docs, year, period):
        # _pick_documents 为关键词检索设计了「无同年文档则回退最近」的行为；
        # 要点库必须严格同期，否则拿 2023 年报解释 2022 会造成期次错配。
        doc_year, doc_quarter = _doc_period_key(doc)
        if doc_year != target_year:
            continue
        if target_quarter is not None and doc_quarter not in (target_quarter, 4):
            continue
        path = _text_path(doc)
        if path is None:
            continue
        try:
            raw = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            _logger.warning("读取财报原文失败 %s: %s", path, exc)
            continue
        if is_garbled_text(raw):
            _logger.warning("跳过 CID 乱码财报文本 %s", path)
            continue
        selected.append((doc, path, raw))
    return selected


def _map_segment(
    segment: dict[str, str],
    focus: list[str],
    meta: dict[str, str],
    system: str,
) -> dict[str, Any]:
    """单段按科目定向抽取；失败显式记账，不静默当成无发现。"""
    payload = {
        "section": segment["section"],
        "text": segment["text"],
        "focus": focus,
        "document": meta,
    }
    empty: dict[str, Any] = {
        "summary": "", "excerpts": [], "section": segment["section"], **meta,
    }
    try:
        messages = [
            ChatMessage("system", system),
            ChatMessage("user", json.dumps(payload, ensure_ascii=False)),
        ]
        try:
            raw = chat_json(messages, max_tokens=_max_tokens("report_digest", 1400))
        except Exception:  # noqa: BLE001 - 与 report_mining 一致，重试一次
            raw = chat_json(
                messages + [ChatMessage("user", _JSON_RETRY)],
                temperature=0,
                max_tokens=_max_tokens("report_digest", 1400),
            )
        if not isinstance(raw, dict):
            raise ValueError("返回内容不是 JSON 对象")

        excerpts: list[dict[str, str]] = []
        for item in (raw.get("excerpts") or [])[:8]:
            if not isinstance(item, dict):
                continue
            quote = str(item.get("quote") or "").strip()
            if not quote:
                continue
            excerpts.append({
                "原文": quote[:_DIGEST_QUOTE_CHARS],
                "章节": str(item.get("section") or segment["section"])[:60],
                "关联科目": str(item.get("why") or "")[:60],
                "报告期": meta.get("report_label", ""),
                "来源": meta.get("source", ""),
            })
        return {
            "summary": str(raw.get("summary") or "").strip()[:_DIGEST_SUMMARY_CHARS],
            "excerpts": excerpts,
            "section": segment["section"],
            **meta,
        }
    except Exception as exc:  # noqa: BLE001
        _logger.warning("财报要点分段抽取失败 %s: %s", segment["section"], exc)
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


def _rank_excerpts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """公司原因说明优先、裸数字表格行沉底。

    只影响顺序不影响取舍：_MAX_EXCERPTS 截断前先排序，避免季报里成片的
    「科目名 + 数字」占满名额，把年报/附注里带「主要系…」的实质解释挤掉。
    同分时保留原始顺序（分段遍历顺序），不引入额外随机性。
    """
    ranked = sorted(
        enumerate(rows),
        key=lambda pair: (
            -excerpt_quality(str(pair[1].get("原文") or "")),
            is_numeric_quote(str(pair[1].get("原文") or "")),
            pair[0],
        ),
    )
    return [row for _, row in ranked]


def ensure_report_digest(
    symbol: str,
    period: str,
    focus: list[str],
    *,
    refresh: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """确保该 (标的, 期次, 关注科目) 有可用的当期财报要点，返回给指标解释。

    命中库且指纹一致则直接返回（不调模型、不读文件缓存）；否则全读当期原文、
    按科目抽取后落库。原文未归档或模型不可用返回 unavailable，不伪造证据。
    """
    cleaned = sorted({str(item).strip() for item in focus if str(item).strip()})
    fkey = focus_key(cleaned)
    conn = db.init_db(db_path)
    try:
        cached = repository.get_report_digest(conn, symbol, period, fkey)
    finally:
        conn.close()

    selected = _select_documents(symbol, period, db_path)
    if not selected:
        return {
            "available": False,
            "cached": False,
            "reason": "该报告期财报原文未归档，无法按需全读；不会用其他期次顶替。",
            "报告期": period,
            "关注科目": cleaned,
            "要点": [],
            "原文引文": [],
        }

    fingerprint = _doc_fingerprint([(path, raw) for _, path, raw in selected])
    if (
        cached
        and not refresh
        and cached["version"] == _DIGEST_VERSION
        and cached["doc_fingerprint"] == fingerprint
    ):
        return dict(cached["payload"], cached=True, available=True)

    if not has_live_llm():
        return {
            "available": False,
            "cached": False,
            "reason": "模型不可用，无法按要求全读当期财报要点。",
            "报告期": period,
            "关注科目": cleaned,
            "要点": [],
            "原文引文": [],
        }

    try:
        system = load_prompt("report_digest")
    except FileNotFoundError:
        return {
            "available": False, "cached": False, "reason": "要点抽取提示词缺失。",
            "报告期": period, "关注科目": cleaned, "要点": [], "原文引文": [],
        }

    tagged: list[tuple[dict[str, str], dict[str, str]]] = []
    for doc, path, raw in selected:
        meta = {
            "source": str(doc.get("title") or path.name),
            "period": str(doc.get("period") or ""),
            "report_label": str(doc.get("period") or "") + ("年报" if doc.get("doc_type") == "annual_report" else ""),
            "doc_type": str(doc.get("doc_type") or ""),
        }
        for segment in split_report(raw):
            tagged.append((segment, meta))
    if not tagged:
        return {
            "available": False, "cached": False, "reason": "当期财报原文为空或无法分段。",
            "报告期": period, "关注科目": cleaned, "要点": [], "原文引文": [],
        }

    results: list[dict[str, Any]] = []
    workers = max(1, min(_MAX_WORKERS, len(tagged)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_map_segment, seg, cleaned, meta, system) for seg, meta in tagged]
        for future in as_completed(futures):
            results.append(future.result())

    # 逐字核验：改写过或模型编造的引文一律剔除；只要能在当期任一份原文里定位即可
    raw_texts = [raw for _, _, raw in selected]
    excerpts: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for res in results:
        for item in res.get("excerpts") or []:
            quote = str(item.get("原文") or "")
            if not any(_quote_verified(quote, raw) for raw in raw_texts):
                _logger.warning("财报要点引文未通过逐字核验，已剔除：%s", quote[:40])
                continue
            excerpts.append(item)
        summary = str(res.get("summary") or "").strip()
        if summary:
            summaries.append({
                "报告期": str(res.get("report_label") or ""),
                "章节": str(res.get("section") or ""),
                "内容": summary,
            })
    excerpts = _rank_excerpts(_dedup(excerpts, "原文"))[:_MAX_EXCERPTS]
    summaries = _dedup(summaries, "内容")[:_MAX_SUMMARIES]

    payload: dict[str, Any] = {
        "报告期": period,
        "关注科目": cleaned,
        "要点": summaries,
        "原文引文": excerpts,
        "分段数": len(tagged),
        "失败分段数": sum(1 for res in results if res.get("parse_failed")),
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
            version=_DIGEST_VERSION,
            payload=payload,
            summary="；".join(row["内容"][:80] for row in summaries[:3]),
            segment_count=len(tagged),
            failed_segments=payload["失败分段数"],
            generated_at=payload["生成时间"],
        )
        conn.commit()  # 不 commit 会回滚，之前补 K 线踩过这个坑
    finally:
        conn.close()
    return dict(payload, cached=False, available=True)
