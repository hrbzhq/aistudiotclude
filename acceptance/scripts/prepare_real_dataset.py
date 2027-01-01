"""把真实招标文件与人工标注打包成验收数据集（acceptance/data_real）。

与 generate_dataset.py 的区别：
  那个脚本**造**合成样本，用来验证流程；
  本脚本用**真实文件 + 人工标注**，用来在真机上算召回率与误报——两种用途不能混。

用法：
    python acceptance/scripts/prepare_real_dataset.py --clean
    python acceptance/scripts/run_acceptance.py --dataset acceptance/data_real --mode acceptance

标注在 acceptance/labels/gold_*.json，用编辑器直接改；本脚本只负责搬运文件。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
LABELS = ROOT / "acceptance" / "labels"
OUT = ROOT / "acceptance" / "data_real"


def load_tenders(db_path: Path) -> dict[str, dict]:
    """招标记录按「项目编号」与「项目名称」双键索引，标注里写哪个都能命中。"""
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "select id, name, filename, stored_path, page_count, extracted_json from tenders"
    ).fetchall()
    con.close()

    index: dict[str, dict] = {}
    for row in rows:
        item = dict(row)
        try:
            extracted = json.loads(row["extracted_json"] or "{}")
        except json.JSONDecodeError:
            extracted = {}
        item["project_code"] = extracted.get("project_code", "")
        index[row["name"]] = item
        if item["project_code"]:
            index[item["project_code"]] = item
    return index


def _match_tender(tenders: dict[str, dict], label: dict) -> dict | None:
    """标注里写的是易读文件名，库里存的是原始上传名，只能靠编号与项目名对齐。"""
    code = (label.get("project_code") or "").strip()
    if code:
        for item in tenders.values():
            stored = (item.get("project_code") or "").strip()
            if stored and (stored.startswith(code) or code.startswith(stored)):
                return item
    name = (label.get("tender_name") or "").strip()
    if name:
        for item in tenders.values():
            if item.get("name", "")[:8] and item["name"][:8] in label.get("file", ""):
                return item
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="用真实文件与人工标注生成验收数据集")
    parser.add_argument("--db", default=str(BACKEND / "data_opt" / "app.db"), help="含招标记录的 SQLite")
    parser.add_argument("--out", default=str(OUT))
    parser.add_argument("--clean", action="store_true", help="先清空输出目录")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"找不到数据库：{db_path}")
        print("提示：先让演示库就位，或用 --db 指定含招标记录的数据文件")
        return 1

    out = Path(args.out)
    if args.clean and out.exists():
        shutil.rmtree(out)
    tender_dir = out / "tender"
    gold_dir = out / "gold"
    knowledge_dir = out / "knowledge"
    for path in (tender_dir, gold_dir, knowledge_dir):
        path.mkdir(parents=True, exist_ok=True)

    tenders = load_tenders(db_path)
    labels = sorted(LABELS.glob("gold_*.json"))
    if not labels:
        print(f"{LABELS} 下没有标注文件")
        return 1

    used = 0
    for label_path in labels:
        label = json.loads(label_path.read_text(encoding="utf-8"))
        tender = _match_tender(tenders, label)
        if tender is None:
            print(f"[跳过] {label_path.name}：找不到对应招标记录")
            continue

        source = BACKEND / tender["stored_path"]
        if not source.is_file():
            source = ROOT / tender["stored_path"]
        if not source.is_file():
            print(f"[跳过] {label_path.name}：源文件不存在 {tender['stored_path']}")
            continue

        target = tender_dir / label["file"]
        shutil.copy(source, target)
        shutil.copy(label_path, gold_dir / label_path.name)
        used += 1
        print(f"[招标] {label['file']}  ←  {source.name}（{target.stat().st_size // 1024} KB）")

    # 知识库素材：生成时要用，缺了会把模型逼出编造，评测结果会失真
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    docs = con.execute("select title, category, filename, stored_path from knowledge_docs").fetchall()
    con.close()

    manifest = []
    for doc in docs:
        source = BACKEND / doc["stored_path"]
        if not source.is_file():
            source = ROOT / doc["stored_path"]
        if not source.is_file():
            continue
        target_name = f"{doc['category']}_{source.name}"
        shutil.copy(source, knowledge_dir / target_name)
        manifest.append({"file": target_name, "category": doc["category"], "title": doc["title"]})
    (knowledge_dir / "_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"\n数据集已生成：{out}")
    print(f"  招标文件 {used} 份 / 标注 {used} 份 / 知识库素材 {len(manifest)} 份")
    if used < len(labels):
        print(f"  注意：{len(labels) - used} 份标注没找到对应文件，见上面的 [跳过] 行")
    return 0


if __name__ == "__main__":
    sys.exit(main())
