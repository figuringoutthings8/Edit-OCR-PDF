from __future__ import annotations

import re
from pathlib import Path

import cv2
import numpy as np
import pytesseract
from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from lxml import etree
from PIL import Image

VML_NS = "urn:schemas-microsoft-com:vml"
OFFICE_NS = "urn:schemas-microsoft-com:office:office"
MAX_WORD_PAGE_PT = 22 * 72
DATE_LINE_RE = re.compile(
    r"(?:\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b|\b\d{4}[./-]\d{1,2}[./-]\d{1,2}\b|"
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b.*\b\d{1,4}\b|"
    r"\b\d{1,4}\b.*\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b)",
    re.IGNORECASE,
)


def _set_section(section, width, height):
    section.page_width = width
    section.page_height = height
    section.top_margin = section.bottom_margin = Inches(0)
    section.left_margin = section.right_margin = Inches(0)
    section.header_distance = section.footer_distance = Inches(0)


def fit_page_to_word_limits(width_pt: float, height_pt: float) -> tuple[float, float]:
    """Uniformly fit unusually large source pages inside Word's 22-inch page limit."""
    scale = min(1.0, MAX_WORD_PAGE_PT / max(width_pt, height_pt))
    return width_pt * scale, height_pt * scale


def _float_picture_behind(run, image_path, width, height):
    inline = run.add_picture(str(image_path), width=width, height=height)._inline
    anchor = OxmlElement("wp:anchor")
    for key, value in {
        "distT": "0", "distB": "0", "distL": "0", "distR": "0", "simplePos": "0",
        "relativeHeight": "0", "behindDoc": "1", "locked": "0", "layoutInCell": "1", "allowOverlap": "1",
    }.items():
        anchor.set(key, value)
    simple = OxmlElement("wp:simplePos")
    simple.set("x", "0")
    simple.set("y", "0")
    anchor.append(simple)
    for axis in ("H", "V"):
        position = OxmlElement(f"wp:position{axis}")
        position.set("relativeFrom", "page")
        offset = OxmlElement("wp:posOffset")
        offset.text = "0"
        position.append(offset)
        anchor.append(position)
    for tag, values in (
        ("wp:extent", {"cx": str(inline.extent.cx), "cy": str(inline.extent.cy)}),
        ("wp:effectExtent", {"l": "0", "t": "0", "r": "0", "b": "0"}),
    ):
        element = OxmlElement(tag)
        for key, value in values.items():
            element.set(key, value)
        anchor.append(element)
    anchor.append(OxmlElement("wp:wrapNone"))
    for child in list(inline):
        if child.tag.rsplit("}", 1)[-1] in {"docPr", "cNvGraphicFramePr", "graphic"}:
            anchor.append(child)
    inline.getparent().replace(inline, anchor)


def _estimated_text_width_em(text: str) -> float:
    """Conservatively estimate Arial's advance so OCR text cannot spill past its source line."""
    narrow = set("ilI.,:;!'|`\u00a1\u00a6")
    wide = set("MW@%&")
    units = 0.0
    for char in text:
        if char.isspace():
            units += 0.30
        elif char in narrow:
            units += 0.30
        elif char in wide:
            units += 0.82
        elif char.isupper():
            units += 0.66
        elif char.isdigit():
            units += 0.56
        else:
            units += 0.54
    return max(units, 1.0)


def fit_ocr_textbox(box, text, page_width_pt, page_height_pt, image_width_px, image_height_px, font_size_cap=None):
    """Fit an editable OCR line to its measured source bounds and keep it inside the page."""
    x_px, y_px, right_px, bottom_px = box
    scale_x = page_width_pt / image_width_px
    scale_y = page_height_pt / image_height_px
    x = min(max(0.0, x_px * scale_x), max(0.0, page_width_pt - 1))
    y = min(max(0.0, y_px * scale_y), max(0.0, page_height_pt - 1))
    glyph_height_pt = max(1.0, (bottom_px - y_px) * scale_y)
    measured_width_pt = max(1.0, (right_px - x_px) * scale_x)
    available_width_pt = max(1.0, min(measured_width_pt, page_width_pt - x))
    # Tesseract boxes bound visible glyphs rather than a full em box. Treating their height as
    # line leading and multiplying by 0.76 undersized ordinary body text; allow a modest em-height
    # correction while keeping the independently measured line-width cap as a safety limit.
    height_limit = glyph_height_pt * 1.05
    width_limit = available_width_pt / _estimated_text_width_em(text) * 1.0
    caps = [24.0, width_limit]
    if font_size_cap is None:
        caps.append(height_limit)
    else:
        caps.append(font_size_cap)
    font_size = max(0.5, min([*caps, page_height_pt / 1.25]))
    width = available_width_pt
    height = min(page_height_pt, max(font_size * 1.25, glyph_height_pt + 1))
    y = min(y, max(0.0, page_height_pt - height))
    return x, y, width, height, font_size


def _add_flow_textbox(paragraph, shape_id, lines, page_width_pt, page_height_pt, image_width_px, image_height_px):
    """Overlay a single flowing text frame so enlarged OCR lines wrap instead of colliding."""
    pict = OxmlElement("w:pict")
    shape_type = etree.SubElement(pict, etree.QName(VML_NS, "shapetype"), id="_x0000_t202", coordsize="21600,21600")
    shape_type.set(etree.QName(OFFICE_NS, "spt"), "202")
    shape_type.set("path", "m,l,21600r21600,l21600,xe")
    etree.SubElement(shape_type, etree.QName(VML_NS, "stroke")).set("joinstyle", "miter")
    etree.SubElement(shape_type, etree.QName(VML_NS, "path")).set(etree.QName(OFFICE_NS, "connecttype"), "rect")
    shape = etree.SubElement(pict, etree.QName(VML_NS, "shape"), id=f"EditableOCRFlow{shape_id}", type="#_x0000_t202", filled="f", stroked="f")
    shape.set("style", (
        f"position:absolute;margin-left:0pt;margin-top:0pt;width:{page_width_pt:.3f}pt;height:{page_height_pt:.3f}pt;"
        f"z-index:{shape_id + 10};mso-position-horizontal-relative:page;mso-position-vertical-relative:page;mso-wrap-style:none"
    ))
    textbox = etree.SubElement(shape, etree.QName(VML_NS, "textbox"), inset="0,0,0,0", style="mso-fit-shape-to-text:t;")
    contents = etree.SubElement(textbox, qn("w:txbxContent"))
    scale_x = page_width_pt / image_width_px
    scale_y = page_height_pt / image_height_px
    previous_bottom = 0.0
    for left_px, top_px, bottom_px, runs in lines:
        p = OxmlElement("w:p")
        ppr = OxmlElement("w:pPr")
        spacing = OxmlElement("w:spacing")
        spacing.set(qn("w:before"), str(round(max(0.0, top_px - previous_bottom) * scale_y * 20)))
        spacing.set(qn("w:after"), "0")
        ppr.append(spacing)
        indent = OxmlElement("w:ind")
        indent.set(qn("w:left"), str(round(left_px * scale_x * 20)))
        ppr.append(indent)
        justification = OxmlElement("w:jc")
        justification.set(qn("w:val"), "left")
        ppr.append(justification)
        p.append(ppr)
        for text, color, font_size, is_bold in runs:
            run = OxmlElement("w:r")
            rpr = OxmlElement("w:rPr")
            fonts = OxmlElement("w:rFonts")
            fonts.set(qn("w:ascii"), "Arial")
            fonts.set(qn("w:hAnsi"), "Arial")
            fonts.set(qn("w:eastAsia"), "Arial")
            rpr.append(fonts)
            size = OxmlElement("w:sz")
            size.set(qn("w:val"), str(round(font_size * 2)))
            rpr.append(size)
            size_cs = OxmlElement("w:szCs")
            size_cs.set(qn("w:val"), str(round(font_size * 2)))
            rpr.append(size_cs)
            color_element = OxmlElement("w:color")
            color_element.set(qn("w:val"), color)
            rpr.append(color_element)
            if is_bold:
                rpr.append(OxmlElement("w:b"))
            run.append(rpr)
            value = OxmlElement("w:t")
            value.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            value.text = text
            run.append(value)
            p.append(run)
        contents.append(p)
        previous_bottom = max(previous_bottom, bottom_px)
    shape_run = OxmlElement("w:r")
    shape_run.append(pict)
    paragraph._p.append(shape_run)


def _correct_isolated_vertical_bar(words):
    """Correct a common OCR glyph error when a lone bar begins a prose line as the pronoun I."""
    if len(words) < 3 or words[0][4].strip() != "|":
        return words
    next_word = words[1][4].strip()
    alpha_word_count = sum(any(char.isalpha() for char in item[4]) for item in words)
    bar_width = max(0, words[0][2] - words[0][0])
    bar_height = max(1, words[0][3] - words[0][1])
    if next_word and next_word[0].islower() and alpha_word_count >= 3 and bar_width <= bar_height * 0.5:
        words[0] = (*words[0][:4], "I")
    return words


def _clean_and_ocr_page(image_path: Path, language: str, dpi: int):
    rgb = np.asarray(Image.open(image_path).convert("RGB"))
    height, width = rgb.shape[:2]
    try:
        data = pytesseract.image_to_data(
            Image.fromarray(rgb), lang=language, output_type=pytesseract.Output.DICT, timeout=180
        )
    except pytesseract.TesseractNotFoundError as exc:
        raise RuntimeError("Tesseract OCR is not installed in the server image.") from exc
    except pytesseract.TesseractError as exc:
        raise RuntimeError("OCR failed while building the editable page. Check the selected language model.") from exc

    line_words = {}
    for i, raw_text in enumerate(data.get("text", [])):
        text = re.sub(r"\s+", " ", str(raw_text)).strip()
        try:
            confidence = float(data["conf"][i])
        except (ValueError, TypeError, KeyError):
            continue
        x = int(data["left"][i]); y = int(data["top"][i])
        w = int(data["width"][i]); h = int(data["height"][i])
        if not text or confidence < 70 or w <= 0 or h <= 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        line_words.setdefault(key, []).append((x, y, x + w, y + h, text))

    # Expose horizontal letterhead copy outside the logo area, while retaining logos, seals,
    # signatures, and footer artwork as raster. Body lines and recognized dates stay editable.
    editable_words = []
    word_boxes = []
    for key, words in line_words.items():
        words.sort(key=lambda item: item[0])
        words = _correct_isolated_vertical_bar(words)
        text = " ".join(word[4] for word in words).strip()
        x0 = min(word[0] for word in words); y0 = min(word[1] for word in words)
        x1 = max(word[2] for word in words); y1 = max(word[3] for word in words)
        is_body = y0 >= int(height * 0.16) and y1 <= int(height * 0.94)
        is_letterhead_text = y1 <= int(height * 0.16) and x0 >= int(width * 0.14) and x1 - x0 >= int(width * 0.08)
        if not is_body and not is_letterhead_text and not DATE_LINE_RE.search(text):
            continue
        word_boxes.extend((word[0], word[1], word[2], word[3]) for word in words)
        # Keep each OCR word at its own source location. This preserves the scan's exact
        # paragraph indentation, justified spacing, and line endings without font reflow.
        editable_words.extend((key[:2], key, word[:4], word[4]) for word in words)

    mask = np.zeros((height, width), dtype=np.uint8)
    for x0, y0, x1, y1 in word_boxes:
        pad = 2
        left = max(0, x0 - pad); top = max(0, y0 - pad)
        right = min(width, x1 + pad); bottom = min(height, y1 + pad)
        roi_rgb = rgb[top:bottom, left:right].astype(np.int16)
        # Estimate local paper color. Grow only out from strong text cores through adjacent
        # antialiased pixels; disconnected watermarks, stamps, and other artwork stay intact.
        border = np.concatenate((roi_rgb[:1].reshape(-1, 3), roi_rgb[-1:].reshape(-1, 3), roi_rgb[:, :1].reshape(-1, 3), roi_rgb[:, -1:].reshape(-1, 3)))
        background = np.median(border, axis=0)
        delta = background - roi_rgb
        contrast = np.max(np.abs(delta), axis=2)
        core_pixels = (contrast > 100)
        if not np.any(core_pixels):
            continue
        ink_direction = np.median(delta[core_pixels], axis=0).astype(np.float32)
        direction_length = float(np.linalg.norm(ink_direction))
        if direction_length < 1:
            continue
        direction = ink_direction / direction_length
        projection = np.sum(delta * direction, axis=2)
        perpendicular = np.linalg.norm(delta - projection[:, :, None] * direction, axis=2)
        # Only follow antialiased pixels whose color tracks the OCR ink. This keeps chromatic
        # watermarks/stamps that touch glyphs from being absorbed into the text cleanup mask.
        aligned = (projection > 14) & (perpendicular <= np.maximum(12, projection * 0.4))
        candidate = ((contrast > 14) & aligned).astype(np.uint8)
        core = ((contrast > 100) & aligned).astype(np.uint8)
        count, labels = cv2.connectedComponents(candidate, connectivity=8)
        if count > 1 and np.any(core):
            core_labels = np.unique(labels[core > 0])
            core_labels = core_labels[core_labels != 0]
            glyphs = np.isin(labels, core_labels)
            mask[top:bottom, left:right] = np.maximum(mask[top:bottom, left:right], glyphs.astype(np.uint8) * 255)
    # Connected-component expansion removes antialiased glyph fringes without a broad dilation
    # that could sweep disconnected watermarks, signatures, stamps, or page rules into the mask.
    if np.any(mask):
        clean_bgr = cv2.inpaint(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), mask, 3, cv2.INPAINT_TELEA)
        cleaned = cv2.cvtColor(clean_bgr, cv2.COLOR_BGR2RGB)
    else:
        cleaned = rgb

    lines = []
    for paragraph_key, line_key, box, text in editable_words:
        x0, y0, x1, y1 = box
        # Use a near-black sample from the original glyph pixels, falling back to a print-like charcoal.
        patch = rgb[max(0, y0):min(height, y1), max(0, x0):min(width, x1)]
        dark = patch[(patch.max(axis=2) < 150) & ((patch.max(axis=2).astype(np.int16) - patch.min(axis=2).astype(np.int16)) < 55)] if patch.size else np.empty((0, 3))
        if len(dark):
            color = "".join(f"{int(v):02X}" for v in np.median(dark, axis=0))
        else:
            color = "202020"
        lines.append((box, text, color, paragraph_key, line_key))
    return Image.fromarray(cleaned), lines


def pdf_to_faithful_docx(
    source: Path,
    pages: list[Path],
    out_dir: Path,
    dpi: int,
    language: str,
    *,
    page_sizes_pt: list[tuple[float, float]] | None = None,
) -> Path:
    """Make a same-page editable OCR Word file while retaining the rendered scan as artwork."""
    if not pages:
        raise RuntimeError("PDF renderer produced no pages for editable Word export.")
    document = Document()
    document.core_properties.title = f"{source.stem} — editable scan reconstruction"
    shape_id = 0
    for index, page_path in enumerate(pages):
        if index:
            section = document.add_section(WD_SECTION.NEW_PAGE)
        else:
            section = document.sections[0]
        with Image.open(page_path) as page_image:
            px_width, px_height = page_image.size
        if page_sizes_pt and index < len(page_sizes_pt):
            page_width_pt, page_height_pt = page_sizes_pt[index]
        else:
            page_width_pt, page_height_pt = px_width * 72 / dpi, px_height * 72 / dpi
        page_width_pt, page_height_pt = fit_page_to_word_limits(page_width_pt, page_height_pt)
        page_width = Inches(page_width_pt / 72)
        page_height = Inches(page_height_pt / 72)
        _set_section(section, page_width, page_height)

        cleaned, lines = _clean_and_ocr_page(page_path, language, dpi)
        clean_path = out_dir / f"{source.stem}-editable-page-{index + 1}-clean.png"
        cleaned.save(clean_path, format="PNG", optimize=True)
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.space_before = Pt(0)
        paragraph.paragraph_format.space_after = Pt(0)
        paragraph.paragraph_format.line_spacing = 1
        _float_picture_behind(paragraph.add_run(), clean_path, page_width, page_height)
        page_width_pt = page_width.pt
        page_height_pt = page_height.pt
        ocr_lines = {}
        for box, text, color, paragraph_key, line_key in lines:
            row = ocr_lines.setdefault(line_key, {"paragraph": paragraph_key, "words": [], "bounds": [px_width, px_height, 0, 0]})
            row["words"].append((box, text, color))
            row["bounds"][0] = min(row["bounds"][0], box[0])
            row["bounds"][1] = min(row["bounds"][1], box[1])
            row["bounds"][2] = max(row["bounds"][2], box[2])
            row["bounds"][3] = max(row["bounds"][3], box[3])
        paragraph_candidates = {}
        line_candidates = {}
        line_bold = {}
        for line_key, row in ocr_lines.items():
            text = " ".join(word for _box, word, _color in row["words"])
            line_bold[line_key] = len(text) >= 6 and text.upper() == text and any(char.isalpha() for char in text)
            candidate = fit_ocr_textbox(
                tuple(row["bounds"]), text, page_width_pt, page_height_pt, px_width, px_height
            )[-1]
            line_candidates[line_key] = candidate
            paragraph_candidates.setdefault(row["paragraph"], []).append(candidate)
        paragraph_sizes = {key: float(np.median(sizes)) for key, sizes in paragraph_candidates.items()}
        flow_lines = []
        for line_key, row in sorted(ocr_lines.items(), key=lambda item: (item[1]["bounds"][1], item[1]["bounds"][0])):
            line_font = min(paragraph_sizes[row["paragraph"]], line_candidates[line_key])
            ordered_words = sorted(row["words"], key=lambda item: item[0][0])
            runs = []
            for word_index, (_box, text, color) in enumerate(ordered_words):
                runs.append((f" {text}" if word_index else text, color, line_font, line_bold[line_key]))
            bounds = row["bounds"]
            flow_lines.append((bounds[0], bounds[1], bounds[3], runs))
        if flow_lines:
            shape_id += 1
            _add_flow_textbox(paragraph, shape_id, flow_lines, page_width_pt, page_height_pt, px_width, px_height)

    output = out_dir / f"{source.stem}-editable.docx"
    document.save(output)
    return output
