# -*- coding: utf-8 -*-
"""往初赛 docx 的「技术方案」里补「关键模块 4：纵向随访与生长判读」。

插在「关键模块 3」之后、「方案最终达到的效果」之前。
幂等 + 自愈：如果之前误插到了单元格末尾，会先清理再按正确位置重插。
"""
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from pathlib import Path

DOCX = str(Path(__file__).resolve().parents[2] / "交付" / "【赛题1-模板1】初赛-杭州电子科技大学-EWBOOM-林祺铭.docx")
BODY_FONT = "仿宋"
MONO_FONT = "Consolas"
GREY = RGBColor(0x44, 0x44, 0x44)

TITLE = "关键模块 4：纵向随访与生长判读（VDT）"
ANCHOR_TEXT = "方案最终达到的效果"

PARAS = [
    "一次概率只能回答「这次像不像癌」，决定下一次什么时候复查的是生长速度。"
    "我们把「体积倍增时间（VDT）」做成了与检出并行的一条链路：医生录入每次的结节径线，"
    "系统按球体体积换算后给出 VDT、年增长速率、状态与下次复查日期。VDT 的定义是体积翻一倍所需的天数：",
]

FORMULA = "VDT = (ln2 / 3) · Δt / ln(d1 / d0)     （d0、d1 为前后两次最长径，Δt 为间隔天数）"

PARAS2 = [
    "判读阈值取文献常用的 400 天与 600 天：VDT < 400 天判「可疑生长」，> 600 天判「稳定」，"
    "中间 400~600 天单独列为「生长待定」，这一段既不能报稳定也不能报生长，"
    "临床上就是要更近一次复查来定性，把它藏进「稳定」里是不诚实的。",

    "在此之上是一台六态状态机：新发现 / 生长中 / 生长待定 / 稳定 / 缩小 / 失访。"
    "计划复查日由模型给出的 3/6/12 个月推出；超过计划日 90 天未复查标为「失访」，"
    "但生长中的病例不因逾期而降级，风险优先级高于流程状态。这条规则正是针对"
    "县域「随访靠 Excel 和电话、失访率高」的痛点。",

    "一个必须交代的取舍：径线不吃图像估计值。我们试过用 ROI 阈值分割反推等效直径，"
    "在演示病例上偏差可达 2 倍（20 mm 的结节估成 13 mm，30 mm 的估成 72 mm），"
    "因为 64×64 的 ROI 已经丢掉了边缘细节。所以 VDT 只吃医生录入的径线，"
    "把「测不准」留给实际的测量工具（PACS 卡尺），系统只负责算他算不动的那部分。",
]

CODE = [
    "def vdt(d0, d1, days):",
    "    \"\"\"体积倍增时间（天）；体积不增或输入异常返回 None。\"\"\"",
    "    if not d0 or not d1 or days <= 0 or d0 <= 0 or d1 <= 0:",
    "        return None",
    "    ratio = (d1 / d0) ** 3",
    "    if ratio <= 1:",
    "        return None                 # 缩小/不变：VDT 无定义，别硬报一个数",
    "    return days * math.log(2) / math.log(ratio)",
]

FOOT_TMPL = (
    "演示里 5 个病例刚好覆盖 5 种状态：生长中（VDT 209 天）、稳定（1385 天）、生长待定（484 天）、"
    "失访（逾期 408 天）、以及一个缩小后稳定的良性对照。这套算术由 {n} 项自动化测试固定住，"
    "包括「体积恰好翻倍时 VDT 必须等于间隔天数」和「闰年间隔是 366 天」这类边界。"
    "医生侧还配了两条实际应用必需的能力：一键导出 CSV（汇总 / 逐次径线两种口径，带 BOM，"
    "Excel 直接打开不乱码）与全操作审计（谁、何时、对哪个病例做了什么），"
    "后者是「模型给建议、医生签字」这条责任链能被医院信息科接受的前提。"
    "对外是 REST 接口，写操作配了 RBAC + JWT（默认关闭以便演示，开启后读接口开放、"
    "写接口需医生角色），原始影像不出院、只传结构化数值。"
)

# 用来识别「上一次误插」的段落前缀（清理用）
_SIGNATURES = [TITLE, "一次概率只能回答", FORMULA[:20], "判读阈值取文献常用的 400",
               "在此之上是一台六态状态机", "一个必须交代的取舍", "演示里 5 个病例刚好覆盖",
               "def vdt(d0, d1, days):", "    \"\"\"体积倍增时间", "    if not d0 or not d1",
               "        return None", "    ratio = (d1 / d0) ** 3", "    if ratio <= 1:",
               "        return None                 #", "    return days * math.log(2)"]


def _body(p, indent=True):
    pf = p.paragraph_format
    if indent:
        pf.first_line_indent = Pt(23)
    pf.space_before = Pt(0)
    pf.space_after = Pt(3)
    pf.line_spacing = 1.34
    # add_paragraph 会继承上一段的段落属性，这里显式复位，避免整段被「与下段同页」绑死
    pf.keep_with_next = False
    for r in p.runs:
        r.font.name = BODY_FONT
        r.font.size = Pt(11.5)
        r._element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)


def _shade(p, fill="F4F6F8"):
    pPr = p._p.get_or_add_pPr()
    pPr.append(pPr.makeelement(qn("w:shd"), {
        qn("w:val"): "clear", qn("w:color"): "auto", qn("w:fill"): fill}))


def _find_cell(doc):
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if "关键模块 3" in cell.text and ANCHOR_TEXT in cell.text:
                    return cell
    return None


def main(n_tests: int = 50) -> None:
    doc = Document(DOCX)
    cell = _find_cell(doc)
    if cell is None:
        raise SystemExit("没找到同时含「关键模块 3」和「方案最终达到的效果」的单元格")

    # 1) 清理旧插入（按段落前缀识别）
    removed = 0
    for p in list(cell.paragraphs):
        txt = p.text.strip()
        if any(txt.startswith(s.strip()) for s in _SIGNATURES):
            p._p.getparent().remove(p._p)
            removed += 1
    if removed:
        print(f"清理旧插入 {removed} 段")

    # 2) 找锚点：方案最终达到的效果
    anchor = next((p for p in cell.paragraphs if p.text.strip().startswith(ANCHOR_TEXT)), None)
    if anchor is None:
        raise SystemExit("找不到锚点段落")
    before = anchor._p

    def add(paragraph):
        before.addprevious(paragraph._p)

    # 3) 按顺序插入
    p = cell.add_paragraph()
    r = p.add_run(TITLE)
    r.bold = True
    r.font.name = BODY_FONT
    r.font.size = Pt(11.5)
    r._element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)
    p.paragraph_format.space_before = Pt(9)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True   # 标题不和下一段分页撕开
    add(p)

    for t in PARAS:
        _body((lambda q: (add(q), q)[1])(cell.add_paragraph(t)))

    pf = cell.add_paragraph()
    rf = pf.add_run(FORMULA)
    rf.font.name = MONO_FONT
    rf.font.size = Pt(9.5)
    rf.font.color.rgb = GREY
    rf._element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)
    pf.paragraph_format.left_indent = Pt(20)
    pf.paragraph_format.space_after = Pt(5)
    pf.paragraph_format.keep_with_next = False
    add(pf)

    for t in PARAS2:
        q = cell.add_paragraph(t)
        _body(q)
        add(q)

    for line in CODE:
        pc = cell.add_paragraph()
        rr = pc.add_run(line)
        rr.font.name = MONO_FONT
        rr.font.size = Pt(9)
        rr._element.rPr.rFonts.set(qn("w:eastAsia"), MONO_FONT)
        pc.paragraph_format.space_before = Pt(0)
        pc.paragraph_format.space_after = Pt(0)
        pc.paragraph_format.line_spacing = 1.0
        pc.paragraph_format.keep_with_next = False
        pc.alignment = WD_ALIGN_PARAGRAPH.LEFT
        _shade(pc)
        add(pc)

    q = cell.add_paragraph(FOOT_TMPL.format(n=n_tests))
    _body(q)
    add(q)

    doc.save(DOCX)
    print("已写入", DOCX)


if __name__ == "__main__":
    main()
