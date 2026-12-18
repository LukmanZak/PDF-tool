"""Text-span extraction and text-free page rendering for the viewer's Edit mode.

Plain text runs become editable items. Math runs (Computer Modern / math fonts)
are grouped per line and converted to a best-effort LaTeX string, wrapped in `$...$`,
so the viewer can render them with KaTeX and let the user edit the LaTeX.

Uses PyMuPDF (AGPL-3.0 / commercial): fine for local experiments, check the
licence before shipping this inside a closed-source product.
"""
import collections
import re
import unicodedata

import pymupdf

# Fonts that are always math/symbol fonts.
MATH_ONLY_RE = re.compile(
    r"(CMMI|CMSY|CMEX|CMBSY|CMMIB|MSAM|MSBM|EUSM|EUFM|Math|MTExtra|MT-Extra|MTMI|MTSY|STIX|Symbol)", re.I)
# Computer Modern text fonts: math when the page's body text is NOT Computer Modern
# (e.g. a Times paper whose formulas come from LaTeX), plain text otherwise.
CM_TEXT_RE = re.compile(r"^(CMR|CMBX|CMTI|CMSL|CMSS|CMTT|CMCSC|CMB|CMBXTI)\d", re.I)
ITALIC_MATH_RE = re.compile(r"(CMMI|MTMI|Math|STIX)", re.I)
BOLD_RE = re.compile(r"(bold|black|heavy|semibold|demi|\bbd\b|CMBX|CMB\d)", re.I)
ITALIC_RE = re.compile(r"(italic|oblique|\bital\b|-it$|slanted)", re.I)
MONO_RE = re.compile(r"(courier|mono|consolas|menlo|lucida ?console|typewriter|cmtt)", re.I)

GREEK = {
    'α': 'alpha', 'β': 'beta', 'γ': 'gamma', 'δ': 'delta', 'ε': 'varepsilon', 'ϵ': 'epsilon',
    'ǫ': 'epsilon', 'ζ': 'zeta', 'η': 'eta', 'θ': 'theta', 'ϑ': 'vartheta', 'ι': 'iota',
    'κ': 'kappa', 'λ': 'lambda', 'μ': 'mu', 'ν': 'nu', 'ξ': 'xi', 'π': 'pi', 'ϖ': 'varpi',
    'ρ': 'rho', 'ϱ': 'varrho', 'σ': 'sigma', 'ς': 'varsigma', 'τ': 'tau', 'υ': 'upsilon',
    'φ': 'varphi', 'ϕ': 'phi', 'χ': 'chi', 'ψ': 'psi', 'ω': 'omega',
    'Γ': 'Gamma', 'Δ': 'Delta', 'Θ': 'Theta', 'Λ': 'Lambda', 'Ξ': 'Xi', 'Π': 'Pi',
    'Σ': 'Sigma', 'Υ': 'Upsilon', 'Φ': 'Phi', 'Ψ': 'Psi', 'Ω': 'Omega',
}
SYMBOLS = {
    '−': '-', '–': '-', '≤': r'\le', '≥': r'\ge', '≠': r'\ne', '≈': r'\approx', '∼': r'\sim',
    '≡': r'\equiv', '∀': r'\forall', '∃': r'\exists', '∈': r'\in', '∉': r'\notin',
    '⊂': r'\subset', '⊆': r'\subseteq', '∪': r'\cup', '∩': r'\cap', '∞': r'\infty',
    '±': r'\pm', '∓': r'\mp', '×': r'\times', '÷': r'\div', '·': r'\cdot', '⋅': r'\cdot',
    '∗': '*', '→': r'\to', '←': r'\leftarrow', '↔': r'\leftrightarrow', '⇒': r'\Rightarrow',
    '⇔': r'\Leftrightarrow', '∑': r'\sum', '∏': r'\prod', '∫': r'\int', '∂': r'\partial',
    '∇': r'\nabla', '′': "'", '∅': r'\emptyset', '⊕': r'\oplus', '⊗': r'\otimes',
    '…': r'\ldots', '⋯': r'\cdots', '〈': r'\langle', '〉': r'\rangle', '⟨': r'\langle',
    '⟩': r'\rangle', '∥': r'\parallel', '⊥': r'\perp', '°': r'^\circ', '∝': r'\propto',
    '≪': r'\ll', '≫': r'\gg', 'ℓ': r'\ell', 'ℏ': r'\hbar', '‖': r'\|', '⌈': r'\lceil',
    '⌉': r'\rceil', '⌊': r'\lfloor', '⌋': r'\rfloor',
}
ASCII_ESC = {'{': r'\{', '}': r'\}', '%': r'\%', '&': r'\&', '#': r'\#', '_': r'\_',
             '$': r'\$', '\\': r'\backslash ', '~': r'\sim ', '^': r'\^{}'}


def _hex(c: int) -> str:
    return f"#{c & 0xFFFFFF:06x}"


def _clean_font(name: str) -> str:
    return re.sub(r"^[A-Z]{6}\+", "", name or "")


def _style(font: str, flags: int):
    bold = bool(flags & 16) or bool(BOLD_RE.search(font))
    italic = bool(flags & 2) or bool(ITALIC_RE.search(font))
    mono = bool(flags & 8) or bool(MONO_RE.search(font))
    serif = bool(flags & 4)
    return bold, italic, mono, serif


# ---------------------------------------------------------------- math -> LaTeX
def _span_latex(sp: dict):
    """LaTeX for one math span, or None when it contains something we cannot map."""
    font, out, letters = sp["font"], [], []
    text = unicodedata.normalize("NFKC", sp["text"])
    cal = bool(re.search(r"CMSY|CMBSY", font, re.I))
    bb = bool(re.search(r"MSBM", font, re.I))
    italic = bool(ITALIC_MATH_RE.search(font)) or sp["italic"]
    bold = sp["bold"]

    def flush():
        if letters:
            word = "".join(letters)
            out.append(rf"\mathbf{{{word}}}" if bold else rf"\mathrm{{{word}}}")
            letters.clear()

    for ch in text:
        if ch.isspace():
            flush(); continue
        if ch.isascii() and ch.isalpha():
            if cal and ch.isupper():
                flush(); out.append(rf"\mathcal{{{ch}}}")
            elif bb:
                flush(); out.append(rf"\mathbb{{{ch}}}")
            elif italic:
                flush(); out.append(rf"\mathbf{{{ch}}}" if bold else ch)
            else:
                letters.append(ch)
            continue
        flush()
        if ch.isascii() and (ch.isdigit() or ch in "+-=<>()[]/,.;:!?'|*@\""):
            out.append(ch)
        elif ch in ASCII_ESC:
            out.append(ASCII_ESC[ch])
        elif ch in GREEK:
            out.append("\\" + GREEK[ch] + " ")
        elif ch in SYMBOLS:
            s = SYMBOLS[ch]
            out.append(s + " " if s.startswith("\\") else s)
        else:
            return None            # PUA glyph, big operator piece, √ ... : keep it as a picture
    flush()
    return "".join(out)


def _group_latex(spans: list[dict]):
    """Math spans of one line -> one LaTeX string; sub/superscripts come from size + baseline."""
    base_size = max(s["size"] for s in spans)
    base_y = next(s["oy"] for s in spans if s["size"] == base_size)
    parts, level, cur = [], None, ""

    def flush():
        nonlocal cur
        if not cur.strip():
            cur = ""; return
        parts.append(cur.strip() if level == "base" else ("_" if level == "sub" else "^") + "{" + cur.strip() + "}")
        cur = ""

    for s in spans:
        tex = _span_latex(s)
        if tex is None:
            return None
        if not tex:
            continue
        lvl = "base"
        dy = s["oy"] - base_y
        if abs(dy) > 0.55 * base_size:
            return None            # stacked fraction / matrix: not a plain sub/superscript
        if s["size"] < 0.88 * base_size:
            if dy > 0.12 * base_size:
                lvl = "sub"
            elif dy < -0.12 * base_size:
                lvl = "sup"
        if lvl != level:
            flush(); level = lvl
        cur += (" " if cur else "") + tex
    flush()
    if not parts:
        return None
    latex = " ".join(parts)
    if parts[0][0] in "_^":
        latex = "{}" + latex
    return re.sub(r"\s+", " ", latex).strip()


# ---------------------------------------------------------------- extraction
def _is_math(font: str, cm_doc: bool) -> bool:
    return bool(MATH_ONLY_RE.search(font)) or (not cm_doc and bool(CM_TEXT_RE.match(font)))


def extract_page(pdf: bytes, page_no: int, formula_boxes: list[tuple] | None = None) -> dict:
    """Return the page size and a list of editable items (text runs and math groups)."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        page = doc[page_no - 1]
        W, H = page.rect.width, page.rect.height
        if page.rotation:
            return {"width": W, "height": H, "spans": [],
                    "note": f"Halaman diputar {page.rotation}°, belum didukung."}
        raw = page.get_text(
            "dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP
        )
    finally:
        doc.close()

    # Is the body text itself Computer Modern (a pure-LaTeX paper)? Then CMR etc. are text.
    chars = collections.Counter()
    for blk in raw["blocks"]:
        for line in blk.get("lines", []):
            for s in line["spans"]:
                chars[_clean_font(s["font"])] += len(s["text"].strip())
    top = chars.most_common(1)[0][0] if chars else ""
    cm_doc = bool(CM_TEXT_RE.match(top))

    out, line_no = [], 0
    for blk in raw["blocks"]:
        if blk.get("type") != 0:
            continue
        for line in blk["lines"]:
            dx, dy = line["dir"]
            horizontal = abs(dy) < 0.01 and dx > 0
            spans = []
            for s in line["spans"]:
                if not s["text"].strip():
                    continue
                font = _clean_font(s["font"])
                bold, italic, mono, serif = _style(font, s["flags"])
                spans.append({
                    "text": s["text"], "x0": s["bbox"][0], "y0": s["bbox"][1],
                    "x1": s["bbox"][2], "y1": s["bbox"][3],
                    "ox": s["origin"][0], "oy": s["origin"][1], "size": s["size"],
                    "font": font, "color": _hex(s["color"]),
                    "bold": bold, "italic": italic, "mono": mono, "serif": serif,
                    "math": horizontal and _is_math(font, cm_doc),
                })
            spans.sort(key=lambda t: t["x0"])

            # build runs: text runs (same style merged) and math groups (consecutive math spans)
            runs = []
            for sp in spans:
                prev = runs[-1] if runs else None
                gap = sp["ox"] - prev["x1"] if prev else 0
                if sp["math"]:
                    if prev and prev["kind"] == "math" and gap < 1.2 * sp["size"]:
                        prev["spans"].append(sp); prev["x1"] = max(prev["x1"], sp["x1"])
                    else:
                        runs.append({"kind": "math", "spans": [sp], "x1": sp["x1"]})
                else:
                    same = (prev and prev["kind"] == "text" and
                            (prev["font"], round(prev["size"], 1), prev["color"]) ==
                            (sp["font"], round(sp["size"], 1), sp["color"]))
                    if same and gap < 0.6 * sp["size"]:
                        if gap > 0.15 * sp["size"] and not prev["text"].endswith(" ") and not sp["text"].startswith(" "):
                            prev["text"] += " "
                        prev["text"] += sp["text"]
                        prev["x1"] = max(prev["x1"], sp["x1"])
                        prev["y0"], prev["y1"] = min(prev["y0"], sp["y0"]), max(prev["y1"], sp["y1"])
                        prev["rects"].append(_rect(sp))
                    else:
                        runs.append({"kind": "text", **sp, "rects": [_rect(sp)]})

            for r in runs:
                if r["kind"] == "text":
                    item = {
                        "kind": "text", "text": r["text"].replace("$", r"\$"),
                        "x": round(r["ox"], 3), "y": round(r["oy"], 3),
                        "w": round(r["x1"] - r["ox"], 3), "size": round(r["size"], 3),
                        "font": r["font"], "color": r["color"], "bold": r["bold"],
                        "italic": r["italic"], "mono": r["mono"], "serif": r["serif"],
                        "rects": r["rects"], "editable": horizontal,
                        "locked_reason": None if horizontal else "rotated",
                    }
                else:
                    gs = r["spans"]
                    latex = _group_latex(gs)
                    base = max(gs, key=lambda t: t["size"])
                    first = gs[0]
                    item = {
                        "kind": "math", "text": f"${latex}$" if latex else "",
                        "x": round(first["ox"], 3), "y": round(base["oy"], 3),
                        "w": round(r["x1"] - first["ox"], 3), "size": round(base["size"], 3),
                        "font": "KaTeX_Main", "color": base["color"], "bold": False,
                        "italic": False, "mono": False, "serif": True,
                        "rects": [_rect(t) for t in gs] if latex else [],
                        "editable": bool(latex),
                        "locked_reason": None if latex else "math-unmapped",
                    }
                item["id"] = len(out); item["line"] = line_no
                out.append(item)
            line_no += 1
    return {"width": W, "height": H, "spans": out}


def _rect(sp: dict) -> list[float]:
    """Glyph body of a span (not the full font bbox), so neighbours stay untouched."""
    return [round(sp["x0"] + 0.2, 2), round(sp["oy"] - 0.8 * sp["size"], 2),
            round(sp["x1"] - 0.2, 2), round(sp["oy"] + 0.28 * sp["size"], 2)]


def render_without_text(pdf: bytes, page_no: int, spans: list[dict], scale: float) -> bytes:
    """Render the page with the editable items' text removed; lines, images and
    locked text stay as they are."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        page = doc[page_no - 1]
        for s in spans:
            if not s["editable"]:
                continue
            for r in s["rects"]:
                page.add_redact_annot(pymupdf.Rect(*r), fill=False)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
        )
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()


# ---------------------------------------------------------------- export
_BASE14 = {"mono": ("cour", "cobo", "coit", "cobi"),
           "serif": ("tiro", "tibo", "tiit", "tibi"),
           "sans": ("helv", "hebo", "heit", "hebi")}
_FONTS: dict = {}
_PUNCT = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2212": "-", "\u00a0": " ",
          "\u2009": " ", "\u2002": " ", "\u2003": " ", "\ufb01": "fi", "\ufb02": "fl"}


def _font(name: str):
    if name not in _FONTS:
        _FONTS[name] = pymupdf.Font(name)
    return _FONTS[name]


def _rgb(color) -> tuple:
    if isinstance(color, str) and color.startswith("#") and len(color) == 7:
        return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return (0, 0, 0)


def export_pdf(pdf: bytes, pages: list[dict]) -> bytes:
    """Write the viewer's edits into a copy of the PDF.

    `pages`: [{page_no, spans, items:[{id, rows:[{text,x,y,w}], chips:[{x,y,w,h,png}]}]}] where every
    coordinate is in PDF points and `y` is the baseline. Only the changed items are touched: their
    original text is removed (rules, images and the other text stay vector), then the new text is
    drawn with the closest built-in font, stretched to the width it has in the viewer; formulas are
    placed as images."""
    import base64
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        for pg in pages:
            page = doc[pg["page_no"] - 1]
            spans, items = pg["spans"], [i for i in pg["items"] if 0 <= i["id"] < len(pg["spans"])]
            for it in items:
                for r in spans[it["id"]]["rects"]:
                    # a thin band around the baseline: char boxes of the neighbouring lines reach into the
                    # full glyph body, and anything they touch would be deleted too
                    sz = (r[3] - r[1]) / 1.08
                    oy = r[3] - 0.28 * sz
                    page.add_redact_annot(pymupdf.Rect(r[0], oy - 0.5 * sz, r[2], oy + 0.05 * sz), fill=False)
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                  graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                  text=pymupdf.PDF_REDACT_TEXT_REMOVE)
            for it in items:
                s = spans[it["id"]]
                kind = "mono" if s["mono"] else "serif" if s["serif"] else "sans"
                fname = _BASE14[kind][(1 if s["bold"] else 0) + (2 if s["italic"] else 0)]
                font, size = _font(fname), float(s["size"])
                for row in it.get("rows", []):
                    text = "".join(_PUNCT.get(c, c) for c in row["text"]).strip()
                    text = "".join(c if font.has_glyph(ord(c)) else "?" for c in text)
                    if not text:
                        continue
                    nat = font.text_length(text, size)
                    sx = min(1.6, max(0.6, row["w"] / nat)) if nat > 0 and row.get("w", 0) > 0 else 1.0
                    p = pymupdf.Point(row["x"], row["y"])
                    page.insert_text(p, text, fontname=fname, fontsize=size, color=_rgb(s["color"]),
                                     morph=(p, pymupdf.Matrix(sx, 0, 0, 1, 0, 0)))
                for ch in it.get("chips", []):
                    png = ch["png"].split(",", 1)[-1]
                    page.insert_image(pymupdf.Rect(ch["x"], ch["y"], ch["x"] + ch["w"], ch["y"] + ch["h"]),
                                      stream=base64.b64decode(png))
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()
