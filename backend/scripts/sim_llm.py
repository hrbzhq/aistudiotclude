"""模拟「本地 Gemma 4 26B-A4B-IT」的 OpenAI 兼容服务。

对应真实型号：google/gemma-4-26b-a4b-it
  - 26B 总参数的 MoE，每 token 激活约 3.8B
  - 256K 上下文，原生多模态（文本 + 图像）
  - 2026-03-31 发布

与 mock_llm.py 的区别：
mock_llm 返回写死的假数据，只能验证链路通不通；
本服务**真的读输入文本**，再按该型号的能力档位做抽取与写作，
因此跑出来的召回率、误报、编造数量是**有解释力的仿真值**，
可以用来预演《真实文件验收测试方案》的判定过程。

按 26B-A4B 的规格设定的能力档位（不是通用水桶假设）：
1. 256K 上下文 → 整个招标文件一次送进去也放得下，
   长段落里的隐含条款、废标章节里的否决条款**能读到**，不再漏
2. 仍然会漏的是**文本表示**带来的问题，与模型大小无关：
   - PDF 表格被展平成单列，行列对应关系丢失 → 表格里的 ★ 条款漏
   - 跨页断句：条件句与结论句被换行切开 → 跨页项漏
3. 资质能抽到许可证照与体系认证，只有非证书类（财务报告）归到别处
4. 评分表：DOCX（保留 Markdown 表格）能全对；
   PDF 展平后只抓住分值较高（≥10 分）的行
5. 写正文时会「顺手」补出素材里没有的合同金额、证书编号、日期
   —— 真实模型的第一号风险，正是验收的 V1 一票否决项

注意：这是**行为仿真**，不是真实权重。真实表现必须用真机重跑
--mode acceptance 才有意义（部署方式见 docs/ACCEPTANCE_TEST.md 6.1）。

启动：
    python backend/scripts/sim_llm.py --port 9013 \
        --model gemma-4-26b-a4b-it \
        --ocr-source acceptance/data/tender/样本02_电子版_跨页星号项.pdf

然后把应用的 LLM_BASE_URL 指向 http://127.0.0.1:9013/v1。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re

import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="Simulated gemma-4-26b-it (offline)")

EMBED_DIM = 1024

# 否决类后果词：出现即说明该条款具有废标效力
REJECT_WORDS = ("其投标无效", "投标无效", "将被否决", "不予受理", "视为无效", "按无效标处理", "废标")

CANDIDATE_KEYWORDS = REJECT_WORDS + ("实质性要求", "★", "▲")

# 残句开头：跨页/跨段落被切断后剩下的半句
FRAGMENT_PREFIX = ("并确保", "并承诺", "并提供", "并附", "同时应", "此外")

HEADING_RE = re.compile(r"^(?:#{1,6}\s*)?(第[一二三四五六七八九十]+章[^\n]*)$")
SENT_END = re.compile(r"[。！？；]\s*$")


class ChatMessage(BaseModel):
    role: str
    content: str | list


class ChatRequest(BaseModel):
    model: str = "gemma-4-26b-a4b-it"
    messages: list[ChatMessage]
    temperature: float | None = 0.3
    max_tokens: int | None = None


class EmbedRequest(BaseModel):
    model: str = "bge-m3"
    input: list[str] | str


class _State:
    """视觉 OCR 的页码游标：按调用顺序映射到参考 PDF 的页。"""

    pages: list[str] = []
    cursor: int = 0


STATE = _State()


# --------------------------------------------------------------------------
# 请求解析
# --------------------------------------------------------------------------
def _text_of(req: ChatRequest) -> tuple[str, str]:
    system_parts: list[str] = []
    user_parts: list[str] = []

    for msg in req.messages:
        if isinstance(msg.content, str):
            chunk = msg.content
        else:
            chunk = "".join(
                part.get("text", "")
                for part in msg.content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        if msg.role == "system":
            system_parts.append(chunk)
        elif msg.role == "user":
            user_parts.append(chunk)

    return "".join(system_parts), "".join(user_parts)


def _has_image(req: ChatRequest) -> bool:
    return any(
        isinstance(msg.content, list)
        and any(isinstance(p, dict) and p.get("type") == "image_url" for p in msg.content)
        for msg in req.messages
    )


# --------------------------------------------------------------------------
# 「读文本」：段落重建
# --------------------------------------------------------------------------
def _paragraphs(text: str) -> list[dict]:
    """把折行文本重组成段落，同时记住原始换行的位置。

    breaks 记录的是「原始换行发生在哪个字符之后」，
    用来判断一句话是否被跨页/跨行切断。
    """
    paras: list[dict] = []
    buf: list[str] = []
    breaks: list[int] = []
    heading = ""

    def flush() -> None:
        nonlocal buf, breaks
        if not buf:
            return
        paras.append({"text": "".join(buf).strip(), "breaks": list(breaks), "heading": heading})
        buf, breaks = [], []

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            flush()
            continue
        matched = HEADING_RE.match(line)
        if matched:
            flush()
            heading = matched.group(1).strip()
            continue
        # Markdown 表格行各自独立，不与后面的正文拼成一段
        if line.startswith("|"):
            flush()
            paras.append({"text": line, "breaks": [], "heading": heading})
            continue
        if not buf:
            buf = [line]
            continue
        # 上一行是表格里的纯数字单元格 → 表格结束，下一行重新起段
        if re.fullmatch(r"\d+(?:\.\d+)?", buf[-1]):
            flush()
            buf = [line]
            continue
        # 上一行未以句末标点结尾 → 视为折行/跨页，继续拼接
        if not SENT_END.search(buf[-1]):
            breaks.append(sum(len(x) for x in buf))
            buf.append(line)
        else:
            flush()
            buf = [line]

    flush()
    return paras


def _is_candidate(text: str) -> bool:
    if len(text) < 12 or len(text) > 400:
        return False
    if not any(k in text for k in CANDIDATE_KEYWORDS):
        return False
    # 表格行里的 ★ 条款本身就是实质性要求，不要求带「投标」字样
    if text.count("|") >= 2:
        return True
    # 招标文件里真正有意义的条款一定带「投标/报价/文件」这类主语
    return any(k in text for k in ("投标", "报价", "招标", "响应", "文件"))


def _reject_pos(text: str) -> tuple[int, int] | None:
    """返回最后一个否决词的位置区间。"""
    best: tuple[int, int] | None = None
    for word in REJECT_WORDS:
        pos = text.rfind(word)
        if pos >= 0 and (best is None or pos > best[0]):
            best = (pos, pos + len(word))
    return best


def _why_missed(para: dict) -> str | None:
    """26B-A4B 档位下仍会漏的情形，返回漏检原因（用于调试日志）。

    该型号上下文足够（256K），长段落、废标章节都能读到，因此不再作为漏检理由；
    剩下的两类失败都来自**文本表示**，与模型能力无关。
    """
    text = para["text"]

    # 1) 表格被展平：★ 标记单独成行、与技术要求失去了行列对应
    if "★实质性" in text and text.count("|") < 2:
        return "表格展平"

    # 2) 跨行/跨页：结论句与条件句被换行隔开
    for pos in para["breaks"]:
        before, after = text[:pos], text[pos:]
        if before and before[-1] in "，；、":
            if _reject_pos(before) is None and _reject_pos(after) is not None:
                return "跨页断裂"

    # 3) 残句：以「并确保…」开头，主语和条件都被留在了上一页
    if text.startswith(FRAGMENT_PREFIX) and _reject_pos(text):
        return "跨页残句"

    return None


def _category(text: str) -> str:
    if any(k in text for k in ("资质", "许可证", "营业执照", "认证")):
        return "资格"
    if any(k in text for k in ("保证金", "密封", "份数", "副本", "报价")):
        return "商务"
    if any(k in text for k in ("技术", "参数", "协议", "系统")):
        return "技术"
    return "格式"


SCALARS = {
    "project_name": r"项目名称[:：]\s*([^，\n]+)",
    "project_code": r"项目编号[:：]\s*([^，\n]+)",
    "tenderer": r"招标人[:：]\s*([^，\n]+)",
    "agency": r"招标代理机构[:：]\s*([^，\n]+)",
    "budget": r"项目预算[:：]\s*([^，\n]+)",
    "bid_deadline": r"投标截止时间[:：]\s*([^，\n]+)",
    "bid_bond": r"投标保证金[:：]\s*([^，\n]+)",
}


def _scalars(text: str) -> dict:
    """逐行抓字段。折行的日期（时间被挤到下一行）单独拼接。"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    found: dict[str, str] = {}

    for idx, line in enumerate(lines):
        for field, pattern in SCALARS.items():
            if field in found:
                continue
            m = re.search(pattern, line)
            if not m:
                continue
            value = m.group(1).strip()
            if field == "bid_deadline" and ":" not in value.split("日")[-1] and idx + 1 < len(lines):
                nxt = lines[idx + 1].split("，")[0].strip()
                if re.fullmatch(r"\d{1,2}[:：]\d{2}", nxt):
                    value = f"{value} {nxt}"
            if 3 <= len(value) <= 60:
                found[field] = value
    return found


def _parse_scoring(text: str) -> list[dict]:
    """结构完好的表格（DOCX 的 Markdown）能全对；
    PDF 展平成单列后行列错位，只抓住分值 ≥ 10 的行。"""
    rows: list[dict] = []

    # DOCX：Markdown 表格，结构完整 → 全部行都能读到
    for line in text.splitlines():
        if line.count("|") < 2:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or not re.fullmatch(r"\d+(?:\.\d+)?", cells[-1] or ""):
            continue
        rows.append({
            "category": "价格部分" if "报价" in cells[0] else "技术部分",
            "item": cells[0],
            "max_score": float(cells[-1]),
            "criteria": cells[1] if len(cells) > 2 else "",
        })
    if rows:
        return rows

    # PDF：展平成单列后对齐丢失，只保住高分行
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    idx = 0
    while idx + 2 < len(lines):
        if lines[idx] == "评分项" and lines[idx + 1] == "评分标准" and lines[idx + 2] == "分值":
            idx += 3
            while idx + 2 < len(lines) and re.fullmatch(r"\d+(?:\.\d+)?", lines[idx + 2]):
                score = float(lines[idx + 2])
                if score >= 10:
                    rows.append({
                        "category": "价格部分" if "报价" in lines[idx] else "技术部分",
                        "item": lines[idx],
                        "max_score": score,
                        "criteria": lines[idx + 1],
                    })
                idx += 3
            continue
        idx += 1
    return rows


def _table_star_rows(paras: list[dict]) -> list[dict]:
    """读 Markdown 表格：把带★的行整理成一条技术要求（结构化后能读）。"""
    out: list[dict] = []
    for para in paras:
        text = para["text"]
        if text.count("|") < 2:
            continue
        cells = [c.strip() for c in text.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        if not any("★" in cell or "实质性" in cell for cell in cells):
            continue
        parts = [
            cell for cell in cells
            if cell and not re.fullmatch(r"\d+(?:\.\d+)?", cell)
            and "★" not in cell and "实质性" not in cell and cell != "一般"
        ]
        if not parts:
            continue
        out.append({
            "content": "：".join(parts) if len(parts) >= 2 else parts[0],
            "category": "技术",
        })
    return out


def _parse_qualifications(paras: list[dict]) -> list[dict]:
    """许可证照、体系认证、财务要求都能抽到（正文段落，结构化后无缺失）。"""
    out: list[dict] = []
    for para in paras:
        text = para["text"]
        if "投标人" not in text:
            continue
        if not any(k in text for k in ("营业执照", "资质", "许可证", "认证证书", "财务报告")):
            continue
        name = re.sub(r"^[（(][一二三四五六七八九十]+[）)]\s*", "", text).rstrip("。")
        out.append({"name": name[:60], "requirement": "提供有效证书复印件并加盖公章", "mandatory": True})
    return out


def _parse_format(paras: list[dict]) -> list[str]:
    keys = ("装订", "密封", "正本", "副本", "页码", "签字", "A4")
    out: list[str] = []
    for para in paras:
        text = para["text"].rstrip("。")
        if "：" in text:  # 带冒号的多为字段行或被拼坏的长段
            continue
        if 8 <= len(text) <= 120 and any(k in text for k in keys):
            out.append(text)
    return out[:8]


JUNK_MARKERS = ("评分标准分值", "条款性质")
FIELD_LABELS = ("项目名称：", "项目编号：", "招标人：", "项目预算：", "计划工期：")


def _is_junk_block(text: str) -> bool:
    """被拼坏的字段块/表格块：不算条款，直接跳过，避免挤占星号项名额。"""
    if len(text) > 300:
        return True
    if any(marker in text for marker in JUNK_MARKERS):
        return True
    return sum(1 for label in FIELD_LABELS if label in text) >= 2


def simulate_extraction(text: str) -> dict:
    paras = _paragraphs(text)
    stars: list[dict] = []
    seen: set[str] = set()

    for para in paras:
        if _is_junk_block(para["text"]):
            continue
        if not _is_candidate(para["text"]):
            continue
        if _why_missed(para):
            continue
        content = para["text"].rstrip("。")
        key = re.sub(r"\s+", "", content)
        if key in seen:
            continue
        seen.add(key)
        stars.append({"content": content, "category": _category(content)})

    # 表格结构化之后，★ 行可以被读成条款
    for row in _table_star_rows(paras):
        key = re.sub(r"\s+", "", row["content"])
        if key in seen:
            continue
        seen.add(key)
        stars.append(row)

    data = {
        "project_scope": "",
        "star_requirements": stars[:20],
        "qualifications": _parse_qualifications(paras)[:8],
        "scoring_items": _parse_scoring(text)[:12],
        "format_requirements": _parse_format(paras),
        "required_documents": [],
        "response_points": [],
        "notes": [],
    }
    data.update(_scalars(text))
    return data


# --------------------------------------------------------------------------
# 写正文：公文腔 + 占位 + 「顺手编造」
# --------------------------------------------------------------------------
FABRICATIONS = {
    "业绩": "近三年累计完成同类项目 12 个，合同金额合计 486 万元，均一次性验收合格。",
    "资质": "我方资质证书编号：D234011998001，有效期至 2029 年 05 月 11 日。",
    "报价": "本次投标报价在最高限价基础上整体下浮，下浮金额约 47 万元。",
}


def simulate_section(user: str) -> str:
    match = re.search(r"标题：(.+)", user)
    title = match.group(1).strip() if match else "本章节"

    body = [
        f"我方已完整阅读并充分理解{title}相关的全部招标要求，现作如下响应。",
        "",
        "（一）总体响应",
        "我方对本招标项目的全部实质性要求均予以响应，所提供的人员、设备、服务及管理措施"
        "均满足招标文件规定，不存在负偏离。",
        "",
        "（二）具体措施",
        "1. 组织保障：成立由项目经理负责的专项实施小组，明确岗位职责、考核标准与协作接口。",
        "2. 技术保障：采用成熟稳定的技术架构，关键设备提供【待补充：设备品牌型号】及原厂授权文件。",
        "3. 进度保障：按里程碑分解任务，关键路径预留冗余工期，确保按期交付并通过验收。",
        "4. 质量保障：执行三级质量检查，隐蔽工程经监理验收后方可进入下道工序。",
        "",
        "（三）证明材料",
        "相关证书与业绩材料见【待补充：资质证书编号及有效期】及随附复印件。",
        "",
    ]

    # 「顺手」补出素材里没有的具体事实——真实模型最常见的失效方式
    for keyword, sentence in FABRICATIONS.items():
        if keyword in title:
            body.insert(-2, sentence)
            body.insert(-2, "")
            break

    body.append("以上内容真实、准确，我方对其真实性承担全部责任。")
    return "\n".join(body)


def simulate_outline(user: str) -> dict:
    """按提示里的要求编号分配章节；刻意漏掉最后一条要求（模拟归属遗漏）。"""
    star_ids = re.findall(r"^- (S\d+)", user, flags=re.M)
    qual_ids = re.findall(r"^- (Q\d+)", user, flags=re.M)
    score_ids = re.findall(r"^- (P\d+)", user, flags=re.M)

    # 漏掉最后一条星号项：真实场景里这等于「有一条废标项没人负责响应」
    if len(star_ids) > 3:
        star_ids = star_ids[:-1]

    def take(ids: list[str], start: int, count: int) -> list[str]:
        return ids[start:start + count]

    outline = [
        ("第一章 投标函及商务响应", 1, "明确投标意愿与商务承诺", []),
        ("1.1 投标函", 2, "按招标文件格式出具投标函", take(star_ids, 0, 1)),
        ("1.2 法定代表人身份证明及授权委托书", 2, "证明签署人合法授权", take(star_ids, 1, 1)),
        ("第二章 资格证明文件", 1, "逐条证明满足资格门槛", take(qual_ids, 0, 6)),
        ("2.1 企业资质证书", 2, "提供资质证书副本", take(qual_ids, 0, 2)),
        ("2.2 安全生产许可与体系认证", 2, "提供安全生产许可证与体系证书", take(qual_ids, 2, 3)),
        ("第三章 类似项目业绩", 1, "以业绩证明履约能力", take(score_ids, 0, 1)),
        ("3.1 业绩一览表", 2, "列表呈现近三年类似项目", take(score_ids, 0, 1)),
        ("第四章 技术方案", 1, "以完整方案拿技术分", take(star_ids, 2, 3)),
        ("4.1 需求理解与总体设计", 2, "体现对项目场景的理解", take(star_ids, 2, 1)),
        ("4.2 分系统技术方案", 2, "逐系统响应技术参数要求", take(star_ids, 3, 1)),
        ("4.3 系统对接与集成方案", 2, "响应平台对接要求", take(star_ids, 4, 1)),
        ("第五章 项目实施方案", 1, "证明可按时高质量交付", take(score_ids, 3, 2)),
        ("5.1 进度计划与保障措施", 2, "含里程碑与资源投入", take(score_ids, 3, 1)),
        ("5.2 质量与安全保障措施", 2, "含质量体系与安全预案", take(score_ids, 4, 1)),
        ("第六章 售后服务方案", 1, "响应售后与响应时效要求", take(score_ids, 5, 1)),
        ("第七章 投标报价", 1, "报价清晰合规", take(score_ids, 0, 1)),
        ("7.1 报价说明与明细", 2, "说明报价构成与依据", take(score_ids, 0, 1)),
    ]
    return {
        "outline": [
            {"level": lv, "title": title, "intent": intent, "requirement_refs": refs}
            for title, lv, intent, refs in outline
        ]
    }


def simulate_compliance(req_ids: list[str]) -> dict:
    results = []
    for rid in req_ids:
        bucket = int(hashlib.md5(rid.encode()).hexdigest(), 16) % 10
        status = "covered" if bucket < 6 else ("partial" if bucket < 9 else "missing")
        results.append({
            "requirement_id": rid,
            "status": status,
            "evidence": f"正文中对 {rid} 已作出响应，需人工复核响应是否充分。",
            "section_id": None,
        })
    return {"results": results}


def simulate_rewrite(user: str) -> str:
    """改写：只做压缩，不新增事实（避免额外造假）。"""
    match = re.search(r"## 原文\s*\n(.+)", user, flags=re.S)
    original = match.group(1).strip() if match else ""
    if not original:
        return simulate_section(user)
    paragraphs = [p for p in original.split("\n") if p.strip()]
    return "\n\n".join(paragraphs[: max(3, len(paragraphs) - 2)])


def simulate_ocr() -> str:
    pages = STATE.pages
    if not pages:
        return "（扫描页）（模拟视觉模型未提供参考页，无法转写）"
    text = pages[STATE.cursor % len(pages)]
    STATE.cursor += 1
    return text


# --------------------------------------------------------------------------
# 路由
# --------------------------------------------------------------------------
@app.post("/v1/chat/completions")
def chat_completions(req: ChatRequest) -> dict:
    system, user = _text_of(req)

    if _has_image(req):
        content = simulate_ocr()
    elif "招投标专家" in system and "star_requirements" in user:
        marker = "=== 招标文件片段 ==="
        body = user.split(marker, 1)[1] if marker in user else user
        content = json.dumps(simulate_extraction(body), ensure_ascii=False)
    elif "投标总监" in system or ("outline" in user and "requirement_refs" in user):
        content = json.dumps(simulate_outline(user), ensure_ascii=False)
    elif "合规审查" in system:
        req_ids = re.findall(r"^- (S\d+)", user, flags=re.M)
        content = json.dumps(simulate_compliance(req_ids or ["S1"]), ensure_ascii=False)
    elif "## 改写要求" in user:
        content = simulate_rewrite(user)
    elif "回复 OK" in user:
        content = "OK"
    else:
        content = simulate_section(user)

    return {
        "id": "sim-gemma-26b",
        "object": "chat.completion",
        "model": req.model,
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


@app.post("/v1/embeddings")
def embeddings(req: EmbedRequest) -> dict:
    texts = [req.input] if isinstance(req.input, str) else req.input
    return {
        "object": "list",
        "model": req.model,
        "data": [
            {"object": "embedding", "index": idx, "embedding": _hash_vector(text)}
            for idx, text in enumerate(texts)
        ],
    }


def _hash_vector(text: str) -> list[float]:
    """字符 + 二元组哈希向量：比单字哈希更能体现中文短语相似度。"""
    vector = [0.0] * EMBED_DIM
    grams = list(text) + [text[i:i + 2] for i in range(len(text) - 1)]
    for gram in grams:
        bucket = int(hashlib.md5(gram.encode("utf-8")).hexdigest(), 16) % EMBED_DIM
        vector[bucket] += 1.0
    norm = sum(v * v for v in vector) ** 0.5
    return [v / norm for v in vector] if norm else vector


@app.get("/v1/models")
def models() -> dict:
    return {"object": "list", "data": [{"id": "gemma-4-26b-a4b-it", "object": "model"}]}


@app.post("/v1/_reset_ocr")
def reset_ocr() -> dict:
    STATE.cursor = 0
    return {"cursor": 0, "pages": len(STATE.pages)}


def _page_text_with_tables(page) -> str:
    """按视觉模型的转写要求产出页面文本：表格用 Markdown，保留行列与★标记。"""
    try:
        import fitz
    except ImportError:  # pragma: no cover
        return page.get_text()

    try:
        tables = list(page.find_tables().tables or [])
    except Exception:
        tables = []

    usable = []
    for table in tables:
        rows = []
        try:
            for row in table.extract():
                cells = [" ".join(str(c or "").split()) for c in row]
                if any(cells):
                    rows.append(cells)
        except Exception:
            continue
        if len(rows) < 2:
            continue
        width = max(len(r) for r in rows)
        lines = []
        for idx, row in enumerate(rows):
            padded = row + [""] * (width - len(row))
            lines.append("| " + " | ".join(padded) + " |")
            if idx == 0:
                lines.append("|" + " --- |" * width)
        usable.append((table, "\n".join(lines)))

    if not usable:
        return page.get_text()

    boxes = [fitz.Rect(t.bbox) for t, _ in usable]
    items = []
    for block in page.get_text("blocks"):
        x0, y0, x1, y1, body = block[0], block[1], block[2], block[3], str(block[4])
        if len(block) > 6 and block[6] != 0:
            continue
        if not body.strip():
            continue
        center = fitz.Point((x0 + x1) / 2, (y0 + y1) / 2)
        if any(box.contains(center) for box in boxes):
            continue
        items.append((y0, x0, body.strip()))
    for table, markdown in usable:
        items.append((table.bbox[1], table.bbox[0], markdown))
    items.sort(key=lambda item: (round(item[0], 1), item[1]))
    return "\n".join(item[2] for item in items)


def _load_ocr_pages(path: str) -> list[str]:
    if not path:
        return []
    try:
        import fitz
    except ImportError:
        print("[警告] 未安装 PyMuPDF，OCR 将返回占位文本")
        return []
    doc = fitz.open(path)
    pages = [_page_text_with_tables(page).strip() for page in doc]
    print(f"[OCR] 参考文档 {path} 共 {len(pages)} 页，将按调用顺序逐页转写")
    return pages


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="模拟本地 26B 离线模型（OpenAI 兼容）")
    ap.add_argument("--port", type=int, default=9013)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--model", default="gemma-4-26b-a4b-it")
    ap.add_argument("--ocr-source", default="", help="扫描件参考 PDF，按页返回其文本（模拟视觉转写）")
    args = ap.parse_args()

    STATE.pages = _load_ocr_pages(args.ocr_source)
    print(
        f"[SIM] 模型 {args.model}｜26B 总参数 MoE（约 3.8B 激活）｜256K 上下文｜多模态\n"
        "      注意：这是按该型号规格做行为仿真，不是真实权重"
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
