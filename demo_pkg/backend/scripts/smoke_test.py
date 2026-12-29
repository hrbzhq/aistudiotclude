"""端到端冒烟测试：造一份招标文件，跑通 解析→目录→生成→校验→导出。

前置：后端已启动，且 LLM_BASE_URL 指向可用模型（或 scripts/mock_llm.py）。

    python scripts/smoke_test.py --base http://127.0.0.1:8099
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx
from docx import Document

TENDER_SAMPLE = """某某产业园区智能化系统建设项目 招标文件

第一章 招标公告
项目编号：ZB-2026-0815
招标人：某某产业园区管理委员会
招标代理机构：某某招标代理有限公司
项目预算：人民币 860 万元
投标截止时间：2026 年 09 月 10 日 09:30
投标保证金：人民币 10 万元，须在投标截止时间前到账

第二章 投标人资格要求
★投标人须具备电子与智能化工程专业承包二级及以上资质。
★投标人须具备有效的 ISO9001 质量管理体系认证。
★近三年须具有不少于 2 个单项合同额 300 万元以上的类似项目业绩。
▲投标人须提供所投视频监控设备的原厂授权书及售后服务承诺函。

第三章 技术要求
▲技术方案须包含与园区现有管理平台的对接方案，否则视为无效投标。
视频监控系统须支持 GB/T 28181 协议，存储不少于 30 天。
门禁一卡通系统须支持人脸识别与刷卡双模。

第四章 评分办法
商务部分（20 分）：类似业绩 10 分，每提供 1 个有效业绩得 2 分，最高 10 分。
技术部分（40 分）：技术方案完整性 25 分，项目实施方案 15 分。
价格部分（40 分）：经评审最低投标报价为评标基准价。

第五章 投标文件格式要求
投标文件正本一份、副本四份，采用 A4 纸双面打印。
正本与副本分别密封，封口处加盖投标人公章。
投标文件须逐页编制页码并装订成册，未按要求密封的投标文件将被否决。

第六章 投标文件组成
投标函及投标函附录、法定代表人身份证明及授权委托书、资格证明文件、
商务及技术响应文件、投标报价明细表。
"""

KNOWLEDGE_SAMPLE = """某某公司智能安防项目业绩说明

项目名称：某某科技园区视频监控系统升级改造项目
合同金额：人民币 420 万元
签订时间：2024 年 5 月
建设单位：某某科技园区运营管理有限公司
项目内容：园区 320 路高清视频监控点位改造、存储扩容至 60 天、接入园区统一管理平台。
验收情况：2024 年 11 月一次性通过验收，用户评价优良。

项目名称：某某医院智能化弱电系统集成项目
合同金额：人民币 680 万元
签订时间：2023 年 8 月
建设单位：某某市第一人民医院
项目内容：综合布线、门禁一卡通、视频监控、机房工程整体集成。
验收情况：2024 年 3 月通过竣工验收，运行稳定。

企业资质情况
电子与智能化工程专业承包二级，证书编号【待补充：证书编号】，有效期至 2028 年。
ISO9001 质量管理体系认证，证书编号【待补充：证书编号】，有效期至 2027 年。
"""


def make_docx(path: Path, content: str, title: str) -> Path:
    doc = Document()
    doc.add_heading(title, level=1)
    for line in content.split("\n"):
        doc.add_paragraph(line)
    doc.save(str(path))
    return path


def make_template_docx(path: Path, paragraphs: list[str]) -> Path:
    """造一份导出模板：每行一个段落，可含 Jinja 变量。"""
    doc = Document()
    for line in paragraphs:
        doc.add_paragraph(line)
    doc.save(str(path))
    return path


def make_scanned_pdf(path: Path, pages: int = 2) -> Path:
    """造一份「只有图片、没有文本层」的 PDF，用于验证 OCR 链路。

    做法：先生成带文字的页面 → 渲染成 PNG → 用图片重建 PDF，
    这样 page.get_text() 返回空，正是扫描件的特征。
    """
    import fitz

    images: list[bytes] = []
    for idx in range(pages):
        src = fitz.open()
        page = src.new_page()
        page.insert_text((72, 100), f"SCANNED TENDER PAGE {idx + 1}", fontsize=20)
        page.insert_text((72, 140), "Star item: qualification required", fontsize=12)
        images.append(page.get_pixmap(dpi=150).tobytes("png"))
        src.close()

    out = fitz.open()
    for png in images:
        rect = fitz.open("png", png)[0].rect
        page = out.new_page(width=rect.width, height=rect.height)
        page.insert_image(page.rect, stream=png)
    out.save(str(path))
    out.close()
    return path


def wait_for(fn, label: str, timeout: float = 120.0, interval: float = 2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = fn()
        if result is not None:
            return result
        time.sleep(interval)
    raise TimeoutError(f"{label} 超时")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8099")
    ap.add_argument("--tmp", default="/tmp/smoke")
    ap.add_argument("--username", default="admin")
    ap.add_argument("--password", default="Admin@12345")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    tmp = Path(args.tmp)
    tmp.mkdir(parents=True, exist_ok=True)

    client = httpx.Client(base_url=base, timeout=180.0)

    print("0) 登录")
    resp = client.post("/api/auth/login", json={"username": args.username, "password": args.password})
    if resp.status_code == 401:
        print("   登录失败：请用 --username/--password 指定有效账号")
        print("   提示：首次启动的管理员密码见服务端日志，或通过 ADMIN_INITIAL_PASSWORD 配置")
        return 1
    resp.raise_for_status()
    token = resp.json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"
    print(f"   OK，账号 {args.username}（{resp.json()['user']['role']}）")

    print("1) 健康检查")
    health = client.get("/api/system/health", params={"probe_model": True}).json()
    if not health.get("model", {}).get("chat_ok"):
        print("   模型服务不可用:", health.get("model"))
        return 1
    print("   OK")

    print("2) 上传知识库文档")
    kb_file = make_docx(tmp / "业绩说明.docx", KNOWLEDGE_SAMPLE, "企业业绩与资质说明")
    resp = client.post(
        "/api/knowledge/documents",
        files={"file": (kb_file.name, kb_file.read_bytes())},
        data={"title": "企业业绩与资质说明", "category": "performance"},
    )
    resp.raise_for_status()
    doc_id = resp.json()["id"]

    def kb_ready():
        for item in client.get("/api/knowledge/documents").json():
            if item["id"] == doc_id and item["status"] in {"ready", "failed"}:
                return item
        return None

    kb = wait_for(kb_ready, "知识库入库")
    if kb["status"] != "ready":
        print("   入库失败:", kb["error"])
        return 1
    print(f"   OK，切片 {kb['chunk_count']} 条")

    print("3) 检索验证")
    hits = client.post(
        "/api/knowledge/search", json={"query": "视频监控 业绩 合同金额", "top_k": 3}
    ).json()
    print(f"   OK，命中 {len(hits)} 条")
    if not hits:
        print("   警告：检索无命中，请检查 embedding 服务")

    print("4) 上传招标文件")
    tender_file = make_docx(tmp / "招标文件.docx", TENDER_SAMPLE, "招标文件")
    resp = client.post(
        "/api/tenders",
        files={"file": (tender_file.name, tender_file.read_bytes())},
        data={"name": "智能化系统建设项目"},
    )
    resp.raise_for_status()
    tender_id = resp.json()["id"]

    def tender_ready():
        data = client.get(f"/api/tenders/{tender_id}").json()
        if data["parse_status"] in {"ready", "failed"}:
            return data
        return None

    tender = wait_for(tender_ready, "招标文件解析", timeout=180)
    if tender["parse_status"] != "ready":
        print("   解析失败:", tender["parse_error"])
        return 1
    extracted = tender["extracted"]
    print(
        f"   OK，星号项 {len(extracted['star_requirements'])} 条，"
        f"资质 {len(extracted['qualifications'])} 条，"
        f"评分项 {len(extracted['scoring_items'])} 条"
    )

    print("4b) 扫描件 OCR 验证")
    ocr_info = client.get("/api/system/ocr").json()
    print(f"   OCR 提供方: {ocr_info.get('active') or '未启用'}")
    if ocr_info.get("active"):
        scanned = make_scanned_pdf(tmp / "扫描件招标文件.pdf", pages=2)
        resp = client.post(
            "/api/tenders",
            files={"file": (scanned.name, scanned.read_bytes())},
            data={"name": "扫描件测试"},
        )
        resp.raise_for_status()
        scanned_id = resp.json()["id"]

        def scanned_ready():
            data = client.get(f"/api/tenders/{scanned_id}").json()
            if data["parse_status"] in {"ready", "failed"}:
                return data
            return None

        result = wait_for(scanned_ready, "扫描件 OCR 解析", timeout=300)
        if result["parse_status"] != "ready":
            print("   失败:", result["parse_error"])
            return 1
        if not result["parse_warning"]:
            print("   警告：未产生 OCR 提示，扫描页可能没走 OCR")
        print(f"   OK，{result['parse_warning'] or '无提示'}")
    else:
        print("   跳过（未安装 PaddleOCR 且未配置视觉模型）")

    print("5) 创建标书项目")
    project = client.post("/api/projects", json={"tender_id": tender_id}).json()
    project_id = project["id"]
    print(f"   OK，项目 id={project_id}")

    print("6) 生成目录")
    project = client.post(f"/api/projects/{project_id}/outline").json()
    print(f"   OK，共 {len(project['sections'])} 个章节")

    print("7) 批量生成章节")
    client.post(f"/api/projects/{project_id}/generate")
    wait_for(
        lambda: (
            client.get(f"/api/projects/{project_id}").json()
            if all(s["status"] in {"ready", "failed"} for s in client.get(f"/api/projects/{project_id}").json()["sections"])
            else None
        ),
        "章节生成",
        timeout=300,
    )
    project = client.get(f"/api/projects/{project_id}").json()
    filled = sum(1 for s in project["sections"] if s["content"].strip())
    print(f"   OK，已填充 {filled}/{len(project['sections'])} 章")

    print("8) 合规校验")
    report = client.post(f"/api/projects/{project_id}/compliance").json()
    print(
        f"   OK，覆盖 {report['covered']} / 部分 {report['partial']} / 缺失 {report['missing']}"
    )

    print("9) 导出模板")
    templates = client.get("/api/templates").json()
    builtin = next((t for t in templates if t.get("builtin")), None)
    print(f"   内置模板: {'有' if builtin else '缺失'}，模板总数 {len(templates)}")

    # 9a 缺 {{ content }} 的模板必须被拒
    bad = make_template_docx(tmp / "坏模板.docx", ["只有变量：{{ project_name }}"])
    resp = client.post(
        "/api/templates",
        files={"file": (bad.name, bad.read_bytes())},
        data={"name": "坏模板"},
    )
    if resp.status_code == 400:
        print("   OK，缺正文占位符的模板被拒绝")
    else:
        print(f"   异常：缺正文占位符的模板未被拒绝（{resp.status_code}）")
        return 1

    # 9b 上传合法自定义模板
    custom = make_template_docx(
        tmp / "企业模板.docx",
        [
            "{{ bidder_name }}",
            "项目：{{ project_name }}　编号：{{ project_code }}",
            "致：{{ tenderer }}",
            "投标函：{{ by_title['1.1 投标函'] }}",
            "{{ content }}",
            "落款日期：{{ date }}",
        ],
    )
    resp = client.post(
        "/api/templates",
        files={"file": (custom.name, custom.read_bytes())},
        data={"name": "企业模板"},
    )
    if resp.status_code != 200:
        print("   上传失败:", resp.text[:300])
        return 1
    custom_id = resp.json()["id"]
    unknown = resp.json().get("unknown_vars") or []
    print(f"   OK，自定义模板 id={custom_id}，未知变量 {unknown or '无'}")

    print("10) 导出 Word")
    for label, template_id in (("内置模板", 0), ("自定义模板", custom_id)):
        resp = client.post(
            f"/api/projects/{project_id}/export",
            params={"bidder_name": "某某智能科技有限公司", "template_id": template_id},
        )
        if resp.status_code != 200:
            print(f"   {label} 导出失败:", resp.text[:300])
            return 1
        out = tmp / f"标书_{label}.docx"
        out.write_bytes(resp.content)
        print(f"   OK，{label} → {out.name} ({len(resp.content)} bytes)")

    print("11) 版本历史")
    detail = client.get(f"/api/projects/{project_id}").json()
    first = detail["sections"][0]
    section_id = first["id"]
    generated_words = first["word_count"]

    versions = client.get(f"/api/sections/{section_id}/versions").json()
    if not versions:
        print("   异常：批量生成后没有历史版本")
        return 1
    print(f"   OK，生成后首章版本数 {len(versions)}（最新 v{versions[0]['version_no']}）")

    # 手工编辑制造新版本
    edited = "手工改写的测试内容。\n\n第二段：用于验证版本历史。"
    resp = client.patch(f"/api/sections/{section_id}", json={"content": edited})
    resp.raise_for_status()
    after_edit = client.get(f"/api/sections/{section_id}/versions").json()
    if len(after_edit) <= len(versions):
        print("   异常：手工编辑未产生新版本")
        return 1
    print(f"   OK，手工编辑后版本数 {len(after_edit)}")

    # 回滚到最早的生成版本
    oldest = after_edit[-1]
    resp = client.post(f"/api/sections/{section_id}/versions/{oldest['id']}/restore")
    resp.raise_for_status()
    restored = resp.json()
    print(f"   OK，回滚到 v{oldest['version_no']}，当前 {restored['word_count']} 字")
    if restored["word_count"] != generated_words:
        print(f"   警告：回滚后字数 {restored['word_count']} 与原始 {generated_words} 不一致")

    # 重建目录应先自动存档；标题未变的章节要保留正文与历史版本
    resp = client.post(f"/api/projects/{project_id}/outline")
    resp.raise_for_status()
    after_outline = client.get(f"/api/projects/{project_id}").json()
    kept = [s for s in after_outline["sections"] if s["content"].strip()]
    print(f"   OK，重建目录后保留 {len(kept)}/{len(after_outline['sections'])} 章内容")

    kept_versions = client.get(f"/api/sections/{after_outline['sections'][0]['id']}/versions").json()
    if kept and not kept_versions:
        print("   异常：章节被复用但历史版本丢失")
        return 1
    print(f"   OK，复用章节的历史版本仍为 {len(kept_versions)} 个")

    snaps = client.get(f"/api/projects/{project_id}/snapshots").json()
    if not snaps:
        print("   异常：重建目录前没有自动存档")
        return 1
    print(f"   OK，重建目录前已自动存档（快照 #{snaps[0]['id']}，{snaps[0]['filled_count']} 章有内容）")

    # 从快照整体恢复
    resp = client.post(f"/api/projects/{project_id}/snapshots/{snaps[0]['id']}/restore")
    resp.raise_for_status()
    recovered = resp.json()
    print(f"   OK，整本恢复 {recovered['section_count']} 个章节")

    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
