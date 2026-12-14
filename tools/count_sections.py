"""精确统计模板两个板块的字数（含/不含小标题两种口径都打印）。

python-docx 对合并单元格会重复返回同一批段落，必须先按 tc 去重，否则字数会翻几倍。
"""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document

ROOT = Path(__file__).resolve().parent.parent
DOCX = ROOT.parent / "交付" / "【赛题1-模板1】初赛-杭州电子科技大学-EWBOOM-林祺铭.docx"

BG = "1、方案的背景和价值"
HW = "2、华为云产品在"


def _n(text: str) -> int:
    """字数按「去空白后的字符数」算——模板里的换行、缩进不该算字。"""
    return len(re.sub(r"\s", "", text))


def paragraphs(path: Path) -> list[str]:
    doc = Document(str(path))
    seen: set[str] = set()
    out: list[str] = []
    for t in doc.tables:
        for row in t.rows:
            for c in row.cells:
                key = c._tc.getroottree().getpath(c._tc)
                if key in seen:
                    continue
                seen.add(key)
                out += [p.text.strip() for p in c.paragraphs if p.text.strip()]
    return out


def section(txt: list[str], start_prefix: str, stop_prefix: str) -> tuple[int, int]:
    i = next(k for k, x in enumerate(txt) if x.startswith(start_prefix))
    j = next(k for k, x in enumerate(txt) if k > i and x.startswith(stop_prefix))
    body = sum(_n(x) for x in txt[i + 1:j])
    head = _n(txt[i])
    return body, body + head


def main() -> int:
    txt = paragraphs(DOCX)
    bg_body, bg_all = section(txt, BG, HW)
    hw_body, hw_all = section(txt, HW, "技术方案介绍")
    print(f"背景   ：正文 {bg_body} 字，含小标题 {bg_all} 字（上限 500）")
    print(f"华为云 ：正文 {hw_body} 字，含小标题 {hw_all} 字（上限 1000）")
    ok = bg_all <= 500 and hw_all <= 1000
    print("结论：", "两个口径都达标" if ok else "含小标题口径超限，需要再压")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
