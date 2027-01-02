"""打发布包：纯净版（只有代码）与演示版（含演示库与样例产物）。

    python scripts/package.py [--date 20270102]

编排原则：代码与数据分离。纯净版给甲方部署用，不含任何客户文件；
演示版用于内部演练与验收，带一套可跑的演示库。
"""

from __future__ import annotations

import argparse
import sys
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 两个包都带的
COMMON = [
    "backend/app", "backend/scripts", "backend/requirements.txt", "backend/requirements-ocr.txt",
    "frontend", "docs", "acceptance/README.md", "acceptance/scripts", "acceptance/labels",
    "scripts", "start.sh", "start.bat", "部署说明.md", "README.md", "QUICKSTART.md",
    "CODE_WIKI.md", "Dockerfile", "docker-compose.yml", ".gitignore",
]

# 只在演示版里带的运行时数据
DEMO = ["backend/data"]

EXCLUDE_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", "exports"}
EXCLUDE_SUFFIX = {".pyc", ".pyo", ".zip", ".log"}


def collect(paths: list[str], include_exports: bool = False) -> list[Path]:
    files: list[Path] = []
    for item in paths:
        target = ROOT / item
        if target.is_file():
            files.append(target)
            continue
        if not target.is_dir():
            continue
        for path in target.rglob("*"):
            if not path.is_file():
                continue
            if any(part in EXCLUDE_DIRS for part in path.relative_to(ROOT).parts):
                if include_exports and path.parent.name == "exports":
                    pass
                else:
                    continue
            if path.suffix in EXCLUDE_SUFFIX:
                continue
            files.append(path)
    return files


def write_zip(zip_path: Path, files: list[Path]) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(files):
            zf.write(path, path.relative_to(ROOT).as_posix())


def main() -> int:
    parser = argparse.ArgumentParser(description="打纯净版与演示版发布包")
    parser.add_argument("--date", default=date.today().strftime("%Y%m%d"))
    args = parser.parse_args()

    clean_name = f"bid-agent-clean-{args.date}.zip"
    demo_name = f"bid-agent-demo-{args.date}.zip"

    clean_files = collect(COMMON)
    write_zip(ROOT / clean_name, clean_files)
    print(f"{clean_name}：{len(clean_files)} 个文件")

    demo_files = collect(COMMON + DEMO + ["acceptance/data_real", "deliverables"], include_exports=True)
    if not (ROOT / "backend/data/app.db").is_file():
        print("警告：backend/data/app.db 不存在，演示包里将没有可跑数据")
    write_zip(ROOT / demo_name, demo_files)
    print(f"{demo_name}：{len(demo_files)} 个文件")

    for name in (clean_name, demo_name):
        with zipfile.ZipFile(ROOT / name) as zf:
            bad = zf.testzip()
            print(f"  {name} 校验 {'通过' if bad is None else f'失败：{bad}'}，"
                  f"{(ROOT / name).stat().st_size // 1024 // 1024} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
