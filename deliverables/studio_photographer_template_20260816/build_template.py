from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


OUT_DIR = Path(r"D:\Toni\code\得物生图\deliverables\studio_photographer_template_20260816")
OUT_PATH = OUT_DIR / "棚内摄影师固定机位拍摄模板_20260816.docx"

FONT = "Microsoft YaHei"
NAVY = "17365D"
BLUE = "2E74B5"
DARK_BLUE = "1F4D78"
GRAY = "5B6573"
LIGHT_BLUE = "E8EEF5"
LIGHT_GRAY = "F4F6F9"
INPUT_FILL = "FFFDF2"
WHITE = "FFFFFF"
CAUTION = "FFF3CD"
INK = "20252B"

PAGE_WIDTH_DXA = 9360
TABLE_INDENT_DXA = 120
CELL_MARGIN_TOP_BOTTOM = 80
CELL_MARGIN_LEFT_RIGHT = 120


def set_run_font(
    run,
    *,
    size: float = 11,
    bold: bool | None = None,
    color: str = INK,
    italic: bool = False,
):
    run.font.name = FONT
    run._element.get_or_add_rPr().rFonts.set(qn("w:ascii"), FONT)
    run._element.get_or_add_rPr().rFonts.set(qn("w:hAnsi"), FONT)
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), FONT)
    run.font.size = Pt(size)
    run.font.color.rgb = RGBColor.from_string(color)
    if bold is not None:
        run.bold = bold
    run.italic = italic


def set_paragraph_format(
    paragraph,
    *,
    before: float = 0,
    after: float = 6,
    line_spacing: float = 1.25,
    keep_with_next: bool = False,
):
    fmt = paragraph.paragraph_format
    fmt.space_before = Pt(before)
    fmt.space_after = Pt(after)
    fmt.line_spacing = line_spacing
    fmt.keep_with_next = keep_with_next


def set_cell_shading(cell, fill: str):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_margins(
    cell,
    *,
    top: int = CELL_MARGIN_TOP_BOTTOM,
    start: int = CELL_MARGIN_LEFT_RIGHT,
    bottom: int = CELL_MARGIN_TOP_BOTTOM,
    end: int = CELL_MARGIN_LEFT_RIGHT,
):
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for margin, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{margin}"))
        if node is None:
            node = OxmlElement(f"w:{margin}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def set_cell_width(cell, width_dxa: int):
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_w = tc_pr.find(qn("w:tcW"))
    if tc_w is None:
        tc_w = OxmlElement("w:tcW")
        tc_pr.append(tc_w)
    tc_w.set(qn("w:w"), str(width_dxa))
    tc_w.set(qn("w:type"), "dxa")
    cell.width = Inches(width_dxa / 1440)


def set_table_geometry(table, widths_dxa: list[int], indent_dxa: int = TABLE_INDENT_DXA):
    if sum(widths_dxa) != PAGE_WIDTH_DXA:
        raise ValueError(f"Table widths must total {PAGE_WIDTH_DXA}: {widths_dxa}")
    table.autofit = False
    tbl_pr = table._tbl.tblPr

    tbl_w = tbl_pr.find(qn("w:tblW"))
    if tbl_w is None:
        tbl_w = OxmlElement("w:tblW")
        tbl_pr.append(tbl_w)
    tbl_w.set(qn("w:w"), str(PAGE_WIDTH_DXA))
    tbl_w.set(qn("w:type"), "dxa")

    tbl_ind = tbl_pr.find(qn("w:tblInd"))
    if tbl_ind is None:
        tbl_ind = OxmlElement("w:tblInd")
        tbl_pr.append(tbl_ind)
    tbl_ind.set(qn("w:w"), str(indent_dxa))
    tbl_ind.set(qn("w:type"), "dxa")

    grid = table._tbl.tblGrid
    for child in list(grid):
        grid.remove(child)
    for width in widths_dxa:
        col = OxmlElement("w:gridCol")
        col.set(qn("w:w"), str(width))
        grid.append(col)

    for row in table.rows:
        for index, cell in enumerate(row.cells):
            set_cell_width(cell, widths_dxa[index])
            set_cell_margins(cell)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER


def set_table_borders(table, color: str = "CDD5DF", size: int = 6):
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.find(qn("w:tblBorders"))
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        tbl_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        node = borders.find(qn(f"w:{edge}"))
        if node is None:
            node = OxmlElement(f"w:{edge}")
            borders.append(node)
        node.set(qn("w:val"), "single")
        node.set(qn("w:sz"), str(size))
        node.set(qn("w:space"), "0")
        node.set(qn("w:color"), color)


def clear_cell(cell):
    paragraph = cell.paragraphs[0]
    for run in list(paragraph.runs):
        paragraph._p.remove(run._r)
    return paragraph


def write_cell(
    cell,
    text: str,
    *,
    size: float = 9.5,
    bold: bool = False,
    color: str = INK,
    align=WD_ALIGN_PARAGRAPH.LEFT,
    after: float = 0,
):
    paragraph = clear_cell(cell)
    paragraph.alignment = align
    set_paragraph_format(paragraph, after=after, line_spacing=1.15)
    run = paragraph.add_run(text)
    set_run_font(run, size=size, bold=bold, color=color)
    return paragraph


def add_blank_lines(cell, count: int = 1):
    paragraph = clear_cell(cell)
    set_paragraph_format(paragraph, after=0, line_spacing=1.15)
    run = paragraph.add_run("\u00A0")
    set_run_font(run, size=10)
    for _ in range(count - 1):
        p = cell.add_paragraph()
        set_paragraph_format(p, after=0, line_spacing=1.15)
        r = p.add_run("\u00A0")
        set_run_font(r, size=10)


def add_title_block(doc: Document):
    p = doc.add_paragraph()
    set_paragraph_format(p, after=2)
    run = p.add_run("棚内摄影执行模板")
    set_run_font(run, size=10, bold=True, color=BLUE)

    p = doc.add_paragraph()
    set_paragraph_format(p, after=6, keep_with_next=True)
    run = p.add_run("固定机位拍摄与记录表")
    set_run_font(run, size=24, bold=True, color=NAVY)

    p = doc.add_paragraph()
    set_paragraph_format(p, after=10)
    run = p.add_run("用于后续生成比例、透视、脚底落点和姿势关系准确的 AI 背景")
    set_run_font(run, size=11.5, color=GRAY)

    table = doc.add_table(rows=1, cols=1)
    set_table_geometry(table, [PAGE_WIDTH_DXA])
    set_table_borders(table, color="D7DEE8", size=5)
    cell = table.cell(0, 0)
    set_cell_shading(cell, LIGHT_GRAY)
    p = clear_cell(cell)
    set_paragraph_format(p, after=0, line_spacing=1.18)
    r = p.add_run("摄影师只需要完成三件事：")
    set_run_font(r, size=10.5, bold=True, color=NAVY)
    r = p.add_run(" 固定机位、固定人物站位、按机位编号记录照片。")
    set_run_font(r, size=10.5, color=INK)

    p = doc.add_paragraph()
    set_paragraph_format(p, before=5, after=0)
    r = p.add_run("说明：")
    set_run_font(r, size=9.5, bold=True, color=GRAY)
    r = p.add_run("本表不需要填写任何算法、矩阵或代码参数。请根据相机菜单、卷尺/测距仪和现场标记填写。")
    set_run_font(r, size=9.5, color=GRAY)


def add_heading(doc: Document, text: str, level: int = 1):
    paragraph = doc.add_paragraph(style=f"Heading {level}")
    run = paragraph.add_run(text)
    set_run_font(
        run,
        size={1: 16, 2: 13, 3: 12}[level],
        bold=True,
        color={1: BLUE, 2: BLUE, 3: DARK_BLUE}[level],
    )
    return paragraph


def add_checkbox(
    doc: Document,
    text: str,
    *,
    caution: bool = False,
    compact: bool = False,
):
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.12)
    p.paragraph_format.first_line_indent = Inches(-0.02)
    set_paragraph_format(
        p,
        after=2 if compact else 4,
        line_spacing=1.1 if compact else 1.2,
    )
    r = p.add_run("□ ")
    set_run_font(
        r,
        size=11 if compact else 12,
        bold=True,
        color="7A5A00" if caution else BLUE,
    )
    r = p.add_run(text)
    set_run_font(r, size=10 if compact else 10.5, color=INK)


def add_step(doc: Document, number: int, title: str, detail: str):
    table = doc.add_table(rows=1, cols=2)
    set_table_geometry(table, [700, 8660])
    set_table_borders(table, color="E1E6ED", size=4)
    left, right = table.rows[0].cells
    set_cell_shading(left, LIGHT_BLUE)
    write_cell(
        left,
        str(number),
        size=13,
        bold=True,
        color=NAVY,
        align=WD_ALIGN_PARAGRAPH.CENTER,
    )
    p = clear_cell(right)
    set_paragraph_format(p, after=0, line_spacing=1.18)
    r = p.add_run(title + "：")
    set_run_font(r, size=10.5, bold=True, color=NAVY)
    r = p.add_run(detail)
    set_run_font(r, size=10.5, color=INK)
    spacer = doc.add_paragraph()
    set_paragraph_format(spacer, after=2)


def add_signature_table(doc: Document):
    table = doc.add_table(rows=2, cols=3)
    set_table_geometry(table, [3120, 3120, 3120])
    set_table_borders(table, color="CDD5DF", size=5)
    labels = ["摄影负责人", "技术确认人", "确认日期"]
    for index, label in enumerate(labels):
        set_cell_shading(table.cell(0, index), LIGHT_BLUE)
        write_cell(
            table.cell(0, index),
            label,
            size=9.5,
            bold=True,
            color=NAVY,
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )
        set_cell_shading(table.cell(1, index), INPUT_FILL)
        add_blank_lines(table.cell(1, index), 2)


def add_camera_card(doc: Document, camera_number: int):
    heading = doc.add_paragraph()
    set_paragraph_format(heading, before=4, after=10, keep_with_next=True)
    r = heading.add_run(f"机位 {camera_number:02d} 参数卡")
    set_run_font(r, size=18, bold=True, color=BLUE)

    rows = [
        ("相机机身", "型号：________________________　编号：________________"),
        ("传感器画幅", "□ 全画幅  □ APS-C  □ 中画幅  □ 其他："),
        ("镜头与焦距", "镜头型号：________________________　实际焦距：______ mm"),
        ("对焦状态", "□ 手动锁定  □ 自动对焦后锁定"),
        ("画面规格", "□ 横拍  □ 竖拍　分辨率：________ × ________ px　机内裁切：□ 无  □ 固定"),
        ("镜头中心高度", "离地：________ cm"),
        ("地面水平距离", "镜头正下方 → 人物站位中心：________ cm"),
        ("俯仰角", "□ 水平  □ 向下 ______ °  □ 向上 ______ °"),
        ("左右水平", "□ 电子水平居中  □ 左倾 ______ °  □ 右倾 ______ °"),
        (
            "机内几何修正",
            "自动水平 / 透视修正 / 动态裁切 / 数字防抖：\n□ 全部关闭  □ 固定不变",
        ),
        ("固定标记", "三脚架/底座：________________　人物站位编号：________"),
        ("脚底定位标记", "中心点：□　脚跟线：□　朝向箭头：□"),
        (
            "参考图文件名",
            "标定板：________________________\n"
            "空场地面/网格：________________________\n"
            "机位全景：________________________",
        ),
    ]

    table = doc.add_table(rows=len(rows), cols=2)
    set_table_geometry(table, [2300, 7060])
    set_table_borders(table, color="CBD3DE", size=5)
    for index, (label, value) in enumerate(rows):
        label_cell, value_cell = table.rows[index].cells
        set_cell_shading(label_cell, LIGHT_BLUE)
        set_cell_shading(value_cell, INPUT_FILL)
        write_cell(label_cell, label, size=9.5, bold=True, color=NAVY)
        write_cell(value_cell, value, size=9.3, color=INK)
        table.rows[index].height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST


def add_station_table(doc: Document):
    add_heading(doc, "人物固定站位卡", level=1)

    origin = doc.add_table(rows=1, cols=2)
    set_table_geometry(origin, [2600, 6760])
    set_table_borders(origin, color="CBD3DE", size=5)
    set_cell_shading(origin.cell(0, 0), LIGHT_BLUE)
    set_cell_shading(origin.cell(0, 1), INPUT_FILL)
    write_cell(origin.cell(0, 0), "棚内固定原点标记", size=9.5, bold=True, color=NAVY)
    write_cell(origin.cell(0, 1), "\u00A0", size=9.3)

    spacer = doc.add_paragraph()
    set_paragraph_format(spacer, after=4)

    headers = ["站位编号", "中心点/脚跟线/朝向", "距固定原点", "空场参考图文件名"]
    widths = [1000, 3000, 2500, 2860]
    table = doc.add_table(rows=5, cols=4)
    set_table_geometry(table, widths)
    set_table_borders(table, color="CBD3DE", size=5)
    for col, header in enumerate(headers):
        set_cell_shading(table.cell(0, col), LIGHT_BLUE)
        write_cell(
            table.cell(0, col),
            header,
            size=8.8,
            bold=True,
            color=NAVY,
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )
    for row_index, station in enumerate(("A", "B", "C", "D"), start=1):
        values = [
            station,
            "中心点：□　脚跟线：□　朝向：□",
            "前/后：　　 cm\n左/右：　　 cm",
            "",
        ]
        for col, value in enumerate(values):
            set_cell_shading(table.cell(row_index, col), INPUT_FILL if col > 0 else WHITE)
            write_cell(
                table.cell(row_index, col),
                value or "\u00A0",
                size=9.0,
                bold=col == 0,
                color=INK,
                align=WD_ALIGN_PARAGRAPH.CENTER if col == 0 else WD_ALIGN_PARAGRAPH.LEFT,
            )


def add_daily_check_page(doc: Document):
    add_heading(doc, "单次拍摄记录卡", level=1)

    table = doc.add_table(rows=3, cols=4)
    set_table_geometry(table, [1500, 3180, 1500, 3180])
    set_table_borders(table, color="CBD3DE", size=5)
    fields = [
        ("拍摄日期", ""),
        ("批次/文件夹", ""),
        ("模特编号", ""),
        ("模特净身高", "　　　 cm"),
        ("鞋底高度", "　　　 cm"),
        ("空场地面参考图", ""),
    ]
    for index, (label, value) in enumerate(fields):
        row = index // 2
        col = (index % 2) * 2
        set_cell_shading(table.cell(row, col), LIGHT_BLUE)
        set_cell_shading(table.cell(row, col + 1), INPUT_FILL)
        write_cell(table.cell(row, col), label, size=9.2, bold=True, color=NAVY)
        write_cell(table.cell(row, col + 1), value or "\u00A0", size=9.2)

    spacer = doc.add_paragraph()
    set_paragraph_format(spacer, after=4)

    support = doc.add_table(rows=1, cols=2)
    set_table_geometry(support, [2600, 6760])
    set_table_borders(support, color="CBD3DE", size=5)
    set_cell_shading(support.cell(0, 0), LIGHT_BLUE)
    set_cell_shading(support.cell(0, 1), INPUT_FILL)
    write_cell(support.cell(0, 0), "支撑物参考图文件名", size=9.2, bold=True, color=NAVY)
    write_cell(support.cell(0, 1), "\u00A0", size=9.2)

    add_heading(doc, "照片记录", level=2)
    headers = [
        "序号",
        "原始照片文件名",
        "机位",
        "站位",
        "姿势/支撑",
        "左脚落点/接地",
        "右脚落点/接地",
    ]
    widths = [500, 1900, 600, 650, 1600, 2055, 2055]
    log = doc.add_table(rows=9, cols=7)
    set_table_geometry(log, widths)
    set_table_borders(log, color="CBD3DE", size=5)
    for col, header in enumerate(headers):
        set_cell_shading(log.cell(0, col), LIGHT_BLUE)
        write_cell(
            log.cell(0, col),
            header,
            size=8.0,
            bold=True,
            color=NAVY,
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )
    for row in range(1, 9):
        for col in range(7):
            set_cell_shading(log.cell(row, col), INPUT_FILL if col > 0 else WHITE)
            write_cell(
                log.cell(row, col),
                str(row) if col == 0 else "\u00A0",
                size=8.4,
                align=WD_ALIGN_PARAGRAPH.CENTER if col in (0, 2, 3) else WD_ALIGN_PARAGRAPH.LEFT,
            )


def add_photo_log_page(doc: Document):
    add_heading(doc, "照片与脚底落点记录", level=1)
    p = doc.add_paragraph()
    set_paragraph_format(p, after=7)
    r = p.add_run(
        "同一组连拍不必逐张填写；机位、站位、脚底落点或支撑关系发生变化时，记录一张代表照片。"
    )
    set_run_font(r, size=10, color=GRAY)

    headers = [
        "序号",
        "原始照片文件名",
        "机位",
        "人物站位",
        "姿势与支撑关系",
        "双脚落点与接地情况（左/右）",
    ]
    widths = [600, 2200, 700, 950, 2200, 2710]
    log = doc.add_table(rows=11, cols=6)
    set_table_geometry(log, widths)
    set_table_borders(log, color="CBD3DE", size=5)
    for col, header in enumerate(headers):
        set_cell_shading(log.cell(0, col), LIGHT_BLUE)
        write_cell(
            log.cell(0, col),
            header,
            size=8.3,
            bold=True,
            color=NAVY,
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )
    for row in range(1, 11):
        for col in range(6):
            set_cell_shading(log.cell(row, col), INPUT_FILL if col > 0 else WHITE)
            write_cell(
                log.cell(row, col),
                str(row) if col == 0 else "\u00A0",
                size=8.5,
                align=WD_ALIGN_PARAGRAPH.CENTER if col in (0, 2, 3) else WD_ALIGN_PARAGRAPH.LEFT,
            )

    warning = doc.add_table(rows=1, cols=1)
    set_table_geometry(warning, [PAGE_WIDTH_DXA])
    set_table_borders(warning, color="E5C65E", size=5)
    set_cell_shading(warning.cell(0, 0), CAUTION)
    p = clear_cell(warning.cell(0, 0))
    set_paragraph_format(p, after=0, line_spacing=1.2)
    r = p.add_run("特殊姿势必须记录：")
    set_run_font(r, size=10, bold=True, color="7A5A00")
    r = p.add_run(
        "坐姿、倚靠、手扶物体、单脚支撑或行走姿势，请写清楚身体与椅子、墙面、栏杆、桌面等物体的接触关系。"
        "脚底请分别写明左脚、右脚落在哪个地面标记，是否完整接地、仅前掌/后跟接地或离地。"
        "如支撑物不进入最终抠图，需另外拍摄一张支撑物或空场参考照片。"
    )
    set_run_font(r, size=10, color=INK)


def add_header_footer(doc: Document):
    for section in doc.sections:
        section.header_distance = Inches(0.492)
        section.footer_distance = Inches(0.492)

        header = section.header
        p = header.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        set_paragraph_format(p, after=0, line_spacing=1.0)
        r = p.add_run("棚内固定机位拍摄与记录表")
        set_run_font(r, size=8.5, bold=True, color=GRAY)

        footer = section.footer
        table = footer.add_table(rows=1, cols=2, width=Inches(6.5))
        set_table_geometry(table, [6500, 2860], indent_dxa=0)
        left, right = table.rows[0].cells
        write_cell(left, "版本：2026-08-16", size=8, color=GRAY)
        p = clear_cell(right)
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        set_paragraph_format(p, after=0, line_spacing=1.0)
        r = p.add_run("摄影师执行与填写版本")
        set_run_font(r, size=8, color=GRAY)


def configure_styles(doc: Document):
    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal._element.rPr.rFonts.set(qn("w:ascii"), FONT)
    normal._element.rPr.rFonts.set(qn("w:hAnsi"), FONT)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    normal.font.size = Pt(11)
    normal.font.color.rgb = RGBColor.from_string(INK)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.25

    heading_tokens = {
        "Heading 1": (16, BLUE, 18, 10),
        "Heading 2": (13, BLUE, 14, 7),
        "Heading 3": (12, DARK_BLUE, 10, 5),
    }
    for style_name, (size, color, before, after) in heading_tokens.items():
        style = doc.styles[style_name]
        style.font.name = FONT
        style._element.rPr.rFonts.set(qn("w:ascii"), FONT)
        style._element.rPr.rFonts.set(qn("w:hAnsi"), FONT)
        style._element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor.from_string(color)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True


def build_document():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    doc = Document()
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = Inches(1)
    section.bottom_margin = Inches(1)
    section.left_margin = Inches(1)
    section.right_margin = Inches(1)
    configure_styles(doc)

    for camera_number in range(1, 6):
        add_camera_card(doc, camera_number)
        doc.add_page_break()

    add_station_table(doc)
    doc.add_page_break()
    add_daily_check_page(doc)

    doc.core_properties.title = "棚内摄影师固定机位填写卡"
    doc.core_properties.subject = "五个固定机位、人物站位和单次拍摄记录卡"
    doc.core_properties.author = "Toni"
    doc.save(OUT_PATH)
    print(OUT_PATH)


if __name__ == "__main__":
    build_document()
