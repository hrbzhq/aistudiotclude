"""本地 Mock 模型服务：没有 GPU / 内网模型时用来跑通全链路。

启动：
    python scripts/mock_llm.py --port 9000

然后 .env 里设置 LLM_BASE_URL=http://127.0.0.1:9000/v1 即可。
它实现了 OpenAI 兼容的 /chat/completions 与 /embeddings，
按 prompt 里的关键词返回结构化的假数据，仅供联调与自测，不要用于生产。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re

import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="Mock LLM Server")

EMBED_DIM = 256


class ChatMessage(BaseModel):
    role: str
    # 视觉请求的 content 是数组（含 image_url），所以这里放宽类型
    content: str | list


class ChatRequest(BaseModel):
    model: str = "mock"
    messages: list[ChatMessage]
    temperature: float | None = 0.3
    max_tokens: int | None = None


class EmbedRequest(BaseModel):
    model: str = "mock-embed"
    input: list[str] | str


def _text_of(req: ChatRequest) -> tuple[str, str]:
    """返回 (system 文本, user 文本)，同时把多模态数组里的文本拼出来。"""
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
    for msg in req.messages:
        if isinstance(msg.content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in msg.content
        ):
            return True
    return False


# --------------------------------------------------------------------------
# 各类任务返回的假数据
# --------------------------------------------------------------------------
def _mock_ocr_text() -> str:
    """模拟视觉模型的扫描页转写结果，内容带星号项以验证后续抽取链路。"""
    return (
        "某某产业园区智能化系统建设项目 招标文件（扫描页）\n\n"
        "第二章 投标人资格要求\n"
        "★投标人须具备电子与智能化工程专业承包二级及以上资质。\n"
        "▲投标人须提供所投视频监控设备的原厂授权书及售后服务承诺函。\n\n"
        "第四章 评分办法\n"
        "| 类别 | 评分项 | 分值 |\n"
        "| 商务部分 | 类似业绩 | 10 |\n"
        "| 技术部分 | 技术方案完整性 | 25 |\n"
    )


def _tender_extraction() -> dict:
    return {
        "project_name": "某某产业园区智能化系统建设项目",
        "project_code": "ZB-2026-0815",
        "tenderer": "某某产业园区管理委员会",
        "agency": "某某招标代理有限公司",
        "budget": "人民币 860 万元",
        "bid_deadline": "2026 年 09 月 10 日 09:30",
        "bid_bond": "人民币 10 万元，投标截止时间前到账",
        "project_scope": "园区综合布线、视频监控、门禁一卡通、机房及配套软件平台的采购、安装与调试。",
        "star_requirements": [
            {"content": "★投标人须具备电子与智能化工程专业承包二级及以上资质", "category": "资格"},
            {"content": "★投标人所投视频监控设备须提供原厂授权书及售后服务承诺函", "category": "商务"},
            {"content": "▲技术方案须包含与园区现有平台的对接方案，否则视为无效投标", "category": "技术"},
            {"content": "★未按要求密封的投标文件将被否决", "category": "格式"},
        ],
        "qualifications": [
            {"name": "电子与智能化工程专业承包二级", "requirement": "提供证书副本复印件加盖公章", "mandatory": True},
            {"name": "ISO9001 质量管理体系认证", "requirement": "有效期内", "mandatory": True},
            {"name": "近三年类似项目业绩", "requirement": "不少于 2 个单项合同额 300 万元以上项目", "mandatory": True},
        ],
        "scoring_items": [
            {"category": "商务部分", "item": "类似业绩", "max_score": 10, "criteria": "每提供 1 个有效业绩得 2 分，最高 10 分"},
            {"category": "技术部分", "item": "技术方案完整性", "max_score": 25, "criteria": "方案完整、针对性强的得 20-25 分"},
            {"category": "技术部分", "item": "项目实施方案", "max_score": 15, "criteria": "进度、质量、安全保障措施齐全"},
            {"category": "价格部分", "item": "投标报价", "max_score": 40, "criteria": "经评审最低价为评标基准价"},
        ],
        "format_requirements": [
            "投标文件正本一份、副本四份，采用 A4 纸双面打印",
            "正本与副本分别密封，封口处加盖投标人公章",
            "投标文件须逐页编制页码并装订成册",
        ],
        "required_documents": [
            "投标函及投标函附录",
            "法定代表人身份证明及授权委托书",
            "资格证明文件",
            "商务及技术响应文件",
            "投标报价明细表",
        ],
        "response_points": [
            "须逐条响应招标文件的实质性要求",
            "须提供原厂授权书及售后服务承诺函",
        ],
        "notes": ["星号项缺失将导致废标", "投标保证金须在截止时间前到账"],
    }


def _outline() -> dict:
    outline = [
        ("第一章 投标函及商务响应", 1, "完整体现投标意愿与商务承诺", ["S1", "S4"]),
        ("1.1 投标函", 2, "按招标文件格式出具投标函", []),
        ("1.2 法定代表人身份证明及授权委托书", 2, "证明签署人合法授权", []),
        ("第二章 资格证明文件", 1, "逐条证明满足全部资格门槛", ["S1", "Q1", "Q2", "Q3"]),
        ("2.1 企业资质证书", 2, "提供电子与智能化二级资质证明", ["S1", "Q1"]),
        ("2.2 质量管理体系认证", 2, "提供 ISO9001 证书", ["Q2"]),
        ("第三章 类似项目业绩", 1, "以业绩证明履约能力，争取商务分满分", ["Q3", "P1"]),
        ("3.1 业绩一览表", 2, "列表呈现近三年类似项目", ["P1"]),
        ("3.2 典型业绩说明", 2, "选取 2 个代表项目详述", ["P1"]),
        ("第四章 技术方案", 1, "以完整、有针对性的方案拿技术分", ["S3", "P2"]),
        ("4.1 需求理解与总体设计", 2, "体现对园区场景的理解", ["P2"]),
        ("4.2 视频监控系统方案", 2, "含原厂授权与设备选型", ["S2"]),
        ("4.3 与现有平台对接方案", 2, "显式响应星号项 ▲", ["S3"]),
        ("第五章 项目实施方案", 1, "证明可按时高质量交付", ["P3"]),
        ("5.1 进度计划与保障措施", 2, "含里程碑与资源投入", ["P3"]),
        ("5.2 质量与安全保障措施", 2, "含质量体系与安全预案", ["P3"]),
        ("第六章 售后服务方案", 1, "响应原厂售后承诺要求", ["S2"]),
        ("第七章 投标报价", 1, "报价清晰合规，争取价格分", ["P4"]),
        ("7.1 报价说明", 2, "说明报价构成与依据", ["P4"]),
        ("7.2 报价明细表", 2, "分项报价明细", ["P4"]),
    ]
    return {
        "outline": [
            {"level": lv, "title": title, "intent": intent, "requirement_refs": refs}
            for title, lv, intent, refs in outline
        ]
    }


def _compliance(req_ids: list[str]) -> dict:
    return {
        "results": [
            {
                "requirement_id": rid,
                "status": "covered" if idx % 2 == 0 else "partial",
                "evidence": f"已在正文中响应要求 {rid} 的相关内容。",
                "section_id": None,
            }
            for idx, rid in enumerate(req_ids)
        ]
    }


def _section_text(user: str) -> str:
    title_match = re.search(r"标题：(.+)", user)
    title = title_match.group(1).strip() if title_match else "本章节"
    return (
        f"我方已充分理解{title}相关的全部招标要求，并作如下响应。\n\n"
        "（一）总体响应\n"
        "我方完全响应招标文件提出的各项实质性要求，所提供的人员、设备与服务均满足并部分优于招标需求。\n\n"
        "（二）具体措施\n"
        "1. 组织保障：成立由项目经理牵头的专项实施小组，明确岗位职责与考核要求。\n"
        "2. 技术保障：采用成熟稳定的技术架构，关键设备提供【待补充：设备品牌型号】及原厂授权文件。\n"
        "3. 进度保障：按里程碑分解任务，关键路径设置冗余工期，确保按期交付。\n\n"
        "（三）证明材料\n"
        "相关资质证书与业绩合同见【待补充：资质证书编号及有效期】及随附业绩证明材料。\n\n"
        "以上内容真实有效，我方对响应内容的真实性承担全部责任。"
    )


# --------------------------------------------------------------------------
# 路由
# --------------------------------------------------------------------------
@app.post("/v1/chat/completions")
def chat_completions(req: ChatRequest) -> dict:
    system, user = _text_of(req)

    if _has_image(req):
        # 视觉模型 OCR 请求：返回固定转写结果，用于验证 OCR 链路
        content = _mock_ocr_text()
    elif "招投标专家" in system and "star_requirements" in user:
        content = json.dumps(_tender_extraction(), ensure_ascii=False)
    elif "投标总监" in system or ("outline" in user and "requirement_refs" in user):
        content = json.dumps(_outline(), ensure_ascii=False)
    elif "合规审查" in system:
        req_ids = re.findall(r"^- (S\d+)", user, flags=re.M)
        content = json.dumps(_compliance(req_ids or ["S1"]), ensure_ascii=False)
    elif "回复 OK" in user:
        content = "OK"
    else:
        content = _section_text(user)

    return {
        "id": "mock-1",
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
    data = []
    for idx, text in enumerate(texts):
        vector = _hash_vector(text)
        data.append({"object": "embedding", "index": idx, "embedding": vector})
    return {"object": "list", "data": data, "model": req.model}


def _hash_vector(text: str) -> list[float]:
    """基于字符哈希构造确定性向量，保证相同文本相似度最高。"""
    vector = [0.0] * EMBED_DIM
    for char in text:
        bucket = int(hashlib.md5(char.encode("utf-8")).hexdigest(), 16) % EMBED_DIM
        vector[bucket] += 1.0
    norm = sum(v * v for v in vector) ** 0.5
    if norm > 0:
        vector = [v / norm for v in vector]
    return vector


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
