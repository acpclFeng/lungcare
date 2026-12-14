# -*- coding: utf-8 -*-
"""用最新的 交付/架构图_华为云.png 替换 docx 中的架构图，并按比例更新尺寸。"""
from pathlib import Path

from docx import Document
from docx.shared import Cm
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
DOCX = ROOT / "交付" / "【赛题1-模板1】初赛-杭州电子科技大学-EWBOOM-林祺铭.docx"
PNG = ROOT / "交付" / "架构图_华为云.png"
WIDTH_CM = 13.8  # 留出页内空间，避免图被挤到下一页造成半页空白


def main():
    doc = Document(str(DOCX))
    assert len(doc.inline_shapes) == 1, f"expected 1 inline image, got {len(doc.inline_shapes)}"
    shape = doc.inline_shapes[0]
    rid = shape._inline.graphic.graphicData.pic.blipFill.blip.embed
    part = doc.part.related_parts[rid]
    part._blob = PNG.read_bytes()
    w, h = Image.open(PNG).size
    shape.width = Cm(WIDTH_CM)
    shape.height = Cm(WIDTH_CM * h / w)
    doc.save(str(DOCX))
    print(f"image replaced: rid={rid} {w}x{h}, {WIDTH_CM}cm x {WIDTH_CM*h/w:.1f}cm")


if __name__ == "__main__":
    main()
