"""Excel 读取模块的测试：三种图片嵌入方式、单元格定位、目标文件名配对。"""

from __future__ import annotations

import datetime
import io
import re
import zipfile

import pytest
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor

import helpers as h
from files_rename.core.excel import ExcelReadError, _cell_text, load_workbook_images
from files_rename.core.models import Placement

RD_NS = "http://schemas.microsoft.com/office/spreadsheetml/2017/richdata"
MS_RICH = "http://schemas.microsoft.com/office/2017/06/relationships"
COL_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
OFFICE_DOCUMENT_REL = f"{h.NS_REL_DOC}/officeDocument"
PNG_1, JPEG_2 = "image1.png", "image2.jpeg"


def png1():
    return h.tiny_png(1)


def jpeg2():
    return h.encode(h.synth_photo(2, 80, 60, shapes=3), ".jpg")
UNPLACED_WARNING = "有 1 张图片未能定位到单元格，无法自动关联文件名，可在结果表中手动填写。"


def write(tmp_path, data, name="test.xlsx"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


# ---------- openpyxl 生成的浮动图片 ----------


def save_floating_workbook(
    path,
    sheets,
    *,
    header=None,
    name_col=3,
    image_col=2,
    index_col=1,
    extra_cells=(),
):
    """用 openpyxl 生成带浮动图片的工作簿。

    sheets: [(工作表名, [每行的名称或 None])]；奇数行用 twoCellAnchor，偶数行用单元格字符串锚点。
    extra_cells: [(数据行序号, 列号, 值)]，序号从 1 开始。
    """
    wb = Workbook()
    wb.remove(wb.active)
    for title, names in sheets:
        ws = wb.create_sheet(title)
        if header:
            ws.append(list(header))
        for i, name in enumerate(names, start=1):
            row = i + 1
            if index_col:
                ws.cell(row=row, column=index_col, value=i)
            if name is not None:
                ws.cell(row=row, column=name_col, value=name)
            image = XLImage(io.BytesIO(h.tiny_png(i)))
            if i % 2:
                image.anchor = TwoCellAnchor(
                    _from=AnchorMarker(col=image_col - 1, row=i), to=AnchorMarker(col=image_col, row=i + 1)
                )
            else:
                image.anchor = f"{COL_LETTERS[image_col - 1]}{row}"
            ws.add_image(image)
        for i, col, value in extra_cells:
            ws.cell(row=i + 1, column=col, value=value)
    wb.save(path)
    return path


@pytest.fixture
def floating_book(tmp_path):
    path = save_floating_workbook(
        tmp_path / "名单.xlsx",
        [("名单", [f"张{i}" for i in range(1, 6)])],
        header=("序号", "截图", "目标文件名"),
    )
    return load_workbook_images(path)


def test_floating_images_are_located_and_paired(floating_book):
    assert floating_book.sheet_names == ["名单"]
    assert [img.cell for img in floating_book.images] == ["B2", "B3", "B4", "B5", "B6"]
    assert [img.row for img in floating_book.images] == [2, 3, 4, 5, 6]
    assert [img.col for img in floating_book.images] == [2, 2, 2, 2, 2]
    assert {img.placement for img in floating_book.images} == {Placement.FLOATING}
    assert [img.fmt for img in floating_book.images] == ["png"] * 5
    assert [img.index for img in floating_book.images] == [1, 2, 3, 4, 5]
    assert [img.source for img in floating_book.images] == [f"xl/media/image{i}.png" for i in range(1, 6)]
    assert floating_book.warnings == []

    assert floating_book.assign_target_names() == 3
    assert [img.target_name for img in floating_book.images] == ["张1", "张2", "张3", "张4", "张5"]
    assert [img.name_cell for img in floating_book.images] == ["C2", "C3", "C4", "C5", "C6"]
    assert floating_book.name_column_reason == "自动识别：C 列「目标文件名」（5/5 行有值）"


def test_target_file_name_wins_over_original_file_name(tmp_path):
    path = save_floating_workbook(
        tmp_path / "两张名称列.xlsx",
        [("名单", [f"目标{i}" for i in range(1, 4)])],
        header=("序号", "截图", "原文件名", "新文件名"),
        name_col=4,
        extra_cells=[(i, 3, f"IMG_{i:04d}.jpg") for i in range(1, 4)],
    )
    book = load_workbook_images(path)
    assert book.assign_target_names() == 4
    assert [img.target_name for img in book.images] == ["目标1", "目标2", "目标3"]


def test_auto_column_without_header_uses_right_neighbour(tmp_path):
    path = save_floating_workbook(
        tmp_path / "无表头.xlsx", [("名单", [f"名字{i}" for i in range(1, 4)])], header=None
    )
    book = load_workbook_images(path)
    assert book.assign_target_names() == 3
    assert [img.target_name for img in book.images] == ["名字1", "名字2", "名字3"]


def test_auto_column_falls_back_to_left_side(tmp_path):
    path = save_floating_workbook(
        tmp_path / "名称在左.xlsx",
        [("名单", ["名字1", "名字2"])],
        header=None,
        name_col=1,
        image_col=3,
        index_col=None,
    )
    book = load_workbook_images(path)
    assert book.assign_target_names() == 1
    assert [img.target_name for img in book.images] == ["名字1", "名字2"]


def test_auto_column_title_outweighs_proximity(tmp_path):
    """name | 截图 | price：右侧相邻列没有像「名称」的表头时，应选左侧带 name 表头的一列。"""
    path = save_floating_workbook(
        tmp_path / "名称在左带表头.xlsx",
        [("名单", ["apple", "pear"])],
        header=("name", "截图", "price"),
        name_col=1,
        index_col=None,
        extra_cells=[(1, 3, 100), (2, 3, 200)],
    )
    book = load_workbook_images(path)
    assert book.assign_target_names() == 1
    assert [img.target_name for img in book.images] == ["apple", "pear"]


def test_auto_column_skips_values_that_look_like_original_filenames(tmp_path):
    """截图 | IMG_0001.jpg | 张三：没有表头时，带图片扩展名的取值更像「原文件名」列。"""
    path = save_floating_workbook(
        tmp_path / "原文件名在右.xlsx",
        [("名单", ["张三", "李四"])],
        header=None,
        name_col=4,
        index_col=None,
        extra_cells=[(1, 3, "IMG_0001.jpg"), (2, 3, "IMG_0002.jpg")],
    )
    book = load_workbook_images(path)
    assert book.assign_target_names() == 4
    assert [img.target_name for img in book.images] == ["张三", "李四"]


def test_auto_column_keeps_titled_column_when_values_have_extensions(tmp_path):
    """截图 | 姓名 | 目标文件名(带扩展名)：表头明确是「目标文件名」时不因取值带扩展名而改选别的列。"""
    path = save_floating_workbook(
        tmp_path / "目标带扩展名.xlsx",
        [("名单", ["张三.jpg", "李四.jpg"])],
        header=("截图", "姓名", "目标文件名"),
        name_col=3,
        image_col=1,
        index_col=None,
        extra_cells=[(1, 2, "张三"), (2, 2, "李四")],
    )
    book = load_workbook_images(path)
    assert book.assign_target_names() == 3
    assert [img.target_name for img in book.images] == ["张三.jpg", "李四.jpg"]


def test_multiple_sheets_are_read_in_order(tmp_path):
    path = save_floating_workbook(
        tmp_path / "多表.xlsx",
        [("一年级", ["甲", "乙"]), ("二年级", ["丙"])],
        header=None,
        index_col=None,
    )
    book = load_workbook_images(path)
    assert book.sheet_names == ["一年级", "二年级"]
    assert [(img.sheet, img.cell) for img in book.images] == [("一年级", "B2"), ("一年级", "B3"), ("二年级", "B2")]
    book.assign_target_names()
    assert [img.target_name for img in book.images] == ["甲", "乙", "丙"]


def test_empty_name_cells_stay_blank(tmp_path):
    path = save_floating_workbook(tmp_path / "缺名称.xlsx", [("名单", ["张三", None, "李四"])], header=None)
    book = load_workbook_images(path)
    book.assign_target_names()
    assert [img.target_name for img in book.images] == ["张三", "", "李四"]
    assert [img.name_cell for img in book.images] == ["C2", "C3", "C4"]  # 空单元格也记下位置，便于定位


def test_numeric_name_cells(tmp_path):
    path = save_floating_workbook(tmp_path / "数字.xlsx", [("名单", [1001, 1002])], header=None)
    book = load_workbook_images(path)
    book.assign_target_names()
    assert [img.target_name for img in book.images] == ["1001", "1002"]


def shrink_declared_range(path, ref="A1"):
    """把工作表里登记的使用范围（<dimension>）改小，模拟只登记了 A1 的文件。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename.startswith("xl/worksheets/sheet"):
                data = re.sub(rb'<dimension ref="[^"]*"', f'<dimension ref="{ref}"'.encode(), data)
            target.writestr(info, data)
    path.write_bytes(buffer.getvalue())


def test_cells_outside_declared_range_are_read(tmp_path):
    """有的软件保存时把使用范围（<dimension>）只登记成 A1。只读模式下的 openpyxl 默认只读这个范围，
    截图旁边的目标文件名会整个漏掉，表现为「未能自动识别文件名列」。"""
    path = save_floating_workbook(
        tmp_path / "范围偏小.xlsx",
        [("名单", ["张三", "李四"])],
        header=("截图", "目标文件名"),
        name_col=2,
        image_col=1,
        index_col=None,
    )
    shrink_declared_range(path)
    book = load_workbook_images(path)
    assert book.assign_target_names() == 2
    assert book.name_column_reason == "自动识别：B 列「目标文件名」（2/2 行有值）"
    assert [img.target_name for img in book.images] == ["张三", "李四"]
    assert book.headers() == {1: "截图", 2: "目标文件名"}
    assert book.column_options() == [(1, "A 列 · 截图"), (2, "B 列 · 目标文件名")]


def test_explicit_name_column_forms(floating_book):
    assert floating_book.assign_target_names("目标文件名") == 3
    assert [img.target_name for img in floating_book.images] == [f"张{i}" for i in range(1, 6)]
    assert floating_book.assign_target_names("C") == 3
    assert floating_book.assign_target_names(3) == 3
    assert floating_book.assign_target_names("3") == 3
    assert floating_book.assign_target_names("序号") == 1
    assert [img.target_name for img in floating_book.images] == ["1", "2", "3", "4", "5"]
    assert floating_book.column_options() == [
        (1, "A 列 · 序号"),
        (2, "B 列 · 截图"),
        (3, "C 列 · 目标文件名"),
    ]
    with pytest.raises(ValueError):
        floating_book.assign_target_names("不存在的列")


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, ""),
        (" abc ", "abc"),
        (1001, "1001"),
        (1001.0, "1001"),
        (3.14, "3.14"),
        (True, "TRUE"),
        ("#N/A", ""),
        ("#VALUE!", ""),
        (datetime.datetime(2024, 1, 2, 3, 4, 5), "2024-01-02 03:04:05"),
    ],
)
def test_cell_text(value, expected):
    assert _cell_text(value) == expected


# ---------- Excel 365「置于单元格内」图片 ----------


def incell_cells():
    return [
        h.s_cell("A1", "序号"),
        h.s_cell("B1", "截图"),
        h.s_cell("C1", "目标文件名"),
        h.n_cell("A2", 1),
        h.e_cell("B2", vm=1),
        h.s_cell("C2", "张三"),
        h.n_cell("A3", 2),
        h.e_cell("B3", vm=2),
        h.s_cell("C3", "李四"),
    ]


def excel365_parts(cells):
    """按 Excel 365「置于单元格内」图片的真实结构构造各部件（已对照 Excel 生成的文件）。"""
    future_books = "".join(
        f'<bk><extLst><ext uri="{{3e2802c4-a4d2-4d8b-9148-e3be6c30e623}}"><xlrd:rvb i="{i}"/></ext></extLst></bk>'
        for i in range(2)
    )
    value_books = "".join(f'<bk><rc t="1" v="{i}"/></bk>' for i in range(2))
    rel_ids = ("rId1", "rId2")
    image_rels = [("rId1", h.REL_IMAGE, "../media/" + PNG_1), ("rId2", h.REL_IMAGE, "../media/" + JPEG_2)]
    return {
        "[Content_Types].xml": h.content_types(
            {
                "xl/workbook.xml": h.CT_WORKBOOK,
                "xl/worksheets/sheet1.xml": h.CT_SHEET,
                "xl/metadata.xml": h.CT_METADATA,
                "xl/richData/rdrichvalue.xml": h.CT_RICH_VALUE,
            }
        ),
        "_rels/.rels": h.rels_xml([("rId1", OFFICE_DOCUMENT_REL, "xl/workbook.xml")]),
        "xl/workbook.xml": h.workbook_xml([("名单", "rId1")]),
        "xl/_rels/workbook.xml.rels": h.rels_xml(
            [
                ("rId1", h.REL_WORKSHEET, "/xl/worksheets/sheet1.xml"),  # Excel 写的是绝对路径
                ("rIdMeta", f"{h.NS_REL_DOC}/sheetMetadata", "metadata.xml"),
                ("rIdRv", f"{MS_RICH}/rdRichValue", "richData/rdrichvalue.xml"),
                ("rIdRvs", f"{MS_RICH}/rdRichValueStructure", "richData/rdrichvaluestructure.xml"),
                ("rIdRvr", "http://schemas.microsoft.com/office/2022/10/relationships/richValueRel", "richData/richValueRel.xml"),
            ]
        ),
        "xl/worksheets/sheet1.xml": h.worksheet_xml(cells),
        "xl/metadata.xml": (
            f'{h.XML_HEAD}<metadata xmlns="{h.NS_MAIN}" xmlns:xlrd="{RD_NS}">'
            '<metadataTypes count="1"><metadataType name="XLRICHVALUE" minSupportedVersion="120000"/></metadataTypes>'
            f'<futureMetadata name="XLRICHVALUE" count="2">{future_books}</futureMetadata>'
            f'<valueMetadata count="2">{value_books}</valueMetadata></metadata>'
        ).encode(),
        "xl/richData/rdrichvalue.xml": (
            f'{h.XML_HEAD}<rvData xmlns="{RD_NS}" count="2">'
            '<rv s="0"><v>0</v><v>5</v><v>image1.png</v></rv>'
            '<rv s="1"><v>1</v><v>5</v><v>image2.jpeg</v></rv>'
            "</rvData>"
        ).encode(),
        "xl/richData/rdrichvaluestructure.xml": (
            f'{h.XML_HEAD}<rvStructures xmlns="{RD_NS}" count="2">'
            '<s t="_localImage"><k n="_rvRel:LocalImageIdentifier" t="i"/><k n="CalcOrigin" t="i"/><k n="Text" t="s"/></s>'
            '<s t="_localImage"><k n="_rvRel:LocalImageIdentifier" t="i"/><k n="CalcOrigin" t="i"/></s>'
            "</rvStructures>"
        ).encode(),
        "xl/richData/richValueRel.xml": (
            f'{h.XML_HEAD}<richValueRels xmlns="http://schemas.microsoft.com/office/2022/richvaluerel" xmlns:r="{h.NS_REL_DOC}">'
            + "".join(f'<rel r:id="{rid}"/>' for rid in rel_ids)
            + "</richValueRels>"
        ).encode(),
        "xl/richData/_rels/richValueRel.xml.rels": h.rels_xml(image_rels),
        "xl/media/" + PNG_1: png1(),
        "xl/media/" + JPEG_2: jpeg2(),
    }


def excel365_variant_parts(cells):
    """结构变体（其他工具可能生成的写法）：部件名不同、rvb 直接位于 bk 下、
    工作簿关系里没有登记富值部件、也没有结构定义。解析器应容错处理。"""
    rels = [("rId1", PNG_1), ("rId2", JPEG_2)]
    return {
        "[Content_Types].xml": h.content_types(
            {"xl/workbook.xml": h.CT_WORKBOOK, "xl/worksheets/sheet1.xml": h.CT_SHEET}
        ),
        "_rels/.rels": h.rels_xml([("rId1", OFFICE_DOCUMENT_REL, "xl/workbook.xml")]),
        "xl/workbook.xml": h.workbook_xml([("Sheet1", "rId1")]),
        "xl/_rels/workbook.xml.rels": h.rels_xml([("rId1", h.REL_WORKSHEET, "worksheets/sheet1.xml")]),
        "xl/worksheets/sheet1.xml": h.worksheet_xml(cells),
        "xl/metadata.xml": f"""{h.XML_HEAD}<metadata xmlns="{h.NS_MAIN}" xmlns:xlrd="{RD_NS}">
  <metadataTypes count="2">
    <metadataType name="XLRICHVALUEWEBIMAGE" minSupportedVersion="120000"/>
    <metadataType name="XLRICHVALUE" minSupportedVersion="120000"/>
  </metadataTypes>
  <futureMetadata name="XLRICHVALUE" count="2"><bk><xlrd:rvb i="0"/></bk><bk><xlrd:rvb i="1"/></bk></futureMetadata>
  <valueMetadata count="2"><bk><rc t="2" v="0"/></bk><bk><rc t="2" v="1"/></bk></valueMetadata>
</metadata>""".encode(),
        "xl/richData/richValue.xml": f"""{h.XML_HEAD}<richValues xmlns="{RD_NS}">
  <rv><v kind="rel">0</v><v>image1</v></rv>
  <rv><v kind="rel">1</v><v>image2</v></rv>
</richValues>""".encode(),
        "xl/richData/richValueRel.xml": (
            f'{h.XML_HEAD}<rels xmlns="{RD_NS}" xmlns:r="{h.NS_REL_DOC}">'
            + "".join(f'<rel r:id="{rid}"/>' for rid, _ in rels)
            + "</rels>"
        ).encode(),
        "xl/richData/_rels/richValueRel.xml.rels": h.rels_xml(
            [(rid, h.REL_IMAGE, f"../media/{name}") for rid, name in rels]
        ),
        "xl/media/" + PNG_1: png1(),
        "xl/media/" + JPEG_2: jpeg2(),
    }


@pytest.mark.parametrize("parts_builder", [excel365_parts, excel365_variant_parts], ids=["Excel 365", "结构变体"])
def test_excel365_incell_images(tmp_path, parts_builder):
    book = load_workbook_images(write(tmp_path, h.build_xlsx(parts_builder(incell_cells()))))
    assert [(img.cell, img.placement, img.fmt) for img in book.images] == [
        ("B2", Placement.INCELL, "png"),
        ("B3", Placement.INCELL, "jpeg"),
    ]
    assert book.media_count == 2
    assert book.warnings == []
    assert book.assign_target_names() == 3
    assert [img.target_name for img in book.images] == ["张三", "李四"]


def test_cell_with_unknown_metadata_index_is_ignored(tmp_path):
    cells = incell_cells() + [h.e_cell("B4", vm=9), h.s_cell("C4", "王五")]
    book = load_workbook_images(write(tmp_path, h.build_xlsx(excel365_parts(cells))))
    assert [img.cell for img in book.images] == ["B2", "B3"]
    assert book.warnings == []  # vm=9 解析不出图片；两张图片都已被引用


def test_non_image_rich_values_are_ignored(tmp_path):
    """股票等非图片富值的单元格同样带 vm 属性，不能被当成图片。"""
    cells = incell_cells() + [h.n_cell("A4", 3), h.s_cell("C4", "王五"), ("D4", '<c r="D4" t="e" vm="3"><v>#VALUE!</v></c>')]
    parts = excel365_parts(cells)
    book_block = '<bk><extLst><ext uri="x"><xlrd:rvb i="2"/></ext></extLst></bk>'
    parts["xl/metadata.xml"] = (
        parts["xl/metadata.xml"]
        .decode()
        .replace("</futureMetadata>", book_block + "</futureMetadata>")
        .replace('count="2"><bk><extLst', 'count="3"><bk><extLst')
        .replace("</valueMetadata>", '<bk><rc t="1" v="2"/></bk></valueMetadata>')
        .replace('<valueMetadata count="2">', '<valueMetadata count="3">')
        .encode()
    )
    parts["xl/richData/rdrichvalue.xml"] = parts["xl/richData/rdrichvalue.xml"].decode().replace(
        "</rvData>", '<rv s="2"><v>0</v><v>170</v></rv></rvData>'
    ).encode()
    parts["xl/richData/rdrichvaluestructure.xml"] = parts["xl/richData/rdrichvaluestructure.xml"].decode().replace(
        "</rvStructures>", '<s t="Stock"><k n="Price"/><k n="Currency"/></s></rvStructures>'
    ).encode()

    book = load_workbook_images(write(tmp_path, h.build_xlsx(parts)))
    assert [(img.cell, img.target_name or "") for img in book.images] == [("B2", ""), ("B3", "")]
    assert book.warnings == []


# ---------- WPS「嵌入单元格」图片 ----------


def wps_cells():
    return [
        h.s_cell("A1", "姓名"),
        h.s_cell("B1", "照片"),
        h.s_cell("A2", "张三"),
        h.f_cell("B2", '_xlfn.DISPIMG("ID_A",1)'),
        h.s_cell("A3", "李四"),
        h.f_cell("B3", '_xlfn.DISPIMG("ID_B",1)'),
    ]


def wps_parts(cells, *, with_workbook_rel=True):
    cellimages = f"""{h.XML_HEAD}<etc:cellImages xmlns:xdr="{h.NS_XDR}" xmlns:a="{h.NS_A}" xmlns:r="{h.NS_REL_DOC}" xmlns:etc="http://www.wps.cn/officeDocument/2017/etCustomData">
  <etc:cellImage>{h.pic_xml("rId1", 2, name="ID_A")}</etc:cellImage>
  <etc:cellImage>{h.pic_xml("rId2", 3, name="ID_B")}</etc:cellImage>
</etc:cellImages>"""
    workbook_rels = [("rId1", h.REL_WORKSHEET, "worksheets/sheet1.xml")]
    if with_workbook_rel:
        workbook_rels.append(("rId2", f"{MS_RICH}/cellimages", "cellimages.xml"))
    return {
        "[Content_Types].xml": h.content_types(
            {"xl/workbook.xml": h.CT_WORKBOOK, "xl/worksheets/sheet1.xml": h.CT_SHEET}
        ),
        "_rels/.rels": h.rels_xml([("rId1", OFFICE_DOCUMENT_REL, "xl/workbook.xml")]),
        "xl/workbook.xml": h.workbook_xml([("名单", "rId1")]),
        "xl/_rels/workbook.xml.rels": h.rels_xml(workbook_rels),
        "xl/worksheets/sheet1.xml": h.worksheet_xml(cells),
        "xl/cellimages.xml": cellimages.encode(),
        "xl/_rels/cellimages.xml.rels": h.rels_xml(
            [("rId1", h.REL_IMAGE, f"media/{PNG_1}"), ("rId2", h.REL_IMAGE, f"media/{JPEG_2}")]
        ),
        f"xl/media/{PNG_1}": png1(),
        f"xl/media/{JPEG_2}": jpeg2(),
    }


@pytest.mark.parametrize("with_workbook_rel", [True, False], ids=["通过工作簿关系", "按文件名查找"])
def test_wps_dispimg_images(tmp_path, with_workbook_rel):
    book = load_workbook_images(write(tmp_path, h.build_xlsx(wps_parts(wps_cells(), with_workbook_rel=with_workbook_rel))))
    assert [(img.cell, img.placement) for img in book.images] == [("B2", Placement.INCELL), ("B3", Placement.INCELL)]
    assert book.warnings == []
    assert book.assign_target_names() == 1
    assert [img.target_name for img in book.images] == ["张三", "李四"]


def test_unknown_dispimg_id_lists_orphan_image(tmp_path):
    """DISPIMG 引用了不存在的 ID 时不能崩溃；没有被引用的图片作为未定位图片列出，而不是悄悄丢掉。"""
    cells = wps_cells()[:4] + [h.s_cell("A3", "李四"), h.f_cell("B3", '_xlfn.DISPIMG("ID_MISSING",1)')]
    book = load_workbook_images(write(tmp_path, h.build_xlsx(wps_parts(cells))))
    assert [(img.cell, img.placement) for img in book.images] == [
        ("B2", Placement.INCELL),
        (None, Placement.UNPLACED),
    ]
    assert book.warnings == [UNPLACED_WARNING]


# ---------- 浮动图片的各种锚点（手工构造 drawing 部件） ----------


def drawing_parts(anchors, media):
    """media: [(xl/media 下的文件名, 图片字节)]；anchors 中的 rId 按顺序对应 media。"""
    image_rels = [(f"rId{i}", h.REL_IMAGE, f"../media/{name}") for i, (name, _) in enumerate(media, 1)]
    parts = {
        "[Content_Types].xml": h.content_types(
            {
                "xl/workbook.xml": h.CT_WORKBOOK,
                "xl/worksheets/sheet1.xml": h.CT_SHEET,
                "xl/drawings/drawing1.xml": h.CT_DRAWING,
            },
            defaults=("png", "jpeg", "emf"),
        ),
        "_rels/.rels": h.rels_xml([("rId1", OFFICE_DOCUMENT_REL, "xl/workbook.xml")]),
        "xl/workbook.xml": h.workbook_xml([("Sheet1", "rId1")]),
        "xl/_rels/workbook.xml.rels": h.rels_xml([("rId1", h.REL_WORKSHEET, "worksheets/sheet1.xml")]),
        "xl/worksheets/_rels/sheet1.xml.rels": h.rels_xml([("rId1", h.REL_DRAWING, "../drawings/drawing1.xml")]),
        "xl/drawings/drawing1.xml": h.drawing_xml(anchors),
        "xl/drawings/_rels/drawing1.xml.rels": h.rels_xml(image_rels),
    }
    parts.update({f"xl/media/{name}": data for name, data in media})
    return parts


def worksheet_with_drawing(cells):
    return h.worksheet_xml(cells, extra='<drawing r:id="rId1"/>')


def test_absolute_anchor_and_unreferenced_media_are_unplaced(tmp_path):
    parts = drawing_parts(
        [h.one_cell_anchor("rId1", row=1, col=1), h.absolute_anchor("rId2")],
        [(PNG_1, png1()), ("image2.png", h.tiny_png(2))],
    )
    parts["xl/worksheets/sheet1.xml"] = worksheet_with_drawing([h.s_cell("B2", "张三")])
    parts["xl/media/image3.png"] = h.tiny_png(3)  # 没有被任何锚点引用
    book = load_workbook_images(write(tmp_path, h.build_xlsx(parts)))

    assert [(img.cell, img.placement) for img in book.images] == [
        ("B2", Placement.FLOATING),
        (None, Placement.UNPLACED),
        (None, Placement.UNPLACED),
    ]
    assert [img.warnings for img in book.images] == [[], ["未能定位到单元格"], ["未能定位到单元格"]]
    assert book.media_count == 3
    assert len(book.warnings) == 1 and "2 张图片未能定位到单元格" in book.warnings[0]
    book.assign_target_names("B")
    assert [img.target_name for img in book.images] == ["张三", "", ""]


def test_images_inside_a_group_are_found(tmp_path):
    anchors = [h.group_anchor([h.pic_xml("rId1", 10), h.pic_xml("rId2", 11)], row=2, col=1)]
    parts = drawing_parts(anchors, [(PNG_1, png1()), ("image2.png", h.tiny_png(2))])
    parts["xl/worksheets/sheet1.xml"] = worksheet_with_drawing([])
    book = load_workbook_images(write(tmp_path, h.build_xlsx(parts)))
    assert [(img.cell, img.source) for img in book.images] == [
        ("B3", "xl/media/image1.png"),
        ("B3", "xl/media/image2.png"),
    ]


def test_undecodable_images_are_skipped_with_warning(tmp_path):
    emf = b"\x01\x00\x00\x00" + bytes(36) + b" EMF" + bytes(64)
    anchors = [
        h.two_cell_anchor("rId1", row=0, col=1, row_to=1, col_to=2),
        h.two_cell_anchor("rId2", row=1, col=1, row_to=2, col_to=2),
    ]
    parts = drawing_parts(anchors, [("image1.emf", emf), (PNG_1, png1())])
    parts["xl/worksheets/sheet1.xml"] = worksheet_with_drawing([])
    book = load_workbook_images(write(tmp_path, h.build_xlsx(parts)))
    assert [img.source for img in book.images] == ["xl/media/image1.png"]
    assert book.warnings == ["已跳过 1 个无法识别的图片（EMF × 1）。"]


def test_mixed_floating_and_incell_images(tmp_path):
    """同一个工作表里既有浮动图片又有单元格内图片时，全部列出并按行列排序。"""
    cells = [
        h.s_cell("A1", "序号"),
        h.s_cell("B1", "截图"),
        h.s_cell("C1", "目标文件名"),
        h.n_cell("A2", 1),
        h.s_cell("C2", "浮动图"),
        h.n_cell("A3", 2),
        h.e_cell("B3", vm=1),
        h.s_cell("C3", "单元格图"),
    ]
    parts = excel365_parts(cells)
    parts["xl/drawings/drawing1.xml"] = h.drawing_xml([h.one_cell_anchor("rId1", row=1, col=1)])
    parts["xl/drawings/_rels/drawing1.xml.rels"] = h.rels_xml([("rId1", h.REL_IMAGE, "../media/image3.png")])
    parts["xl/media/image3.png"] = h.tiny_png(3)
    parts["xl/worksheets/_rels/sheet1.xml.rels"] = h.rels_xml([("rId1", h.REL_DRAWING, "../drawings/drawing1.xml")])
    parts["xl/worksheets/sheet1.xml"] = worksheet_with_drawing(cells)

    book = load_workbook_images(write(tmp_path, h.build_xlsx(parts)))
    book.assign_target_names()
    # image2 被富值关系登记但没有单元格使用，因此作为未定位图片列在最后
    assert [(img.cell, img.placement, img.target_name) for img in book.images] == [
        ("B2", Placement.FLOATING, "浮动图"),
        ("B3", Placement.INCELL, "单元格图"),
        (None, Placement.UNPLACED, ""),
    ]


# ---------- 错误处理 ----------


def test_missing_file_raises(tmp_path):
    with pytest.raises(ExcelReadError, match="文件不存在"):
        load_workbook_images(tmp_path / "不存在.xlsx")


def test_non_xlsx_file_raises(tmp_path):
    path = tmp_path / "假表格.xlsx"
    path.write_text("这不是一个 Excel 文件", encoding="utf-8")
    with pytest.raises(ExcelReadError, match=".xlsx"):
        load_workbook_images(path)


def test_workbook_without_images_warns(tmp_path):
    wb = Workbook()
    wb.active.append(["只有", "文字"])
    path = tmp_path / "无图.xlsx"
    wb.save(path)
    book = load_workbook_images(path)
    assert book.images == []
    assert book.warnings == ["Excel 中没有找到内嵌图片。"]
    assert book.assign_target_names() is None
