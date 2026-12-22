"""Любой присланный файл — в вид, который читает система.

Оригинал не меняется: его храним и отдаём при скачивании. Здесь делается только копия для чтения:
xls/xlsm/ods/csv и Strict xlsx → обычный xlsx, doc/rtf/odt → docx (LibreOffice без интерфейса), heic → jpg.
"""
import csv
import io
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile

MAX_FILE = 25 * 1024 * 1024
MAX_UNPACKED = 150_000_000
IMAGES = {"jpg", "jpeg", "png", "webp", "heic", "heif"}
SHEETS = {"xlsx", "xls", "xlsm", "ods", "csv"}
TEXTS = {"docx", "doc", "rtf", "odt"}
SUPPORTED = {"pdf"} | IMAGES | SHEETS | TEXTS
ACCEPT = ",".join("." + e for e in sorted(SUPPORTED))
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
STRICT = b"http://purl.oclc.org/ooxml/"
# Strict Open XML (так сохраняет Excel на Mac) → обычные пространства имён, которые понимают библиотеки.
NAMESPACES = {
    STRICT + b"officeDocument/relationships": b"http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    **{STRICT + part + b"/main": b"http://schemas.openxmlformats.org/" + part + b"/2006/main"
       for part in (b"spreadsheetml", b"wordprocessingml", b"drawingml")},
}
log = logging.getLogger("doc_formats")


class Unreadable(ValueError):
    """Причина, по которой файл не открыть: показываем человеку, файл при этом не выбрасываем."""


def ext_of(name):
    return Path(name or "").suffix.lstrip(".").lower()


def _renamed(name, ext):
    return str(Path(name).with_suffix("." + ext).name)


def inspect(name, data):
    """Понятная причина отказа до чтения: пустой, слишком большой, с паролем, повреждённый."""
    ext = ext_of(name)
    if not data:
        raise Unreadable("Файл пустой.")
    if len(data) > MAX_FILE:
        raise Unreadable("Файл больше 25 МБ.")
    if ext == "pdf":
        import pymupdf
        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                locked = pdf.needs_pass
        except Exception:
            raise Unreadable("Файл повреждён: PDF не открывается.") from None
        if locked:
            raise Unreadable("Файл защищён паролем. Снимите пароль и загрузите снова.")
    elif ext in {"xlsx", "xlsm", "docx", "ods", "odt"}:
        if data.startswith(OLE):  # так выглядит зашифрованный паролем документ Office
            raise Unreadable("Файл защищён паролем. Снимите пароль и загрузите снова.")
        try:
            with ZipFile(io.BytesIO(data)) as archive:
                if sum(item.file_size for item in archive.infolist()) >= MAX_UNPACKED:
                    raise Unreadable("Файл слишком большой после распаковки.")
                if any(item.flag_bits & 1 for item in archive.infolist()) or (
                        ext in {"ods", "odt"} and "META-INF/manifest.xml" in archive.namelist()
                        and b"encryption-data" in archive.read("META-INF/manifest.xml")):
                    raise Unreadable("Файл защищён паролем. Снимите пароль и загрузите снова.")
        except Unreadable:
            raise
        except Exception:
            raise Unreadable("Файл повреждён и не открывается.") from None


def _standard_xml(data):
    """Strict Open XML → обычный; остальные файлы возвращаются как есть."""
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            items = archive.infolist()
            if sum(item.file_size for item in items) >= MAX_UNPACKED:
                return data
            main = next((n for n in ("xl/workbook.xml", "word/document.xml") if n in archive.namelist()), None)
            if not main or STRICT not in archive.read(main):
                return data
            out = io.BytesIO()
            with ZipFile(out, "w") as normalized:
                for item in items:
                    content = archive.read(item)
                    if item.filename.endswith((".xml", ".rels")):
                        for strict, standard in NAMESPACES.items():
                            content = content.replace(strict, standard)
                    normalized.writestr(item.filename, content)
            return out.getvalue()
    except Exception:
        return data


def _workbook(sheets):
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    book = Workbook()
    book.remove(book.active)
    for index, (title, rows) in enumerate(sheets):
        sheet = book.create_sheet("".join(c for c in title if c not in r"[]:*?/\\")[:31] or f"Лист{index + 1}")
        for r, row in enumerate(rows, 1):
            for c, value in enumerate(row, 1):
                if value is None or value == "":
                    continue
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
                if isinstance(value, str):
                    value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell = sheet.cell(r, c, value)
                if isinstance(value, str) and value.startswith("="):
                    cell.data_type = "s"  # текст из файла не должен стать формулой
    if not book.sheetnames:
        book.create_sheet("Лист1")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _csv_rows(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1251", errors="replace")
    first = text.split("\n", 1)[0]
    delimiter = max(";,\t", key=first.count)
    return list(csv.reader(io.StringIO(text), delimiter=delimiter))


def _calamine_sheets(data):
    from python_calamine import CalamineWorkbook
    with CalamineWorkbook.from_filelike(io.BytesIO(data)) as book:
        return [(title, book.get_sheet_by_name(title).to_python(skip_empty_area=False)) for title in book.sheet_names]


def _xlsm_sheets(data):
    """Макросы не выполняются: берём только сохранённые значения ячеек."""
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return [(sheet.title, list(sheet.iter_rows(values_only=True))) for sheet in book]
    finally:
        book.close()


def _office(name, data):
    """doc/rtf/odt → docx через LibreOffice. Имя файла наше: чужое в командную строку не попадает."""
    program = shutil.which("soffice") or shutil.which("libreoffice")
    ext = ext_of(name)
    if not program:
        raise Unreadable(f"Файл .{ext} на этом сервере не открыть. Сохраните его как .docx или PDF.")
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / ("source." + ext)
        source.write_bytes(data)
        profile = (Path(folder) / "profile").as_uri()
        try:
            subprocess.run([program, "-env:UserInstallation=" + profile, "--headless", "--convert-to", "docx",
                            "--outdir", folder, str(source)], check=True, capture_output=True, timeout=90)
            return (Path(folder) / "source.docx").read_bytes()
        except (OSError, subprocess.SubprocessError):
            log.warning("LibreOffice could not convert .%s", ext)
            raise Unreadable(f"Файл .{ext} не открылся: он повреждён или защищён паролем.") from None


def _jpeg(data):
    """HEIC и повёрнутые снимки телефона → ровный JPEG."""
    from PIL import Image, ImageOps
    if data[4:8] == b"ftyp":
        from pillow_heif import register_heif_opener
        register_heif_opener()
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 40_000_000:
            raise Unreadable("Снимок слишком большой: уменьшите его и загрузите снова.")
        picture = ImageOps.exif_transpose(image)
        picture.thumbnail((3200, 3200))
        out = io.BytesIO()
        picture.convert("RGB").save(out, format="JPEG", quality=90)
    return out.getvalue()


def readable_copy(name, data):
    """(имя, содержимое) для чтения системой. Бросает Unreadable с причиной."""
    ext = ext_of(name)
    try:
        if ext in ("xlsx", "docx"):
            return name, _standard_xml(data)
        if ext in ("xls", "ods"):
            return _renamed(name, "xlsx"), _workbook(_calamine_sheets(data))
        if ext == "xlsm":
            return _renamed(name, "xlsx"), _workbook(_xlsm_sheets(_standard_xml(data)))
        if ext == "csv":
            return _renamed(name, "xlsx"), _workbook([("Лист1", _csv_rows(data))])
        if ext in ("doc", "rtf", "odt"):
            return _renamed(name, "docx"), _office(name, data)
        if ext in ("heic", "heif"):
            return _renamed(name, "jpg"), _jpeg(data)
    except Unreadable:
        raise
    except Exception as exc:
        if re_password(exc):
            raise Unreadable("Файл защищён паролем. Снимите пароль и загрузите снова.") from None
        log.warning("cannot convert .%s: %s", ext, exc)
        raise Unreadable(f"Файл .{ext} не открылся: он повреждён или защищён паролем.") from None
    return name, data


def re_password(exc):
    return any(word in str(exc).lower() for word in ("password", "encrypt"))


def photo_problem(data):
    """Почему по снимку не прочитан текст: пусто, размыто или обрезано."""
    try:
        from PIL import Image, ImageFilter, ImageStat
        with Image.open(io.BytesIO(_jpeg(data))) as image:
            gray = image.convert("L")
            gray.thumbnail((1000, 1000))
            if ImageStat.Stat(gray).stddev[0] < 8:
                return "Снимок пустой: на нём нет текста."
            inner = gray.filter(ImageFilter.FIND_EDGES).crop((2, 2, gray.width - 2, gray.height - 2))
            if ImageStat.Stat(inner).var[0] < 120:
                return "Снимок размыт: переснимите документ ровно и при хорошем свете."
    except Exception:
        return "Снимок повреждён и не открывается."
    return "Текст на снимке не прочитан: возможно, документ обрезан. Переснимите его целиком."


def merge_images(files):
    """Несколько фото одной загрузки — один документ; порядок страниц — порядок в списке."""
    import pymupdf
    document = pymupdf.open()
    try:
        for name, data in files:
            try:
                picture = _jpeg(data)
            except Unreadable:
                raise
            except Exception:
                raise Unreadable(f"Фото «{name}» не открывается.") from None
            with pymupdf.open(stream=picture, filetype="jpg") as image:
                with pymupdf.open("pdf", image.convert_to_pdf()) as page:
                    document.insert_pdf(page)
        out = document.tobytes(deflate=True, garbage=3)
    finally:
        document.close()
    if len(out) > MAX_FILE:
        raise Unreadable("Все фото вместе больше 25 МБ. Загрузите их по отдельности или уменьшите.")
    return (Path(files[0][0]).stem + " (фото).pdf", out)


def all_images(files):
    return len(files) > 1 and all(ext_of(name) in IMAGES for name, _ in files)
