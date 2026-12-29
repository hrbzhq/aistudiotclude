"""报价数字的算术自洽校验：分项加起来对不对、单价乘数量对不对、大小写是否一致。

词级校验与关联校验都回答「这个数字从哪来」，回答不了「这个数字自相矛盾」。
标书里最常见的硬伤恰恰是算术：

    分项合计 486 万元，但四行明细加起来是 512 万元
    单价 12 万元 × 数量 40 = 512 万元，但金额列写 486 万元
    报价「肆佰捌拾陆万元整（512 万元）」

这类错误不是编造，两个数都是真的，只是对不上。模型、模板、人工复制粘贴都会引入。

只做三类**可判定**的校验，且只在结构明确的位置做，避免误报：

| 类型 | 判定位置 | 规则 |
|------|----------|------|
| `unit_price` | Markdown 表格，表头同时有「数量」「单价」「金额」列 | 单行内 `数量 × 单价 ≈ 金额`（容差 1%，最少 1 元） |
| `sum` | Markdown 表格中含「合计/总计」的行 | 其余行的金额列之和 ≈ 合计行金额 |
| `capital` | 同一句话 | 中文大写金额与阿拉伯数字金额一致 |

文本段落里的「A、B、C 合计 D」这类自由表述**不校验** —— 分项与合计的边界靠语义，
正则判不准，宁可漏报。表格与大小写是结构清晰的场景，误报率可以压到很低。
"""

from __future__ import annotations

import re

_AMOUNT_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(万元|元)")
_CELL_NUM_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")

_TOTAL_CELL = re.compile(r"^(合计|总计|小计|总价|总金额|合价)$")
_TOTAL_LABEL = re.compile(r"(合计|总计|小计|总价|总金额)")

_COL_QTY = ("数量", "工程量")
_COL_PRICE = ("单价",)
_COL_AMOUNT = ("金额", "小计", "合价", "总价")

_CAPITAL_RE = re.compile(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿元圆角分整]{2,}")
_CN_DIGITS = {
    "零": 0, "壹": 1, "贰": 2, "叁": 3, "肆": 4, "伍": 5,
    "陆": 6, "柒": 7, "捌": 8, "玖": 9, "两": 2,
}
_CN_UNITS = {"拾": 10, "佰": 100, "仟": 1000}

TOLERANCE_RATE = 0.01
TOLERANCE_MIN = 1.0

_PLACEHOLDER = re.compile(r"【待补充[^】]*】")
_RAW_IN_PLACEHOLDER = re.compile(r"原写\s*([^，,）)]+)")


def restore_placeholders(text: str) -> str:
    """把占位里保留的原值放回去，**仅供算术校验**。

    事实被遮罩后金额变成【待补充：金额（原写 486 万元，素材中无出处）】，
    直接校验会失去输入。算术关系是数字之间的事，与「有没有出处」无关，
    所以先还原再算——否则一旦遮罩，分红合计之类的错误就永远发现不了。
    """
    def _repl(match: re.Match[str]) -> str:
        inner = _RAW_IN_PLACEHOLDER.search(match.group())
        return inner.group(1).strip() if inner else ""

    return _PLACEHOLDER.sub(_repl, text or "")


def _to_number(text: str) -> float | None:
    cleaned = (text or "").replace(",", "").replace("，", "").strip()
    match = _CELL_NUM_RE.search(cleaned)
    if not match:
        return None
    try:
        return float(match.group())
    except ValueError:
        return None


def _unit_of(text: str) -> str:
    return "万元" if "万" in (text or "") else "元"


def _to_yuan(text: str) -> float | None:
    """把「486 万元」「1234 元」统一换算成元。"""
    match = _AMOUNT_RE.search((text or "").replace(",", ""))
    if not match:
        return None
    value = float(match.group(1))
    return value * 10000 if match.group(2) == "万元" else value


def parse_capital(text: str) -> float | None:
    """解析中文大写金额为元。无法解析返回 None。"""
    cleaned = (text or "").strip().replace("圆", "元").replace("整", "")
    if not cleaned:
        return None

    result = 0.0
    section = 0.0
    number = 0.0
    hit = False

    for char in cleaned:
        if char in _CN_DIGITS:
            number = float(_CN_DIGITS[char])
            hit = True
        elif char in _CN_UNITS:
            section += (number or 1) * _CN_UNITS[char]
            number = 0.0
            hit = True
        elif char == "万":
            result += (section + number) * 10000
            section = 0.0
            number = 0.0
            hit = True
        elif char == "亿":
            result = (result + section + number) * 100000000
            section = 0.0
            number = 0.0
            hit = True
        elif char == "元":
            section += number
            result += section
            section = 0.0
            number = 0.0
            hit = True
        elif char in ("角", "分"):
            result += (number or 1) * (0.1 if char == "角" else 0.01)
            number = 0.0
            hit = True
        else:
            return None

    result += section + number
    return result if hit else None


def tables(text: str) -> list[list[list[str]]]:
    """从 Markdown 文本里切出表格（每张表是行列表，每行是单元格列表）。"""
    blocks: list[list[list[str]]] = []
    current: list[list[str]] = []

    for line in (text or "").split("\n"):
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|") and len(stripped) > 2:
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if all(set(cell) <= set("-: ") for cell in cells):  # 分隔行
                continue
            current.append(cells)
        else:
            if current:
                blocks.append(current)
                current = []
    if current:
        blocks.append(current)
    return blocks


def _column(header: list[str], names: tuple[str, ...]) -> int | None:
    for index, cell in enumerate(header):
        if any(name in cell for name in names):
            return index
    return None


def _cell(cells: list[str], index: int | None) -> str:
    if index is None or index >= len(cells):
        return ""
    return cells[index]


def _close(left: float, right: float) -> bool:
    return abs(left - right) <= max(TOLERANCE_MIN, abs(right) * TOLERANCE_RATE)


def check_table_math(text: str) -> list[dict]:
    """表格内：单价×数量=金额，以及分项之和=合计。"""
    findings: list[dict] = []

    for table in tables(text):
        if len(table) < 2:
            continue
        header = table[0]
        qty_idx = _column(header, _COL_QTY)
        price_idx = _column(header, _COL_PRICE)
        amount_idx = _column(header, _COL_AMOUNT)

        # 1) 单价 × 数量 = 金额
        if None not in (qty_idx, price_idx, amount_idx):
            for row in table[1:]:
                if _TOTAL_CELL.match(_cell(row, 0)) or _TOTAL_LABEL.search(_cell(row, 0)):
                    continue
                qty = _to_number(_cell(row, qty_idx))
                price_text = _cell(row, price_idx)
                amount_text = _cell(row, amount_idx)
                price = _to_number(price_text)
                amount = _to_number(amount_text)
                if None in (qty, price, amount):
                    continue
                # 单价与金额单位不同则无法直接相乘，跳过以免误判
                if _unit_of(price_text) != _unit_of(amount_text):
                    continue
                if not _close(qty * price, amount):
                    findings.append({
                        "type": "算术",
                        "kind": "unit_price",
                        "value": (
                            f"{_cell(row, 0) or '明细行'}：数量 {qty:g} × 单价 {price:g}"
                            f" = {qty * price:g}，但金额写 {amount:g}"
                        ),
                        "reason": "arithmetic",
                    })

        # 2) 分项之和 = 合计
        if amount_idx is None:
            continue
        total_row = None
        subtotal = 0.0
        for row in table[1:]:
            label = _cell(row, 0)
            if _TOTAL_CELL.match(label) or _TOTAL_LABEL.search(label):
                total_row = row
                continue
            value = _to_number(_cell(row, amount_idx))
            if value is not None:
                subtotal += value * (10000 if _unit_of(_cell(row, amount_idx)) == "万元" else 1)

        if total_row is None:
            continue
        total_text = _cell(total_row, amount_idx) or " ".join(total_row)
        total = _to_number(_cell(total_row, amount_idx))
        if total is None:
            total = _to_number(total_text)
            if total is None:
                continue
        if _unit_of(_cell(total_row, amount_idx)) == "万元":
            total *= 10000

        if subtotal > 0 and not _close(subtotal, total):
            findings.append({
                "type": "算术",
                "kind": "sum",
                "value": (
                    f"分项合计 {subtotal:,.0f} 元，与表中合计 {total:,.0f} 元不符"
                ),
                "reason": "arithmetic",
            })

    return findings


def check_capital(text: str) -> list[dict]:
    """同一句里的大小写金额必须一致。"""
    findings: list[dict] = []

    for sentence in re.split(r"[。！？；\n]", text or ""):
        if not sentence.strip():
            continue
        capitals = [item for item in _CAPITAL_RE.findall(sentence) if len(item) >= 3]
        if not capitals:
            continue
        amounts = _AMOUNT_RE.findall(sentence)
        if not amounts:
            continue
        arabic = [
            float(value.replace(",", "")) * (10000 if unit == "万元" else 1)
            for value, unit in amounts
        ]
        for capital in capitals:
            parsed = parse_capital(capital)
            if parsed is None or parsed <= 0:
                continue
            if not any(_close(parsed, value) for value in arabic):
                findings.append({
                    "type": "算术",
                    "kind": "capital",
                    "value": (
                        f"大写「{capital}」= {parsed:,.0f} 元，与同句的 "
                        f"{arabic[0]:,.0f} 元不一致"
                    ),
                    "reason": "arithmetic",
                })

    return findings


def check(text: str) -> list[dict]:
    """跑全部算术校验。返回的条目**不遮罩**，只标记并拦截导出。"""
    restored = restore_placeholders(text)
    return check_table_math(restored) + check_capital(restored)
