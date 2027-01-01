"""按招标特征决定标书里哪些章节需要出现。

判定依据是招标文件**全文词频**，不是抽取字段是否为空。
抽取会漏字段（真实文件测试里预算、保证金、截止时间三个字段都漏过），
如果拿「字段为空」当依据，就会把招标明确要求的章节删掉——少一章的代价是废标。

三道护栏：
1. 只有标题命中可省略规则、且该主题在招标全文里一次都没出现，才隐藏；
2. 章节已绑定星号项/评分点（requirement_refs 非空）时一律保留；
3. 必备章节（投标函、资格、报价、技术方案等）永不隐藏。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..models import BidProject

# 招标正文少于此长度时不启用判定：解析异常或扫描件未识别时全文会很短
MIN_TEXT_CHARS = 3000


@dataclass(frozen=True)
class TenderFeature:
    key: str
    label: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class SectionRule:
    pattern: re.Pattern[str]
    feature: str
    reason: str


FEATURES: tuple[TenderFeature, ...] = (
    TenderFeature("bond", "投标保证金", ("保证金", "投标担保", "保函", "履约担保")),
    TenderFeature(
        "performance",
        "类似项目业绩",
        ("业绩", "类似项目", "同类项目", "成功案例", "项目经验", "案例"),
    ),
    TenderFeature(
        "after_sales",
        "售后服务",
        ("售后", "质保", "保修", "运维", "维保", "运行维护", "服务保障", "服务承诺"),
    ),
    TenderFeature("training", "培训", ("培训",)),
    TenderFeature("demo", "样品/演示", ("样品", "样机", "演示", "述标", "答辩")),
    TenderFeature("scoring", "评分办法", ("评分", "评审标准", "评标办法", "综合评分")),
)

# 章节标题里指向同一主题的常见写法。
# 匹配口径要比 FEATURES 收得更紧：FEATURES 放宽只会多保留（安全），
# RULES 放宽会把该留的章节判成可省（危险）。
RULES: tuple[SectionRule, ...] = (
    SectionRule(
        re.compile(r"保证金|投标担保|履约保函|履约担保|银行保函|担保函"),
        "bond",
        "招标文件未要求投标保证金或履约担保",
    ),
    SectionRule(
        re.compile(r"业绩|成功案例|类似项目|同类项目|项目经验|案例"),
        "performance",
        "招标文件未要求类似项目业绩",
    ),
    SectionRule(
        re.compile(
            r"售后|质保|保修|运维|维保|运行维护"
            r"|服务保障|服务承诺|服务体系|技术支持与服务"
        ),
        "after_sales",
        "招标文件未提出售后服务或质保要求",
    ),
    SectionRule(re.compile(r"培训"), "training", "招标文件未要求培训"),
    SectionRule(
        re.compile(r"样品|样机|演示|述标|答辩|讲解"),
        "demo",
        "招标文件未要求样品、演示或答辩",
    ),
    SectionRule(
        re.compile(r"评分响应|评审响应|评分点|得分点"),
        "scoring",
        "招标文件无评分办法",
    ),
)

# 任何招标都跑不掉的章节，永不自动隐藏。
# 这里的词要写全称，不能用「承诺」「声明」这种裸词——
# 否则「服务保障承诺」「业绩声明」会被当成必备章，对应的省略规则永远不生效。
MANDATORY = re.compile(
    r"投标函|法定代表人|授权委托|授权书|承诺函|承诺书|声明函|声明书"
    r"|资格|资质|营业执照|报价|技术方案|实施方案|项目理解|需求理解|目录|封面|商务响应"
)


def count_features(tender_text: str) -> dict[str, int]:
    """统计每个特征在招标全文里出现的次数。"""
    return {f.key: sum(tender_text.count(k) for k in f.keywords) for f in FEATURES}


def build_plan(project: BidProject, tender_text: str, *, enabled: bool = True) -> dict:
    """生成导出计划：哪些章节进本次标书，被省的为什么省。"""
    text = tender_text or ""
    sections = list(project.sections)

    if not enabled:
        return _all_included(sections, enabled=False, reason="已关闭按招标特征自动筛选")

    if len(text) < MIN_TEXT_CHARS:
        return _all_included(
            sections,
            enabled=False,
            reason=f"招标文件正文仅 {len(text)} 字，不足以判定，本次输出全部章节",
        )

    counts = count_features(text)
    labels = {f.key: f.label for f in FEATURES}

    rows: list[dict] = []
    for section in sections:
        title = (section.title or "").strip()
        included, reason = _judge(section, title, counts, labels)
        rows.append(
            {
                "id": section.id,
                "level": getattr(section, "level", 1),
                "title": title,
                "included": included,
                "reason": reason,
            }
        )

    _keep_parents_of_included(rows)

    hidden = [row for row in rows if not row["included"]]
    return {
        "enabled": True,
        "reason": f"依据招标文件全文（{len(text)} 字）判定",
        "included_ids": [row["id"] for row in rows if row["included"]],
        "sections": rows,
        "hidden": hidden,
        "features": [
            {"key": f.key, "label": f.label, "count": counts[f.key]} for f in FEATURES
        ],
    }


def _keep_parents_of_included(rows: list[dict]) -> None:
    """父章节被省掉、子章节却要输出时，把父章节留下。

    否则导出件里会出现没有上级标题的孤儿小节（如只留「3.1 业绩一览表」
    却删掉了「第三章 类似项目业绩」）。
    """
    parent: dict | None = None
    for row in rows:
        if row["level"] <= 1:
            parent = row
        elif row["included"] and parent is not None and not parent["included"]:
            parent["included"] = True
            parent["reason"] = "含本次要输出的子章节"


def _judge(
    section: object,
    title: str,
    counts: dict[str, int],
    labels: dict[str, str],
) -> tuple[bool, str]:
    if MANDATORY.search(title):
        return True, "必备章节"

    rules = [r for r in RULES if r.pattern.search(title)]
    if not rules:
        return True, "未匹配到可省略规则"

    refs = (getattr(section, "requirement_refs", "") or "").strip()
    if refs:
        return True, f"已绑定要求 {refs}"

    # 合并标题（如「售后服务及培训方案」）必须所有主题都不涉及才可省，
    # 只缺一个主题就整章删掉，等于把招标要的培训内容一起丢了
    hits = [r for r in rules if counts.get(r.feature, 0) > 0]
    if hits:
        detail = "、".join(f"{labels[r.feature]} {counts[r.feature]} 次" for r in hits)
        return True, f"招标文件提到{detail}"

    if len(rules) == 1:
        return False, rules[0].reason
    themes = "、".join(labels[r.feature] for r in rules)
    return False, f"招标文件未涉及本章主题（{themes}）"


def _all_included(sections: list, *, enabled: bool, reason: str) -> dict:
    rows = [
        {
            "id": s.id,
            "level": getattr(s, "level", 1),
            "title": (s.title or "").strip(),
            "included": True,
            "reason": reason,
        }
        for s in sections
    ]
    return {
        "enabled": enabled,
        "reason": reason,
        "included_ids": [s.id for s in sections],
        "sections": rows,
        "hidden": [],
        "features": [],
    }
