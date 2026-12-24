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
HEADER_METADATA_RE = re.compile(r"\b(?:ref(?:erence)?|date)\b", re.IGNORECASE)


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


def _normalize_justified_layout_offsets(ocr_lines, line_candidates, paragraph_sizes, line_baselines, page_width_pt, page_height_pt, image_width_px, image_height_px, existing_offsets):
    """Normalize body margins, full-line spacing, and OCR row leading while leaving page art fixed."""
    body_rows = []
    for line_key, row in ocr_lines.items():
        boxes_and_text = sorted(row["words"], key=lambda item: item[0][0])
        bounds = row["bounds"]
        top, bottom = bounds[1], bounds[3]
        if top < image_height_px * 0.22 or bottom > image_height_px * 0.85 or len(boxes_and_text) < 2:
            continue
        if top > image_height_px * 0.68 and len(boxes_and_text) < 4:
            continue
        if _is_centered_heading([
            (*box, word, 100.0) for box, word in boxes_and_text
        ], image_width_px, image_height_px):
            continue
        font_size = min(paragraph_sizes[row["paragraph"]], line_candidates[line_key])
        fitted = [fit_ocr_word_textbox(
            box, word, font_size, page_width_pt, page_height_pt, image_width_px, image_height_px,
            line_baselines.get(line_key),
        ) for box, word in boxes_and_text]
        positions = [fit[0] + existing_offsets.get((line_key, box, word), 0.0)
                     for (box, word), fit in zip(boxes_and_text, fitted)]
        extents = [fit[2] for fit in fitted]
        body_rows.append({
            "key": line_key, "row": row, "words": boxes_and_text, "fitted": fitted,
            "left": min(positions), "right": max(x + width for x, width in zip(positions, extents)),
            "font": font_size,
        })
    long_body_rows = [row for row in body_rows if len(row["words"]) >= 4]
    if len(long_body_rows) < 2:
        return existing_offsets

    body_left = float(np.median([row["left"] for row in long_body_rows]))
    body_right = float(np.quantile([row["right"] for row in long_body_rows], 0.9))
    body_width = body_right - body_left
    if body_width <= page_width_pt * 0.2:
        return existing_offsets

    rows_by_paragraph = {}
    for row in body_rows:
        rows_by_paragraph.setdefault(row["row"]["paragraph"], []).append(row)
    observed_indents = []
    for paragraph_rows in rows_by_paragraph.values():
        paragraph_rows.sort(key=lambda row: line_baselines.get(row["key"], row["row"]["bounds"][1]))
        if len(paragraph_rows) < 2:
            continue
        interior_left = float(np.median([row["left"] for row in paragraph_rows[1:]]))
        indent = paragraph_rows[0]["left"] - interior_left
        if 2 < indent < page_width_pt * 0.08:
            observed_indents.append(indent)
    first_line_indent = float(np.median(observed_indents)) if len(observed_indents) >= 2 else 0.0

    for paragraph_rows in rows_by_paragraph.values():
        paragraph_rows.sort(key=lambda row: line_baselines.get(row["key"], row["row"]["bounds"][1]))
        for line_index, row in enumerate(paragraph_rows):
            words = row["words"]
            positions = [fit[0] + existing_offsets.get((row["key"], box, word), 0.0)
                         for (box, word), fit in zip(words, row["fitted"])]
            widths = [fit[2] for fit in row["fitted"]]
            source_width = row["right"] - row["left"]
            full_line = source_width >= body_width * 0.72
            target_left = body_left + (first_line_indent if line_index == 0 else 0.0)
            gap = (body_right - target_left - sum(widths)) / max(1, len(words) - 1)
            if full_line and 0 <= gap <= row["font"] * 2.5:
                cursor = target_left
                for (box, word), fitted in zip(words, row["fitted"]):
                    existing_offsets[(row["key"], box, word)] = cursor - fitted[0]
                    cursor += fitted[2] + gap
            else:
                shift = target_left - positions[0]
                for (box, word), position, fitted in zip(words, positions, row["fitted"]):
                    existing_offsets[(row["key"], box, word)] = position + shift - fitted[0]

    # Equalize OCR line spacing to the page's median body leading. Retain a slightly larger
    # gap where the scan shows a paragraph break rather than moving all rows into one block.
    ordered = sorted(body_rows, key=lambda row: line_baselines.get(row["key"], row["row"]["bounds"][3]))
    scale_y = page_height_pt / image_height_px
    baseline_pt = [line_baselines.get(row["key"], row["row"]["bounds"][3]) * scale_y for row in ordered]
    gaps = [later - earlier for earlier, later in zip(baseline_pt, baseline_pt[1:]) if later > earlier]
    if gaps:
        middle = float(np.median(gaps))
        regular = [gap for gap in gaps if gap <= middle * 1.6]
        line_gap = float(np.median(regular or gaps))
        previous_target = baseline_pt[0]
        for index in range(1, len(ordered)):
            original_gap = baseline_pt[index] - baseline_pt[index - 1]
            desired_gap = line_gap * (1.45 if original_gap > line_gap * 1.6 else 1.0)
            target = previous_target + desired_gap
            shift_px = (target - baseline_pt[index]) / scale_y
            line_baselines[ordered[index]["key"]] = line_baselines.get(ordered[index]["key"], ordered[index]["row"]["bounds"][3]) + shift_px
            previous_target = target
    return existing_offsets


def _minimum_word_spacing_offsets(words, fitted, page_width_pt):
    """Move later word boxes only when estimated glyph advances would visibly collide."""
    positions = [box[0] for box in fitted]
    offsets = [0.0] * len(fitted)
    for index in range(1, len(words)):
        previous_text = words[index - 1][1].strip()
        current_text = words[index][1].strip()
        if not previous_text or not current_text or not previous_text[-1].isalnum() or not current_text[0].isalnum():
            continue
        previous_font = fitted[index - 1][4]
        current_font = fitted[index][4]
        advance = min(_estimated_text_width_em(previous_text) * previous_font, max(0.0, fitted[index - 1][2] - 0.5))
        min_gap = min(previous_font, current_font) * 0.3
        delta = max(0.0, positions[index - 1] + advance + min_gap - positions[index])
        if not delta:
            continue
        available = max(0.0, min(page_width_pt - positions[later] - fitted[later][2] for later in range(index, len(fitted))))
        shift = min(delta, available)
        for later in range(index, len(fitted)):
            positions[later] += shift
            offsets[later] += shift
    return offsets


def fit_ocr_word_textbox(box, text, font_size, page_width_pt, page_height_pt, image_width_px, image_height_px, baseline_px=None, x_offset_pt=0.0):
    """Place a word at its OCR coordinates without shrinking it to the ink-only word box."""
    x0, y0, x1, y1 = box
    scale_x = page_width_pt / image_width_px
    scale_y = page_height_pt / image_height_px
    x = min(max(0.0, x0 * scale_x + x_offset_pt), max(0.0, page_width_pt - 1))
    y = min(max(0.0, y0 * scale_y), max(0.0, page_height_pt - 1))
    available_width = max(1.0, page_width_pt - x)
    font_size = min(font_size, available_width / _estimated_text_width_em(text), page_height_pt / 1.25)
    if baseline_px is not None:
        # Use the row's shared baseline instead of the varying top edge of each word's ink box.
        y = min(max(0.0, baseline_px * scale_y - font_size * 0.82), max(0.0, page_height_pt - 1))
    ink_width = max(1.0, (x1 - x0) * scale_x)
    text_width = _estimated_text_width_em(text) * font_size + 0.5
    width = min(available_width, max(ink_width + 0.5, text_width))
    glyph_height = max(1.0, (y1 - y0) * scale_y)
    height = min(page_height_pt, max(glyph_height + 1.0, font_size * 1.25))
    y = min(y, max(0.0, page_height_pt - height))
    return x, y, width, height, font_size


def _add_textbox(paragraph, shape_id, box, text, page_width_pt, page_height_pt, image_width_px, image_height_px, color, font_size_cap=None, baseline_px=None, is_bold=False, x_offset_pt=0.0):
    if font_size_cap is None:
        x, y, width, height, font_size = fit_ocr_textbox(
            box, text, page_width_pt, page_height_pt, image_width_px, image_height_px
        )
    else:
        x, y, width, height, font_size = fit_ocr_word_textbox(
            box, text, font_size_cap, page_width_pt, page_height_pt, image_width_px, image_height_px, baseline_px, x_offset_pt
        )
    pict = OxmlElement("w:pict")
    shape_type = etree.SubElement(pict, etree.QName(VML_NS, "shapetype"), id="_x0000_t202", coordsize="21600,21600")
    shape_type.set(etree.QName(OFFICE_NS, "spt"), "202")
    shape_type.set("path", "m,l,21600r21600,l21600,xe")
    etree.SubElement(shape_type, etree.QName(VML_NS, "stroke")).set("joinstyle", "miter")
    etree.SubElement(shape_type, etree.QName(VML_NS, "path")).set(etree.QName(OFFICE_NS, "connecttype"), "rect")

    shape = etree.SubElement(pict, etree.QName(VML_NS, "shape"), id=f"EditableOCR{shape_id}", type="#_x0000_t202", filled="f", stroked="f")
    shape.set("style", (
        f"position:absolute;margin-left:{x:.3f}pt;margin-top:{y:.3f}pt;width:{width:.3f}pt;height:{height:.3f}pt;"
        f"z-index:{shape_id + 10};mso-position-horizontal-relative:page;mso-position-vertical-relative:page;mso-wrap-style:none"
    ))
    # Let Word grow the shape when users enlarge the font instead of clipping glyphs to OCR-sized bounds.
    textbox = etree.SubElement(shape, etree.QName(VML_NS, "textbox"), inset="0,0,0,0", style="mso-fit-shape-to-text:t;")
    contents = etree.SubElement(textbox, qn("w:txbxContent"))
    p = OxmlElement("w:p")
    ppr = OxmlElement("w:pPr")
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:before"), "0")
    spacing.set(qn("w:after"), "0")
    # Leave line spacing automatic; exact OCR-derived leading would clip text after font-size edits.
    ppr.append(spacing)
    justification = OxmlElement("w:jc")
    justification.set(qn("w:val"), "left")
    ppr.append(justification)
    p.append(ppr)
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
    ink = OxmlElement("w:color")
    ink.set(qn("w:val"), color)
    rpr.append(ink)
    if is_bold:
        rpr.append(OxmlElement("w:b"))
    run.append(rpr)
    value = OxmlElement("w:t")
    value.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    value.text = text
    run.append(value)
    p.append(run)
    contents.append(p)
    shape_run = OxmlElement("w:r")
    shape_run.append(pict)
    paragraph._p.append(shape_run)


def _boxes_overlap_chromatic_artwork(rgb: np.ndarray, boxes) -> bool:
    """Skip replacement only when colored artwork overlaps the actual OCR glyph boxes."""
    height, width = rgb.shape[:2]
    for x0, y0, x1, y1 in boxes:
        left = max(0, int(x0)); top = max(0, int(y0))
        right = min(width, int(x1)); bottom = min(height, int(y1))
        if right <= left or bottom <= top:
            continue
        patch = rgb[top:bottom, left:right].astype(np.int16)
        chroma = patch.max(axis=2) - patch.min(axis=2)
        if int(np.count_nonzero(chroma >= 34)) >= 3 and float(np.mean(chroma >= 34)) >= 0.005:
            return True
    return False


def _line_overlaps_protected_artwork(rgb: np.ndarray, words) -> bool:
    """Protect stamps, seals, watermarks, and pen marks from OCR replacement."""
    if not words:
        return False
    height, width = rgb.shape[:2]
    x0 = max(0, min(int(word[0]) for word in words))
    y0 = max(0, min(int(word[1]) for word in words))
    x1 = min(width, max(int(word[2]) for word in words))
    y1 = min(height, max(int(word[3]) for word in words))
    if x1 <= x0 or y1 <= y0:
        return False
    pad = 6
    left, top = max(0, x0 - pad), max(0, y0 - pad)
    right, bottom = min(width, x1 + pad), min(height, y1 + pad)
    patch = rgb[top:bottom, left:right].astype(np.int16)
    chroma = patch.max(axis=2) - patch.min(axis=2)
    if int(np.count_nonzero(chroma >= 34)) >= 3 and float(np.mean(chroma >= 34)) >= 0.005:
        return True
    # Faint grayscale artwork is preserved by the page raster and should not suppress OCR
    # for an entire body line. Inspect the surrounding ring only for concentrated near-black
    # pen ink that is likely to be damaged by glyph cleanup.
    ring = np.ones(chroma.shape, dtype=bool)
    # OCR boxes are tight to visible ink, so ignore a one-pixel edge halo to avoid
    # interpreting the printed glyph's own antialiased boundary as separate pen artwork.
    ring[max(0, y0 - top - 1):min(bottom - top, y1 - top + 1), max(0, x0 - left - 1):min(right - left, x1 - left + 1)] = False
    gray = patch.mean(axis=2)
    ring_neutral = ring & (chroma <= 28)
    # Scanned paper can vary by well over 18 grayscale levels within a single OCR line;
    # using the full range mistakes page texture and shadows for stamps/watermarks and
    # silently rejects every body line. Protect only concentrated near-black pen/artwork
    # in the immediate ring; faint grayscale artwork remains on the untouched page raster.
    ring_pixels = int(np.count_nonzero(ring_neutral))
    dark_ring_pixels = int(np.count_nonzero(ring_neutral & (gray <= 100)))
    return dark_ring_pixels >= max(24, int(np.ceil(ring_pixels * 0.015)))


def _select_editable_line_words(words, page_height: int):
    """Keep strong OCR and short contextual body words, while rejecting low-confidence artwork noise."""
    ordered = sorted(words, key=lambda item: item[0])
    strong = [word for word in ordered if word[5] >= 70]
    top = min(word[1] for word in ordered)
    bottom = max(word[3] for word in ordered)
    line_text = " ".join(word[4] for word in ordered)
    header_meta = top <= int(page_height * 0.22) and (
        HEADER_METADATA_RE.search(line_text) or DATE_LINE_RE.search(line_text)
    )
    if header_meta:
        return [word for word in ordered if word[5] >= 55]

    selected = [word for word in ordered if word[5] >= 70]
    body_line = top >= int(page_height * 0.16) and bottom <= int(page_height * 0.85)
    strong_alpha = [word for word in strong if any(char.isalpha() for char in word[4])]
    if not body_line or len(strong_alpha) < 3:
        return selected
    for index, word in enumerate(ordered):
        if word[5] < 50 or word[5] >= 70 or len(word[4].strip()) > 3 or not any(char.isalpha() for char in word[4]):
            continue
        before = any(item[5] >= 70 and item[2] <= word[0] for item in ordered[:index])
        after = any(item[5] >= 70 and item[0] >= word[2] for item in ordered[index + 1:])
        if before and after:
            selected.append(word)
    return sorted(selected, key=lambda item: item[0])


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
    elif next_word in {"This", "The", "A", "An", "These", "Those", "It", "We", "He", "She", "My", "In", "When", "There", "Our"} and bar_width <= bar_height * 0.5:
        # A scan speck/rule before a capitalized sentence is not a pronoun I.
        words = words[1:]
    return words


def _prepare_ocr_image(rgb: np.ndarray) -> Image.Image:
    """Lift contrast for a photographed/faded page without altering its artwork coordinates."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    low, high = np.percentile(gray, (1, 99))
    contrast_range = high - low
    if contrast_range < 20 or contrast_range >= 205:
        return Image.fromarray(rgb)
    stretched = np.clip((gray.astype(np.float32) - low) * (255.0 / contrast_range), 0, 255)
    return Image.fromarray(stretched.astype(np.uint8))


def _ocr_quality(data) -> float:
    """Estimate OCR confidence weighted by the amount of recognized alphanumeric text."""
    weighted_confidence = 0.0
    character_count = 0
    for text, raw_confidence in zip(data.get("text", []), data.get("conf", [])):
        value = "".join(char for char in str(text) if char.isalnum())
        try:
            confidence = float(raw_confidence)
        except (TypeError, ValueError):
            continue
        if not value or not 0 <= confidence <= 100:
            continue
        weighted_confidence += confidence * len(value)
        character_count += len(value)
    return weighted_confidence / character_count if character_count else 0.0


def _metadata_categories(text: str) -> set[str]:
    categories = set()
    if re.search(r"\bref(?:erence)?\b", text, re.IGNORECASE):
        categories.add("reference")
    if re.search(r"\bdate\b", text, re.IGNORECASE) or DATE_LINE_RE.search(text):
        categories.add("date")
    return categories


def _ocr_lines(data, y_offset: int = 0, confidence_floor: float = 50.0):
    lines = {}
    for i, raw_text in enumerate(data.get("text", [])):
        text = re.sub(r"\s+", " ", str(raw_text)).strip()
        try:
            confidence = float(data["conf"][i])
            x = int(data["left"][i]); y = int(data["top"][i]) + y_offset
            w = int(data["width"][i]); h = int(data["height"][i])
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        except (ValueError, TypeError, KeyError, IndexError):
            continue
        if not text or confidence < confidence_floor or w <= 0 or h <= 0:
            continue
        lines.setdefault(key, []).append((x, y, x + w, y + h, text, confidence))
    return lines


def _correct_narrow_word_boxes(words):
    """Recover clipped leading glyphs when OCR places a short word far inside a line gap."""
    ordered = sorted(words, key=lambda word: word[0])
    if len(ordered) < 2:
        return ordered
    line_height = max(1.0, float(np.median([word[3] - word[1] for word in ordered])))
    minimum_gap = max(10.0, line_height * 0.12)
    gap_threshold = max(18.0, line_height * 0.55)
    refined = [ordered[0]]
    for word in ordered[1:]:
        x0, y0, x1, y1, text, confidence = word
        previous = refined[-1]
        previous_right = previous[2]
        gap = x0 - previous_right
        expected_width = _estimated_text_width_em(text) * line_height + line_height * 0.08
        observed_width = x1 - x0
        if (
            len(re.findall(r"[A-Za-z]", text)) >= 3
            and gap > gap_threshold
            and observed_width < expected_width * 0.72
        ):
            left_limit = previous_right + minimum_gap
            corrected_left = max(left_limit, x1 - expected_width)
            if corrected_left < x0:
                x0 = int(max(0, round(corrected_left)))
                word = (x0, y0, x1, y1, text, confidence)
        refined.append(word)
    return refined


def _shared_header_metadata_baseline(ocr_lines, page_height: int):
    """Return a shared image-space baseline for reference/date rows the OCR split apart."""
    header_rows = {}
    for key, row in ocr_lines.items():
        top = row["bounds"][1]
        text = " ".join(text for _box, text in row["words"])
        if top <= int(page_height * 0.22) and (HEADER_METADATA_RE.search(text) or DATE_LINE_RE.search(text)):
            header_rows[key] = row
    if len(header_rows) < 2:
        return set(header_rows), None
    centers = [(row["bounds"][1] + row["bounds"][3]) / 2 for row in header_rows.values()]
    heights = [row["bounds"][3] - row["bounds"][1] for row in header_rows.values()]
    if max(centers) - min(centers) > max(24, float(np.median(heights)) * 0.75):
        return set(header_rows), None
    line_baselines = [float(np.median([box[3] for box, _text in row["words"]])) for row in header_rows.values()]
    return set(header_rows), float(np.median(line_baselines))


def _is_centered_heading(words, page_width: int, page_height: int) -> bool:
    """Keep short, centered upper-page titles as original artwork instead of erasing them."""
    if not words:
        return False
    # Ignore punctuation/noise tokens that Tesseract can attach to the same line from
    # distant page marks; they must not drag the title's measured center off the page.
    content_words = [word for word in words if re.search(r"[A-Za-z0-9]", word[4])]
    if not content_words:
        return False
    text = " ".join(word[4] for word in content_words).strip()
    if len(text.split()) > 10 or len(text) > 90:
        return False
    if HEADER_METADATA_RE.search(text) or DATE_LINE_RE.search(text):
        return False
    normalized_text = re.sub(r"[^A-Za-z0-9]+", " ", text).strip().casefold()
    if normalized_text == "to whom it may concern":
        return True
    x0 = min(word[0] for word in content_words); y0 = min(word[1] for word in content_words)
    x1 = max(word[2] for word in content_words); y1 = max(word[3] for word in content_words)
    if y0 < page_height * 0.22 or y1 > page_height * 0.50:
        return False
    if x1 - x0 > page_width * 0.62:
        return False
    return abs((x0 + x1) / 2 - page_width / 2) <= page_width * 0.09


def _map_header_words_to_source_boxes(header_words, source_words):
    """Use high-confidence header OCR text but tight, source-coordinate boxes from raw OCR."""
    mapped = []
    matched_flags = []
    used = set()
    for word in header_words:
        x0, y0, x1, y1, text, confidence = word
        target_width = max(1, x1 - x0)
        target_height = max(1, y1 - y0)
        target_cy = (y0 + y1) / 2
        best = None
        for index, source in enumerate(source_words):
            if index in used:
                continue
            sx0, sy0, sx1, sy1, _source_text, _source_confidence = source
            source_width = max(1, sx1 - sx0)
            if source_width > target_width * 2.5 or target_width > source_width * 2.5:
                continue
            overlap = max(0, min(x1, sx1) - max(x0, sx0)) / max(1, min(target_width, source_width))
            source_cy = (sy0 + sy1) / 2
            vertical_limit = max(18, min(target_height, sy1 - sy0) * 1.5)
            vertical_distance = abs(target_cy - source_cy)
            if overlap < 0.25 or vertical_distance > vertical_limit:
                continue
            score = overlap - 0.25 * vertical_distance / vertical_limit
            if best is None or score > best[0]:
                best = (score, index, source)
        if best:
            _, source_index, source = best
            used.add(source_index)
            mapped.append((*source[:4], text, confidence))
            matched_flags.append(True)
        else:
            mapped.append((x0, y0, x1, y1, text, confidence))
            matched_flags.append(False)

    source_boxes = [word for word, matched in zip(mapped, matched_flags) if matched]
    if source_boxes:
        center_y = float(np.median([(word[1] + word[3]) / 2 for word in source_boxes]))
        glyph_height = max(1, int(round(float(np.median([word[3] - word[1] for word in source_boxes])))))
        for index, (word, matched) in enumerate(zip(mapped, matched_flags)):
            if not matched:
                x0, _y0, x1, _y1, text, confidence = word
                mapped[index] = (x0, int(round(center_y - glyph_height / 2)), x1,
                                 int(round(center_y + glyph_height / 2)), text, confidence)
    return sorted(mapped, key=lambda word: word[0])


def _clean_and_ocr_page(image_path: Path, language: str, dpi: int):
    rgb = np.asarray(Image.open(image_path).convert("RGB"))
    height, width = rgb.shape[:2]
    try:
        source_image = Image.fromarray(rgb)
        data = pytesseract.image_to_data(
            source_image, lang=language, output_type=pytesseract.Output.DICT, timeout=180
        )
        source_data = data
        # Contrast normalization can help faded photos but can also amplify paper texture
        # enough to break already-readable type. Only keep it when the raw OCR pass is weak.
        prepared_ocr = _prepare_ocr_image(rgb)
        if prepared_ocr.mode == "L" and _ocr_quality(data) < 85:
            enhanced_data = pytesseract.image_to_data(
                prepared_ocr, lang=language, output_type=pytesseract.Output.DICT, timeout=180
            )
            if _ocr_quality(enhanced_data) > _ocr_quality(data) + 1:
                data = enhanced_data
    except pytesseract.TesseractNotFoundError as exc:
        raise RuntimeError("Tesseract OCR is not installed in the server image.") from exc
    except pytesseract.TesseractError as exc:
        raise RuntimeError("OCR failed while building the editable page. Check the selected language model.") from exc

    line_words = _ocr_lines(data)
    # Full-page segmentation often loses pale reference/date characters where a stamp or rule
    # crosses the header. Re-read only the page's proportional header band with local contrast
    # enhancement and single-block segmentation; this is OCR-only and never changes page artwork.
    header_height = max(1, int(height * 0.22))
    header_gray = cv2.cvtColor(rgb[:header_height], cv2.COLOR_RGB2GRAY)
    header_ocr = Image.fromarray(cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(header_gray))
    try:
        header_data = pytesseract.image_to_data(
            header_ocr, lang=language, output_type=pytesseract.Output.DICT, timeout=180, config="--psm 6"
        )
    except pytesseract.TesseractError:
        header_data = None
    if header_data:
        header_lines = _ocr_lines(header_data)
        metadata_lines = {
            key: words for key, words in header_lines.items()
            if _metadata_categories(" ".join(word[4] for word in words))
        }
        source_header_words = [
            word for source_line in _ocr_lines(source_data, confidence_floor=0).values()
            for word in source_line if word[1] <= int(height * 0.22)
        ]
        metadata_lines = {
            key: _map_header_words_to_source_boxes(words, source_header_words)
            for key, words in metadata_lines.items()
        }
        if metadata_lines:
            targeted_categories = set().union(*(
                _metadata_categories(" ".join(word[4] for word in words))
                for words in metadata_lines.values()
            ))
            line_words = {
                key: words for key, words in line_words.items()
                if not (
                    min(word[1] for word in words) <= int(height * 0.22)
                    and _metadata_categories(" ".join(word[4] for word in words)) & targeted_categories
                )
            }
            for key, words in metadata_lines.items():
                line_words[("header-pass", *key)] = words

    # Only central body text and explicitly labeled reference/date fields are editable.
    # Other header/footer content remains source artwork, as do detected stamps/signatures.
    editable_words = []
    word_boxes = []
    for key, all_words in sorted(line_words.items(), key=lambda item: min(word[1] for word in item[1])):
        all_top = min(word[1] for word in all_words)
        all_bottom = max(word[3] for word in all_words)
        all_text = " ".join(word[4] for word in all_words)
        is_header_metadata = all_top <= int(height * 0.22) and bool(_metadata_categories(all_text))
        is_body_region = all_top >= int(height * 0.22) and all_bottom <= int(height * 0.85)
        if not is_header_metadata and not is_body_region:
            continue
        if is_header_metadata:
            if _boxes_overlap_chromatic_artwork(rgb, [word[:4] for word in all_words]):
                continue
        elif _line_overlaps_protected_artwork(rgb, all_words):
            continue
        # A short centered line in the upper page is commonly a printed document title.
        # Leave both its original pixels and text untouched to avoid damaging underlines or
        # nearby artwork; ordinary body lines remain independently editable.
        if _is_centered_heading(all_words, width, height):
            continue
        words = _select_editable_line_words(all_words, height)
        if not words:
            continue
        words = _correct_narrow_word_boxes(words)
        words = _correct_isolated_vertical_bar(words)
        text = " ".join(word[4] for word in words).strip()
        x0 = min(word[0] for word in words); y0 = min(word[1] for word in words)
        x1 = max(word[2] for word in words); y1 = max(word[3] for word in words)
        is_body = y0 >= int(height * 0.16) and y1 <= int(height * 0.85)
        is_header_metadata = y0 <= int(height * 0.22) and HEADER_METADATA_RE.search(text)
        is_header_date = y0 <= int(height * 0.22) and DATE_LINE_RE.search(text)
        if not is_body and not is_header_date and not is_header_metadata:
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
            # Faded scans may contain no strong-ink core at all. Remove only connected,
            # neutral-gray pixels inside the OCR word box; the area cap avoids erasing
            # broad paper shading or lightly printed artwork.
            yy, xx = np.ogrid[top:bottom, left:right]
            inside_word = (xx >= x0) & (xx < x1) & (yy >= y0) & (yy < y1)
            pixel_chroma = roi_rgb.max(axis=2) - roi_rgb.min(axis=2)
            background_chroma = float(np.max(background) - np.min(background))
            darkness = np.mean(delta, axis=2)
            faint = inside_word & (pixel_chroma <= 28) & (darkness >= 14) & (darkness <= 100)
            if background_chroma <= 28 and np.any(faint):
                count, labels = cv2.connectedComponents(faint.astype(np.uint8), connectivity=8)
                component_sizes = np.bincount(labels.ravel(), minlength=count)
                keep_labels = np.flatnonzero(component_sizes >= 3)
                keep_labels = keep_labels[keep_labels != 0]
                faint_glyphs = np.isin(labels, keep_labels)
                box_area = max(1, (x1 - x0) * (y1 - y0))
                if 3 <= int(faint_glyphs.sum()) <= box_area * 0.55:
                    mask[top:bottom, left:right] = np.maximum(
                        mask[top:bottom, left:right], faint_glyphs.astype(np.uint8) * 255
                    )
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
        # Follow faint antialias fringes of the printed glyphs to avoid a visible shadow after OCR replacement.
        # The ink-direction constraint and strong-core connectivity keep unrelated colored artwork intact.
        aligned = (projection > 7) & (perpendicular <= np.maximum(18, projection * 0.55))
        candidate = ((contrast > 7) & aligned).astype(np.uint8)
        core = ((contrast > 100) & aligned).astype(np.uint8)
        count, labels = cv2.connectedComponents(candidate, connectivity=8)
        if count > 1 and np.any(core):
            core_labels = np.unique(labels[core > 0])
            core_labels = core_labels[core_labels != 0]
            glyphs = np.isin(labels, core_labels)
            # Include a one-pixel antialias fringe only inside the OCR box; do not expand
            # into adjacent stamps, signatures, or other page artwork.
            expanded = cv2.dilate(glyphs.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=3) > 0
            yy, xx = np.ogrid[top:bottom, left:right]
            # Include a one-pixel neutral antialias halo beyond the OCR bounds so moved
            # replacement text does not leave the original glyph fringe as a shadow.
            inside_word = (xx >= x0 - 1) & (xx < x1 + 1) & (yy >= y0 - 1) & (yy < y1 + 1)
            pixel_chroma = roi_rgb.max(axis=2) - roi_rgb.min(axis=2)
            background_chroma = float(np.max(background) - np.min(background))
            fringe = expanded & inside_word & (pixel_chroma <= 28) & (background_chroma <= 28)
            fringe &= (np.abs(projection) > 2) & (perpendicular <= np.maximum(30, np.abs(projection) * 0.8))
            glyphs |= fringe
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
    justify_body: bool = False,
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
            source_rgb = np.asarray(page_image.convert("RGB"))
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
        entries_by_line = {}
        for entry in lines:
            entries_by_line.setdefault(entry[4], []).append(entry)
        allowed_lines = set()
        for line_key, entries in entries_by_line.items():
            boxes = [entry[0] for entry in entries]
            line_top = min(box[1] for box in boxes)
            line_bottom = max(box[3] for box in boxes)
            line_text = " ".join(entry[1] for entry in entries)
            is_header_metadata = line_top <= int(px_height * 0.22) and bool(_metadata_categories(line_text))
            is_body_region = line_top >= int(px_height * 0.22) and line_bottom <= int(px_height * 0.85)
            if not is_header_metadata and not is_body_region:
                continue
            if is_header_metadata:
                if _boxes_overlap_chromatic_artwork(source_rgb, boxes):
                    continue
            elif _line_overlaps_protected_artwork(source_rgb, boxes):
                continue
            allowed_lines.add(line_key)
        lines = [entry for entry in lines if entry[4] in allowed_lines]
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
        for box, text, _color, paragraph_key, line_key in lines:
            row = ocr_lines.setdefault(line_key, {"paragraph": paragraph_key, "words": [], "bounds": [px_width, px_height, 0, 0], "baselines": []})
            row["words"].append((box, text))
            row["baselines"].append(box[3])
            row["bounds"][0] = min(row["bounds"][0], box[0])
            row["bounds"][1] = min(row["bounds"][1], box[1])
            row["bounds"][2] = max(row["bounds"][2], box[2])
            row["bounds"][3] = max(row["bounds"][3], box[3])
        paragraph_candidates = {}
        line_candidates = {}
        line_bold = {}
        for line_key, row in ocr_lines.items():
            text = " ".join(word for _box, word in row["words"])
            line_bold[line_key] = len(text) >= 6 and text.upper() == text and any(char.isalpha() for char in text)
            candidate = fit_ocr_textbox(
                tuple(row["bounds"]), text, page_width_pt, page_height_pt, px_width, px_height
            )[-1]
            line_candidates[line_key] = candidate
            paragraph_candidates.setdefault(row["paragraph"], []).append(candidate)
        paragraph_sizes = {key: float(np.median(sizes)) for key, sizes in paragraph_candidates.items()}
        line_baselines = {key: float(np.median(row["baselines"])) for key, row in ocr_lines.items() if row["baselines"]}
        header_line_keys, shared_header_baseline = _shared_header_metadata_baseline(ocr_lines, px_height)
        if header_line_keys:
            header_baseline_correction = 8.0 * px_height / page_height_pt
            for key in header_line_keys:
                baseline = shared_header_baseline if shared_header_baseline is not None else line_baselines[key]
                line_baselines[key] = baseline - header_baseline_correction
        line_word_offsets = {}
        for line_key, row in ocr_lines.items():
            line_font = min(paragraph_sizes[row["paragraph"]], line_candidates[line_key])
            ordered_words = sorted(row["words"], key=lambda item: item[0][0])
            fitted_words = [
                fit_ocr_word_textbox(
                    box, text, line_font, page_width_pt, page_height_pt, px_width, px_height,
                    line_baselines.get(line_key),
                )
                for box, text in ordered_words
            ]
            offsets = _minimum_word_spacing_offsets(ordered_words, fitted_words, page_width_pt)
            for (box, text), offset in zip(ordered_words, offsets):
                line_word_offsets[(line_key, box, text)] = offset
        if justify_body:
            line_word_offsets = _normalize_justified_layout_offsets(
                ocr_lines, line_candidates, paragraph_sizes, line_baselines,
                page_width_pt, page_height_pt, px_width, px_height, line_word_offsets,
            )
        for box, text, color, paragraph_key, line_key in lines:
            shape_id += 1
            line_font = min(paragraph_sizes[paragraph_key], line_candidates[line_key])
            _add_textbox(
                paragraph, shape_id, box, text, page_width_pt, page_height_pt, px_width, px_height,
                color, font_size_cap=line_font, baseline_px=line_baselines.get(line_key),
                is_bold=line_bold.get(line_key, False), x_offset_pt=line_word_offsets.get((line_key, box, text), 0.0),
            )

    output = out_dir / f"{source.stem}-editable.docx"
    document.save(output)
    return output
