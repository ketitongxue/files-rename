"""测试共用的辅助函数：合成图片、手工构造 xlsx 包。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import cv2
import numpy as np

NS_REL_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_REL_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
REL_IMAGE = f"{NS_REL_DOC}/image"
REL_DRAWING = f"{NS_REL_DOC}/drawing"
REL_WORKSHEET = f"{NS_REL_DOC}/worksheet"


# ---------- 图片 ----------


def _value_noise(rng: np.random.Generator, width: int, height: int) -> np.ndarray:
    """多倍频程的值噪声叠加：各个尺度上都有结构，会产生大量稳定的 SIFT 特征点。"""
    field = np.zeros((height, width), np.float32)
    amplitude, total = 1.0, 0.0
    for octave in range(1, 8):
        cells = 2**octave
        grid = rng.random((cells + 1, cells + 1), dtype=np.float32)
        field += amplitude * cv2.resize(grid, (width, height), interpolation=cv2.INTER_CUBIC)
        total += amplitude
        amplitude *= 0.6
    return field / total


def _texture(rng: np.random.Generator, width: int, height: int) -> np.ndarray:
    """细颗粒纹理：略加模糊的白噪声，模拟照片里的高频细节。"""
    noise = rng.random((height, width), dtype=np.float32)
    return cv2.GaussianBlur(noise, (0, 0), 0.9)


def synth_photo(
    seed: int,
    width: int = 960,
    height: int = 640,
    shapes: int = 40,
    details: int = 220,
    background: int | None = None,
) -> np.ndarray:
    """生成一张纹理和细节丰富的合成「照片」，用于 SIFT 匹配测试。

    由低频色块、随机图形、大量小细节和整幅细颗粒纹理叠加而成，960×640 下有上千个 SIFT 特征点；
    不同 seed 之间差异很大，互不匹配。

    background: 指定后，噪声底图和纹理由它决定（与 background 相同的其他图片共享背景），
    图形和细节仍由 seed 决定，可用来模拟「同一场景、不同内容」的照片。
    """
    rng = np.random.default_rng(seed)
    noise_rng = np.random.default_rng(background) if background is not None else rng
    first, second = _value_noise(noise_rng, width, height), _value_noise(noise_rng, width, height)
    texture = _texture(noise_rng, width, height)
    channels = [first, 0.5 * (first + second), second]
    img = np.dstack([np.clip(255 * channel, 0, 255) for channel in channels]).astype(np.uint8)
    for i in range(shapes + details):
        color = tuple(int(v) for v in rng.integers(0, 255, 3))
        center = (int(rng.integers(0, width)), int(rng.integers(0, height)))
        if i >= shapes:  # 小细节：小圆点、小方块、短粗线段，是稳定特征点的主要来源
            size = int(rng.integers(4, 22))
            choice = rng.random()
            if choice < 0.4:
                cv2.circle(img, center, size // 2, color, -1, lineType=cv2.LINE_AA)
            elif choice < 0.7:
                x, y = center
                cv2.rectangle(img, (x, y), (x + size, y + size), color, -1, lineType=cv2.LINE_AA)
            else:
                end = (int(np.clip(center[0] + rng.integers(-30, 31), 0, width - 1)), int(np.clip(center[1] + rng.integers(-30, 31), 0, height - 1)))
                cv2.line(img, center, end, color, max(1, size // 5), lineType=cv2.LINE_AA)
        elif rng.random() < 0.35:
            axes = (int(rng.integers(15, 130)), int(rng.integers(15, 130)))
            cv2.ellipse(img, center, axes, float(rng.integers(0, 180)), 0, 360, color, -1, lineType=cv2.LINE_AA)
        elif rng.random() < 0.5:
            pts = rng.integers(0, [width, height], (4, 2)).astype(np.int32)
            cv2.fillPoly(img, [pts], color, lineType=cv2.LINE_AA)
        elif rng.random() < 0.6:
            end = (int(rng.integers(0, width)), int(rng.integers(0, height)))
            cv2.line(img, center, end, color, int(rng.integers(1, 5)), lineType=cv2.LINE_AA)
        else:
            text = f"{int(rng.integers(0, 10**int(rng.integers(2, 7))))}"
            cv2.putText(
                img,
                text,
                center,
                int(rng.integers(0, 7)),
                float(rng.uniform(0.5, 1.6)),
                color,
                int(rng.integers(1, 4)),
                lineType=cv2.LINE_AA,
            )
    # 给整幅图叠加细颗粒纹理，避免出现没有任何特征点的大片纯色
    textured = img.astype(np.float32) * (0.7 + 0.6 * texture)[:, :, None]
    return cv2.GaussianBlur(np.clip(textured, 0, 255).astype(np.uint8), (0, 0), 0.35)


def encode(img: np.ndarray, ext: str = ".png", quality: int | None = None) -> bytes:
    params = [cv2.IMWRITE_JPEG_QUALITY, quality] if quality is not None and ext in (".jpg", ".jpeg") else []
    ok, buf = cv2.imencode(ext, img, params)
    assert ok
    return buf.tobytes()


def tiny_png(seed: int = 0, width: int = 24, height: int = 18) -> bytes:
    return encode(synth_photo(seed, width, height, shapes=1))


def crop(img: np.ndarray, x: float, y: float, w: float, h: float) -> np.ndarray:
    """按比例裁剪：x/y/w/h 均为相对宽高的 0-1 比例。"""
    height, width = img.shape[:2]
    return img[int(y * height) : int((y + h) * height), int(x * width) : int((x + w) * width)]


def scale(img: np.ndarray, factor: float) -> np.ndarray:
    height, width = img.shape[:2]
    size = (max(8, round(width * factor)), max(8, round(height * factor)))
    interp = cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC
    return cv2.resize(img, size, interpolation=interp)


# ---------- 匹配结果 ----------


def make_item(path, name, *, included=True, confidence=95.0, status="matched"):
    """构造一条「已匹配到 path、目标文件名为 name」的结果行，供重命名测试使用。"""
    from files_rename.core.models import Candidate, EmbeddedImage, MatchItem, MatchStatus, MediaFile, MediaKind

    shot = EmbeddedImage(index=1, sheet="名单", data=b"", source="xl/media/image1.png", fmt="png", target_name=name)
    item = MatchItem(shot=shot, status=MatchStatus(status), included=included)
    if path is not None:
        item.best = Candidate(file=MediaFile(Path(path), MediaKind.IMAGE), inliers=50, good=80, coverage=0.5, confidence=confidence)
    return item


# ---------- xlsx 包 ----------

XML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def build_xlsx(parts: dict[str, bytes]) -> bytes:
    """把各个部件打包成 xlsx（就是个 zip）。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def content_types(overrides: dict[str, str], defaults: tuple[str, ...] = ("png", "jpeg")) -> bytes:
    lines = [
        XML_HEAD,
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
    ]
    for ext in defaults:
        lines.append(f'<Default Extension="{ext}" ContentType="image/{"jpeg" if ext == "jpeg" else ext}"/>')
    for part, content_type in overrides.items():
        lines.append(f'<Override PartName="/{part.lstrip("/")}" ContentType="{content_type}"/>')
    lines.append("</Types>")
    return "".join(lines).encode()


def rels_xml(items: list[tuple[str, str, str]]) -> bytes:
    """items: [(Id, Type, Target)]"""
    body = "".join(f'<Relationship Id="{rid}" Type="{typ}" Target="{target}"/>' for rid, typ, target in items)
    return f"{XML_HEAD}<Relationships xmlns=\"{NS_REL_PKG}\">{body}</Relationships>".encode()


def workbook_xml(sheets: list[tuple[str, str]]) -> bytes:
    """sheets: [(名称, rId)]"""
    body = "".join(
        f'<sheet name="{name}" sheetId="{i + 1}" r:id="{rid}"/>' for i, (name, rid) in enumerate(sheets)
    )
    return (
        f'{XML_HEAD}<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL_DOC}"><sheets>{body}</sheets></workbook>'
    ).encode()


def worksheet_xml(cells: list[tuple[str, str]], extra: str = "") -> bytes:
    """cells: [(单元格引用, 单元格 XML)]，同一行的单元格需要调用方自己包进 <row>。"""
    rows: dict[str, list[str]] = {}
    for ref, xml in cells:
        row = "".join(ch for ch in ref if ch.isdigit())
        rows.setdefault(row, []).append(xml)
    body = "".join(f'<row r="{row}">{"".join(xmls)}</row>' for row, xmls in rows.items())
    return f'{XML_HEAD}<worksheet xmlns="{NS_MAIN}" xmlns:r="{NS_REL_DOC}"><sheetData>{body}</sheetData>{extra}</worksheet>'.encode()


def s_cell(ref: str, text: str) -> tuple[str, str]:
    return ref, f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'


def n_cell(ref: str, value: object) -> tuple[str, str]:
    return ref, f'<c r="{ref}"><v>{value}</v></c>'


def e_cell(ref: str, vm: int | None = None) -> tuple[str, str]:
    """「置于单元格内」图片所在单元格：错误值 #VALUE!，带 vm 元数据索引。"""
    attr = f' vm="{vm}"' if vm is not None else ""
    return ref, f'<c r="{ref}" t="e"{attr}><v>#VALUE!</v></c>'


def f_cell(ref: str, formula: str) -> tuple[str, str]:
    return ref, f'<c r="{ref}" t="e"><f>{formula}</f><v>#VALUE!</v></c>'


def drawing_xml(anchors: list[str]) -> bytes:
    return (
        f'{XML_HEAD}<xdr:wsDr xmlns:xdr="{NS_XDR}" xmlns:a="{NS_A}" xmlns:r="{NS_REL_DOC}">'
        + "".join(anchors)
        + "</xdr:wsDr>"
    ).encode()


def _marker(col: int, row: int) -> str:
    return f"<xdr:from><xdr:col>{col}</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{row}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from>"


def _to_marker(col: int, row: int) -> str:
    return f"<xdr:to><xdr:col>{col}</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{row}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>"


def pic_xml(rid: str, pid: int, name: str | None = None) -> str:
    name_attr = f' name="{name}"' if name else ""
    return (
        f"<xdr:pic><xdr:nvPicPr><xdr:cNvPr id=\"{pid}\"{name_attr}/><xdr:cNvPicPrv/></xdr:nvPicPr>"
        f'<xdr:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill>'
        '<xdr:spPr><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr></xdr:pic>'
    )


def one_cell_anchor(rid: str, row: int, col: int, pid: int = 1) -> str:
    return f'<xdr:oneCellAnchor>{_marker(col, row)}<xdr:ext cx="1905000" cy="1200000"/>{pic_xml(rid, pid)}<xdr:clientData/></xdr:oneCellAnchor>'


def two_cell_anchor(rid: str, row: int, col: int, row_to: int, col_to: int, pid: int = 1) -> str:
    return f'<xdr:twoCellAnchor editAs="oneCell">{_marker(col, row)}{_to_marker(col_to, row_to)}{pic_xml(rid, pid)}<xdr:clientData/></xdr:twoCellAnchor>'


def absolute_anchor(rid: str, pid: int = 1) -> str:
    return f'<xdr:absoluteAnchor><xdr:pos x="100000" y="100000"/><xdr:ext cx="1000000" cy="1000000"/>{pic_xml(rid, pid)}<xdr:clientData/></xdr:absoluteAnchor>'


def group_anchor(pics: list[str], row: int, col: int) -> str:
    group_props = (
        '<xdr:nvGrpSpPr><xdr:cNvPr id="99" name="Group"/><xdr:cNvGrpSpPr/></xdr:nvGrpSpPr>'
        '<xdr:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></xdr:grpSpPr>'
    )
    body = "<xdr:grpSp>" + group_props + "".join(pics) + "</xdr:grpSp>"
    return f"<xdr:twoCellAnchor>{_marker(col, row)}<xdr:to/>{body}<xdr:clientData/></xdr:twoCellAnchor>"


CT_SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
CT_WORKBOOK = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
CT_DRAWING = "application/vnd.openxmlformats-officedocument.drawing+xml"
CT_METADATA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheetMetadata+xml"
CT_RICH_VALUE = "application/vnd.ms-excel.richvalue+xml"
