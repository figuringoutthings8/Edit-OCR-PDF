from pathlib import Path
from subprocess import CompletedProcess
from zipfile import ZipFile
from xml.etree import ElementTree as ET

import pytest
from docx import Document as WordDocument
from PIL import Image, ImageDraw

import app as converter
import faithful_docx as visual_converter


def fake_ocr_data(text="OCR transcript words"):
    words = text.split()
    return {
        "text": words, "conf": ["95"] * len(words),
        "left": [100 + i * 80 for i in range(len(words))], "top": [250] * len(words),
        "width": [70] * len(words), "height": [24] * len(words),
        "block_num": [1] * len(words), "par_num": [1] * len(words), "line_num": [1] * len(words),
    }


def test_ocr_preparation_stretches_low_contrast_photos_without_changing_source_pixels():
    import numpy as np

    rgb = np.full((40, 40, 3), 170, dtype=np.uint8)
    rgb[:12, :, :] = 130
    original = rgb.copy()

    prepared = visual_converter._prepare_ocr_image(rgb)

    assert prepared.mode == "L"
    assert prepared.getextrema() == (0, 255)
    assert np.array_equal(rgb, original)


def test_ocr_preparation_keeps_high_contrast_artwork_in_color():
    import numpy as np

    rgb = np.full((40, 40, 3), 255, dtype=np.uint8)
    rgb[:12, :, :] = (0, 0, 0)

    prepared = visual_converter._prepare_ocr_image(rgb)

    assert prepared.mode == "RGB"
    assert np.array_equal(np.asarray(prepared), rgb)


def test_ocr_preparation_leaves_near_uniform_pages_unchanged():
    import numpy as np

    rgb = np.full((40, 40, 3), 245, dtype=np.uint8)
    rgb[:12, :, :] = 239

    prepared = visual_converter._prepare_ocr_image(rgb)

    assert prepared.mode == "RGB"
    assert np.array_equal(np.asarray(prepared), rgb)


def test_ocr_quality_weights_confidence_by_recognized_alphanumeric_characters():
    data = {"text": ["To", "Whom", "!!!", "noise"], "conf": ["90", "80", "100", "-1"]}
    assert visual_converter._ocr_quality(data) == pytest.approx(83.3333333333)
    assert visual_converter._ocr_quality({"text": ["---"], "conf": ["95"]}) == 0


def test_ocr_uses_enhanced_copy_only_when_raw_recognition_is_weak(tmp_path, monkeypatch):
    import numpy as np

    page = tmp_path / "faded.png"
    pixels = np.full((400, 1000, 3), 170, dtype=np.uint8)
    pixels[:48] = 130
    Image.fromarray(pixels).save(page)
    raw = fake_ocr_data("wrod")
    raw["conf"] = ["60"]
    enhanced = fake_ocr_data("word")
    enhanced["conf"] = ["96"]
    empty = {key: [] for key in ("text", "conf", "left", "top", "width", "height", "block_num", "par_num", "line_num")}
    calls = []

    def ocr(image, **kwargs):
        calls.append((image.mode, kwargs.get("config")))
        if kwargs.get("config") == "--psm 6":
            return empty
        return enhanced if image.mode == "L" else raw

    monkeypatch.setattr(converter.pytesseract, "image_to_data", ocr)

    _cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert calls == [("RGB", None), ("L", None), ("L", "--psm 6")]
    assert [text for _box, text, _color, _paragraph, _line in lines] == ["word"]


def test_artwork_guard_ignores_scanned_paper_variation_but_protects_dark_pen_ink():
    import numpy as np

    page = np.full((80, 180, 3), 255, dtype=np.uint8)
    # A broad scanner shadow/gradient around readable body text is not artwork.
    for x in range(page.shape[1]):
        page[:, x] = 225 + (x % 31)
    words = [(30, 30, 140, 45, "body text", 95)]
    assert not visual_converter._line_overlaps_protected_artwork(page, words)

    # A coherent near-black pen stroke immediately beside the text remains protected.
    page[24, 18:50] = (35, 35, 35)
    assert visual_converter._line_overlaps_protected_artwork(page, words)


def test_justified_layout_equalizes_body_margins_and_row_spacing_without_touching_artwork():
    rows = {}
    for line_key, top, xs in [
        ("first", 300, [60, 140, 240, 340]),
        ("second", 330, [60, 94, 128, 162]),
        ("third", 400, [60, 94, 128, 162]),
    ]:
        words = [((x, top, x + 20, top + 12), text) for x, text in zip(xs, ["The", "body", "line", "continues"])]
        rows[line_key] = {
            "paragraph": "p1", "words": words,
            "bounds": [xs[0], top, xs[-1] + 20, top + 12], "baselines": [top + 12] * 4,
        }
    baselines = {"first": 312, "second": 342, "third": 412}
    offsets = {}
    result = visual_converter._normalize_justified_layout_offsets(
        rows, {key: 10 for key in rows}, {"p1": 10}, baselines,
        500, 842, 600, 1000, offsets,
    )
    first_word_boxes = rows["first"]["words"]
    first_line_positions = [box[0] + result[("first", box, text)] for box, text in first_word_boxes]
    assert first_line_positions[0] == 60
    assert first_line_positions[-1] + 20 > 300
    assert result[("second", *rows["second"]["words"][0])] == 0
    assert baselines["second"] > 342
    assert baselines["third"] - baselines["second"] < 80


def test_justified_layout_preserves_a_repeated_first_line_indent():
    rows = {}
    for line_key, paragraph, top, x0 in [
        ("p1-first", "p1", 300, 96), ("p1-next", "p1", 330, 60),
        ("p2-first", "p2", 500, 96), ("p2-next", "p2", 530, 60),
    ]:
        words = [((x0 + index * 40, top, x0 + index * 40 + 20, top + 12), text)
                 for index, text in enumerate(["The", "body", "line", "continues"])]
        rows[line_key] = {
            "paragraph": paragraph, "words": words,
            "bounds": [x0, top, x0 + 140, top + 12], "baselines": [top + 12] * 4,
        }
    baselines = {key: row["bounds"][3] for key, row in rows.items()}
    offsets = visual_converter._normalize_justified_layout_offsets(
        rows, {key: 10 for key in rows}, {"p1": 10, "p2": 10}, baselines,
        500, 842, 600, 1000, {},
    )
    first_word_x = {
        key: row["words"][0][0][0] * 500 / 600 + offsets[(key, *row["words"][0])]
        for key, row in rows.items()
    }
    assert first_word_x["p1-first"] - first_word_x["p1-next"] >= 20
    assert first_word_x["p2-first"] - first_word_x["p2-next"] >= 20


def test_contextually_clear_short_body_word_is_retained_but_stamp_noise_is_not():
    body = [
        (10, 300, 24, 320, "To", 96),
        (30, 300, 64, 320, "Whom", 95),
        (70, 300, 82, 320, "It", 55),
        (90, 300, 120, 320, "May", 96),
        (130, 300, 180, 320, "Concern", 96),
    ]
    assert [word[4] for word in visual_converter._select_editable_line_words(body, 1000)] == [
        "To", "Whom", "It", "May", "Concern",
    ]

    header = [
        (10, 40, 40, 55, "Ref.", 95),
        (45, 40, 65, 55, "No.", 94),
        (70, 40, 145, 55, "001/2026", 91),
        (160, 40, 200, 55, "seal", 50),
    ]
    assert [word[4] for word in visual_converter._select_editable_line_words(header, 1000)] == [
        "Ref.", "No.", "001/2026",
    ]


def test_header_reference_and_date_are_editable_without_fading_the_stamp_or_rules(tmp_path, monkeypatch):
    import numpy as np

    page = tmp_path / "header.png"
    image = Image.new("RGB", (1000, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.line((50, 25, 950, 25), fill=(80, 80, 80), width=2)
    draw.line((50, 70, 950, 70), fill=(80, 80, 80), width=2)
    draw.ellipse((440, 35, 560, 60), outline=(190, 25, 35), width=4)
    # Simulated printed glyph groups, kept separate from the central colored stamp.
    for x0, x1 in [(90, 115), (125, 150), (160, 230), (650, 680), (690, 780)]:
        draw.rectangle((x0, 38, x1, 56), fill=(25, 25, 25))
    image.save(page)
    data = {
        "text": ["Ref.", "No.", "001/2026", "Date:", "06/08/2023"],
        "conf": ["95"] * 5,
        "left": [90, 125, 160, 650, 690], "top": [38] * 5,
        "width": [25, 25, 70, 30, 90], "height": [18] * 5,
        "block_num": [1] * 5, "par_num": [1] * 5, "line_num": [1, 1, 1, 2, 2],
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert [text for _box, text, _color, _paragraph, _line in lines] == data["text"]
    pixels = np.asarray(cleaned)
    assert tuple(pixels[48, 500]) == (255, 255, 255)  # stamp interior stays unchanged
    assert tuple(pixels[25, 500]) == (80, 80, 80)  # upper printed rule remains unchanged
    assert tuple(pixels[70, 500]) == (80, 80, 80)  # lower printed rule remains unchanged

def test_header_metadata_rows_share_a_baseline_without_moving_source_cleanup_boxes():
    ocr_lines = {
        (1, 4, 1): {
            "bounds": [1260, 406, 1619, 444],
            "words": [((1260, 409, 1365, 444), "Date:"), ((1378, 406, 1619, 443), "06/08/2023")],
        },
        (1, 5, 1): {
            "bounds": [167, 421, 705, 463],
            "words": [((167, 428, 245, 463), "Ref."), ((260, 426, 342, 463), "No.:"),
                      ((355, 421, 705, 459), "001/CAC/86/1312")],
        },
    }

    keys, baseline = visual_converter._shared_header_metadata_baseline(ocr_lines, 2924)

    assert keys == {(1, 4, 1), (1, 5, 1)}
    assert baseline == pytest.approx(453.25)
    assert ocr_lines[(1, 4, 1)]["bounds"][1] == 406
    assert ocr_lines[(1, 5, 1)]["bounds"][1] == 421


def test_narrow_ocr_word_box_expands_left_into_an_abnormally_large_word_gap():
    words = [
        (190, 1976, 333, 2027, "(Kishan", 94),
        (402, 1984, 477, 2011, "Kumar", 93),
        (490, 1972, 650, 2016, "Keshari)", 88),
    ]

    corrected = visual_converter._correct_narrow_word_boxes(words)

    assert corrected[1][0] == 349
    assert corrected[1][2] == 477
    assert corrected[1][4] == "Kumar"


def test_cleanup_removes_clipped_leading_letters_and_positions_the_full_name_word(tmp_path, monkeypatch):
    raster = Image.new("RGB", (700, 1000), "white")
    draw = ImageDraw.Draw(raster)
    draw.rectangle((190, 600, 333, 644), fill="black")
    draw.rectangle((350, 608, 477, 635), fill="black")  # actual Kumar starts well left of OCR's K box
    draw.rectangle((490, 600, 650, 643), fill="black")
    page = tmp_path / "underboxed-name.png"
    raster.save(page)
    data = {
        "text": ["(Kishan", "Kumar", "Keshari)"], "conf": ["94", "93", "88"],
        "left": [190, 402, 490], "top": [600, 608, 600],
        "width": [143, 75, 160], "height": [45, 27, 44],
        "block_num": [1] * 3, "par_num": [1] * 3, "line_num": [1] * 3,
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    name_word = next(line for line in lines if line[1] == "Kumar")
    assert name_word[0][0] <= 349
    assert min(cleaned.getpixel((352, 620))) > 150


def test_header_reocr_uses_tight_original_coordinates_instead_of_broad_crop_boxes():
    header_words = [
        (98, 10, 155, 90, "Ref.", 93),
        (160, 10, 205, 90, "No.", 91),
        (210, 10, 420, 90, "0042/2026", 88),
    ]
    source_words = [
        (100, 40, 150, 56, "Rer.", 24),
        (162, 41, 202, 56, "No.", 31),
        (212, 39, 415, 55, "0042/2026", 12),
    ]

    mapped = visual_converter._map_header_words_to_source_boxes(header_words, source_words)

    assert [word[4] for word in mapped] == ["Ref.", "No.", "0042/2026"]
    assert all(39 <= word[1] <= 41 and 54 <= word[3] <= 56 for word in mapped)


def test_header_region_reocr_recovers_reference_and_date_hidden_by_full_page_layout(tmp_path, monkeypatch):
    page = tmp_path / "header-stamp.png"
    Image.new("RGB", (1000, 400), "white").save(page)
    primary = {
        "text": ["Ref.", "No.", "001/CAC/86/1312", "Date:", "06/08/2023"],
        "conf": ["90", "89", "14", "0", "0"],
        "left": [50, 100, 150, 600, 670], "top": [50] * 5,
        "width": [40, 40, 140, 50, 100], "height": [20] * 5,
        "block_num": [1] * 5, "par_num": [1] * 5, "line_num": [1] * 5,
    }
    enhanced_header = {
        "text": ["Ref.", "No.", "001/CAC/86/1312", "Date:", "-", "06/08/2023"],
        "conf": ["93", "91", "77", "93", "92", "96"],
        "left": [50, 100, 150, 600, 650, 670], "top": [38, 38, 38, 40, 40, 40],
        "width": [40, 40, 140, 50, 10, 100], "height": [20] * 6,
        "block_num": [1] * 6, "par_num": [1] * 6, "line_num": [1, 1, 1, 2, 2, 2],
    }
    calls = []

    def ocr(image, **kwargs):
        calls.append(kwargs.get("config"))
        return enhanced_header if kwargs.get("config") == "--psm 6" else primary

    monkeypatch.setattr(converter.pytesseract, "image_to_data", ocr)

    _cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    text = [value for _box, value, _color, _paragraph, _line in lines]
    assert calls == [None, "--psm 6"]
    assert text[:3] == ["Ref.", "No.", "001/CAC/86/1312"]
    assert text[-3:] == ["Date:", "-", "06/08/2023"]


def test_ocr_cleanup_removes_faint_grayscale_word_pixels_without_a_strong_ink_core(tmp_path, monkeypatch):
    import numpy as np

    raster = Image.new("RGB", (120, 120), "white")
    pixels = np.asarray(raster).copy()
    for x, y in [(42, 54), (43, 54), (44, 54), (42, 55), (44, 55), (42, 56), (43, 56), (44, 56)]:
        pixels[y, x] = (238, 238, 238)
    page = tmp_path / "faint-gray-word.png"
    Image.fromarray(pixels).save(page)
    data = {
        "text": ["faint"], "conf": ["95"], "left": [40], "top": [50],
        "width": [10], "height": [10], "block_num": [1], "par_num": [1], "line_num": [1],
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert [line[1] for line in lines] == ["faint"]
    assert cleaned.getpixel((43, 55))[0] > 238


def test_ocr_cleanup_inpaints_the_antialias_pixel_outside_word_bounds(tmp_path, monkeypatch):
    raster = Image.new("RGB", (200, 300), "white")
    draw = ImageDraw.Draw(raster)
    draw.rectangle((42, 152, 75, 177), fill=(60, 60, 60))
    draw.point((39, 160), fill=(130, 130, 130))  # one-pixel antialias shadow outside OCR box
    page = tmp_path / "edge-shadow.png"
    raster.save(page)
    data = {
        "text": ["BODYTEXT"], "conf": ["96"], "left": [40], "top": [150],
        "width": [40], "height": [30], "block_num": [1], "par_num": [1], "line_num": [1],
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, _lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert min(cleaned.getpixel((39, 160))) > 180
    assert cleaned.getpixel((38, 160)) == (255, 255, 255)


def test_centered_upper_page_heading_is_kept_as_original_artwork(tmp_path, monkeypatch):
    import numpy as np

    raster = Image.new("RGB", (1000, 1000), "white")
    draw = ImageDraw.Draw(raster)
    # Simulate glyphs plus an underline connected to the centered title.
    draw.rectangle((320, 300, 350, 325), fill="black")
    draw.rectangle((360, 300, 435, 325), fill="black")
    draw.rectangle((445, 300, 465, 325), fill="black")
    draw.rectangle((475, 300, 540, 325), fill="black")
    draw.rectangle((550, 300, 680, 325), fill="black")
    draw.line((320, 332, 680, 332), fill="black", width=2)
    draw.rectangle((100, 600, 160, 620), fill="black")
    page = tmp_path / "centered-heading.png"
    raster.save(page)
    data = {
        "text": [":", ":", "To", "Whom", "It", "May", "Concern", "Body"],
        "conf": ["96"] * 8,
        "left": [43, 210, 320, 360, 445, 475, 550, 100],
        "top": [300] * 7 + [600],
        "width": [4, 7, 30, 75, 20, 65, 130, 60], "height": [1, 4, 26, 26, 26, 26, 26, 26],
        "block_num": [1] * 8, "par_num": [1] * 8, "line_num": [1] * 7 + [2],
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert [text for _, text, _, _, _ in lines] == ["Body"]
    assert np.array_equal(np.asarray(cleaned.crop((310, 290, 690, 340))), np.asarray(raster.crop((310, 290, 690, 340))))
    assert cleaned.getpixel((120, 610)) != raster.getpixel((120, 610))


def test_page_artwork_preserves_letterhead_logo_stamp_signature_and_footer(tmp_path, monkeypatch):
    raster = Image.new("RGB", (200, 300), "white")
    draw = ImageDraw.Draw(raster)
    draw.rectangle((30, 20, 80, 40), fill="black")
    draw.rectangle((120, 10, 160, 30), fill=(30, 100, 190))  # logo artwork
    draw.rectangle((100, 35, 170, 50), fill="black")  # date just above body boundary
    draw.line((25, 150, 70, 150), fill=(240, 150, 90), width=2)  # colored watermark crosses the body line
    draw.rectangle((30, 140, 60, 160), fill="black")  # printed glyph occludes part of the watermark
    draw.point((29, 150), fill=(160, 160, 160))  # antialiased edge of body text
    draw.point((27, 150), fill=(170, 170, 170))  # adjacent artwork beyond the cleanup fringe
    draw.rectangle((70, 140, 95, 160), fill=(170, 170, 170))
    draw.line([(110, 185), (120, 178), (130, 192), (140, 180), (150, 190)], fill="black", width=3)  # handwritten signature
    draw.rectangle((30, 250, 80, 290), fill="black")
    page = tmp_path / "features.png"
    raster.save(page)
    data = {
        "text": ["LETTERHEAD", "12/01/2025", "BODYTEXT", "FOOTER"],
        "conf": ["95", "95", "95", "95"],
        "left": [30, 100, 30, 30], "top": [20, 35, 140, 250],
        "width": [50, 70, 65, 50], "height": [20, 15, 20, 20],
        "block_num": [1, 1, 1, 1], "par_num": [1, 1, 1, 1], "line_num": [1, 4, 2, 3],
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert [text for _, text, _, _, _ in lines] == ["12/01/2025"]  # Header date editable; colored body artwork untouched.
    assert cleaned.getpixel((40, 30)) == (0, 0, 0)  # letterhead remains unchanged
    assert cleaned.getpixel((130, 20)) == (30, 100, 190)  # logo artwork remains unchanged
    assert cleaned.getpixel((40, 260)) == (0, 0, 0)  # footer OCR is not cleaned or overlaid
    assert cleaned.getpixel((40, 280)) == (0, 0, 0)  # footer remains unchanged
    assert cleaned.getpixel((80, 150)) == (170, 170, 170)  # light watermark survives
    assert cleaned.getpixel((29, 150)) == (160, 160, 160)  # stamp-overlapped ink is left untouched
    assert cleaned.getpixel((65, 150)) == (240, 150, 90)  # colored watermark touching glyphs survives cleanup
    assert cleaned.getpixel((27, 150)) == (170, 170, 170)  # nearby non-text detail is preserved
    assert cleaned.getpixel((110, 185)) == (0, 0, 0)  # handwritten signature remains unchanged
    assert cleaned.getpixel((45, 150)) == (0, 0, 0)  # OCR overlapped a colored stamp and remains untouched
    assert min(cleaned.getpixel((110, 40))) > 150  # editable date glyph is cleaned for replacement


def test_ocr_line_layout_fits_sample_text_to_its_detected_width_and_stays_on_page():
    text = "This is to certify that Mr. Prabesh Kuikel, worked as a waiter and senior waiter in our company for four"
    dpi = 300
    image_width, image_height = round(592 * dpi / 72), round(826 * dpi / 72)
    box = tuple(round(value * dpi / 72) for value in (67.34, 215.45, 538.28, 227.22))

    x, y, width, height, font_size = visual_converter.fit_ocr_textbox(
        box, text, 592, 826, image_width, image_height
    )

    assert x == pytest.approx(67.34, abs=0.1)
    assert y == pytest.approx(215.45, abs=0.1)
    assert x + width <= 592
    assert width == pytest.approx(538.28 - 67.34, abs=0.2)
    assert font_size == pytest.approx(9.5, abs=0.05)  # modestly larger while staying close to the ~9 pt source
    assert height >= font_size


def test_ocr_word_spacing_prevents_adjacent_words_from_colliding():
    words = [((100, 10, 102, 20), "a"), ((105.4, 10, 150, 20), "commitment")]
    fitted = [(100, 0, 5.7, 12, 9.5), (105.4, 0, 50, 12, 9.5)]
    offsets = visual_converter._minimum_word_spacing_offsets(words, fitted, 200)
    assert offsets[0] == 0
    assert offsets[1] > 2
    advance = min(visual_converter._estimated_text_width_em("a") * fitted[0][4], fitted[0][2] - 0.5)
    gap = fitted[1][0] + offsets[1] - (fitted[0][0] + advance)
    assert 2.84 <= gap < 3.1


def test_ocr_corrects_an_isolated_bar_misread_as_the_pronoun_i():
    prose = [(10, 100, 14, 120, "|"), (20, 100, 60, 120, "highly"), (70, 100, 130, 120, "recommend"), (140, 100, 190, 120, "him")]
    corrected = visual_converter._correct_isolated_vertical_bar(prose)
    assert corrected[0][4] == "I"

    table = [(10, 100, 14, 120, "|"), (20, 100, 60, 120, "123"), (70, 100, 130, 120, "456")]
    assert visual_converter._correct_isolated_vertical_bar(table)[0][4] == "|"

    paragraph = [(10, 100, 14, 120, "|"), (20, 100, 60, 120, "This"), (70, 100, 130, 120, "certificate"), (140, 100, 190, 120, "stands")]
    assert [word[4] for word in visual_converter._correct_isolated_vertical_bar(paragraph)] == ["This", "certificate", "stands"]


def test_common_letter_greeting_is_left_as_source_artwork_even_when_ocr_boxes_are_off_center():
    words = [
        (168, 587, 173, 590, ";", 96),
        (360, 587, 390, 631, "To", 98),
        (400, 587, 475, 631, "Whom", 98),
        (485, 587, 520, 631, "It", 98),
        (530, 587, 600, 631, "May", 98),
        (610, 587, 928, 631, "Concern", 98),
    ]
    assert visual_converter._is_centered_heading(words, 1653, 2339)


def test_ocr_word_textbox_is_clamped_inside_all_page_edges():
    x, y, width, height, _font_size = visual_converter.fit_ocr_word_textbox(
        (900, 128, 1000, 150), "Overflow", 60, 500, 100, 1000, 150, baseline_px=150
    )
    assert x >= 0 and y >= 0
    assert x + width <= 500
    assert y + height <= 100


def test_words_on_the_same_ocr_line_share_a_common_text_baseline():
    first = visual_converter.fit_ocr_word_textbox(
        (10, 20, 40, 40), "Tall", 8.5, 300, 300, 300, 300, baseline_px=45
    )
    second = visual_converter.fit_ocr_word_textbox(
        (45, 26, 75, 40), "short", 8.5, 300, 300, 300, 300, baseline_px=45
    )
    assert first[1] == pytest.approx(second[1])


def test_ocr_line_font_uses_visible_glyph_height_without_legacy_shrink_factor():
    _x, _y, _width, _height, font_size = visual_converter.fit_ocr_textbox(
        (10, 10, 900, 20), "OK", 1000, 1000, 1000, 1000
    )
    assert font_size == pytest.approx(10.5)


def test_page_fit_preserves_edge_padding_proportions_for_mixed_source_dimensions():
    cases = [(600, 800), (1200, 500), (2200, 1000), (1000, 2500)]
    fitted = [visual_converter.fit_page_to_word_limits(width, height) for width, height in cases]
    assert fitted[0] == (600, 800)
    assert fitted[1] == (1200, 500)
    for index in (2, 3):
        assert max(fitted[index]) == pytest.approx(22 * 72)
        assert fitted[index][0] / fitted[index][1] == pytest.approx(cases[index][0] / cases[index][1])


@pytest.mark.parametrize(
    ("source_name", "adapter"),
    [("letter.pdf", None), ("letter.docx", "office"), ("scan.png", "image"), ("letter.txt", "text")],
)
def test_visual_docx_normalizes_supported_inputs_to_pdf_before_ocr(tmp_path, monkeypatch, source_name, adapter):
    source = tmp_path / source_name
    source.write_bytes(b"sample input")
    normalized_pdf = tmp_path / "normalized.pdf"
    output = tmp_path / "result.docx"
    calls = []
    visual_modes = []

    def make_pdf(input_path, out_dir, *args):
        calls.append((adapter, input_path.suffix, args))
        return normalized_pdf

    if adapter == "office":
        monkeypatch.setattr(converter, "office_convert", lambda path, out, target: make_pdf(path, out, target))
    elif adapter == "image":
        monkeypatch.setattr(converter, "image_to_pdf", lambda path, out: make_pdf(path, out))
    elif adapter == "text":
        monkeypatch.setattr(converter, "text_to_pdf", lambda path, out: make_pdf(path, out))
    monkeypatch.setattr(converter, "get_pdf_page_count", lambda *_args: 1)
    def make_visual_docx(pdf, *_args):
        visual_modes.append(_args[-1])
        return output if pdf == normalized_pdf or pdf == source else None

    monkeypatch.setattr(converter, "pdf_to_visual_docx", make_visual_docx)

    converted, metadata = converter.convert(source, tmp_path, "visual-docx", 300, "eng", False)

    assert converted == output
    assert visual_modes == [True]
    assert metadata is None
    if adapter:
        assert calls and calls[0][0] == adapter
    else:
        assert calls == []


def test_justified_visual_docx_returns_both_word_and_pdf_with_artwork_aware_mode(tmp_path, monkeypatch):
    source = tmp_path / "letter.pdf"
    source.write_bytes(b"mock source")
    word = tmp_path / "letter-justified.docx"
    pdf = tmp_path / "letter-justified.pdf"
    word.write_bytes(b"word file")
    pdf.write_bytes(b"pdf file")
    calls = []
    monkeypatch.setattr(converter, "get_pdf_page_count", lambda *_args: 1)
    monkeypatch.setattr(converter, "pdf_to_visual_docx", lambda _source, *_args: calls.append(_args[-1]) or word)
    monkeypatch.setattr(converter, "office_convert", lambda _source, _out, target: pdf if target == "pdf" else None)

    archive, metadata = converter.convert(source, tmp_path, "visual-docx-justify", 200, "eng", False)

    assert metadata is None
    assert calls == [True]
    with ZipFile(archive) as package:
        assert set(package.namelist()) == {"letter-justified.docx", "letter-justified.pdf"}
        assert package.read("letter-justified.docx") == b"word file"
        assert package.read("letter-justified.pdf") == b"pdf file"


def test_visual_docx_keeps_header_reference_and_date_as_artwork(tmp_path, monkeypatch):
    source = tmp_path / "header.pdf"
    source.write_bytes(b"mock source")
    page = tmp_path / "header.png"
    Image.new("RGB", (1000, 1000), "white").save(page)
    paragraph_key = (1, 1)
    lines = [
        ((100, 120, 250, 158), "Ref. No. 001/2026", "202020", paragraph_key, (1, 1, 1)),
        ((500, 132, 700, 170), "Date: 06/08/2023", "202020", paragraph_key, (1, 1, 2)),
    ]
    monkeypatch.setattr(visual_converter, "_clean_and_ocr_page", lambda *_args: (Image.new("RGB", (1000, 1000), "white"), lines))

    output = visual_converter.pdf_to_faithful_docx(source, [page], tmp_path, 300, "eng", page_sizes_pt=[(500, 500)])
    with ZipFile(output) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "Ref. No. 001/2026" in xml
    assert "Date: 06/08/2023" in xml

def test_visual_docx_keeps_body_text_editable_from_near_top_to_near_bottom(tmp_path, monkeypatch):
    source = tmp_path / "body.pdf"
    source.write_bytes(b"mock source")
    page = tmp_path / "body.png"
    Image.new("RGB", (1000, 1000), "white").save(page)
    lines = [
        ((100, 240, 380, 275), "Opening body text", "202020", (1, 1), (1, 1, 1)),
        ((100, 800, 390, 835), "Closing body text", "202020", (2, 1), (2, 1, 1)),
    ]
    monkeypatch.setattr(visual_converter, "_clean_and_ocr_page", lambda *_args: (Image.new("RGB", (1000, 1000), "white"), lines))

    output = visual_converter.pdf_to_faithful_docx(source, [page], tmp_path, 300, "eng", page_sizes_pt=[(500, 500)])
    with ZipFile(output) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "Opening body text" in xml
    assert "Closing body text" in xml


def test_lines_in_the_same_ocr_paragraph_share_a_consistent_font_size(tmp_path, monkeypatch):
    source = tmp_path / "paragraph.pdf"
    source.write_bytes(b"mock source")
    page = tmp_path / "paragraph.png"
    Image.new("RGB", (600, 900), "white").save(page)
    paragraph_key = (1, 1)
    lines = [
        ((80, 350, 180, 374), "First", "202020", paragraph_key, (1, 1, 1)),
        ((190, 350, 260, 374), "line", "202020", paragraph_key, (1, 1, 1)),
        ((80, 385, 200, 409), "Second", "202020", paragraph_key, (1, 1, 2)),
        ((210, 385, 280, 409), "line", "202020", paragraph_key, (1, 1, 2)),
    ]
    monkeypatch.setattr(visual_converter, "_clean_and_ocr_page", lambda *_args: (Image.new("RGB", (600, 900), "white"), lines))

    output = visual_converter.pdf_to_faithful_docx(source, [page], tmp_path, 300, "eng", page_sizes_pt=[(144, 216)])
    with ZipFile(output) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    ns = {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "v": "urn:schemas-microsoft-com:vml",
    }
    font_sizes = [node.get(f"{{{ns['w']}}}val") for node in root.findall(".//w:txbxContent//w:sz", ns)]
    assert len(font_sizes) == 4
    assert len(set(font_sizes)) == 1
    shapes = root.findall(".//v:shape", ns)
    styles = [shape.get("style") for shape in shapes if shape.get("id", "").startswith("EditableOCR")]
    assert len(styles) == 4
    vml_textboxes = root.findall(".//v:textbox", ns)
    assert len(vml_textboxes) == 4
    assert all("mso-fit-shape-to-text:t" in textbox.get("style", "") for textbox in vml_textboxes)
    assert all(textbox.find(".//w:spacing", ns).get(f"{{{ns['w']}}}line") is None for textbox in vml_textboxes)
    assert styles[0].startswith("position:absolute;margin-left:19.200pt")
    assert styles[1].startswith("position:absolute;margin-left:45.600pt")
    assert styles[2].startswith("position:absolute;margin-left:19.200pt")


def test_uppercase_heading_is_bold_as_a_line_without_adding_a_duplicate_underline(tmp_path, monkeypatch):
    source = tmp_path / "heading.pdf"
    source.write_bytes(b"mock source")
    page = tmp_path / "heading.png"
    Image.new("RGB", (600, 900), "white").save(page)
    paragraph_key = (1, 1)
    line_key = (1, 1, 1)
    words = ["TO", "WHOM", "IT", "MAY", "CONCERN"]
    lines = [
        ((80 + index * 55, 350, 125 + index * 55, 375), word, "202020", paragraph_key, line_key)
        for index, word in enumerate(words)
    ]
    monkeypatch.setattr(visual_converter, "_clean_and_ocr_page", lambda *_args: (Image.new("RGB", (600, 900), "white"), lines))

    output = visual_converter.pdf_to_faithful_docx(source, [page], tmp_path, 300, "eng", page_sizes_pt=[(144, 216)])
    with ZipFile(output) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    heading = " ".join(node.text or "" for node in root.findall(".//w:t", ns))
    assert "TO WHOM IT MAY CONCERN" in heading
    assert len(root.findall(".//w:txbxContent//w:b", ns)) == len(words)
    assert root.findall(".//w:txbxContent//w:u", ns) == []


def test_faithful_docx_keeps_each_mixed_dimension_page_full_bleed(tmp_path, monkeypatch):
    source = tmp_path / "mixed-pages.pdf"
    source.write_bytes(b"mock source")
    page_specs = [((600, 800), (600.0, 800.0)), ((1200, 500), (1200.0, 500.0)), ((600, 300), (2200.0, 1000.0))]
    pages = []
    for index, ((width, height), _) in enumerate(page_specs, start=1):
        path = tmp_path / f"mixed-{index}.png"
        Image.new("RGB", (width, height), "white").save(path)
        pages.append(path)
    monkeypatch.setattr(visual_converter, "_clean_and_ocr_page", lambda path, *_args: (Image.open(path).convert("RGB"), []))

    output = visual_converter.pdf_to_faithful_docx(
        source, pages, tmp_path, 300, "eng", page_sizes_pt=[size for _, size in page_specs]
    )
    document = WordDocument(output)
    actual = [(round(section.page_width.pt, 2), round(section.page_height.pt, 2)) for section in document.sections]
    assert actual == [(600.0, 800.0), (1200.0, 500.0), (1584.0, round(1584 * 1000 / 2200, 2))]
    with ZipFile(output) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    ns = {"wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"}
    extents = [element.attrib for element in root.findall(".//wp:anchor/wp:extent", ns)]
    assert len(extents) == 3
    assert int(extents[-1]["cx"]) / int(extents[-1]["cy"]) == pytest.approx(2.2)


def test_visual_docx_keeps_page_raster_and_separates_editable_text(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    source.write_bytes(b"not parsed by mocked renderer")
    raster_bytes = b""
    commands = []

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        nonlocal raster_bytes
        commands.append(args)
        if args[0] == "pdftoppm":
            prefix = Path(args[-1])
            page_path = Path(f"{prefix}-1.png")
            Image.new("RGB", (600, 900), "white").save(page_path, format="PNG")
            raster_bytes = page_path.read_bytes()
        return CompletedProcess(args=args, returncode=0, stdout="\f", stderr="")

    monkeypatch.setattr(converter, "run_command", fake_command)
    mocked_data = fake_ocr_data()
    mocked_data["top"] = [350] * len(mocked_data["text"])
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: mocked_data)

    output = converter.pdf_to_visual_docx(source, tmp_path, dpi=300, language="eng")
    document = WordDocument(output)

    assert output.name == "scan-editable.docx"
    assert document.sections[0].page_width == 144 * 12700
    assert document.sections[0].page_height == 216 * 12700
    with ZipFile(output) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "wp:anchor" in xml
    assert all(word in xml for word in ("OCR", "transcript", "words"))
    assert "EditableOCR" in xml
    root = ET.fromstring(xml)
    ns = {"wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing", "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    anchor = root.find(".//wp:anchor", ns)
    assert anchor.find("wp:positionH/wp:posOffset", ns).text == "0"
    assert anchor.find("wp:positionV/wp:posOffset", ns).text == "0"
    assert anchor.find("wp:extent", ns).attrib == {"cx": "1828800", "cy": "2743200"}
    page_size = root.find(".//w:sectPr/w:pgSz", ns)
    assert page_size.attrib[f"{{{ns['w']}}}w"] == "2880"
    assert page_size.attrib[f"{{{ns['w']}}}h"] == "4320"
    assert raster_bytes
    assert len(document.part.package.image_parts) == 1
    embedded = Image.open(__import__("io").BytesIO(next(iter(document.part.package.image_parts)).blob))
    assert embedded.size == (600, 900)
    assert any(command[:3] == ["pdftoppm", "-r", "300"] and "-cropbox" not in command and "-png" in command for command in commands)
