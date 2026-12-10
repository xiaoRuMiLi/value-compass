"""从财报/公告 PDF 原文抽取「分红计划 / 回购注销 / 股东回报承诺」段落。

设计原则（数据铁律）：
- 只抽原文句子，不改写、不概括、不推算；空白做了规范化（PDF 断行）但语义不变。
- 每条都带来源 URL、期间、原文 quote；抽不到就返回空列表，绝不编造承诺。
- 「未来承诺」与「已实施历史」分开：只有含未来时态/规划/预案的才标 kind=commitment，
  已实施的历史分红标 kind=observed，供 LLM 区分。
"""

from __future__ import annotations

import re
from typing import Any

# 段落级关键词：命中后整段作为候选（财报段落一般完整表达一个政策/预案）
_RE_DIST = re.compile(r"利润分配(?:预案|政策|方案)|现金分红(?:政策|比例|金额|情况)|股东回报规划|分红回报规划|未来三年|分配预案")
_RE_BB = re.compile(r"回购(?:公司)?股份|回购注销|用于注销|减少注册资本|拟回购|回购金额")
# 未来/承诺时态词
_RE_FUTURE = re.compile(r"拟|计划|预案|规划|未来|将|预计|承诺|拟提交|尚需")


def _clean(text: str) -> str:
    """规范化 PDF 文本：统一空白与断行，保留中文语义。"""
    text = text.replace("\u3000", " ").replace("\x0c", " ")
    # PDF 断行：中文之间的换行直接连接，英文/数字之间保留空格
    text = re.sub(r"(?<=[\u4e00-\u9fff])\n(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n+", "\n", text)
    return text.strip()


def _sentences(text: str) -> list[str]:
    # 句子级切分：财报一段常混入多个小节（股权结构、质押等），按段抽取会把噪声带进来。
    # 按句切分后只保留命中回报关键词的句子，边界更干净。
    parts = re.split(r"(?<=[。！？])", text)
    return [p.strip() for p in parts if 12 <= len(p.strip()) <= 500]


_NOISE = re.compile(
    r"重要提示|目录和释义|保证年度报告内容|审阅|审计报告|目录\s|第一节|第二节|"
    r"触达全球|国家和地区|薪酬绩效|五大洲|质押股份数量占|法人股东名称|法定代表人|"
    r"适用\s*□不适用|过户情况|批准情况|股份变动的原因"
)


def extract_commitments(text: str) -> list[dict[str, Any]]:
    """从财报全文中抽取与股东回报相关的原文段落。

    Returns:
        list of dict: {metric, kind, quote}；metric 是短标签，kind 为 commitment/observed。
    """
    clean = _clean(text)
    sents = _sentences(clean)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, sent in enumerate(sents):
        is_dist = bool(_RE_DIST.search(sent))
        is_bb = bool(_RE_BB.search(sent))
        if not (is_dist or is_bb):
            continue
        # 过滤噪声句：重要提示/目录/股权结构表/审计意见等。
        if _NOISE.search(sent) or sent.startswith("前10"):
            continue
        # 要求句中含实义回报信息：金额/比例/股数/期限/用途，排除泛泛而谈的定义句。
        substantive = re.search(r"\d|元|股|%|比例|不低于|不超过|每10股|每10 股", sent)
        if not substantive:
            continue
        # 带上前一句作为语境（如「经董事会决议…」），但不超过 500 字
        ctx = sent
        if i > 0 and len(sents[i - 1]) <= 200 and not _NOISE.search(sents[i - 1]):
            combined = sents[i - 1] + sent
            if len(combined) <= 500:
                ctx = combined
        key = re.sub(r"\s+", "", ctx)[:120]
        if key in seen:
            continue
        seen.add(key)
        kind = "commitment" if _RE_FUTURE.search(ctx) else "observed"
        metric = ("现金分红政策与预案" if is_dist else "回购注销安排")
        out.append({"metric": metric, "kind": kind, "quote": ctx})
        if len(out) >= 8:  # 防止把整份年报塞进全文
            break
    return out
