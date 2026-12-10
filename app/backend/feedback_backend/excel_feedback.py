"""Excel template and preview for the customer feedback form.

Adapted from the defect-management feedback importer. Modules and priorities
are passed in; this module does not talk to the database itself.
"""

from __future__ import annotations

import base64
import io
import logging
import struct
import zipfile
from datetime import date, datetime
from zoneinfo import ZoneInfo
from typing import Dict, List, Optional, Tuple

from .customer_store import PRIORITIES, FeedbackError

_log = logging.getLogger(__name__)
_THUMB_MAX = (160, 100)


def _openpyxl():
    try:
        from openpyxl import Workbook, load_workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.worksheet.datavalidation import DataValidation
    except ImportError as exc:
        raise FeedbackError(503, "Excel support is not installed (openpyxl).") from exc
    return Workbook, load_workbook, Alignment, Border, Font, PatternFill, Side, DataValidation

_EXCEL_DATA_ROWS = 200
_INDIA = ZoneInfo("Asia/Kolkata")
_EXCEL_IMAGE_KEYS = ("image1", "image2", "image3")
_EXCEL_IMAGE_MAX_BYTES = 8 * 1024 * 1024
_MAX_IMAGES = 20


def build_template(
    modules: list[dict],
    roster_names: Optional[List[str]] = None,
    default_given_by: Optional[str] = None,
) -> tuple[bytes, str]:
    Workbook, _load, Alignment, Border, Font, PatternFill, Side, DataValidation = _openpyxl()
    names = [p["name"] for p in modules if p.get("name")]
    if not names:
        raise FeedbackError(400, "No modules available to put in the template")
    priorities = list(PRIORITIES)
    users = []
    seen = set()
    for raw in roster_names or []:
        name = str(raw or "").strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        users.append(name)
    default_name = str(default_given_by or "").strip()
    if default_name and default_name.casefold() not in seen:
        users.insert(0, default_name)
        seen.add(default_name.casefold())
    wb = Workbook()
    ws = wb.active
    ws.title = "Feedback"
    lists = wb.create_sheet("Lists")
    headers = [
        "Module",
        "Priority",
        "Feedback given by",
        "Detailed description",
        "Image 1",
        "Image 2",
        "Image 3",
    ]
    header_fill = PatternFill("solid", fgColor="0D61AE")
    header_font = Font(color="FFFFFF", bold=True)
    thin = Border(
        left=Side(style="thin", color="D0D7DE"),
        right=Side(style="thin", color="D0D7DE"),
        top=Side(style="thin", color="D0D7DE"),
        bottom=Side(style="thin", color="D0D7DE"),
    )
    for col, title in enumerate(headers, start=1):
        cell = ws.cell(1, col, title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin
    lists.cell(1, 1, "Module")
    lists.cell(1, 2, "Priority")
    lists.cell(1, 3, "User")
    for idx, name in enumerate(names, start=2):
        lists.cell(idx, 1, name)
    for idx, name in enumerate(priorities, start=2):
        lists.cell(idx, 2, name)
    for idx, name in enumerate(users, start=2):
        lists.cell(idx, 3, name)
    lists.sheet_state = "hidden"
    last_data = _EXCEL_DATA_ROWS + 1
    module_range = f"Lists!$A$2:$A${max(2, len(names) + 1)}"
    priority_range = f"Lists!$B$2:$B${max(2, len(priorities) + 1)}"
    user_range = f"Lists!$C$2:$C${max(2, len(users) + 1)}"
    dv_module = DataValidation(
        type="list", formula1=module_range, allow_blank=True, showDropDown=False,
        showErrorMessage=True, errorTitle="Invalid module",
        error="Choose a module from the dropdown.",
    )
    dv_priority = DataValidation(
        type="list", formula1=priority_range, allow_blank=True, showDropDown=False,
        showErrorMessage=True, errorTitle="Invalid priority",
        error="Choose a priority from the dropdown.",
    )
    dv_module.add(f"A2:A{last_data}")
    dv_priority.add(f"B2:B{last_data}")
    ws.add_data_validation(dv_module)
    ws.add_data_validation(dv_priority)
    if users:
        dv_user = DataValidation(
            type="list", formula1=user_range, allow_blank=False, showDropDown=False,
            showErrorMessage=True, errorTitle="User required",
            error="Choose a username from the dropdown. Feedback given by is required.",
            promptTitle="Feedback given by",
            prompt="Select a username from the list (required).",
            showInputMessage=True,
        )
        dv_user.add(f"C2:C{last_data}")
        ws.add_data_validation(dv_user)
    for row in range(2, last_data + 1):
        ws.row_dimensions[row].height = 48
        for col in range(1, len(headers) + 1):
            ws.cell(row, col).border = thin
            ws.cell(row, col).alignment = Alignment(vertical="center", wrap_text=(col == 4))
        if default_name:
            ws.cell(row, 3, default_name)
    widths = {"A": 36, "B": 14, "C": 24, "D": 60, "E": 18, "F": 18, "G": 18}
    for col, width in widths.items():
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:G{last_data}"
    note = wb.create_sheet("Instructions")
    note["A1"] = "Feedback Excel template"
    note["A1"].font = Font(bold=True, size=14, color="0D61AE")
    note["A3"] = (
        "1. Use the Feedback sheet.\n"
        "2. Module, Priority, and Feedback given by are dropdowns.\n"
        "3. Feedback given by is required — pick a username from the dropdown for every filled row.\n"
        "4. There is no date column. Each imported row is dated the day the file is imported.\n"
        "5. Fill Detailed description for every row you want to import.\n"
        "6. Optional: insert pictures into Image 1 / Image 2 / Image 3 for that row.\n"
        "7. Leave unused rows blank.\n"
        "8. Each row gets its own unique serial number when you submit."
    )
    note["A3"].alignment = Alignment(wrap_text=True, vertical="top")
    note.column_dimensions["A"].width = 100
    buf = io.BytesIO()
    wb.save(buf)
    filename = f"feedback_template_{date.today().isoformat()}.xlsx"
    return buf.getvalue(), filename


def preview_workbook(content: bytes, modules: list[dict]) -> dict:
    _Workbook, load_workbook, *_rest = _openpyxl()
    if not content:
        raise FeedbackError(400, "Excel file is empty")
    try:
        wb = load_workbook(io.BytesIO(content), data_only=True)
    except Exception as exc:
        raise FeedbackError(400, "Could not read the Excel file") from exc
    ws = wb["Feedback"] if "Feedback" in wb.sheetnames else wb[wb.sheetnames[0]]
    mapping = {}
    header_row = None
    for idx, row in enumerate(ws.iter_rows(min_row=1, max_row=10, values_only=True), start=1):
        mapping = _header_map(["" if value is None else str(value) for value in row])
        if {"module", "description"} <= set(mapping):
            header_row = idx
            break
    if header_row is None:
        raise FeedbackError(400, "Excel must have Module and Detailed description columns")
    priorities = list(PRIORITIES)
    images_by_cell = _images_by_cell(ws)
    rows_out = []
    errors = []
    for excel_row, values in enumerate(ws.iter_rows(min_row=header_row + 1, values_only=True), start=header_row + 1):
        def col(key, values=values):
            index = mapping.get(key)
            if index is None or index >= len(values):
                return None
            return values[index]

        module_raw = col("module")
        priority_raw = col("priority")
        given_raw = col("given_by")
        desc_raw = col("description")
        if all(value is None or str(value).strip() == "" for value in (module_raw, priority_raw, given_raw, desc_raw)):
            continue
        module_name = str(module_raw or "").strip()
        description = str(desc_raw or "").strip()
        given_by = str(given_raw or "").strip()
        if not module_name and not description:
            continue
        problems = []
        module = _match_module(module_name, modules)
        if not module:
            problems.append(f"Unknown module '{module_name or '(blank)'}'")
        if not given_by:
            problems.append("Feedback given by is required")
        if not description:
            problems.append("Description is required")
        priority = _match_priority(str(priority_raw or ""), priorities)
        if not priority:
            if not str(priority_raw or "").strip():
                priority = "Medium"
            else:
                problems.append(f"Unknown priority '{priority_raw}'")
        if problems:
            errors.append({"row": excel_row, "error": "; ".join(problems)})
            continue
        rows_out.append({
            "module_id": module["id"],
            "module_name": module["name"],
            "feedback_date": date.today().isoformat(),
            "priority": priority,
            "given_by": given_by,
            "description": description,
            "images": _row_excel_images(excel_row, mapping, images_by_cell),
        })
    if not rows_out and not errors:
        raise FeedbackError(400, "No feedback rows found in the Excel file")
    return {"rows": rows_out, "errors": errors, "imported": len(rows_out)}


def _header_map(row_values: List[str]) -> dict:
    aliases = {
        "module": "module",
        "module name": "module",
        "project": "module",
        "project / module": "module",
        "project/module": "module",
        "project name": "module",
        "priority": "priority",
        "feedback given by": "given_by",
        "given by": "given_by",
        "given_by": "given_by",
        "raised by": "given_by",
        "customer": "given_by",
        "detailed description / expected behavior": "description",
        "detailed description": "description",
        "description": "description",
        "expected behavior": "description",
        "expected behaviour": "description",
        "image 1": "image1",
        "image1": "image1",
        "image 2": "image2",
        "image2": "image2",
        "image 3": "image3",
        "image3": "image3",
    }
    mapping = {}
    for idx, raw in enumerate(row_values):
        key = aliases.get(" ".join(str(raw or "").strip().lower().split()))
        if key and key not in mapping:
            mapping[key] = idx
    return mapping


def _match_module(name: str, modules: list[dict]) -> Optional[dict]:
    needle = " ".join((name or "").strip().lower().split())
    if not needle:
        return None
    for module in modules:
        if (module.get("name") or "").strip().lower() == needle:
            return module
    for module in modules:
        if needle in (module.get("name") or "").strip().lower():
            return module
    return None


def _match_priority(name: str, priorities: list[str]) -> Optional[str]:
    needle = (name or "").strip().lower()
    if not needle:
        return None
    for item in priorities:
        if item.lower() == needle:
            return item
    return None


def _anchor_row_col(anchor) -> Tuple[Optional[int], Optional[int]]:
    if anchor is None:
        return None, None
    origin = getattr(anchor, "_from", None)
    if origin is not None:
        try:
            return int(origin.row) + 1, int(origin.col) + 1
        except (TypeError, ValueError, AttributeError):
            return None, None
    return None, None


def _guess_image_meta(data: bytes, fallback_stem: str) -> Tuple[str, str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return f"{fallback_stem}.png", "image/png"
    if data[:2] == b"\xff\xd8":
        return f"{fallback_stem}.jpg", "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return f"{fallback_stem}.gif", "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return f"{fallback_stem}.webp", "image/webp"
    return f"{fallback_stem}.bin", "application/octet-stream"


def _serialize_excel_image(data: bytes, stem: str) -> Optional[dict]:
    if not data or len(data) > _EXCEL_IMAGE_MAX_BYTES:
        return None
    filename, content_type = _guess_image_meta(data, stem)
    if not content_type.startswith("image/"):
        return None
    return {
        "filename": filename,
        "content_type": content_type,
        "data_base64": base64.b64encode(data).decode("ascii"),
    }


def _images_by_cell(ws) -> Dict[Tuple[int, int], List[dict]]:
    out: Dict[Tuple[int, int], List[dict]] = {}
    for idx, img in enumerate(getattr(ws, "_images", []) or [], start=1):
        row, col = _anchor_row_col(getattr(img, "anchor", None))
        if not row or not col:
            continue
        try:
            data = img._data()
        except Exception:
            continue
        payload = _serialize_excel_image(data, f"excel_r{row}_c{col}_{idx}")
        if not payload:
            continue
        out.setdefault((row, col), []).append(payload)
    return out


def _excel_date(value) -> str:
    """Calendar date as dd/mm/YYYY. Empty stays empty."""
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        stamp = value.astimezone(_INDIA) if value.tzinfo else value
        return stamp.strftime("%d/%m/%Y")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    text = str(value).strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return f"{text[8:10]}/{text[5:7]}/{text[0:4]}"
    return text


def _excel_when(value) -> str:
    """India time (GMT+5:30) as dd/mm/YYYY HH:MM. A date-only value stays a date."""
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    else:
        text = str(value).strip()
        if len(text) <= 10 and "T" not in text and " " not in text:
            return _excel_date(text)
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return _excel_date(text)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(_INDIA)
    return parsed.strftime("%d/%m/%Y %H:%M")


_LEGACY_TEXT = (
    ("improvements", "Improvements"),
    ("good_features", "Good features"),
    ("shortcomings", "Shortcomings"),
)


def _text_columns(items: list[dict]) -> list[tuple[str, str]]:
    """Written survey answers, in first-seen order, placed after Description."""
    found: list[tuple[str, str]] = []
    seen = set()
    for item in items or []:
        for answer in item.get("custom_answers") or []:
            if answer.get("question_type") != "text":
                continue
            key = f"q-{answer.get('question_id')}"
            if key in seen:
                continue
            label = (answer.get("title") or answer.get("prompt") or "Additional information").strip()
            found.append((key, label or "Additional information"))
            seen.add(key)
        for key, label in _LEGACY_TEXT:
            if key in seen:
                continue
            if str(item.get(key) or "").strip():
                found.append((key, label))
                seen.add(key)
    return found


def _text_value(item: dict, key: str) -> str:
    if key.startswith("q-"):
        question_id = key[2:]
        for answer in item.get("custom_answers") or []:
            if str(answer.get("question_id")) == question_id:
                return str(answer.get("answer") or "").strip()
        return ""
    return str(item.get(key) or "").strip()


def _raster_size(data: bytes) -> Optional[Tuple[int, int]]:
    """Width/height from PNG or JPEG magic bytes (no Pillow)."""
    if not data:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data.startswith(b"\xff\xd8\xff"):
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                break
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD9:
                i += 2
                continue
            if i + 3 >= len(data):
                break
            length = struct.unpack(">H", data[i + 2 : i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 8 < len(data):
                    return struct.unpack(">HH", data[i + 5 : i + 9])[::-1]
                break
            i += 2 + length
    return None


def _fit_thumb(width: int, height: int, max_size: Tuple[int, int] = _THUMB_MAX) -> Tuple[int, int]:
    max_w, max_h = max_size
    if width <= 0 or height <= 0:
        return max_w, max_h
    scale = min(max_w / width, max_h / height, 1.0)
    return max(1, int(width * scale)), max(1, int(height * scale))


def _prepare_thumb(data: bytes) -> Optional[Tuple[bytes, str, int, int]]:
    """Return (bytes, ext, display_w, display_h) for embedding. Prefer Pillow thumbnails."""
    if not data:
        return None
    try:
        from PIL import Image as PILImage

        pil = PILImage.open(io.BytesIO(data))
        if pil.mode not in ("RGB", "RGBA"):
            pil = pil.convert("RGB")
        pil.thumbnail(_THUMB_MAX)
        buf = io.BytesIO()
        pil.save(buf, format="PNG")
        return buf.getvalue(), "png", pil.size[0], pil.size[1]
    except Exception:
        pass
    size = _raster_size(data)
    if not size:
        return None
    width, height = _fit_thumb(*size)
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "png", width, height
    if data.startswith(b"\xff\xd8\xff"):
        return data, "jpeg", width, height
    return None


def _embed_images_openpyxl(ws, row_index: int, col_index: int, images: list[dict]) -> int:
    """Place thumbnails with openpyxl+Pillow. Returns how many were embedded."""
    try:
        from openpyxl.drawing.image import Image as XLImage
        from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
        from openpyxl.drawing.xdr import XDRPositiveSize2D
        from openpyxl.utils.units import pixels_to_EMU
    except ImportError:
        return 0
    placed = 0
    offset = 4
    tallest = 0
    for img in images:
        prepared = _prepare_thumb(img.get("content") or b"")
        if not prepared:
            continue
        payload, _ext, width, height = prepared
        try:
            drawing = XLImage(io.BytesIO(payload))
            drawing.width = width
            drawing.height = height
            marker = AnchorMarker(
                col=col_index,
                colOff=pixels_to_EMU(offset),
                row=row_index,
                rowOff=pixels_to_EMU(4),
            )
            drawing.anchor = OneCellAnchor(
                _from=marker,
                ext=XDRPositiveSize2D(pixels_to_EMU(width), pixels_to_EMU(height)),
            )
            ws.add_image(drawing)
        except Exception as exc:
            _log.warning("Excel image embed failed: %s", exc)
            continue
        placed += 1
        offset += width + 8
        tallest = max(tallest, height)
    if placed:
        ws.row_dimensions[row_index + 1].height = max(18, tallest * 0.75 + 8)
    return placed


def _pixels_to_emu(value: int) -> int:
    return int(value) * 9525


def _inject_images_zip(
    xlsx_bytes: bytes,
    placements: list[tuple[int, int, bytes, str, int, int]],
) -> bytes:
    """Embed images by patching the xlsx zip when openpyxl Image/Pillow is unavailable.

    Each placement is ``(row_0based, col_0based, data, ext, width_px, height_px)``.
    """
    if not placements:
        return xlsx_bytes
    src = zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r")
    out_buf = io.BytesIO()
    sheet_name = "xl/worksheets/sheet1.xml"
    rels_name = "xl/worksheets/_rels/sheet1.xml.rels"
    drawing_name = "xl/drawings/drawing1.xml"
    drawing_rels_name = "xl/drawings/_rels/drawing1.xml.rels"
    content_types_name = "[Content_Types].xml"

    # Group images by row so horizontal offset works within a cell.
    by_row: dict[int, list] = {}
    for row, col, data, ext, width, height in placements:
        by_row.setdefault(row, []).append((col, data, ext, width, height))

    anchors_xml = []
    media_files: list[tuple[str, bytes]] = []
    rels_xml = []
    img_index = 0
    tallest_by_row: dict[int, int] = {}
    for row, entries in sorted(by_row.items()):
        offset = 4
        for col, data, ext, width, height in entries:
            img_index += 1
            media_path = f"xl/media/image{img_index}.{ext}"
            media_files.append((media_path, data))
            rels_xml.append(
                f'<Relationship Id="rId{img_index}" '
                f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                f'Target="../media/image{img_index}.{ext}"/>'
            )
            anchors_xml.append(
                "<xdr:oneCellAnchor>"
                f'<xdr:from><xdr:col>{col}</xdr:col><xdr:colOff>{_pixels_to_emu(offset)}</xdr:colOff>'
                f"<xdr:row>{row}</xdr:row><xdr:rowOff>{_pixels_to_emu(4)}</xdr:rowOff></xdr:from>"
                f'<xdr:ext cx="{_pixels_to_emu(width)}" cy="{_pixels_to_emu(height)}"/>'
                f'<xdr:pic><xdr:nvPicPr><xdr:cNvPr id="{img_index}" name="Image {img_index}"/>'
                "<xdr:cNvPicPr/></xdr:nvPicPr>"
                f'<xdr:blipFill><a:blip xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:embed="rId{img_index}"/>'
                "<a:stretch><a:fillRect/></a:stretch></xdr:blipFill>"
                '<xdr:spPr><a:xfrm><a:off x="0" y="0"/>'
                f'<a:ext cx="{_pixels_to_emu(width)}" cy="{_pixels_to_emu(height)}"/></a:xfrm>'
                '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr></xdr:pic>'
                "<xdr:clientData/></xdr:oneCellAnchor>"
            )
            offset += width + 8
            tallest_by_row[row] = max(tallest_by_row.get(row, 0), height)

    drawing_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        + "".join(anchors_xml)
        + "</xdr:wsDr>"
    )
    drawing_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rels_xml)
        + "</Relationships>"
    )

    names = set(src.namelist())
    with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == sheet_name:
                text = data.decode("utf-8")
                # Row heights for image rows.
                for row, tallest in tallest_by_row.items():
                    excel_row = row + 1
                    height = max(18, tallest * 0.75 + 8)
                    marker = f'<row r="{excel_row}"'
                    if marker in text and f'<row r="{excel_row}" ht="' not in text:
                        text = text.replace(
                            marker,
                            f'<row r="{excel_row}" ht="{height:.2f}" customHeight="1"',
                            1,
                        )
                if "</worksheet>" in text and "<drawing " not in text:
                    text = text.replace(
                        "</worksheet>",
                        '<drawing r:id="rIdImages"/></worksheet>',
                        1,
                    )
                    if 'xmlns:r=' not in text.split(">", 1)[0]:
                        text = text.replace(
                            "<worksheet ",
                            '<worksheet xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ',
                            1,
                        )
                data = text.encode("utf-8")
            elif info.filename == content_types_name:
                text = data.decode("utf-8")
                extras = []
                if 'PartName="/xl/drawings/drawing1.xml"' not in text:
                    extras.append(
                        '<Override PartName="/xl/drawings/drawing1.xml" '
                        'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>'
                    )
                if 'Extension="png"' not in text:
                    extras.append('<Default Extension="png" ContentType="image/png"/>')
                if 'Extension="jpeg"' not in text and 'Extension="jpg"' not in text:
                    extras.append('<Default Extension="jpeg" ContentType="image/jpeg"/>')
                if extras and "</Types>" in text:
                    text = text.replace("</Types>", "".join(extras) + "</Types>", 1)
                data = text.encode("utf-8")
            elif info.filename == rels_name:
                text = data.decode("utf-8")
                if "rIdImages" not in text:
                    rel = (
                        '<Relationship Id="rIdImages" '
                        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" '
                        'Target="../drawings/drawing1.xml"/>'
                    )
                    if "</Relationships>" in text:
                        text = text.replace("</Relationships>", rel + "</Relationships>", 1)
                    else:
                        text = (
                            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                            + rel
                            + "</Relationships>"
                        )
                data = text.encode("utf-8")
            dst.writestr(info, data)
        if rels_name not in names:
            dst.writestr(
                rels_name,
                (
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rIdImages" '
                    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" '
                    'Target="../drawings/drawing1.xml"/>'
                    "</Relationships>"
                ),
            )
        dst.writestr(drawing_name, drawing_xml)
        dst.writestr(drawing_rels_name, drawing_rels)
        for path, payload in media_files:
            dst.writestr(path, payload)
    src.close()
    return out_buf.getvalue()


def _embed_images(ws, row_index: int, col_index: int, images: list[dict]) -> int:
    """Place thumbnail images in one cell via openpyxl when Pillow works."""
    return _embed_images_openpyxl(ws, row_index, col_index, images)


def build_observations_workbook(items: list[dict]) -> tuple[bytes, str]:
    """Excel export of manage-feedback rows (already filtered and sorted).

    Images are embedded as thumbnails in the Images column. Filenames are never
    written as a substitute — a missing file shows a short note instead.
    """
    from openpyxl.utils import get_column_letter

    Workbook, _load, Alignment, Border, Font, PatternFill, Side, _DataValidation = _openpyxl()
    text_columns = _text_columns(items)
    headers = [
        "ID",
        "Module",
        "Date",
        "Given at",
        "Priority",
        "Raised by",
        "Description",
        *[label for _key, label in text_columns],
        "Images",
        "Action owner",
        "Development status",
        "Resolution remarks",
        "Meeting date",
        "Deadline date",
        "Meeting remarks",
    ]
    image_col = 7 + len(text_columns)
    wb = Workbook()
    ws = wb.active
    ws.title = "Feedback"
    header_fill = PatternFill("solid", fgColor="0D61AE")
    header_font = Font(color="FFFFFF", bold=True)
    thin = Border(
        left=Side(style="thin", color="D0D7DE"),
        right=Side(style="thin", color="D0D7DE"),
        top=Side(style="thin", color="D0D7DE"),
        bottom=Side(style="thin", color="D0D7DE"),
    )
    images_excel_col = image_col + 1
    wrap_cols = {7, images_excel_col + 3, images_excel_col + 6}
    for col, title in enumerate(headers, start=1):
        cell = ws.cell(1, col, title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = thin

    # Probe whether openpyxl can embed (needs Pillow). If not, collect for zip inject.
    can_openpyxl_embed = True
    try:
        from openpyxl.drawing.image import Image as _XLImage  # noqa: F401
        from PIL import Image as _PILImage  # noqa: F401
    except ImportError:
        can_openpyxl_embed = False
        _log.warning(
            "Pillow/openpyxl Image unavailable — Excel export will embed via zip fallback"
        )

    widest_images = 1
    zip_placements: list[tuple[int, int, bytes, str, int, int]] = []
    for index, item in enumerate(items or [], start=2):
        images = item.get("images") or []
        with_bytes = [img for img in images if img.get("content")]
        missing = len(images) - len(with_bytes)
        embedded = 0
        if with_bytes and can_openpyxl_embed:
            embedded = _embed_images(ws, index - 1, image_col, with_bytes)
        elif with_bytes:
            offset_count = 0
            for img in with_bytes:
                prepared = _prepare_thumb(img.get("content") or b"")
                if not prepared:
                    missing += 1
                    continue
                payload, ext, width, height = prepared
                zip_placements.append((index - 1, image_col, payload, ext, width, height))
                offset_count += 1
                widest_images = max(widest_images, offset_count)
            embedded = offset_count
            if embedded:
                tallest = max(p[5] for p in zip_placements if p[0] == index - 1)
                ws.row_dimensions[index].height = max(18, tallest * 0.75 + 8)
        widest_images = max(widest_images, embedded or (1 if images else 0))
        if embedded:
            image_cell = ""
        elif images:
            image_cell = f"({missing or len(images)} image(s) unavailable)"
        else:
            image_cell = ""
        values = [
            item.get("serial_no"),
            item.get("module_name") or item.get("module") or "",
            _excel_date(item.get("feedback_date")),
            _excel_when(item.get("submitted_at") or item.get("entry_date")),
            item.get("priority") or "",
            item.get("given_by") or "",
            item.get("description") or "",
            *[_text_value(item, key) for key, _label in text_columns],
            image_cell,
            item.get("action_by_owner") or "",
            item.get("development_status") or "",
            item.get("developer_remarks") or "",
            _excel_date(item.get("meeting_date")),
            _excel_date(item.get("deadline_date")),
            item.get("meeting_clarification") or "",
        ]
        for col, value in enumerate(values, start=1):
            cell = ws.cell(index, col, value if value is not None else "")
            cell.border = thin
            cell.alignment = Alignment(
                vertical="center" if embedded and col == images_excel_col else "top",
                wrap_text=(col in wrap_cols),
            )
    base_widths = [10, 28, 14, 18, 12, 22, 60]
    for offset, (_key, _label) in enumerate(text_columns):
        base_widths.append(28)
    base_widths.extend([
        max(24, widest_images * 22),
        20, 22, 36, 14, 16, 36,
    ])
    for index, width in enumerate(base_widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width
    ws.freeze_panes = "A2"
    last_row = max(2, len(items or []) + 1)
    last_col = get_column_letter(len(headers))
    ws.auto_filter.ref = f"A1:{last_col}{last_row}"
    buf = io.BytesIO()
    wb.save(buf)
    content = buf.getvalue()
    if zip_placements:
        content = _inject_images_zip(content, zip_placements)
    return content, f"feedback_{date.today().strftime('%d-%m-%Y')}.xlsx"


def _row_excel_images(excel_row: int, mapping: dict, by_cell) -> list[dict]:
    collected = []
    for key in _EXCEL_IMAGE_KEYS:
        col_idx = mapping.get(key)
        if col_idx is None:
            continue
        for payload in by_cell.get((excel_row, col_idx + 1), []):
            collected.append(payload)
            if len(collected) >= _MAX_IMAGES:
                return collected
    return collected
