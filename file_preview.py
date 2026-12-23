from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pypdfium2 as pdfium
import rarfile
from PIL import Image, ImageOps


@dataclass
class Preview:
    description: str
    text: str = ""
    image: Image.Image | None = None


def office_xml(archive, name):
    with archive.open(name) as stream:
        data = stream.read(4_000_001)
    if len(data) > 4_000_000:
        raise ValueError("文档内容过大，双击可在对应程序中查看。")
    if b"<!DOCTYPE" in data.upper():
        raise ValueError("无法在此预览中读取该文档。")
    return ElementTree.fromstring(data)


def office_text(path):
    with ZipFile(path) as archive:
        if path.suffix.casefold() in {".docx", ".docm"}:
            document = office_xml(archive, "word/document.xml")
            lines = ["".join(t.text or "" for t in p.findall(".//{*}t")) for p in document.findall(".//{*}p")]
            return Preview("Word · 文字预览", "\n".join(lines)[:6000])
        if path.suffix.casefold() in {".pptx", ".pptm"}:
            slide = office_xml(archive, "ppt/slides/slide1.xml")
            return Preview("PPT · 第 1 张的文字", "\n".join(t.text or "" for t in slide.findall(".//{*}t"))[:6000])
        sheet = office_xml(archive, "xl/worksheets/sheet1.xml")
        shared = (
            ["".join(t.text or "" for t in item.findall(".//{*}t")) for item in office_xml(archive, "xl/sharedStrings.xml")]
            if "xl/sharedStrings.xml" in archive.namelist() else []
        )
        rows = []
        for row in sheet.findall(".//{*}row")[:20]:
            values = []
            for cell in list(row)[:10]:
                value = cell.findtext("{*}v", default="")
                if cell.get("t") == "s" and value.isdecimal() and int(value) < len(shared):
                    value = shared[int(value)]
                if cell.get("t") == "inlineStr":
                    value = "".join(t.text or "" for t in cell.findall(".//{*}t"))
                values.append(value)
            rows.append("  |  ".join(values))
        return Preview("Excel · 工作表内容摘录", "\n".join(rows)[:6000])


def load_preview(path: Path):
    suffix = path.suffix.casefold()
    if suffix in {".txt", ".md", ".log", ".csv", ".json", ".xml", ".ini", ".yaml", ".yml"}:
        with path.open("rb") as stream:
            contents = stream.read(32000)
        if contents.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = contents.decode("utf-16", errors="replace")
        else:
            try:
                text = contents.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = contents.decode("gb18030", errors="replace")
        return Preview("文本预览", text[:6000])
    if suffix in {".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm"}:
        return office_text(path)
    if suffix == ".pdf":
        try:
            with pdfium.PdfDocument(path) as document:
                page_count = len(document)
                if not page_count:
                    return Preview("PDF · 没有可显示的页面")
                page = document[0]
                width, height = page.get_size()
                scale = min(1.8, 600 / width, 740 / height)
                bitmap = page.render(scale=scale, draw_annots=False)
                try:
                    image = bitmap.to_pil().copy()
                finally:
                    bitmap.close()
                return Preview(f"PDF · 第 1 页 / 共 {page_count} 页", image=image)
        except pdfium.PdfiumError as error:
            if error.err_code == pdfium.raw.FPDF_ERR_PASSWORD:
                return Preview("PDF · 文件已加密", "双击文件可在默认阅读器中输入密码。")
            raise
    if suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}:
        with Image.open(path) as original:
            if original.width * original.height > 45_000_000:
                return Preview("图片 · 尺寸较大", f"{original.width} × {original.height}\n双击可在默认程序中查看。")
            image = ImageOps.exif_transpose(original)
            image.thumbnail((600, 740))
            return Preview(f"图片 · {original.width} × {original.height}", image=image.copy())
    if suffix in {".zip", ".rar"}:
        reader = ZipFile if suffix == ".zip" else rarfile.RarFile
        with reader(path) as archive:
            names = archive.namelist()
            text = "\n".join(names[:80])[:6000]
            return Preview(f"压缩包 · {len(names)} 项", text or "压缩包为空。")
    size = path.stat().st_size
    return Preview("文件信息", f"大小：{size:,} 字节\n\n此类型可双击在默认程序中查看。")
