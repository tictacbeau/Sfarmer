#!/usr/bin/env python3
"""
State Farm Remittance PDF Reformatter

Reformats State Farm EFT remittance PDFs into a compact multi-column portrait layout.
Header is rebuilt as compact text. Column count auto-fits to content width.
Multiple input PDFs are sorted by payment total (descending) and combined.

Usage:
    python3 reformat.py input1.pdf [input2.pdf ...] -o output.pdf
    python3 reformat.py -d /folder/of/pdfs -o output.pdf [-c COLS]

Requires: pymupdf, pytesseract, pillow, tesseract-ocr (system)
"""

import fitz
import re
import sys
import os
import io
import argparse
from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# ── Bundled-binary support (PyInstaller --onefile) ────────────────────────────
# When frozen, sys._MEIPASS points to the temp extraction dir.
# We ship the tesseract binary + tessdata inside a "tesseract/" sub-folder.
if getattr(sys, "frozen", False):
    _bundle = sys._MEIPASS
    _tess_bin = os.path.join(_bundle, "tesseract", "tesseract")
    _tess_data = os.path.join(_bundle, "tesseract", "tessdata")
    if os.path.isfile(_tess_bin):
        os.environ["TESSDATA_PREFIX"] = _tess_data
        os.environ["PATH"] = os.path.join(_bundle, "tesseract") + os.pathsep + os.environ.get("PATH", "")

try:
    import pytesseract
    from PIL import Image
    # Point pytesseract at the bundled binary when frozen
    if getattr(sys, "frozen", False) and os.path.isfile(_tess_bin):
        pytesseract.pytesseract.tesseract_cmd = _tess_bin
    _HAVE_OCR = True
except ImportError:
    _HAVE_OCR = False


# ── Page geometry ─────────────────────────────────────────────────────────────
PAGE_W   = 612.0
PAGE_H   = 792.0
MARGIN_H = 18.0
MARGIN_V = 14.0

COL_GAP  = 5.0
BOX_GAP  = 4.0
BOX_PAD  = 4.0

# MIN_COL_INNER: minimum inner content width per column (allows wrapping on long names)
MIN_COL_INNER = 105.0

FONT       = "helv"
FONT_SIZE  = 7.5

# Empirically measured line spacing for Helvetica 7.5pt in PyMuPDF (baseline-to-baseline)
LINE_H     = FONT_SIZE * 1.48   # ≈ 11.1 pt
LINE_PAD   = 2.0                # extra pt so the descender of the last line fits in its rect

HEADER_FONT_SIZE  = 8.5
HEADER_LINE_H     = HEADER_FONT_SIZE * 1.48
HEADER_LINE_PAD   = 2.0
HEADER_BOTTOM_GAP = 6.0   # space between header block and first invoice row

BOX_BG     = (0.96, 0.96, 0.98)
BOX_BORDER = (0.58, 0.58, 0.72)
BORDER_W   = 0.4
HDR_RULE   = (0.50, 0.50, 0.65)   # colour of the separator rule under the header

OCR_SCALE  = 2.0
OCR_CONFIG = "--psm 6"


# ── Field definitions ─────────────────────────────────────────────────────────

OUTPUT_LABELS = {
    "billing_ref":   "Billing Ref #:",
    "invoice_date":  "Invoice Date:",
    "named_insured": "Insured:",
    "claim_number":  "Claim #:",
    "contact_name":  "Contact:",
    "contact_phone": "Phone:",
    "submitted":     "Submitted:",
    "adjusted":      "Adjusted:",
    "paid":          "Paid:",
    "comment":       "Comment:",
}

FIELD_ORDER = [
    "billing_ref", "invoice_date", "named_insured", "claim_number",
    "contact_name", "contact_phone", "submitted", "adjusted", "paid", "comment",
]

SOURCE_LABELS: List[Tuple[str, str]] = [
    ("billing reference number:", "billing_ref"),
    ("invoice date:",             "invoice_date"),
    ("named insured:",            "named_insured"),
    ("claim number:",             "claim_number"),
    ("contact name:",             "contact_name"),
    ("contact phone number:",     "contact_phone"),
    ("submitted amount:",         "submitted"),
    ("adjusted amount:",          "adjusted"),
    ("paid amount:",              "paid"),
    ("comment:",                  "comment"),
]


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class Invoice:
    billing_ref:   str = ""
    invoice_date:  str = ""
    named_insured: str = ""
    claim_number:  str = ""
    contact_name:  str = ""
    contact_phone: str = ""
    submitted:     str = ""
    adjusted:      str = ""
    paid:          str = ""
    comment:       str = ""


@dataclass
class SourceDoc:
    path:          str           = ""
    payment_total: float         = 0.0
    header_lines:  List[str]     = field(default_factory=list)
    invoices:      List[Invoice] = field(default_factory=list)


# ── OCR extraction ────────────────────────────────────────────────────────────

def _page_to_pil(page: fitz.Page, scale: float = OCR_SCALE) -> "Image.Image":
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    return Image.open(io.BytesIO(pix.tobytes("png")))


def _ocr_page_lines(page: fitz.Page) -> List[str]:
    img  = _page_to_pil(page)
    text = pytesseract.image_to_string(img, config=OCR_CONFIG)
    return [ln.strip() for ln in text.split("\n") if ln.strip()]


# ── Line normalisation ────────────────────────────────────────────────────────
#
# "Print to PDF" from a two-column web form produces artefacts where
# Tesseract reads the label and value across the two columns:
#
#   "Billing Reference 4729059F"  +  "Number:"
#   "Contact phone 8442928615"    +  "number:"
#   "Submitted $720"              +  "amount:"
#   "Payment"                     +  "Total: $22580"
#
# Collapse each pair back into a single canonical "Label: value" line.

_TWO_PART = [
    (re.compile(r"^Billing\s+Reference\s+(.*)", re.I),
     re.compile(r"^Number\s*:?$",               re.I),
     "Billing Reference Number:"),

    (re.compile(r"^Contact\s+[Pp]hone\s+(.*)",  re.I),
     re.compile(r"^number\s*:?$",               re.I),
     "Contact phone number:"),

    (re.compile(r"^Submitted\s+(.*)",            re.I),
     re.compile(r"^amount\s*:?$",               re.I),
     "Submitted amount:"),

    (re.compile(r"^Payment$",                    re.I),
     re.compile(r"^Total\s*:",                   re.I),
     None),   # None → join with a space
]


def _normalise_lines(raw: List[str]) -> List[str]:
    out: List[str] = []
    i = 0
    while i < len(raw):
        line = raw[i]
        merged = False
        if i + 1 < len(raw):
            nxt = raw[i + 1]
            for first_re, second_re, merged_label in _TWO_PART:
                m1 = first_re.match(line)
                m2 = second_re.match(nxt)
                if m1 and m2:
                    if merged_label is None:
                        out.append(line + " " + nxt)
                    else:
                        val = m1.group(1).strip()
                        out.append(f"{merged_label} {val}" if val else merged_label)
                    i += 2
                    merged = True
                    break
        if not merged:
            out.append(line)
            i += 1
    return out


# ── Header line cleaning ──────────────────────────────────────────────────────

def _clean_header_lines(raw_header: List[str]) -> List[str]:
    """Filter OCR garbage from the header section and return meaningful lines."""
    out = []
    skip_next_if = re.compile(r"^number\s*:?$", re.I)   # dangling "number:" label
    for line in raw_header:
        # Skip very short or symbol-only lines
        alphanum = re.sub(r"\s", "", line)
        if len(alphanum) < 3:
            continue
        if not re.search(r"[A-Za-z0-9]", line):
            continue
        # Skip obvious logo-OCR garbage (e.g. "Asta )", "|", etc.)
        if re.match(r"^[^A-Za-z0-9]*$", line):
            continue
        if re.match(r"^\W{0,3}[A-Z][a-z]{1,3}[^a-zA-Z]", line) and len(line) < 8:
            continue
        # Skip dangling "number:" in header (already collapsed in body)
        if skip_next_if.match(line):
            continue
        # Strip leading digit/garbage prefix (e.g. "7 Not Archived" → "Not Archived")
        line = re.sub(r"^[\d\W]+(?=[A-Z])", "", line).strip()
        if line:
            out.append(line)
    return out


# ── Invoice parsing ───────────────────────────────────────────────────────────

def _split_header_and_body(lines: List[str]) -> Tuple[List[str], List[str]]:
    """Split normalised lines into (header_lines, body_lines)."""
    for i, line in enumerate(lines):
        if re.match(r"billing\s+reference\s+number\s*:", line, re.I):
            return lines[:i], lines[i:]
    return lines, []


def _parse_invoices(lines: List[str]) -> Tuple[List[Invoice], float]:
    """Parse body lines into (invoices, payment_total)."""
    invoices: List[Invoice] = []
    payment_total = 0.0
    current: Optional[Invoice] = None
    cur_field: Optional[str]   = None

    for line in lines:
        lo = line.lower()

        m = re.match(r"payment\s+total\s*:\s*\$?([\d,]+\.?\d*)", lo)
        if m:
            payment_total = float(m.group(1).replace(",", ""))
            if current:
                invoices.append(current)
                current = None
            break

        m = re.match(r"billing\s+reference\s+number\s*:\s*(.*)", lo)
        if m:
            if current:
                invoices.append(current)
            current   = Invoice()
            cur_field = "billing_ref"
            val = line[m.start(1):].strip()
            if val:
                current.billing_ref = val
                cur_field = None
            continue

        if current is None:
            continue

        matched = False
        for label_lo, field_name in SOURCE_LABELS:
            if field_name == "billing_ref":
                continue
            if lo == label_lo:
                cur_field = field_name
                matched   = True
                break
            if lo.startswith(label_lo):
                val = line[len(label_lo):].strip()
                old = getattr(current, field_name)
                setattr(current, field_name, (old + " " + val).strip() if old else val)
                cur_field = field_name
                matched   = True
                break

        if matched:
            continue

        if cur_field:
            old = getattr(current, cur_field, "")
            setattr(current, cur_field, (old + " " + line).strip() if old else line)

    if current:
        invoices.append(current)

    return invoices, payment_total


# ── Document loading ──────────────────────────────────────────────────────────

def _get_lines_fitz(fdoc: fitz.Document) -> List[str]:
    lines = []
    for page in fdoc:
        for ln in page.get_text("text").split("\n"):
            s = ln.strip()
            if s:
                lines.append(s)
    return lines


def load_source_doc(pdf_path: str) -> Optional[SourceDoc]:
    try:
        fdoc = fitz.open(pdf_path)
    except Exception as exc:
        print(f"  Error opening {pdf_path}: {exc}", file=sys.stderr)
        return None

    doc = SourceDoc(path=pdf_path)

    native = _get_lines_fitz(fdoc)
    if native:
        all_lines = native
    else:
        if not _HAVE_OCR:
            print("  Error: OCR required but pytesseract/Pillow not installed.",
                  file=sys.stderr)
            fdoc.close()
            return None
        raw: List[str] = []
        for page in fdoc:
            raw.extend(_ocr_page_lines(page))
        all_lines = _normalise_lines(raw)

    fdoc.close()

    hdr_raw, body = _split_header_and_body(all_lines)
    doc.header_lines = _clean_header_lines(hdr_raw)
    doc.invoices, doc.payment_total = _parse_invoices(body)
    return doc


# ── Column geometry ───────────────────────────────────────────────────────────

def _natural_line_width(text: str) -> float:
    """Width of text rendered as a single unwrapped line."""
    return fitz.get_text_length(text, fontname=FONT, fontsize=FONT_SIZE)


def compute_col_geometry(
    all_invoices: List[Invoice],
    forced_cols: Optional[int] = None,
) -> Tuple[int, float]:
    """
    Return (num_cols, col_w) that best fit the content.
    forced_cols overrides auto-calculation when provided.
    """
    avail = PAGE_W - 2 * MARGIN_H

    if forced_cols:
        col_w = (avail - (forced_cols - 1) * COL_GAP) / forced_cols
        return forced_cols, col_w

    # Measure the widest single line across all invoices
    max_natural = MIN_COL_INNER
    for inv in all_invoices:
        for fn in FIELD_ORDER:
            val = getattr(inv, fn, "")
            if val:
                w = _natural_line_width(f"{OUTPUT_LABELS[fn]} {val}")
                if w > max_natural:
                    max_natural = w

    # Minimum box width = content + padding; aim for content to fill ~90% of box
    min_box_w = max_natural + 2 * BOX_PAD
    # How many such columns fit?
    num_cols = max(1, int((avail + COL_GAP) / (min_box_w + COL_GAP)))
    col_w    = (avail - (num_cols - 1) * COL_GAP) / num_cols
    return num_cols, col_w


# ── Height estimation ─────────────────────────────────────────────────────────

def _wrap_line_count(text: str, max_w: float) -> int:
    if not text:
        return 0
    sp_w  = fitz.get_text_length(" ", fontname=FONT, fontsize=FONT_SIZE)
    words = text.split()
    lines = 1
    cur_w = 0.0
    for word in words:
        w = fitz.get_text_length(word, fontname=FONT, fontsize=FONT_SIZE)
        if cur_w > 0 and cur_w + sp_w + w > max_w:
            lines += 1
            cur_w  = w
        else:
            cur_w += (sp_w if cur_w > 0 else 0) + w
    return lines


def invoice_box_height(inv: Invoice, col_w: float) -> float:
    inner_w = col_w - 2 * BOX_PAD
    total   = 0
    for fn in FIELD_ORDER:
        val = getattr(inv, fn, "")
        if val:
            total += _wrap_line_count(f"{OUTPUT_LABELS[fn]} {val}", inner_w)
    return (total * LINE_H + LINE_PAD + 2 * BOX_PAD) if total > 0 else 0.0


# ── Rendering ─────────────────────────────────────────────────────────────────

def render_header(page: fitz.Page, lines: List[str], payment_total: float) -> float:
    """
    Draw compact header text block.  Returns the y coordinate just below the block.
    Always renders "State Farm" as a prominent branded first line.
    """
    x0 = MARGIN_H
    x1 = PAGE_W - MARGIN_H
    y  = MARGIN_V

    # ── "State Farm" brand line (always present) ──────────────────────────
    SF_SIZE = 11.0
    sf_lh   = SF_SIZE * 1.48
    sf_pad = max(HEADER_LINE_PAD, SF_SIZE * 0.22)   # enough for descender at this size
    page.insert_textbox(
        fitz.Rect(x0, y, x1 * 0.55, y + sf_lh + sf_pad),
        "State Farm",
        fontname="hebo",          # Helvetica Bold
        fontsize=SF_SIZE,
        color=(0.75, 0.0, 0.0),   # State Farm red
        align=fitz.TEXT_ALIGN_LEFT,
    )
    y += sf_lh

    # ── Remaining header lines (Payment Details, remittance info, etc.) ───
    for line in lines:
        # Skip "State Farm" if OCR happened to capture it cleanly
        if re.match(r"state\s+farm", line, re.I):
            continue
        sz   = HEADER_FONT_SIZE
        lh   = sz * 1.48
        rect = fitz.Rect(x0, y, x1, y + lh + HEADER_LINE_PAD)
        page.insert_textbox(
            rect, line,
            fontname=FONT, fontsize=sz,
            color=(0.1, 0.1, 0.3),
            align=fitz.TEXT_ALIGN_LEFT,
        )
        y += lh

    # ── Payment total (right-aligned, on the "State Farm" baseline) ───────
    if payment_total > 0:
        total_text = f"Payment Total: ${payment_total:,.2f}"
        page.insert_textbox(
            fitz.Rect(x1 * 0.58, MARGIN_V,
                      x1, MARGIN_V + sf_lh + sf_pad),
            total_text,
            fontname="hebo", fontsize=SF_SIZE,
            color=(0.0, 0.35, 0.0),
            align=fitz.TEXT_ALIGN_RIGHT,
        )

    y += HEADER_LINE_PAD + 3
    # Separator rule
    page.draw_line(fitz.Point(x0, y), fitz.Point(x1, y),
                   color=HDR_RULE, width=0.8)
    y += HEADER_BOTTOM_GAP
    return y


def render_invoice(page: fitz.Page, inv: Invoice,
                   rect: fitz.Rect, col_w: float) -> None:
    """Draw one invoice box inside rect."""
    page.draw_rect(rect, color=BOX_BORDER, fill=BOX_BG, width=BORDER_W)

    x0    = rect.x0 + BOX_PAD
    x1    = rect.x1 - BOX_PAD
    iw    = x1 - x0
    y     = rect.y0 + BOX_PAD
    y_max = rect.y1 - BOX_PAD

    for fn in FIELD_ORDER:
        val = getattr(inv, fn, "")
        if not val:
            continue
        text    = f"{OUTPUT_LABELS[fn]} {val}"
        n_lines = _wrap_line_count(text, iw)
        tb_h    = n_lines * LINE_H + LINE_PAD
        if y + tb_h > y_max + LINE_PAD:
            break
        page.insert_textbox(
            fitz.Rect(x0, y, x1, y + tb_h),
            text,
            fontname=FONT, fontsize=FONT_SIZE,
            color=(0.0, 0.0, 0.0),
            align=fitz.TEXT_ALIGN_LEFT,
        )
        y += n_lines * LINE_H


# ── Output builder ────────────────────────────────────────────────────────────

def build_output(docs: List[SourceDoc], out_path: str,
                 forced_cols: Optional[int] = None) -> None:
    all_invoices = [inv for doc in docs for inv in doc.invoices]
    num_cols, col_w = compute_col_geometry(all_invoices, forced_cols)

    avail_w = PAGE_W - 2 * MARGIN_H
    col_x   = [MARGIN_H + i * (col_w + COL_GAP) for i in range(num_cols)]

    out = fitz.open()

    for doc in docs:
        page = out.new_page(width=PAGE_W, height=PAGE_H)

        body_top = render_header(page, doc.header_lines, doc.payment_total)
        body_bottom = PAGE_H - MARGIN_V
        cur_page    = page
        y = body_top

        # ── Row-major fill: group invoices into rows of num_cols ──────────
        rows = [doc.invoices[i:i + num_cols]
                for i in range(0, len(doc.invoices), num_cols)]

        for row in rows:
            row_h = max(invoice_box_height(inv, col_w) for inv in row)
            if row_h <= 0:
                continue

            # New page if this row doesn't fit
            if y + row_h > body_bottom:
                cur_page = out.new_page(width=PAGE_W, height=PAGE_H)
                y        = MARGIN_V
                body_bottom = PAGE_H - MARGIN_V

            for col_idx, inv in enumerate(row):
                cx = col_x[col_idx]
                render_invoice(cur_page, inv,
                               fitz.Rect(cx, y, cx + col_w, y + row_h),
                               col_w)
            y += row_h + BOX_GAP

    out.save(out_path, garbage=4, deflate=True)
    out.close()
    print(f"Saved → {out_path}  ({num_cols} columns, col_w={col_w:.1f}pt)")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Reformat State Farm remittance PDFs into compact multi-column layout"
    )
    ap.add_argument("inputs", nargs="*", help="Input PDF file(s)")
    ap.add_argument("-d", "--dir",    help="Directory of input PDFs")
    ap.add_argument("-o", "--output", required=True, help="Output PDF path")
    ap.add_argument("-c", "--cols",   type=int, default=None,
                    help="Force number of columns (default: auto)")
    args = ap.parse_args()

    paths: List[Path] = []
    if args.dir:
        paths.extend(sorted(Path(args.dir).glob("*.pdf")))
    for p in args.inputs:
        pp = Path(p)
        if pp.is_dir():
            paths.extend(sorted(pp.glob("*.pdf")))
        elif pp.exists():
            paths.append(pp)
        else:
            print(f"Warning: not found — {p}", file=sys.stderr)

    if not paths:
        ap.error("No input PDFs found.")

    print(f"Processing {len(paths)} PDF(s)...")
    docs: List[SourceDoc] = []
    for p in paths:
        print(f"  {p.name}", end=" ", flush=True)
        doc = load_source_doc(str(p))
        if doc:
            print(f"→ {len(doc.invoices)} invoices  ${doc.payment_total:,.2f}")
            docs.append(doc)
        else:
            print("[FAILED]")

    if not docs:
        sys.exit("No documents parsed successfully.")

    docs.sort(key=lambda d: d.payment_total, reverse=True)

    print(f"\nBuilding output PDF → {args.output}")
    build_output(docs, args.output, args.cols)


if __name__ == "__main__":
    main()
