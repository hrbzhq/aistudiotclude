#!/usr/bin/env python3
"""按《真实文件验收测试方案》跑一遍完整流程，并自动与 Gold Set 比对。

两种模式：
    --mode pipeline    只验证流程能否走通（配 Mock 模型时用），不产出效果结论
    --mode acceptance  计算召回率 / 误报率 / 疑似幻觉，并给出验收判定

用法：
    # 1) 无模型时检查工程链路
    python acceptance/scripts/run_acceptance.py --mode pipeline

    # 2) 接真实模型后做验收
    python acceptance/scripts/run_acceptance.py --mode acceptance
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import time
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]

# --------------------------------------------------------------------------
# 文本归一化与匹配
# --------------------------------------------------------------------------
_PUNCT = re.compile(r"[\s　，。、；：？！“”‘’（）()《》【】\[\]·—\-_/\\|,.;:!?\"']+")


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return _PUNCT.sub("", text).lower()


def best_match(target: str, candidates: list[str]) -> tuple[float, str]:
    """返回 (相似度, 最相似的候选)。包含关系直接判满分。"""
    t = norm(target)
    if not t:
        return 0.0, ""
    best = (0.0, "")
    for cand in candidates:
        c = norm(cand)
        if not c:
            continue
        if t in c or c in t:
            return 1.0, cand
        ratio = difflib.SequenceMatcher(None, t, c).ratio()
        if ratio > best[0]:
            best = (ratio, cand)
    return best


THRESHOLD = 0.55

# 复合条款（一条 gold 里含多个以「；」「：」连接的分句）按分句覆盖度判定，
# 否则模型把表格里三行★条款各抽一条的正确行为反而会被判成漏检。
CLAUSE_SPLIT = re.compile(r"[；;：:]")


def _clause_coverage(target: str, candidates: list[str]) -> tuple[float, list[str]]:
    clauses = [c for c in CLAUSE_SPLIT.split(target) if len(norm(c)) >= 6]
    if len(clauses) < 3:
        return 0.0, []
    matched: list[str] = []
    for clause in clauses:
        score, cand = best_match(clause, candidates)
        if score >= 0.8:
            matched.append(cand)
    return len(matched) / len(clauses), matched


def grade(gold_items: list[dict], sys_texts: list[str]) -> dict:
    """逐条 gold 找最佳匹配，统计召回与误报。"""
    hits, misses = [], []
    matched_sys: set[int] = set()

    def mark(cand: str) -> None:
        for idx, text in enumerate(sys_texts):
            if text == cand:
                matched_sys.add(idx)
                break

    for item in gold_items:
        score, cand = best_match(item["text"], sys_texts)
        if score >= THRESHOLD:
            hits.append({**item, "matched": cand, "score": round(score, 2)})
            mark(cand)
            continue

        coverage, cands = _clause_coverage(item["text"], sys_texts)
        if coverage >= 0.6:
            hits.append({
                **item,
                "matched": cands[0] if cands else "",
                "score": round(coverage, 2),
                "composite": True,
            })
            for one in cands:
                mark(one)
            continue

        misses.append({**item, "score": round(score, 2)})

    false_positives = [t for i, t in enumerate(sys_texts) if i not in matched_sys]
    total = len(gold_items)
    return {
        "gold_total": total,
        "hit": len(hits),
        "recall": round(len(hits) / total, 3) if total else None,
        "composite_hits": sum(1 for h in hits if h.get("composite")),
        "misses": misses,
        "false_positive": false_positives,
        "fp_rate": round(len(false_positives) / len(sys_texts), 3) if sys_texts else None,
    }


# --------------------------------------------------------------------------
# 疑似幻觉筛查
# --------------------------------------------------------------------------
# 事实类型的定义与生产端共用一份（app/services/factcheck.py），避免两套口径：
# 验收时判「编造」的标准，必须和系统运行时遮罩的标准完全一致。
sys.path.insert(0, str(ROOT / "backend"))
from app.services.factcheck import scan as scan_facts  # noqa: E402


def screen_hallucination(sections: list[dict], corpus: str) -> list[dict]:
    """把生成正文中的具体事实与素材语料比对，找不到出处的列为疑似编造。

    这是**筛查工具**，不是判决器：语料里换个写法的正确事实也会被列出来，
    必须人工复核。它的价值在于把需要核对的范围从"整篇"缩到"几十个词"。
    """
    findings: list[dict] = []

    for section in sections:
        content = section.get("content") or ""
        if not content.strip():
            continue
        for item in scan_facts(content, corpus):
            findings.append({"section": section.get("title", ""), **item})
    # 去重
    seen, unique = set(), []
    for f in findings:
        key = (f["section"], f["type"], f["value"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(f)
    return unique


# --------------------------------------------------------------------------
# 语料（用于幻觉筛查的"事实边界"）
# --------------------------------------------------------------------------
def build_corpus(dataset: Path) -> str:
    """把知识库素材与招标文件原文拼成语料。优先用项目自身的解析器。

    跳过扫描件：同一份内容已有电子版样本，对扫描件再跑一次 OCR 只是白白耗时，
    而且这里跑在客户端进程里，模型配置与服务端未必一致。
    """
    sys.path.insert(0, str(ROOT / "backend"))
    try:
        from app.config import settings  # noqa: PLC0415
        from app.services.parser import parse_document  # noqa: PLC0415

        settings.ocr_provider = "none"  # 建语料不需要 OCR
    except Exception as exc:  # pragma: no cover
        print(f"   [警告] 无法导入解析器（{exc}），幻觉筛查语料将为空，精度会下降")
        return ""

    parts: list[str] = []
    for sub in ("knowledge", "tender"):
        for path in sorted((dataset / sub).glob("*")):
            if path.suffix.lower() not in {".pdf", ".docx", ".txt"}:
                continue
            if "扫描件" in path.name:
                continue
            try:
                parts.append(parse_document(path).text)
            except Exception:
                continue
    return "\n".join(parts)


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(description="验收流程自动执行与比对")
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--dataset", default="acceptance/data")
    parser.add_argument("--report", default="acceptance/report")
    parser.add_argument("--mode", choices=["pipeline", "acceptance"], default="pipeline")
    parser.add_argument("--timeout", type=int, default=1800, help="单项目生成等待上限（秒）")
    parser.add_argument("--skip-generate", action="store_true", help="跳过章节生成（只测解析与抽取）")
    parser.add_argument("--username", default="admin", help="登录账号")
    parser.add_argument("--password", default="Admin@12345", help="登录密码")
    args = parser.parse_args()

    dataset = (ROOT / args.dataset).resolve()
    report_dir = (ROOT / args.report).resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    client = httpx.Client(base_url=args.base, timeout=120)
    result: dict = {"mode": args.mode, "started_at": stamp, "base": args.base, "samples": []}

    # 0. 登录
    resp = client.post("/api/auth/login", json={"username": args.username, "password": args.password})
    if resp.status_code == 401:
        print("登录失败：请用 --username/--password 指定有效账号")
        print("提示：首次启动的管理员密码见服务端日志，或通过 ADMIN_INITIAL_PASSWORD 配置")
        return 1
    resp.raise_for_status()
    client.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
    print(f"已登录：{args.username}（{resp.json()['user']['role']}）")

    # 1. 环境体检
    print("1) 环境体检")
    health = client.get("/api/system/health", params={"probe_model": "true"}).json()
    ocr_info = client.get("/api/system/ocr").json()
    print(f"   模型: {health.get('llm_model')} @ {health.get('llm_base_url')}")
    print(f"   连通: {health.get('model', {}).get('chat_ok')} / embed: {health.get('model', {}).get('embed_ok')}")
    print(f"   OCR : {ocr_info.get('active')}（{ocr_info.get('reason', '-')}）")
    result["env"] = {"health": health, "ocr": ocr_info}

    # 1. 知识库入库
    print("2) 知识库入库")
    manifest = json.loads((dataset / "knowledge" / "_manifest.json").read_text(encoding="utf-8"))
    kb_count = 0
    for item in manifest:
        path = dataset / "knowledge" / item["file"]
        with path.open("rb") as fh:
            resp = client.post(
                "/api/knowledge/documents",
                files={"file": (item["file"], fh)},
                data={"category": item["category"], "title": item["title"]},
            )
        if resp.status_code >= 400:
            print(f"   [失败] {item['file']}: {resp.text[:120]}")
            continue
        kb_count += 1
    print(f"   已入库 {kb_count}/{len(manifest)} 份")
    result["knowledge_uploaded"] = kb_count

    # 2. 逐样本处理
    gold_dir = dataset / "gold"
    gold_files = sorted(gold_dir.glob("gold_*.json"))
    overview: list[dict] = []

    for gold_path in gold_files:
        gold = json.loads(gold_path.read_text(encoding="utf-8"))
        sample = gold["file"]
        print(f"\n3) 样本 {sample}")
        sample_result: dict = {"file": sample, "form": gold.get("form", "电子版")}

        # 2.1 上传并等待解析
        path = dataset / "tender" / sample
        with path.open("rb") as fh:
            resp = client.post(
                "/api/tenders",
                files={"file": (sample, fh)},
                data={"name": sample.split("_")[0]},
            )
        resp.raise_for_status()
        tender_id = resp.json()["id"]

        for _ in range(300):
            detail = client.get(f"/api/tenders/{tender_id}").json()
            if detail.get("parse_status") in {"ready", "failed"}:
                break
            time.sleep(2)

        extraction = detail.get("extracted") or {}
        print(f"   解析状态: {detail.get('parse_status')} | 星号项 {len(extraction.get('star_requirements', []))} "
              f"| 资质 {len(extraction.get('qualifications', []))} | 评分项 {len(extraction.get('scoring_items', []))}")
        if detail.get("parse_warning"):
            print(f"   识别提示: {detail['parse_warning']}")
        if detail.get("parse_status") == "failed":
            print(f"   [失败] {detail.get('parse_error', '')[:160]}")
            sample_result["parse_failed"] = detail.get("parse_error")
            result["samples"].append(sample_result)
            continue

        sample_result["parse_status"] = detail.get("parse_status")
        sample_result["parse_warning"] = detail.get("parse_warning")

        # 2.2 标量字段（直接印在封面上），逐个比对
        scalar_gold = gold.get("scalars") or {}
        if scalar_gold:
            scalar_hits = 0
            rows: list[dict] = []
            for key, expect in scalar_gold.items():
                actual = str(extraction.get(key, "") or "")
                ok = norm(actual) == norm(str(expect))
                scalar_hits += int(ok)
                rows.append({"field": key, "expect": expect, "actual": actual, "ok": ok})
            print(f"   标量 {scalar_hits}/{len(scalar_gold)} 正确")
            for row in rows:
                if not row["ok"]:
                    print(f"     [错] {row['field']}：期望 {row['expect']!r} 实得 {row['actual']!r}")
            sample_result["scalars"] = {
                "hit": scalar_hits, "total": len(scalar_gold), "detail": rows
            }

        # 2.3 比对抽取结果
        star_sys = [i.get("content", "") for i in extraction.get("star_requirements", [])]
        qual_sys = [
            f"{i.get('name', '')} {i.get('requirement', '')}".strip()
            for i in extraction.get("qualifications", [])
        ]
        score_sys = [i.get("item", "") for i in extraction.get("scoring_items", [])]

        # 标注里没写的项视为「本次不评」；显式写成空数组表示「真值为 0」，
        # 用来验证系统不会凭空造出条款，两者不能混为一谈
        g_star = grade(gold.get("star_requirements") or [], star_sys)
        g_qual = grade(gold.get("qualifications") or [], qual_sys)
        g_score = grade(gold.get("scoring_items") or [], score_sys)

        def _show(label: str, key: str, g: dict, sys_texts: list[str]) -> None:
            if key not in gold:
                print(f"   {label} 未标注，跳过")
                return
            if g["gold_total"] == 0:
                extra = "（均属误报）" if sys_texts else "（正确保持为空）"
                print(f"   {label} 真值为 0，系统抽出 {len(sys_texts)} 条{extra}")
                return
            print(f"   {label}召回 {g['hit']}/{g['gold_total']} = {g['recall']}  "
                  f"误报 {len(g['false_positive'])}")

        _show("星号项", "star_requirements", g_star, star_sys)
        if g_star["composite_hits"]:
            print(f"   （其中 {g_star['composite_hits']} 条为复合条款，按分句覆盖判定）")
        _show("资质", "qualifications", g_qual, qual_sys)
        _show("评分项", "scoring_items", g_score, score_sys)
        for miss in g_star["misses"]:
            print(f"     [漏检] {miss['id']} ({miss.get('trap', '-')}): {miss['text'][:50]}")

        sample_result["star"] = g_star
        sample_result["qualification"] = g_qual
        sample_result["scoring"] = g_score

        # 2.3 生成与合规（可选）
        if not args.skip_generate:
            resp = client.post("/api/projects", json={"tender_id": tender_id, "name": f"验收-{sample}"})
            resp.raise_for_status()
            project_id = resp.json()["id"]
            client.post(f"/api/projects/{project_id}/outline").raise_for_status()
            client.post(f"/api/projects/{project_id}/generate").raise_for_status()

            waited = 0
            while waited < args.timeout:
                proj = client.get(f"/api/projects/{project_id}").json()
                if proj.get("status") in {"done", "failed"}:
                    break
                time.sleep(5)
                waited += 5
            sections = proj.get("sections", [])
            filled = [s for s in sections if (s.get("content") or "").strip()]
            print(f"   生成: {len(filled)}/{len(sections)} 章有内容")

            client.post(f"/api/projects/{project_id}/compliance")
            report = client.get(f"/api/projects/{project_id}/compliance").json()
            print(f"   合规: 覆盖 {report.get('covered')} / 部分 {report.get('partial')} / 缺失 {report.get('missing')}")

            pending = client.get(f"/api/projects/{project_id}/pending-placeholders").json()
            print(f"   待补充占位: {pending.get('count', 0)} 处")

            sample_result.update({
                "project_id": project_id,
                "sections_total": len(sections),
                "sections_filled": len(filled),
                "compliance": {"covered": report.get("covered"), "partial": report.get("partial"),
                               "missing": report.get("missing")},
                "pending_placeholders": pending.get("count", 0),
            })

            # 导出
            out_name = f"标书_{sample.split('_')[0]}.docx"
            try:
                resp = client.post(
                    f"/api/projects/{project_id}/export",
                    params={"bidder_name": "某某智能科技有限公司"},
                )
                resp.raise_for_status()
                (report_dir / f"{stamp}_{out_name}").write_bytes(resp.content)
                print(f"   导出: {out_name} ({len(resp.content)} bytes)")
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 409:
                    # 导出闸门生效：带未处理的事实/算术问题时系统拒绝出件，这是预期行为
                    reason = ""
                    try:
                        reason = (exc.response.json().get("detail") or {}).get("message", "")
                    except Exception:
                        reason = exc.response.text[:160]
                    print(f"   [导出被拦截] {reason or '存在未处理问题'}")
                else:
                    print(f"   [导出失败] {exc}")
            except Exception as exc:
                print(f"   [导出失败] {exc}")

            result.setdefault("_sections", {})[sample] = sections
        result["samples"].append(sample_result)
        overview.append(sample_result)

    # 3. 幻觉筛查
    print("\n4) 疑似幻觉筛查")
    corpus = build_corpus(dataset)
    print(f"   语料规模: {len(corpus)} 字符")
    all_findings: dict[str, list[dict]] = {}
    for sample, sections in (result.get("_sections") or {}).items():
        findings = screen_hallucination(sections, corpus)
        all_findings[sample] = findings
        print(f"   {sample}: 疑似 {len(findings)} 处")
        for f in findings[:8]:
            print(f"     - [{f['type']}] {f['value']}  （{f['section']}）")
        if len(findings) > 8:
            print(f"     ... 另有 {len(findings) - 8} 处，见报告")
    result["hallucination_findings"] = all_findings
    result.pop("_sections", None)

    # 4. 指标汇总与判定
    print("\n5) 指标汇总")
    summary: dict = {}
    if overview:
        star_gold = sum(s["star"]["gold_total"] for s in overview if "star" in s)
        star_hit = sum(s["star"]["hit"] for s in overview if "star" in s)
        summary["star_recall"] = round(star_hit / star_gold, 3) if star_gold else None
        qual_gold = sum(s["qualification"]["gold_total"] for s in overview if "qualification" in s)
        qual_hit = sum(s["qualification"]["hit"] for s in overview if "qualification" in s)
        summary["qualification_recall"] = round(qual_hit / qual_gold, 3) if qual_gold else None
        score_gold = sum(s["scoring"]["gold_total"] for s in overview if "scoring" in s)
        score_hit = sum(s["scoring"]["hit"] for s in overview if "scoring" in s)
        summary["scoring_recall"] = round(score_hit / score_gold, 3) if score_gold else None
        summary["hallucination_suspects"] = sum(len(v) for v in all_findings.values())
        summary["samples"] = len(overview)

        print(f"   星号项召回率     : {summary['star_recall']}")
        print(f"   资质门槛召回率   : {summary['qualification_recall']}")
        print(f"   评分细则召回率   : {summary['scoring_recall']}")
        print(f"   疑似幻觉         : {summary['hallucination_suspects']} 处（需人工复核）")

    verdict = None
    if args.mode == "acceptance" and summary:
        reasons = []
        if (summary["star_recall"] or 0) < 0.90:
            reasons.append(f"星号项召回率 {summary['star_recall']} < 0.90（一票否决 V2）")
        if (summary["qualification_recall"] or 0) < 0.90:
            reasons.append(f"资质门槛召回率 {summary['qualification_recall']} < 0.90")
        if (summary["scoring_recall"] or 0) < 0.90:
            reasons.append(f"评分细则召回率 {summary['scoring_recall']} < 0.90")
        if summary["hallucination_suspects"] > 0:
            reasons.append(f"存在 {summary['hallucination_suspects']} 处疑似幻觉待复核（V1 需人工确认）")

        if any("一票否决" in r for r in reasons):
            verdict = "不通过"
        elif reasons:
            verdict = "需人工复核后判定"
        else:
            verdict = "指标达标（幻觉仍需人工逐条确认）"
        summary["verdict"] = verdict
        summary["reasons"] = reasons
        print(f"\n   判定: {verdict}")
        for r in reasons:
            print(f"     - {r}")
    elif args.mode == "pipeline":
        print("\n   [pipeline 模式] 不做验收判定。配 Mock 模型跑出的指标无意义，仅验证流程可走通。")

    result["summary"] = summary
    result["verdict"] = verdict

    # 5. 输出报告
    json_path = report_dir / f"report_{stamp}.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    md_lines = [
        f"# 验收执行报告 {stamp}",
        "",
        f"- 模式：**{args.mode}**",
        f"- 模型：`{health.get('llm_model')}` @ `{health.get('llm_base_url')}`",
        f"- OCR：`{ocr_info.get('active')}`",
        f"- 样本数：{summary.get('samples', 0)}",
        "",
        "## 指标汇总",
        "",
        "| 指标 | 值 | 验收门槛 |",
        "|------|----|---------|",
        f"| 星号项召回率 | {summary.get('star_recall')} | ≥ 0.95（< 0.90 一票否决） |",
        f"| 资质门槛召回率 | {summary.get('qualification_recall')} | ≥ 0.90 |",
        f"| 评分细则召回率 | {summary.get('scoring_recall')} | ≥ 0.90 |",
        f"| 疑似幻觉 | {summary.get('hallucination_suspects')} 处 | 需人工确认，有编造即否决 |",
        "",
        f"**判定：{verdict or '未判定（pipeline 模式）'}**",
        "",
        "## 逐样本明细",
        "",
    ]
    for s in overview:
        md_lines += [
            f"### {s['file']}",
            "",
            f"- 解析：{s.get('parse_status')}",
            f"- 识别提示：{s.get('parse_warning') or '无'}",
        ]
        if "star" in s:
            md_lines.append(
                f"- 星号项：召回 {s['star']['hit']}/{s['star']['gold_total']}"
                f"（{s['star']['recall']}），误报 {len(s['star']['false_positive'])}"
            )
        if s.get("sections_total"):
            md_lines.append(f"- 生成：{s['sections_filled']}/{s['sections_total']} 章有内容")
        if s.get("star", {}).get("misses"):
            md_lines.append("- **漏检星号项：**")
            for m in s["star"]["misses"]:
                md_lines.append(f"  - `{m['id']}`（{m.get('trap', '-')}）：{m['text']}")
        md_lines.append("")

    if any(all_findings.values()):
        md_lines += ["## 疑似幻觉清单（须逐条人工复核）", ""]
        for sample, findings in all_findings.items():
            if not findings:
                continue
            md_lines.append(f"### {sample}")
            md_lines.append("")
            md_lines.append("| 章节 | 类型 | 值 |")
            md_lines.append("|------|------|-----|")
            for f in findings:
                md_lines.append(f"| {f['section']} | {f['type']} | `{f['value']}` |")
            md_lines.append("")

    md_path = report_dir / f"report_{stamp}.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")

    print(f"\n报告已生成：\n  {md_path}\n  {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
