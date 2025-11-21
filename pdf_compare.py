from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Sequence, Tuple

import fitz  # PyMuPDF

Color = Tuple[float, float, float]
ColorPair = Tuple[Color, Color]

DEFAULT_COLOR_MAP: Mapping[str, ColorPair] = {
    "deleted": ((1.0, 0.64, 0.84), (0.8, 0.2, 0.2)),
    "removed": ((1.0, 0.64, 0.84), (0.8, 0.2, 0.2)),
    "added": ((0.4, 1.0, 0.4), (0.2, 0.8, 0.2)),
    "inserted": ((0.4, 1.0, 0.4), (0.2, 0.8, 0.2)),
    "modified": ((1.0, 0.95, 0.4), (0.9, 0.7, 0.2)),
    "changed": ((1.0, 0.95, 0.4), (0.9, 0.7, 0.2)),
}

ORIGINAL_TARGETS = {"original", "old", "source", "before", "left"}
NEW_TARGETS = {"new", "updated", "after", "revised", "right", "target"}
NEUTRAL_TARGETS = {"both", "either", "all", "any"}

POPUP_VERTICAL_OFFSET = 5.0


def highlight_in_pdf(
    pdf_bytes: bytes,
    words_pages: List[List[Dict]],
    diff_info: List[Dict],
    original: bool = True,
) -> bytes:
    """
    Annotate a PDF with highlight and popup annotations using diff metadata.

    Args:
        pdf_bytes: Binary content of the PDF to annotate.
        words_pages: A list per page containing word dictionaries with at least a
            ``rect`` key describing the bounding box (x0, y0, x1, y1). If a word
            carries ``global_index`` (or ``index``/``idx``), that value will be
            used instead of the running counter.
        diff_info: A list of dictionaries describing which word indices should be
            annotated. Each item is expected to provide an ``index`` (or
            ``original_index`` / ``new_index``) along with a ``type`` and
            ``comment``.
        original: When True, use the index information meant for the original
            (left) document. When False, use new/updated document indices.

    Returns:
        The annotated PDF as bytes.
    """

    if not isinstance(pdf_bytes, (bytes, bytearray)):
        raise TypeError("pdf_bytes must be bytes-like")

    if not pdf_bytes:
        return b""

    index_to_diff = _build_index_to_diff(diff_info, original=original)
    if not index_to_diff:
        # Nothing to annotate; return the incoming bytes unchanged.
        return bytes(pdf_bytes)

    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise ValueError("Unable to open PDF bytes") from exc

    try:
        total_pages = min(doc.page_count, len(words_pages))
        global_word_index = 1

        for page_number in range(total_pages):
            page = doc.load_page(page_number)
            page_words = words_pages[page_number] or []

            for word in page_words:
                rect = _rect_from_word(word)
                if rect is None or rect.is_empty:
                    global_word_index += 1
                    continue

                word_index = _resolve_word_index(word, global_word_index)
                global_word_index = max(global_word_index, word_index + 1)

                entries = index_to_diff.get(word_index)
                if not entries:
                    continue

                highlight_type = (entries[0].get("type") or "modified").lower()
                fill_color, border_color = _color_for_type(highlight_type)
                comment_text = _compose_comment(entries, highlight_type)

                _add_highlight_with_popup(
                    page=page,
                    rect=rect,
                    highlight_type=highlight_type,
                    comment_text=comment_text,
                    fill_color=fill_color,
                    border_color=border_color,
                )
    finally:
        pdf_bytes_out = doc.tobytes()
        doc.close()

    return pdf_bytes_out


def generate_html_report(
    old_pdf_path: str,
    new_pdf_path: str,
    highlighted_pdf1_path: str,
    highlighted_pdf2_path: str,
    output_html: str = "pdf_compare_report.html",
) -> str:
    """
    Build a side-by-side HTML report that embeds the highlighted PDFs.

    Args:
        old_pdf_path: Path to the original/source PDF.
        new_pdf_path: Path to the updated/target PDF.
        highlighted_pdf1_path: Path to the highlighted original PDF.
        highlighted_pdf2_path: Path to the highlighted updated PDF.
        output_html: Destination HTML file path.

    Returns:
        The path to the generated HTML file.
    """

    output_path = Path(output_html)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    rel = lambda target: _safe_relpath(target, start=output_path.parent)

    pdf1_name = os.path.basename(old_pdf_path)
    pdf2_name = os.path.basename(new_pdf_path)

    highlighted1_src = rel(highlighted_pdf1_path)
    highlighted2_src = rel(highlighted_pdf2_path)

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8" />
    <title>PDF Compare Report</title>
    <style>
        body {{
            font-family: Arial, sans-serif;
            margin: 0;
            padding: 1rem;
            background-color: #f4f4f4;
        }}
        h1 {{
            margin-bottom: 0.25rem;
        }}
        .summary {{
            margin-bottom: 1rem;
            padding: 1rem;
            background-color: #fff;
            border-radius: 8px;
            box-shadow: 0 1px 3px rgba(0, 0, 0, 0.1);
        }}
        .pdf-container {{
            display: flex;
            gap: 1rem;
            flex-wrap: wrap;
        }}
        .pdf-column {{
            flex: 1 1 480px;
            background-color: #fff;
            border-radius: 8px;
            padding: 0.5rem;
            box-shadow: 0 1px 3px rgba(0, 0, 0, 0.1);
        }}
        .pdf-column h2 {{
            font-size: 1rem;
            margin: 0.5rem 0;
        }}
        embed {{
            width: 100%;
            height: 80vh;
            border: 1px solid #ddd;
            border-radius: 4px;
        }}
        .legend {{
            margin-top: 1rem;
            padding: 0.5rem 1rem;
            background-color: #fff;
            border-radius: 8px;
            box-shadow: 0 1px 3px rgba(0,0,0,0.1);
        }}
        .legend-item {{
            display: flex;
            align-items: center;
            gap: 0.5rem;
            margin-bottom: 0.25rem;
        }}
        .swatch {{
            width: 18px;
            height: 18px;
            border-radius: 4px;
            border: 1px solid #999;
        }}
    </style>
</head>
<body>
    <header>
        <h1>PDF Comparison Report</h1>
        <p>Comparing <strong>{pdf1_name}</strong> with <strong>{pdf2_name}</strong></p>
    </header>
    <section class="summary">
        <p><strong>Original:</strong> {old_pdf_path}</p>
        <p><strong>Updated:</strong> {new_pdf_path}</p>
        <p><strong>Generated:</strong> {output_path}</p>
    </section>
    <section class="pdf-container">
        <div class="pdf-column">
            <h2>Original (annotated)</h2>
            <embed src="{highlighted1_src}" type="application/pdf" />
        </div>
        <div class="pdf-column">
            <h2>Updated (annotated)</h2>
            <embed src="{highlighted2_src}" type="application/pdf" />
        </div>
    </section>
    <section class="legend">
        <h3>Legend</h3>
        <div class="legend-item">
            <span class="swatch" style="background-color: rgb(255,163,214); border-color: rgb(204,51,51);"></span>
            <span>Deleted / Removed</span>
        </div>
        <div class="legend-item">
            <span class="swatch" style="background-color: rgb(102,255,102); border-color: rgb(51,204,51);"></span>
            <span>Added / Inserted</span>
        </div>
        <div class="legend-item">
            <span class="swatch" style="background-color: rgb(255,242,102); border-color: rgb(230,179,51);"></span>
            <span>Modified / Changed</span>
        </div>
    </section>
</body>
</html>
"""

    output_path.write_text(html_content, encoding="utf-8")
    return str(output_path)


def _build_index_to_diff(
    diff_info: Iterable[Dict], original: bool
) -> Dict[int, List[Dict]]:
    mapping: Dict[int, List[Dict]] = {}
    for entry in diff_info or []:
        if not isinstance(entry, Mapping):
            continue
        if not _entry_targets_document(entry, original):
            continue

        for idx in _extract_indices(entry, original):
            if idx is None:
                continue
            try:
                idx_int = int(idx)
            except (TypeError, ValueError):
                continue
            mapping.setdefault(idx_int, []).append(entry)
    return mapping


def _extract_indices(entry: Mapping, original: bool) -> List[int]:
    ordered_keys = (
        ["original_indices", "original_index"]
        if original
        else ["new_indices", "new_index"]
    )
    ordered_keys.extend(["indices", "index"])

    indices: List[int] = []
    for key in ordered_keys:
        if key not in entry:
            continue
        value = entry.get(key)
        if value is None:
            continue
        if isinstance(value, (list, tuple, set)):
            indices.extend(int(v) for v in value if _is_int_like(v))
        elif _is_int_like(value):
            indices.append(int(value))
        # use the most specific key that was populated
        if indices:
            break
    return indices


def _entry_targets_document(entry: Mapping, original: bool) -> bool:
    target = entry.get("target") or entry.get("document") or entry.get("applies_to")
    if not target:
        return True
    target_str = str(target).lower()
    if target_str in NEUTRAL_TARGETS:
        return True
    if original and target_str in ORIGINAL_TARGETS:
        return True
    if not original and target_str in NEW_TARGETS:
        return True
    # If the target name is unrecognised, treat it as applicable.
    return target_str not in (ORIGINAL_TARGETS | NEW_TARGETS)


def _rect_from_word(word: Mapping) -> fitz.Rect | None:
    rect_like = word.get("rect") if isinstance(word, Mapping) else None
    if rect_like is None:
        return None
    if isinstance(rect_like, fitz.Rect):
        return rect_like
    if isinstance(rect_like, (list, tuple)) and len(rect_like) == 4:
        return fitz.Rect(*rect_like)
    if isinstance(rect_like, Mapping):
        coords = [rect_like.get(key) for key in ("x0", "y0", "x1", "y1")]
        if any(value is None for value in coords):
            return None
        return fitz.Rect(*coords)
    return None


def _resolve_word_index(word: Mapping, fallback_index: int) -> int:
    for key in ("global_index", "index", "idx", "word_index"):
        if key in word:
            candidate = word.get(key)
            if _is_int_like(candidate):
                return int(candidate)
    return fallback_index


def _color_for_type(highlight_type: str) -> ColorPair:
    normalized = (highlight_type or "modified").lower()
    return DEFAULT_COLOR_MAP.get(normalized, DEFAULT_COLOR_MAP["modified"])


def _compose_comment(entries: Sequence[Mapping], highlight_type: str) -> str:
    comments: List[str] = []
    for entry in entries:
        comment = entry.get("comment") or entry.get("description")
        if comment:
            comments.append(str(comment))
    if comments:
        return "\n\n".join(dict.fromkeys(comments))
    return (highlight_type or "modified").title()


def _add_highlight_with_popup(
    page: fitz.Page,
    rect: fitz.Rect,
    highlight_type: str,
    comment_text: str,
    fill_color: Color,
    border_color: Color,
) -> None:
    highlight = page.add_highlight_annot(rect)
    highlight.set_colors(stroke=border_color, fill=fill_color)
    highlight.set_info(
        content=comment_text,
        title=(highlight_type or "modified").upper(),
    )
    highlight.update()

    popup_point = fitz.Point(rect.x0, rect.y0 - POPUP_VERTICAL_OFFSET)
    annot = page.add_text_annot(popup_point, comment_text)
    annot.set_info(
        content=comment_text,
        title=(highlight_type or "modified").upper(),
    )
    annot.set_colors(stroke=border_color)
    annot.set_open(False)
    annot.update()


def _safe_relpath(target: str | os.PathLike, start: Path) -> str:
    try:
        return os.path.relpath(os.fspath(target), start=os.fspath(start))
    except (ValueError, OSError):
        return os.fspath(target)


def _is_int_like(value) -> bool:
    try:
        int(value)
        return True
    except (TypeError, ValueError):
        return False


__all__ = ["highlight_in_pdf", "generate_html_report"]
