#!/usr/bin/env python3
"""
compare.py
-----------

A self-contained PDF comparison helper that:
1. Extracts text (word-by-word) from two PDF files.
2. Computes textual differences per page.
3. Highlights removed/added words inside cloned PDF copies (when PyMuPDF is installed).
4. Generates a side-by-side HTML report that embeds the highlighted PDFs.

The script can be run interactively (it will prompt for paths) or via CLI:

    python compare.py OLD.pdf NEW.pdf --output-html report.html

Dependencies (install as needed):
    PyPDF2      (text extraction)
    PyMuPDF     (optional, for visual highlights)  -> pip install pymupdf

If PyMuPDF is missing, highlighting gracefully falls back to returning the
original PDFs without annotations.
"""

from __future__ import annotations

import argparse
import difflib
import os
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

try:
    import fitz  # PyMuPDF
except Exception:  # pragma: no cover - optional dependency
    fitz = None

try:
    from PyPDF2 import PdfReader
except Exception as exc:  # pragma: no cover
    raise SystemExit(
        "PyPDF2 is required to run compare.py. Install it via 'pip install PyPDF2'."
    ) from exc


WordPage = List[str]
WordPages = List[WordPage]
DiffInfo = List[Dict[str, object]]


def extract_words_from_pdf(pdf_path: str) -> Tuple[WordPages, bytes]:
    """
    Extract words from a PDF file.

    Returns:
        tuple: (list_of_words_per_page, raw_pdf_bytes)
    """
    pdf_file = Path(pdf_path)
    if not pdf_file.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_file}")

    reader = PdfReader(str(pdf_file))
    words_per_page: WordPages = []

    for page in reader.pages:
        text = page.extract_text() or ""
        # Split on whitespace, keep simple words
        words = [w.strip() for w in text.split() if w.strip()]
        words_per_page.append(words)

    return words_per_page, pdf_file.read_bytes()


def compute_word_diffs(old_pages: WordPages, new_pages: WordPages) -> DiffInfo:
    """
    Compute word-level diffs per page using difflib.

    Returns:
        List of dicts containing page index, diff type, and the word text.
    """
    max_pages = max(len(old_pages), len(new_pages))
    diffs: DiffInfo = []

    for page_idx in range(max_pages):
        old_words = old_pages[page_idx] if page_idx < len(old_pages) else []
        new_words = new_pages[page_idx] if page_idx < len(new_pages) else []
        matcher = difflib.SequenceMatcher(None, old_words, new_words)

        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag in ("replace", "delete"):
                removed = old_words[i1:i2]
                for word in removed:
                    diffs.append({"page": page_idx, "type": "removed", "word": word})
            if tag in ("replace", "insert"):
                added = new_words[j1:j2]
                for word in added:
                    diffs.append({"page": page_idx, "type": "added", "word": word})

    return diffs


def highlight_in_pdf(
    pdf_bytes: bytes,
    word_pages: WordPages,
    diff_info: DiffInfo,
    *,
    original: bool,
) -> bytes:
    """
    Highlight differences inside a PDF using PyMuPDF.

    Args:
        pdf_bytes: Original PDF bytes.
        word_pages: Word tokens per page (unused but available for custom logic).
        diff_info: Diff metadata from compute_word_diffs.
        original: True -> highlight removed words, False -> highlight additions.

    Returns:
        Bytes of the highlighted PDF. Falls back to original bytes if PyMuPDF
        isn't installed.
    """
    if fitz is None:
        return pdf_bytes

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")

    target_type = "removed" if original else "added"
    highlight_color = (1, 0, 0) if original else (0, 0.6, 0)

    for entry in diff_info:
        if entry["type"] != target_type:
            continue
        page_idx = int(entry["page"])
        if page_idx >= len(doc):
            continue
        word = str(entry["word"]).strip()
        if not word:
            continue

        page = doc[page_idx]
        for rect in page.search_for(word, hit_max=16):
            annot = page.add_highlight_annot(rect)
            annot.set_colors(stroke=highlight_color)
            annot.update()

    return doc.tobytes()


def generate_html_report(
    old_pdf: str,
    new_pdf: str,
    highlighted_old: str,
    highlighted_new: str,
    output_html: str,
) -> None:
    """
    Produce a lightweight HTML report referencing the highlighted PDFs.
    """
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <title>PDF Comparison Report</title>
    <style>
        body {{
            font-family: Arial, sans-serif;
            background: #fafafa;
            margin: 0;
            padding: 1rem;
        }}
        h1 {{
            text-align: center;
        }}
        .meta {{
            text-align: center;
            margin-bottom: 1.5rem;
        }}
        .pf-container {{
            display: flex;
            gap: 1rem;
            flex-wrap: wrap;
        }}
        .pf-container iframe {{
            flex: 1 1 48%;
            min-height: 80vh;
            border: 1px solid #ddd;
            background: #fff;
        }}
        footer {{
            margin-top: 1rem;
            text-align: center;
            font-size: 0.9rem;
            color: #555;
        }}
    </style>
</head>
<body>
    <h1>PDF Comparison Report</h1>
    <div class="meta">
        <div><strong>Old PDF:</strong> {old_pdf}</div>
        <div><strong>New PDF:</strong> {new_pdf}</div>
    </div>
    <div class="pf-container">
        <iframe src="{highlighted_old}" title="Old PDF with differences"></iframe>
        <iframe src="{highlighted_new}" title="New PDF with differences"></iframe>
    </div>
    <footer>Generated by compare.py</footer>
</body>
</html>
"""
    with open(output_html, "w", encoding="utf-8") as fh:
        fh.write(html)


def save_bytes_to_pdf(pdf_bytes: bytes, output_path: str) -> str:
    Path(output_path).write_bytes(pdf_bytes)
    return output_path


def run_comparison(old_pdf: str, new_pdf: str, output_html: str) -> str:
    """
    Run the full comparison pipeline and return the HTML path.
    """
    words_pages1, pdf_bytes1 = extract_words_from_pdf(old_pdf)
    words_pages2, pdf_bytes2 = extract_words_from_pdf(new_pdf)

    if not words_pages1 or not words_pages2:
        raise RuntimeError("Failed to extract text from one or both PDFs.")

    diff_info = compute_word_diffs(words_pages1, words_pages2)

    print(f"Found {len(diff_info)} differing word fragments.")

    print("Highlighting differences (if PyMuPDF available)...")
    highlighted_pdf1 = highlight_in_pdf(pdf_bytes1, words_pages1, diff_info, original=True)
    highlighted_pdf2 = highlight_in_pdf(pdf_bytes2, words_pages2, diff_info, original=False)

    output_dir = Path(output_html).parent if Path(output_html).parent != Path("") else Path(".")
    highlighted_pdf1_path = output_dir / "highlighted_1.pdf"
    highlighted_pdf2_path = output_dir / "highlighted_2.pdf"

    save_bytes_to_pdf(highlighted_pdf1, str(highlighted_pdf1_path))
    save_bytes_to_pdf(highlighted_pdf2, str(highlighted_pdf2_path))

    print(f"Highlighted PDFs saved: {highlighted_pdf1_path}, {highlighted_pdf2_path}")

    generate_html_report(
        old_pdf,
        new_pdf,
        highlighted_pdf1_path.name,
        highlighted_pdf2_path.name,
        output_html,
    )

    return output_html


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compare two PDFs and highlight differences.")
    parser.add_argument("old_pdf", nargs="?", help="Path to the old/original PDF.")
    parser.add_argument("new_pdf", nargs="?", help="Path to the new/updated PDF.")
    parser.add_argument(
        "--output-html",
        default="pdf_compare_report.html",
        help="Filename for the generated HTML report.",
    )
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()

    old_pdf = args.old_pdf or input("Enter path to old PDF: ").strip()
    new_pdf = args.new_pdf or input("Enter path to new PDF: ").strip()
    output_html = args.output_html or input(
        "Enter output HTML filename (default: pdf_compare_report.html): "
    ).strip()
    output_html = output_html or "pdf_compare_report.html"

    if not os.path.isfile(old_pdf):
        print(f"File not found: {old_pdf}")
        return
    if not os.path.isfile(new_pdf):
        print(f"File not found: {new_pdf}")
        return

    print("Extracting words from PDFs...")
    try:
        report_path = run_comparison(old_pdf, new_pdf, output_html)
    except Exception as exc:
        print(f"Error while generating comparison: {exc}")
        return

    print(f"Report generated: {report_path}")
    print("Done!")


if __name__ == "__main__":
    main()
