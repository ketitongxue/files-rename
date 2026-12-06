"""读取 Excel（.xlsx）中的内嵌截图、所在单元格，以及对应的目标文件名。

兼容三种嵌入方式：
1. 浮动图片：xl/drawings/drawingN.xml 中的锚点（oneCellAnchor / twoCellAnchor / absoluteAnchor）。
2. Excel 365「置于单元格内」图片：按富值（rich value）存储，单元格带 vm 属性，
   经 xl/metadata.xml → xl/richData/* 关联到 xl/media 下的图片。
3. WPS「嵌入单元格」图片：单元格公式 _xlfn.DISPIMG("ID_xxx", 1)，经 xl/cellimages.xml 关联图片。

这里直接解析 xlsx 包（zip + XML），不依赖 openpyxl 的私有属性：openpyxl 读不到后两类图片，
遇到 EMF/WMF 等格式时也会直接丢弃。单元格文本仍然用 openpyxl 读取。
"""

from __future__ import annotations

import datetime as _dt
import io
import logging
import posixpath
import re
import zipfile
from collections import Counter, namedtuple
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, coordinate_to_tuple, get_column_letter

from .imaging import sniff_image_format
from .models import MEDIA_EXTENSIONS, UNDECODABLE_FORMATS, EmbeddedImage, Placement

log = logging.getLogger(__name__)

NS_REL_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_R_ID = f"{{{NS_REL_DOC}}}id"
_R_EMBED = f"{{{NS_REL_DOC}}}embed"
_R_LINK = f"{{{NS_REL_DOC}}}link"

_DISPIMG_RE = re.compile(r'DISPIMG\(\s*"([^"]+)"', re.IGNORECASE)
_COLUMN_LETTERS_RE = re.compile(r"[A-Za-z]{1,3}")

# 表头中出现这些词的列，更可能是「目标文件名」列（越靠前越具体）
_NAME_TITLE_KEYWORDS = (
    "目标文件名",
    "新文件名",
    "重命名",
    "文件名称",
    "文件名",
    "图片名称",
    "图片名",
    "new name",
    "newname",
    "rename",
    "file name",
    "filename",
    "file_name",
    "名称",
    "姓名",
    "name",
)
# 表头中出现这些词的列更可能是「原文件名」，而不是目标文件名
_NEGATIVE_TITLE_KEYWORDS = ("原文件", "原始", "旧文件", "旧", "old", "original", "source", "src")

# openpyxl 读到的 Excel 错误值，不能当作文件名
_ERROR_VALUES = frozenset({"#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A", "#GETTING_DATA"})

_RICHVALUE_TYPE = "XLRICHVALUE"


class ExcelReadError(Exception):
    """Excel 文件无法读取。"""


def _local(tag: object) -> str:
    """去掉命名空间后的标签名：'{ns}pic' → 'pic'。"""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _children(el: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in el if _local(child.tag) == name]


def _rels_part(part: str) -> str:
    """部件对应的关系文件：xl/drawings/drawing1.xml → xl/drawings/_rels/drawing1.xml.rels。"""
    pure = PurePosixPath(part.lstrip("/"))
    return str(pure.parent / "_rels" / (pure.name + ".rels"))


def _resolve(base: str, target: str) -> str:
    """按 OPC 规则把关系目标解析为包内路径。base 是源部件所在目录（如 xl/worksheets）。"""
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    return posixpath.normpath(posixpath.join(base, target))


def _int_text(parent: ET.Element, name: str) -> int | None:
    """读取子元素 <name> 的整数值（如锚点的 row / col）。"""
    el = next(iter(_children(parent, name)), None)
    if el is None or el.text is None:
        return None
    try:
        return int(el.text.strip())
    except ValueError:
        return None


_Rel = namedtuple("_Rel", "rid type target external")  # type: ignore[misc]
_Rc = namedtuple("_Rc", "t v")  # type: ignore[misc]


@dataclass
class _RawImage:
    """xlsx 包内的一处图片引用（尚未读取图片数据）。"""

    sheet: str
    part: str
    row: int | None  # Excel 行号（从 1 开始）
    col: int | None  # 列号（从 1 开始）
    placement: Placement
    order: int = 0  # 工作表顺序


class _Package:
    """xlsx（zip）包的轻量封装：大小写不敏感地定位部件、读取 XML 与关系文件。"""

    def __init__(self, zf: zipfile.ZipFile) -> None:
        self._zf = zf
        self._names = {name.lower(): name for name in zf.namelist() if not name.endswith("/")}
        self._rels: dict[str, dict[str, _Rel]] = {}

    def names(self) -> list[str]:
        return list(self._names.values())

    def find(self, part: str) -> str | None:
        return self._names.get(part.lstrip("/").lower())

    def read(self, part: str) -> bytes | None:
        real = self.find(part)
        if real is None:
            return None
        try:
            return self._zf.read(real)
        except (KeyError, RuntimeError, zipfile.BadZipFile, OSError) as exc:
            log.warning("无法读取 xlsx 部件 %s：%s", part, exc)
            return None

    def xml(self, part: str) -> ET.Element | None:
        data = self.read(part)
        if data is None:
            return None
        try:
            return ET.fromstring(data)
        except ET.ParseError as exc:
            log.warning("XML 解析失败：%s（%s）", part, exc)
            return None

    def rels(self, part: str) -> dict[str, _Rel]:
        """部件的关系表：Id → _Rel。外部链接（external）的目标不解析。"""
        if part in self._rels:
            return self._rels[part]
        result: dict[str, _Rel] = {}
        root = self.xml(_rels_part(part))
        if root is not None:
            base = posixpath.dirname(part.lstrip("/"))
            for el in root.iter():
                if _local(el.tag) != "Relationship":
                    continue
                rid, typ, target = el.get("Id"), el.get("Type") or "", el.get("Target") or ""
                if not rid or not target:
                    continue
                external = (el.get("TargetMode") or "").lower() == "external"
                result[rid] = _Rel(rid, typ, target if external else _resolve(base, target), external)
        self._rels[part] = result
        return result


# 富值相关部件按「工作簿关系类型的最后一段」定位；不同 Excel 版本的类型名并不一致
# （如 rdRichValue 与 richValue、rdRichValueStructure 与 richValueStructure），
# 因此比较时忽略大小写和前缀 rd。找不到关系时再按 xl/richData/ 下的文件名兜底。
_RICH_PART_ROLES = {
    "richvalue": ("richvalue",),
    "richvaluerel": ("richvaluerel",),
    "richvaluestruct": ("richvaluestruct", "richvaluestructure"),
}


def _rich_part_role(name: str) -> str | None:
    """把关系类型或文件名归入富值部件类别：richvalue / richvaluerel / richvaluestruct。"""
    stem = name.rsplit("/", 1)[-1].lower()
    if stem.endswith(".xml"):
        stem = stem[:-4]
    if stem.startswith("rd"):
        stem = stem[2:]
    for role, aliases in _RICH_PART_ROLES.items():
        if stem in aliases:
            return role
    return None


def _find_rich_part(pkg: _Package, role: str) -> str | None:
    for rel in pkg.rels("xl/workbook.xml").values():
        if not rel.external and _rich_part_role(rel.type) == role:
            return rel.target
    for name in pkg.names():
        low = name.lower()
        if low.startswith("xl/richdata/") and "/_rels/" not in low and _rich_part_role(low) == role:
            return name
    return None


def _read_bk(bk: ET.Element) -> list[_Rc]:
    """元数据里的 <bk>：可能是一组 <rc t v>，也可能只有一个 <rvb i>（任意层级）。"""
    rcs = [_Rc(rc.get("t") or "", rc.get("v") or "") for rc in _children(bk, "rc")]
    if not rcs:
        rcs = [_Rc("", el.get("i") or "") for el in bk.iter() if _local(el.tag) == "rvb"]
    return rcs


class _RichValues:
    """Excel 365「置于单元格内」图片的富值索引。

    单元格的 vm 属性 → xl/metadata.xml（valueMetadata → futureMetadata）→ 富值部件中的记录
    → 记录里的 LocalImageIdentifier → richValueRel 部件的关系 → xl/media 下的图片。
    只认结构类型为 _localImage 的富值，股票等其他富值会被忽略。
    """

    def __init__(self, pkg: _Package) -> None:
        self.types: list[str] = []
        self.future: dict[str, list[list[_Rc]]] = {}
        self.meta_sections: list[list[list[_Rc]]] = []  # valueMetadata、cellMetadata 各为一组
        self.values: list[list[str]] = []
        self.rv_struct_refs: list[str] = []
        self.struct_types: list[str] = []
        self.local_key_index: dict[str, int] = {}
        self.rel_targets: list[str | None] = []
        self.available = False
        try:
            self._load(pkg)
        except Exception:  # 结构不符合预期时按「没有单元格内图片」处理
            log.warning("解析单元格内图片（richData）失败，将只读取浮动图片", exc_info=True)

    def _load(self, pkg: _Package) -> None:
        meta = pkg.xml("xl/metadata.xml")
        if meta is None:
            return
        for el in meta.iter():
            name = _local(el.tag)
            if name == "metadataType":
                self.types.append(el.get("name") or "")
            elif name == "futureMetadata":
                self.future[el.get("name") or ""] = [_read_bk(bk) for bk in _children(el, "bk")]
        # 单元格的 vm 属性按规范指向 valueMetadata；旧写法用 cellMetadata，仅在前者不存在时使用
        for section in ("valueMetadata", "cellMetadata"):
            for el in meta.iter():
                if _local(el.tag) == section:
                    self.meta_sections.append([_read_bk(bk) for bk in _children(el, "bk")])

        struct_part = _find_rich_part(pkg, "richvaluestruct")
        struct_root = pkg.xml(struct_part) if struct_part else None
        if struct_root is not None:
            for el in struct_root.iter():
                if _local(el.tag) != "s":
                    continue
                stype = el.get("t") or ""
                # 键名形如 "_rvRel:LocalImageIdentifier"
                keys = [(k.get("n") or "").rsplit(":", 1)[-1].lower() for k in _children(el, "k")]
                self.struct_types.append(stype)
                self.local_key_index[stype] = (
                    keys.index("localimageidentifier") if "localimageidentifier" in keys else -1
                )

        values_part = _find_rich_part(pkg, "richvalue")
        values_root = pkg.xml(values_part) if values_part else None
        if values_root is None:
            return
        for el in values_root.iter():
            if _local(el.tag) == "rv":
                self.values.append([(v.text or "") for v in _children(el, "v")])
                self.rv_struct_refs.append(el.get("s") or el.get("type") or "0")

        rel_part = _find_rich_part(pkg, "richvaluerel")
        rel_root = pkg.xml(rel_part) if rel_part else None
        if rel_root is None:
            return
        rels = pkg.rels(rel_part)
        for el in rel_root.iter():
            # 关系引用的属性名不统一：Excel 用 r:embed，其他实现也可能用 r:id 或 r:link
            rid = el.get(_R_EMBED) or el.get(_R_LINK) or el.get(_R_ID)
            if not rid:
                continue
            rel = rels.get(rid)
            self.rel_targets.append(rel.target if rel is not None and not rel.external else None)
        self.available = any(target is not None for target in self.rel_targets)

    def resolve_image(self, vm: str | None) -> str | None:
        """由单元格的 vm 属性查出图片部件路径；不是本地图片或无法解析时返回 None。"""
        if not vm or not vm.isdigit() or int(vm) < 1:
            return None
        index = int(vm) - 1
        for section in self.meta_sections:
            if index < len(section) and section[index]:
                target = self._follow(section[index][0])
                if target is not None:
                    return target
        return None

    def _struct_type(self, rich_index: int) -> str:
        if not self.struct_types:
            return ""
        ref = self.rv_struct_refs[rich_index] if rich_index < len(self.rv_struct_refs) else "0"
        idx = int(ref) if ref.isdigit() else 0
        return self.struct_types[idx] if idx < len(self.struct_types) else ""

    def _follow(self, rc: _Rc) -> str | None:
        type_name = _RICHVALUE_TYPE
        if rc.t.isdigit() and 0 < int(rc.t) <= len(self.types):
            type_name = self.types[int(rc.t) - 1]
        if type_name != _RICHVALUE_TYPE:
            return None  # 股票、地理等其他类型的富值
        books = self.future.get(type_name, [])
        if not rc.v.isdigit() or int(rc.v) >= len(books) or not books[int(rc.v)]:
            return None
        inner = books[int(rc.v)][0]
        rich_index = int(inner.v) if inner.v.isdigit() else int(rc.v)
        if rich_index >= len(self.values):
            return None
        stype = self._struct_type(rich_index)
        if stype and "localimage" not in stype.lower():
            return None  # 只有 _localImage 结构才是本地图片
        key_index = self.local_key_index.get(stype, 0)
        if key_index < 0:
            return None  # 结构里没有 LocalImageIdentifier 键，不是图片
        values = self.values[rich_index]
        if key_index >= len(values) or not values[key_index].strip().isdigit():
            return None
        local_id = int(values[key_index].strip())
        if 0 <= local_id < len(self.rel_targets):
            return self.rel_targets[local_id]
        return None


class _WpsImages:
    """WPS「嵌入单元格」图片：xl/cellimages.xml 中各 pic 的名称就是 DISPIMG 公式里的 ID。"""

    def __init__(self, pkg: _Package) -> None:
        self.by_name: dict[str, str] = {}
        part = self._find_part(pkg)
        root = pkg.xml(part) if part else None
        if root is None:
            return
        rels = pkg.rels(part)
        for pic in (el for el in root.iter() if _local(el.tag) == "pic"):
            name = embed = None
            for el in pic.iter():
                tag = _local(el.tag).lower()
                if tag == "cnvpr" and name is None:
                    name = el.get("name")
                elif tag == "blip" and embed is None:
                    embed = el.get(_R_EMBED) or el.get(_R_LINK)
            rel = rels.get(embed) if embed else None
            if name and rel is not None and not rel.external:
                self.by_name[name] = rel.target

    @staticmethod
    def _find_part(pkg: _Package) -> str | None:
        for rel in pkg.rels("xl/workbook.xml").values():
            if not rel.external and rel.type.rsplit("/", 1)[-1].lower() in ("cellimages", "cellimages.xml"):
                return rel.target
        return pkg.find("xl/cellimages.xml")

    @property
    def available(self) -> bool:
        return bool(self.by_name)

    def lookup(self, image_id: str) -> str | None:
        return self.by_name.get(image_id)


def _read_sheets(pkg: _Package) -> list[tuple[str, str]]:
    """按顺序返回工作簿中的工作表：[(名称, 部件路径)]。"""
    root = pkg.xml("xl/workbook.xml")
    if root is None:
        raise ExcelReadError("不是有效的 xlsx 文件：缺少 xl/workbook.xml")
    rels = pkg.rels("xl/workbook.xml")
    sheets: list[tuple[str, str]] = []
    for el in root.iter():
        if _local(el.tag) != "sheet":
            continue
        name = el.get("name") or f"Sheet{len(sheets) + 1}"
        rel = rels.get(el.get(_R_ID) or "")
        if rel is None or rel.external:
            log.warning("工作表「%s」的内容部件缺失，已跳过", name)
            continue
        sheets.append((name, rel.target))
    return sheets


def _floating_images(pkg: _Package, sheet_name: str, sheet_part: str, order: int) -> list[_RawImage]:
    """浮动图片：由工作表的 drawing 部件读取锚点。"""
    found: list[_RawImage] = []
    for rel in pkg.rels(sheet_part).values():
        if rel.external or not rel.type.lower().endswith("/drawing"):
            continue
        drawing = pkg.xml(rel.target)
        if drawing is None:
            continue
        drawing_rels = pkg.rels(rel.target)
        for anchor in drawing:
            if _local(anchor.tag) not in ("twoCellAnchor", "oneCellAnchor", "absoluteAnchor"):
                continue
            row = col = None
            marker = next(iter(_children(anchor, "from")), None)
            if marker is not None:
                row = _int_text(marker, "row")
                col = _int_text(marker, "col")
            # 组合形状（grpSp）里的图片也一并列出
            for el in anchor.iter():
                if _local(el.tag) != "pic":
                    continue
                blip = next((e for e in el.iter() if _local(e.tag) == "blip"), None)
                embed = (blip.get(_R_EMBED) if blip is not None else None) or ""
                image_rel = drawing_rels.get(embed)
                if image_rel is None or image_rel.external:
                    continue  # 外部链接图片没有嵌入数据
                found.append(
                    _RawImage(
                        sheet=sheet_name,
                        part=image_rel.target,
                        row=row + 1 if row is not None else None,
                        col=col + 1 if col is not None else None,
                        placement=Placement.FLOATING,
                        order=order,
                    )
                )
    return found


def _incell_images(
    pkg: _Package, sheet_name: str, sheet_part: str, order: int, rich: _RichValues, wps: _WpsImages
) -> list[_RawImage]:
    """单元格内图片：扫描工作表 XML 中带 vm 属性或 DISPIMG 公式的单元格。"""
    use_vm, use_formula = rich.available, wps.available
    if not (use_vm or use_formula):
        return []
    data = pkg.read(sheet_part)
    if data is None:
        return []
    use_vm = use_vm and b"vm=" in data
    use_formula = use_formula and b"DISPIMG" in data
    if not (use_vm or use_formula):
        return []

    found: list[_RawImage] = []
    try:
        context = ET.iterparse(io.BytesIO(data), events=("start", "end"))
        _, root = next(context, (None, None))
        for event, elem in context:
            if event != "end" or _local(elem.tag) != "row":
                continue
            for cell in _children(elem, "c"):
                ref = cell.get("r")
                if not ref:
                    continue
                part = rich.resolve_image(cell.get("vm")) if use_vm else None
                if part is None and use_formula:
                    formula = next(iter(_children(cell, "f")), None)
                    match = _DISPIMG_RE.search(formula.text) if formula is not None and formula.text else None
                    if match:
                        part = wps.lookup(match.group(1))
                if part is None:
                    continue
                try:
                    row, col = coordinate_to_tuple(ref)
                except ValueError:
                    continue
                found.append(_RawImage(sheet_name, part, row, col, Placement.INCELL, order))
            root.clear()  # 及时释放已处理的行，大表也不占内存
    except ET.ParseError as exc:
        log.warning("扫描工作表「%s」的单元格内图片失败：%s", sheet_name, exc)
    return found


def _unreferenced_images(pkg: _Package, referenced: set[str], order: int) -> list[_RawImage]:
    """没有被任何锚点或单元格引用、但能识别出的图片：一并列出，由用户手动指定文件名。"""
    found: list[_RawImage] = []
    for name in pkg.names():
        low = name.lower()
        if not low.startswith("xl/media/") or low in referenced:
            continue
        data = pkg.read(name)
        if not data:
            continue
        fmt = sniff_image_format(data)
        if not fmt or fmt in UNDECODABLE_FORMATS:
            continue
        found.append(_RawImage("", name, None, None, Placement.UNPLACED, order))
    return found


@dataclass
class ExcelWorkbook:
    """一个 Excel 工作簿：其中的内嵌截图、所在单元格，以及目标文件名。"""

    path: Path
    sheet_names: list[str]
    images: list[EmbeddedImage]
    media_count: int = 0  # xlsx 包内 xl/media 下的文件数
    warnings: list[str] = field(default_factory=list)
    cells: dict[str, dict[int, dict[int, str]]] = field(default_factory=dict)  # 表名 → 行 → 列 → 文本
    name_column: int | None = None
    name_column_reason: str = ""

    def load_cells(self) -> None:
        """读取表头行和各截图所在行的单元格文本（只读需要的行，大表也很快）。"""
        if self.cells:
            return
        rows = {1} | {img.row for img in self.images if img.row is not None}
        wanted = {img.sheet for img in self.images}
        try:
            wb = load_workbook(self.path, read_only=True, data_only=True)
        except Exception as exc:
            raise ExcelReadError(f"无法读取 Excel 单元格内容：{exc}") from exc
        try:
            for ws in wb.worksheets:
                if ws.title not in wanted or not hasattr(ws, "iter_rows"):
                    continue
                # 只读模式默认只读文件里登记的使用范围（<dimension>），有的软件只登记了 A1，
                # 会把截图旁边的目标文件名整个漏掉。清除登记的范围，按文件里实际有的单元格读取
                ws.reset_dimensions()
                table: dict[int, dict[int, str]] = {}
                for row in ws.iter_rows():
                    # 只读模式下空单元格（EmptyCell）没有 row 属性，从行内任一非空单元格取行号
                    row_index = next((cell.row for cell in row if hasattr(cell, "row")), None)
                    if row_index not in rows:
                        continue
                    line = {cell.column: text for cell in row if hasattr(cell, "column") and (text := _cell_text(cell.value))}
                    if line:
                        table[row_index] = line
                self.cells[ws.title] = table
        finally:
            wb.close()

    def headers(self) -> dict[int, str]:
        """第 1 行的各列标题：列号 → 标题。"""
        result: dict[int, str] = {}
        for table in self.cells.values():
            for col, text in table.get(1, {}).items():
                result.setdefault(col, text)
        return result

    def column_options(self) -> list[tuple[int, str]]:
        """可选的文件名列：(列号, 显示文本)，包含表头各列以及截图所在行出现过的列。"""
        titles = self.headers()
        for img in self.images:
            if img.row is not None:
                for col in self.cells.get(img.sheet, {}).get(img.row, {}):
                    titles.setdefault(col, "")
        return [
            (col, f"{get_column_letter(col)} 列" + (f" · {text[:24]}" if (text := titles.get(col)) else ""))
            for col in sorted(titles)
        ]

    def assign_target_names(self, name_column: str | int | None = None) -> int | None:
        """把截图与目标文件名配对：取截图所在行、指定列的文本。

        name_column 可以是列号、列字母、列标题；为 None 时自动识别文件名列。
        返回最终使用的列号（自动识别失败时返回 None）。
        """
        self.load_cells()
        headers = self.headers()
        if name_column is None:
            column, reason = _auto_name_column(self.images, self.cells, headers)
        else:
            column, reason = _resolve_column(name_column, headers), ""
        self.name_column, self.name_column_reason = column, reason
        for img in self.images:
            img.target_name, img.name_cell = "", None
            if column is None or img.row is None:
                continue
            img.target_name = self.cells.get(img.sheet, {}).get(img.row, {}).get(column, "")
            img.name_cell = f"{get_column_letter(column)}{img.row}"
        return column


def load_workbook_images(path: str | Path) -> ExcelWorkbook:
    """读取 Excel 中的全部内嵌截图及其所在单元格。

    目标文件名不在这里关联，调用方随后用 ExcelWorkbook.assign_target_names() 指定或自动识别文件名列。
    """
    path = Path(path)
    if not path.is_file():
        raise ExcelReadError(f"文件不存在：{path}")
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ExcelReadError("无法打开该文件。请确认它是 .xlsx 格式（旧版 .xls 请先另存为 .xlsx）") from exc

    raw: list[_RawImage] = []
    images: list[EmbeddedImage] = []
    skipped: Counter[str] = Counter()
    warnings: list[str] = []
    with archive:
        pkg = _Package(archive)
        sheets = _read_sheets(pkg)
        rich = _RichValues(pkg)
        wps = _WpsImages(pkg)
        for order, (name, part) in enumerate(sheets):
            raw.extend(_floating_images(pkg, name, part, order))
            raw.extend(_incell_images(pkg, name, part, order, rich, wps))
        referenced = {item.part.lower() for item in raw}
        raw.extend(_unreferenced_images(pkg, referenced, len(sheets)))
        media_count = sum(1 for name in pkg.names() if name.lower().startswith("xl/media/"))

        rank = {Placement.INCELL: 0, Placement.FLOATING: 1, Placement.UNPLACED: 2}
        raw.sort(key=lambda r: (r.order, r.row if r.row is not None else 1 << 30, r.col or 0, rank[r.placement], r.part))

        for item in raw:
            data = pkg.read(item.part)
            if not data:
                continue
            fmt = sniff_image_format(data) or PurePosixPath(item.part).suffix.lstrip(".").lower()
            if fmt in UNDECODABLE_FORMATS:
                skipped[fmt.upper()] += 1
                continue
            img = EmbeddedImage(
                index=len(images) + 1,
                sheet=item.sheet,
                data=data,
                source=item.part,
                fmt=fmt,
                placement=item.placement,
                cell=f"{get_column_letter(item.col)}{item.row}" if item.row and item.col else None,
                row=item.row,
                col=item.col,
            )
            if img.cell is None:
                img.placement = Placement.UNPLACED
                img.warnings.append("未能定位到单元格")
            images.append(img)

    if not images:
        warnings.append("Excel 中没有找到内嵌图片。")
    if skipped:
        detail = "、".join(f"{fmt} × {count}" for fmt, count in sorted(skipped.items()))
        warnings.append(f"已跳过 {sum(skipped.values())} 个无法识别的图片（{detail}）。")
    unplaced = sum(1 for img in images if img.placement is Placement.UNPLACED)
    if unplaced:
        warnings.append(f"有 {unplaced} 张图片未能定位到单元格，无法自动关联文件名，可在结果表中手动填写。")

    return ExcelWorkbook(
        path=path,
        sheet_names=[name for name, _ in sheets],
        images=images,
        media_count=media_count,
        warnings=warnings,
    )


def _cell_text(value: object) -> str:
    """把单元格的值转成适合做文件名的文本；空值和错误值返回空字符串。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else format(value, ".15g")
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat(sep=" ") if isinstance(value, _dt.datetime) else value.isoformat()
    text = str(value).strip()
    return "" if text in _ERROR_VALUES else text


def _resolve_column(spec: str | int, headers: dict[int, str]) -> int:
    """把用户指定的列（列号 / 列字母 / 列标题）解析为列号。"""
    if isinstance(spec, int) and not isinstance(spec, bool):
        if spec >= 1:
            return spec
        raise ValueError(f"无效的列号：{spec}")
    text = str(spec).strip()
    if text.isdigit():
        return int(text)
    if _COLUMN_LETTERS_RE.fullmatch(text):
        return column_index_from_string(text.upper())
    lowered = text.lower()
    exact = [col for col, title in headers.items() if title.lower() == lowered]
    if exact:
        return exact[0]
    partial = [col for col, title in headers.items() if lowered in title.lower()]
    if len(partial) == 1:
        return partial[0]
    raise ValueError(f"找不到名为「{spec}」的列")


def _title_score(title: str) -> float:
    """列标题与「目标文件名」的匹配程度；像「原文件名」的标题为负分。"""
    text = title.strip().lower()
    if not text:
        return 0.0
    score = 0.0
    for rank, keyword in enumerate(_NAME_TITLE_KEYWORDS):
        if keyword in text:
            score = 4.0 - 0.15 * rank
            break
    if any(keyword in text for keyword in _NEGATIVE_TITLE_KEYWORDS):
        score -= 3.0
    return score


def _proximity(col: int, anchor_col: int) -> float:
    """名称列相对截图所在列的位置：紧邻右侧最常见，其次是紧邻左侧。"""
    offset = col - anchor_col
    if offset == 1:
        return 1.5
    if offset == -1:
        return 0.8
    return 0.4 if offset > 0 else 0.0


def _auto_name_column(
    images: list[EmbeddedImage],
    cells: dict[str, dict[int, dict[int, str]]],
    headers: dict[int, str],
) -> tuple[int | None, str]:
    """自动识别目标文件名所在的列。

    综合三点打分：列标题是否像「目标文件名」（权重最高）、截图所在行里该列有值的比例、
    以及与截图所在列的远近。
    """
    placed = [(img.sheet, img.row, img.col) for img in images if img.row and img.col]
    if not placed:
        return None, "没有可定位到单元格的截图，无法自动识别文件名列"
    anchor_col = Counter(col for _, _, col in placed).most_common(1)[0][0]

    filled: Counter[int] = Counter()
    seen: Counter[int] = Counter()
    with_extension: Counter[int] = Counter()
    for sheet, row, _ in placed:
        line = cells.get(sheet, {}).get(row, {})
        for col in set(line) | set(headers):
            seen[col] += 1
            text = line.get(col)
            if text is None:
                continue
            filled[col] += 1
            if PurePosixPath(text).suffix.lower() in MEDIA_EXTENSIONS:
                with_extension[col] += 1

    best: tuple[tuple[float, float, int], int] | None = None
    for col, count in filled.items():
        if not count:
            continue
        ratio = count / seen[col]
        title = _title_score(headers.get(col, ""))
        score = title + 2.0 * ratio + _proximity(col, anchor_col)
        if title <= 0 and with_extension[col] >= 0.5 * count:
            # 表头不像「文件名」、取值却多半带图片扩展名：更像「原文件名」列
            score -= 2.5
        key = (score, ratio, -abs(col - anchor_col))
        if best is None or key > best[0]:
            best = (key, col)
    if best is None:
        return None, "未能自动识别文件名列，请手动选择"

    column = best[1]
    title = headers.get(column) or f"第 {column} 列"
    reason = f"自动识别：{get_column_letter(column)} 列「{title}」（{filled[column]}/{seen[column]} 行有值）"
    return column, reason
