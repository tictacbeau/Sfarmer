#!/usr/bin/env python3
"""
State Farm Remittance PDF Reformatter

Reformats State Farm EFT remittance PDFs into a compact 3-column portrait layout.
Multiple input PDFs are sorted by payment total (descending) and combined.

Usage:
    python3 reformat.py input1.pdf [input2.pdf ...] -o output.pdf
    python3 reformat.py -d /folder/of/pdfs -o output.pdf

Requires: pymupdf, pytesseract, pillow, tesseract-ocr (system)
"""

import fitz
import re
import sys
import io
import math
import argparse
from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

try:
    import pytesseract
    from PIL import Image
    _HAVE_OCR = True
except ImportError:
    _HAVE_OCR = False


# ── Page geometry ─────────────────────────────────────────────────────────────
PAGE_W   = 612.0
PAGE_H   = 792.0
MARGIN_H = 22.0
MARGIN_V = 16.0

NUM_COLS = 3
COL_GAP  = 6.0
COL_W    = (PAGE_W - 2 * MARGIN_H - (NUM_COLS - 1) * COL_GAP) / NUM_COLS

BOX_GAP  = 4.0
BOX_PAD  = 4.0

FONT      = "helv"
FONT_SIZE = 7.5
# LINE_H: per-line height advance (baseline-to-baseline) — measured empirically at 11.1pt.
# tb_h for a textbox: n * LINE_H + LINE_PAD ensures the descender of the last line fits.
LINE_H    = FONT_SIZE * 1.48   # ≈ 11.1 pt  (baseline-to-baseline advance)
LINE_PAD  = 2.0                # extra pts added to each textbox height for descender

BOX_BG     = (0.96, 0.96, 0.98)
BOX_BORDER = (0.58, 0.58, 0.72)
BORDER_W   = 0.4
HEADER_GAP = 8.0

OCR_SCALE  = 2.0   # render multiplier for OCR quality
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

# (normalised source label, field name) — longest first to avoid prefix clashes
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
    header_png:    bytes         = b""
    header_h_out:  float         = 0.0
    invoices:      List[Invoice] = field(default_factory=list)


# ── OCR extraction ────────────────────────────────────────────────────────────

def _page_to_pil(page: fitz.Page, scale: float = OCR_SCALE) -> Image.Image:
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    return Image.open(io.BytesIO(pix.tobytes("png")))


def _ocr_page_lines_and_header_y(page: fitz.Page) -> Tuple[List[str], Optional[float]]:
    """
    OCR one page. Returns (text_lines, header_clip_y_in_pdf_pts).
    header_clip_y_in_pdf_pts is None if no invoice boundary is found on this page.
    """
    img = _page_to_pil(page)
    data = pytesseract.image_to_data(
        img, output_type=pytesseract.Output.DICT, config=OCR_CONFIG
    )

    # Locate first "Billing" to find where the header ends
    header_clip_y: Optional[float] = None
    for i, word in enumerate(data["text"]):
        if word.strip().lower() == "billing":
            # pixel y → pdf pts (account for render scale)
            px_top = data["top"][i]
            header_clip_y = (px_top / OCR_SCALE) - 4
            break

    # Plain text in reading order
    text = pytesseract.image_to_string(img, config=OCR_CONFIG)
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    return lines, header_clip_y


def _extract_header_png(page: fitz.Page, clip_y: float) -> Tuple[bytes, float]:
    """Render header region and return (png_bytes, output_height_pts)."""
    clip_y = max(clip_y, 10.0)
    clip   = fitz.Rect(0, 0, page.rect.width, clip_y)
    mat    = fitz.Matrix(OCR_SCALE, OCR_SCALE)
    pix    = page.get_pixmap(matrix=mat, clip=clip, alpha=False)
    png    = pix.tobytes("png")
    out_w  = PAGE_W - 2 * MARGIN_H
    out_h  = clip_y * (out_w / page.rect.width)
    return png, out_h


# ── Line normalisation ────────────────────────────────────────────────────────
#
# The PDF is rendered from a two-column web layout via "Print to PDF".
# Tesseract reads across columns, producing OCR artefacts like:
#   "Billing Reference 4729059F"  + "Number:"
#   "Contact phone 8442928615"    + "number:"
#   "Submitted $720"              + "amount:"
#   "Payment"                     + "Total: $22580"
#
# Normalisation collapses these back into canonical "Label: value" strings.

_TWO_PART = [
    # (first-part-prefix, second-part, merged label)
    (re.compile(r"^Billing\s+Reference\s+(.*)", re.I),
     re.compile(r"^Number\s*:?$", re.I),
     "Billing Reference Number:"),

    (re.compile(r"^Contact\s+[Pp]hone\s+(.*)", re.I),
     re.compile(r"^number\s*:?$", re.I),
     "Contact phone number:"),

    (re.compile(r"^Submitted\s+(.*)", re.I),
     re.compile(r"^amount\s*:?$", re.I),
     "Submitted amount:"),

    (re.compile(r"^Payment$", re.I),
     re.compile(r"^Total\s*:", re.I),
     None),   # None → just join the two lines with a space
]


def _normalise_lines(raw: List[str]) -> List[str]:
    """Collapse two-column OCR artefacts into single canonical lines."""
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
                        # e.g. "Payment" + "Total: $22580" → "Payment Total: $22580"
                        out.append(line + " " + nxt)
                    else:
                        val = m1.group(1).strip()
                        if val:
                            out.append(f"{merged_label} {val}")
                        else:
                            out.append(merged_label)
                    i += 2
                    merged = True
                    break

        if not merged:
            out.append(line)
            i += 1

    return out


# ── Invoice parsing ───────────────────────────────────────────────────────────

def _parse_invoices(lines: List[str]) -> Tuple[List[Invoice], float]:
    """Parse normalised text lines into (invoices, payment_total)."""
    invoices: List[Invoice] = []
    payment_total = 0.0
    current: Optional[Invoice] = None
    cur_field: Optional[str]   = None
    in_body = False

    for line in lines:
        lo = line.lower()

        # ── End delimiter ──────────────────────────────────────────────────
        m = re.match(r"payment\s+total\s*:\s*\$?([\d,]+\.?\d*)", lo)
        if m:
            payment_total = float(m.group(1).replace(",", ""))
            if current:
                invoices.append(current)
                current = None
            break

        # ── New invoice (Billing Reference Number: [value]) ────────────────
        m = re.match(r"billing\s+reference\s+number\s*:\s*(.*)", lo)
        if m:
            if current:
                invoices.append(current)
            current   = Invoice()
            cur_field = "billing_ref"
            in_body   = True
            val = line[m.start(1):].strip()   # preserve original case for value
            if val:
                current.billing_ref = val
                cur_field = None
            continue

        if not in_body or current is None:
            continue

        # ── Match other field labels ────────────────────────────────────────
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

        # ── Value continuation ─────────────────────────────────────────────
        if cur_field:
            old = getattr(current, cur_field, "")
            setattr(current, cur_field, (old + " " + line).strip() if old else line)

    if current:
        invoices.append(current)

    return invoices, payment_total


# ── Document loading ──────────────────────────────────────────────────────────

def _get_lines_fitz(fdoc: fitz.Document) -> List[str]:
    """Native text extraction for PDFs that have real text objects."""
    lines = []
    for page in fdoc:
        for ln in page.get_text("text").split("\n"):
            s = ln.strip()
            if s:
                lines.append(s)
    return lines


def load_source_doc(pdf_path: str) -> Optional[SourceDoc]:
    """Open one source PDF, extract text (OCR if needed), return SourceDoc."""
    try:
        fdoc = fitz.open(pdf_path)
    except Exception as exc:
        print(f"  Error opening {pdf_path}: {exc}", file=sys.stderr)
        return None

    doc = SourceDoc(path=pdf_path)

    # ── Try native text extraction first ──────────────────────────────────
    native_lines = _get_lines_fitz(fdoc)

    if native_lines:
        # PDF has real text — use fitz for text, pixmap for header clip
        all_lines = native_lines
        # Find header boundary via search
        pg0      = fdoc[0]
        hits     = pg0.search_for("Billing Reference Number:")
        clip_y   = (min(r.y0 for r in hits) - 4) if hits else pg0.rect.height * 0.28
        try:
            doc.header_png, doc.header_h_out = _extract_header_png(pg0, clip_y)
        except Exception as exc:
            print(f"  Warning: header extraction failed ({exc})", file=sys.stderr)

    else:
        # Vector-path PDF — use OCR ─────────────────────────────────────────
        if not _HAVE_OCR:
            print("  Error: OCR required but pytesseract/Pillow not installed.",
                  file=sys.stderr)
            fdoc.close()
            return None

        all_raw_lines: List[str] = []
        header_clip_y: Optional[float] = None

        for pnum, page in enumerate(fdoc):
            pg_lines, pg_clip_y = _ocr_page_lines_and_header_y(page)
            all_raw_lines.extend(pg_lines)
            if header_clip_y is None and pg_clip_y is not None:
                header_clip_y = pg_clip_y

        # Extract header from page 0
        if header_clip_y is not None:
            try:
                doc.header_png, doc.header_h_out = _extract_header_png(
                    fdoc[0], header_clip_y
                )
            except Exception as exc:
                print(f"  Warning: header extraction failed ({exc})", file=sys.stderr)

        all_lines = _normalise_lines(all_raw_lines)

    doc.invoices, doc.payment_total = _parse_invoices(all_lines)
    fdoc.close()
    return doc


# ── Height estimation ─────────────────────────────────────────────────────────

def _wrap_line_count(text: str, max_w: float) -> int:
    """Count lines needed when text is word-wrapped to max_w pts."""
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


def invoice_box_height(inv: Invoice) -> float:
    inner_w = COL_W - 2 * BOX_PAD
    total   = 0
    for fn in FIELD_ORDER:
        val = getattr(inv, fn, "")
        if not val:
            continue
        total += _wrap_line_count(f"{OUTPUT_LABELS[fn]} {val}", inner_w)
    return (total * LINE_H + LINE_PAD + 2 * BOX_PAD) if total > 0 else 0.0


# ── Box rendering ─────────────────────────────────────────────────────────────

def render_invoice(page: fitz.Page, inv: Invoice, rect: fitz.Rect) -> None:
    """Draw one invoice box inside rect."""
    page.draw_rect(rect, color=BOX_BORDER, fill=BOX_BG, width=BORDER_W)

    x0     = rect.x0 + BOX_PAD
    x1     = rect.x1 - BOX_PAD
    iw     = x1 - x0
    y      = rect.y0 + BOX_PAD
    y_max  = rect.y1 - BOX_PAD

    for fn in FIELD_ORDER:
        val = getattr(inv, fn, "")
        if not val:
            continue

        text    = f"{OUTPUT_LABELS[fn]} {val}"
        n_lines = _wrap_line_count(text, iw)
        tb_h    = n_lines * LINE_H + LINE_PAD

        if y + tb_h > y_max + LINE_PAD:
            break   # safety: don't draw outside box

        page.insert_textbox(
            fitz.Rect(x0, y, x1, y + tb_h),
            text,
            fontname=FONT,
            fontsize=FONT_SIZE,
            color=(0.0, 0.0, 0.0),
            align=fitz.TEXT_ALIGN_LEFT,
        )
        y += n_lines * LINE_H


# ── Output builder ────────────────────────────────────────────────────────────

def build_output(docs: List[SourceDoc], out_path: str) -> None:
    out = fitz.open()

    for doc in docs:
        page    = out.new_page(width=PAGE_W, height=PAGE_H)
        hdr_h   = 0.0

        if doc.header_png:
            hdr_h    = doc.header_h_out
            hdr_rect = fitz.Rect(MARGIN_H, MARGIN_V,
                                 PAGE_W - MARGIN_H, MARGIN_V + hdr_h)
            page.insert_image(hdr_rect, stream=doc.header_png)

        body_top    = MARGIN_V + hdr_h + HEADER_GAP
        body_bottom = PAGE_H - MARGIN_V
        col_x       = [MARGIN_H + i * (COL_W + COL_GAP) for i in range(NUM_COLS)]
        col_y       = [body_top] * NUM_COLS
        cur_col     = 0
        cur_page    = page

        for inv in doc.invoices:
            h = invoice_box_height(inv)
            if h <= 0:
                continue

            # Advance column / new page until space is found
            safety = 0
            while col_y[cur_col] + h > body_bottom:
                cur_col += 1
                safety  += 1
                if cur_col >= NUM_COLS:
                    cur_page    = out.new_page(width=PAGE_W, height=PAGE_H)
                    col_y       = [MARGIN_V] * NUM_COLS
                    body_bottom = PAGE_H - MARGIN_V
                    cur_col     = 0
                if safety > NUM_COLS + 1:
                    break   # invoice taller than page — force place

            cx = col_x[cur_col]
            cy = col_y[cur_col]
            render_invoice(cur_page, inv, fitz.Rect(cx, cy, cx + COL_W, cy + h))
            col_y[cur_col] += h + BOX_GAP

    out.save(out_path, garbage=4, deflate=True)
    out.close()
    print(f"Saved → {out_path}")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Reformat State Farm remittance PDFs into compact 3-column layout"
    )
    ap.add_argument("inputs", nargs="*", help="Input PDF file(s)")
    ap.add_argument("-d", "--dir",    help="Directory of input PDFs")
    ap.add_argument("-o", "--output", required=True, help="Output PDF path")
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
    build_output(docs, args.output)


if __name__ == "__main__":
    main()
