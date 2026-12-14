"""把《模板 1》里「华为云使用价值」一节压到 1000 字以内（含标题）。

背景：该模板对每个板块有建议字数上限（背景 ≤500，华为云价值 ≤1000）。
我们的正文写到了 1002 字（含小标题），只超两个字，但审核是机械的，
所以这里做一次最小幅度的删改——只动"量化对照"那一段的收尾句，不改事实与数字。

用法：python tools/trim_huawei_section.py [--apply]
不带 --apply 时只报告字数。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from docx import Document

DOCX = Path(__file__).resolve().parents[2] / "交付" / \
    "【赛题1-模板1】初赛-杭州电子科技大学-EWBOOM-林祺铭.docx"

LIMIT = 1000


def _count(s: str) -> int:
    return len(re.sub(r"\s", "", s))


def _paragraphs(doc) -> list:
    """按 xpath 去重地取出所有单元格段落（合并单元格在 python-docx 里会重复返回）。"""
    seen, out = set(), []
    for t in doc.tables:
        for row in t.rows:
            for c in row.cells:
                path = c._tc.getroottree().getpath(c._tc)
                if path in seen:
                    continue
                seen.add(path)
                out.extend(p for p in c.paragraphs if p.text.strip())
    return out


def section_len(paras) -> tuple[int, int]:
    """返回 (含标题字数, 正文起始索引)。"""
    i = next(k for k, p in enumerate(paras) if p.text.startswith("2、华为云产品在"))
    j = next(k for k, p in enumerate(paras) if p.text.startswith("技术方案介绍"))
    return sum(_count(p.text) for p in paras[i:j]), i


def set_text(para, text: str) -> None:
    """保留首个 run 的字体格式，把整段文字换掉。"""
    if not para.runs:
        para.add_run(text)
        return
    para.runs[0].text = text
    for r in para.runs[1:]:
        r.text = ""


OLD_TAIL = "我们认为这才是「想法到应用」的真正含义：把人的时间从语法与配置里解放出来，挪到问题本身。"
NEW_TAIL = "把人的时间从语法与配置里解放出来，挪到问题本身——这才是「想法到应用」。"
OLD_HEAD = "一个有基本编程概念、但不熟悉 Web 与云服务的学生"
NEW_HEAD = "一个会写脚本、但不熟悉 Web 与云服务的学生"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    doc = Document(str(DOCX))
    paras = _paragraphs(doc)
    total, start = section_len(paras)
    print(f"华为云一节当前：{total} 字（上限 {LIMIT}）")
    if total <= LIMIT and not args.apply:
        return 0

    changed = 0
    for p in paras[start:]:
        if p.text.startswith("技术方案介绍"):
            break
        if not p.text.startswith("量化对照"):
            continue
        new = p.text.replace(OLD_TAIL, NEW_TAIL).replace(OLD_HEAD, NEW_HEAD)
        if new != p.text:
            set_text(p, new)
            changed += 1
    print(f"改写段落：{changed}")

    if not args.apply:
        print("（未写入，加 --apply 才保存）")
        return 0

    doc.save(str(DOCX))
    total2, _ = section_len(_paragraphs(Document(str(DOCX))))
    print(f"改写后：{total2} 字（上限 {LIMIT}）")
    return 0 if total2 <= LIMIT else 1


if __name__ == "__main__":
    raise SystemExit(main())
