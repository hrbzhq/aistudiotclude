"""图谱式事实关联校验：不只查「这个词有没有」，还查「这件事对不对得上」。

`factcheck` 解决的是词级问题：正文里的 486 万元在素材里出现过吗？
但标书里更隐蔽的错误是**张冠李戴**——金额、证书编号、日期都是真的，
却被安到了错误的主体头上，例如：

    素材：甲公司  证书编号 D234011998071  有效期至 2026-10-20
          乙公司  证书编号 D234011998099
    正文：乙公司持有证书 D234011998071，有效期至 2026 年 10 月 20 日

词级校验全部通过（每个数字都真实存在），但整句话是编的。

做法：把「主体 + 事实」当作一条边（轻量图结构），对语料和正文用**同一套**规则抽取：

- 主体：句内出现的机构名；句内没有则继承同段上文的主体
- 事实：金额 / 日期 / 证书编号 / 百分比
- 判定：主体与事实**各自**都在语料出现过，但两者在语料里**从未同时出现** → 关联不成立

三个刻意的保守设计（宁可漏报，不制造噪音）：
1. 「我方」「我公司」「投标人」这类代词不算主体 —— 标书里大量使用，且无法与语料主体对齐
2. 主体本身在语料中没出现过 → 视为新主体，不判错配（可能是子公司、简称）
3. 只有「主体 ✓ + 事实 ✓ + 共现 ✗」才判，这是语义上最确定的错配形态

不引入图数据库：语料量级（十 MB 以内）用内存集合足够，且这样零依赖。
"""

from __future__ import annotations

import re
from functools import lru_cache

from .factcheck import FACT_PATTERNS, PLACEHOLDER_RE, norm

# 机构名后缀。刻意不含「中心/站」等易误伤的词，聚焦公司、院所、学校
_ORG_TAIL = r"(?:有限责任公司|股份有限公司|有限公司|集团|研究院|设计院|事务所|大学|学院)"
_ORG_RE = re.compile(rf"[\u4e00-\u9fa5A-Za-z0-9（）()·]{{2,20}}?{_ORG_TAIL}")

# 常见引导词，需要从匹配结果前面剥掉，否则会得到「本项目由北京…有限公司」
_LEAD_RE = re.compile(
    r"^(?:本项目|该项目|本工程|该工程|招标人|采购人|投标人|中标人|甲方|乙方|"
    r"由|经|与|和|及|为|在|向|对|是|系)+"
)

# 代词性主体：不参与关联判定
_PRONOUNS = {"我公司", "我方", "本公司", "投标人", "投标单位", "本单位", "中标人", "供应商", "公司"}

_SENT_SPLIT = re.compile(r"[。！？；\n]")


def split_sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENT_SPLIT.split(text or "") if part.strip()]


def orgs_in(sentence: str) -> list[str]:
    """抽取句内机构名（已剥引导词、去代词）。"""
    names: list[str] = []
    for match in _ORG_RE.finditer(sentence or ""):
        name = _LEAD_RE.sub("", match.group().strip())
        if len(name) < 4 or name in _PRONOUNS:
            continue
        if name not in names:
            names.append(name)
    return names


def bindings(text: str) -> list[dict]:
    """把正文里的事实绑定到主体上。主体按「句内优先、同段继承」规则确定。"""
    cleaned = PLACEHOLDER_RE.sub("", text or "")
    items: list[dict] = []

    for paragraph in cleaned.split("\n"):
        carried = ""
        for sentence in split_sentences(paragraph):
            names = orgs_in(sentence)
            if names:
                carried = names[0]
            subject = names[0] if names else carried
            for label, pattern in FACT_PATTERNS.items():
                for match in pattern.finditer(sentence):
                    items.append({"type": label, "value": match.group(), "subject": subject})
    return items


@lru_cache(maxsize=4)
def _build(corpus: str) -> tuple[frozenset[str], frozenset[tuple[str, str]]]:
    """从语料构建「主体集合」与「(主体, 事实) 共现边集合」。按语料内容缓存。"""
    orgs: set[str] = set()
    edges: set[tuple[str, str]] = set()

    for paragraph in (corpus or "").split("\n"):
        carried = ""
        for sentence in split_sentences(paragraph):
            names = orgs_in(sentence)
            if names:
                carried = names[0]
            subject = names[0] if names else carried
            if not subject:
                continue
            orgs.add(norm(subject))
            for _label, pattern in FACT_PATTERNS.items():
                for match in pattern.finditer(sentence):
                    edges.add((norm(subject), norm(match.group())))

    return frozenset(orgs), frozenset(edges)


def mismatches(text: str, corpus: str) -> list[dict]:
    """找出「主体与事实都在素材里，但从未一起出现」的关联错误。"""
    corpus_orgs, corpus_edges = _build(corpus)
    corpus_tokens = {token for _org, token in corpus_edges}

    found: list[dict] = []
    seen: set[tuple[str, str, str]] = set()

    for item in bindings(text):
        subject = item["subject"]
        token = norm(item["value"])
        if not subject or len(token) < 3:
            continue
        # 事实在语料中不存在 → 属于词级问题，交给 factcheck 处理
        if token not in corpus_tokens:
            continue
        # 主体未在语料出现 → 视为新主体，不做关联判定
        if norm(subject) not in corpus_orgs:
            continue
        if (norm(subject), token) in corpus_edges:
            continue

        key = (norm(subject), item["type"], token)
        if key in seen:
            continue
        seen.add(key)
        found.append({
            "type": item["type"],
            "value": item["value"].strip(),
            "subject": subject,
            "reason": "mismatch",
        })

    return found
