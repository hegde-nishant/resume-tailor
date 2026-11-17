"""Render the tailored resume to a one-page PDF (ReportLab) and a matching DOCX (python-docx)."""
import base64
import io
import re
from xml.sax.saxutils import escape

import pymupdf
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import HRFlowable, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .tailor import BOLD_RE, auto_excluded, final_text

# Layout levels, most comfortable first. The fitter picks the first level that fits on one page.
LEVELS = [
    {"font": 10.5, "lead": 12.8, "margin": 0.6, "name": 18, "gap": 7, "entry_gap": 5},
    {"font": 10.0, "lead": 12.2, "margin": 0.55, "name": 17, "gap": 6, "entry_gap": 4},
    {"font": 10.0, "lead": 11.8, "margin": 0.5, "name": 16, "gap": 5, "entry_gap": 3},
    {"font": 9.5, "lead": 11.2, "margin": 0.5, "name": 16, "gap": 4, "entry_gap": 3},
    {"font": 9.5, "lead": 11.0, "margin": 0.4, "name": 15, "gap": 3, "entry_gap": 2},
]

FONT, FONT_B, FONT_I = "Helvetica", "Helvetica-Bold", "Helvetica-Oblique"
DOCX_FONT = "Arial"  # metrically equivalent to Helvetica
# JD keyword highlights inside bullets are bold + this red (skills/headers stay black).
HIGHLIGHT_HEX = "#C00000"
HIGHLIGHT_RGB = RGBColor(0xC0, 0x00, 0x00)


def md_to_rl(text: str) -> str:
    """**bold** markup -> ReportLab markup (bold red keyword highlight), with XML escaping."""
    out, pos = [], 0
    for m in BOLD_RE.finditer(text):
        out.append(escape(text[pos:m.start()]))
        out.append(f'<b><font color="{HIGHLIGHT_HEX}">{escape(m.group(1))}</font></b>')
        pos = m.end()
    out.append(escape(text[pos:]))
    return "".join(out)


def _contact_markup(item: str) -> str:
    s = item.strip()
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.\w+", s):
        return f'<a href="mailto:{escape(s)}">{escape(s)}</a>'
    if re.match(r"(https?://)?(www\.)?[\w-]+(\.[\w-]+)+(/\S*)?$", s) and not re.fullmatch(r"[\d\s().+-]+", s):
        href = s if s.startswith("http") else "https://" + s
        label = re.sub(r"^https?://(www\.)?", "", s).rstrip("/")
        return f'<a href="{escape(href)}">{escape(label)}</a>'
    return escape(s)


def included_bullets(entry: dict) -> list[dict]:
    return [b for b in entry["bullets"] if not b.get("dropped")]


# ---------------------------------------------------------------- PDF

def build_pdf(resume: dict, level: dict) -> bytes:
    L = level
    base = ParagraphStyle("base", fontName=FONT, fontSize=L["font"], leading=L["lead"])
    styles = {
        "name": ParagraphStyle("name", parent=base, fontName=FONT_B, fontSize=L["name"], leading=L["name"] * 1.15, alignment=TA_CENTER),
        "contact": ParagraphStyle("contact", parent=base, alignment=TA_CENTER, fontSize=L["font"] - 0.5),
        "section": ParagraphStyle("section", parent=base, fontName=FONT_B, fontSize=L["font"] + 1, leading=L["lead"] + 1),
        "left_b": ParagraphStyle("left_b", parent=base, fontName=FONT_B),
        "left_i": ParagraphStyle("left_i", parent=base, fontName=FONT_I),
        "right": ParagraphStyle("right", parent=base, alignment=2),
        "right_i": ParagraphStyle("right_i", parent=base, fontName=FONT_I, alignment=2),
        "bullet": base,
    }
    width = LETTER[0] - 2 * L["margin"] * inch - 12  # minus the frame's 6pt padding on each side
    story = [
        Paragraph(escape(resume["name"]), styles["name"]),
        Paragraph(" &nbsp;|&nbsp; ".join(_contact_markup(c) for c in resume["contact"]), styles["contact"]),
    ]

    def section(title):
        story.append(Spacer(1, L["gap"]))
        story.append(Paragraph(title.upper(), styles["section"]))
        story.append(HRFlowable(width="100%", thickness=0.7, spaceBefore=1, spaceAfter=2))

    def two_col(rows):
        t = Table(rows, colWidths=[width * 0.7, width * 0.3])
        t.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        return t

    def entry_header(top_left, top_right, bottom_left, bottom_right):
        rows = [[Paragraph(escape(top_left), styles["left_b"]), Paragraph(escape(top_right), styles["right"])]]
        if bottom_left or bottom_right:
            rows.append([Paragraph(escape(bottom_left), styles["left_i"]), Paragraph(escape(bottom_right), styles["right_i"])])
        story.append(two_col(rows))

    def bullets(items):
        if not items:
            return
        story.append(ListFlowable(
            [ListItem(Paragraph(md_to_rl(t), styles["bullet"]), leftIndent=12, value="•") for t in items],
            bulletType="bullet", start="•", leftIndent=12, bulletFontSize=L["font"], bulletOffsetY=0,
            spaceBefore=1,
        ))

    if resume["education"]:
        section("Education")
        for i, e in enumerate(resume["education"]):
            if i:
                story.append(Spacer(1, L["entry_gap"] / 2))
            entry_header(e["school"], e["dates"], e["degree"], e["location"])
            for d in e["details"]:
                story.append(Paragraph(escape(d), styles["bullet"]))

    for key, title in (("experience", "Work Experience"), ("projects", "Projects")):
        entries = resume[key]
        if not entries:
            continue
        section(title)
        for i, e in enumerate(entries):
            if i:
                story.append(Spacer(1, L["entry_gap"]))
            entry_header(e["title"], e["dates"], e["organization"], e["location"])
            bullets([final_text(b) for b in included_bullets(e)])

    if resume["skills"]:
        section("Technical Skills")
        for s in resume["skills"]:
            story.append(Paragraph(f"<b>{escape(s['category'])}:</b> {escape(', '.join(s['items']))}", styles["bullet"]))

    buf = io.BytesIO()
    m = L["margin"] * inch
    doc = SimpleDocTemplate(buf, pagesize=LETTER, leftMargin=m, rightMargin=m, topMargin=m * 0.8, bottomMargin=m * 0.8,
                            title=f"{resume['name']} Resume", author=resume["name"])
    doc.build(story)
    return buf.getvalue()


def page_count(pdf: bytes) -> int:
    with pymupdf.open(stream=pdf, filetype="pdf") as d:
        return d.page_count


def fit_one_page(resume: dict) -> tuple[bytes, int, bool]:
    """Choose a layout level and drop the least relevant non-pinned bullets until the PDF is one page.
    Returns (pdf_bytes, level_index, fits)."""
    all_b = [b for sec in ("experience", "projects") for e in resume[sec] for b in e["bullets"]]
    for b in all_b:
        b["dropped"] = b.get("include") is False or (b.get("include") is None and auto_excluded(b))
    position = {b["id"]: i for i, b in enumerate(all_b)}
    # Drop order: lowest relevance first; ties -> later bullets first (they are usually less central).
    droppable = sorted(
        (b for b in all_b if b.get("include") is None and not b["dropped"]),
        key=lambda b: (b["relevance"], -position[b["id"]]),
    )
    entries = [e for sec in ("experience", "projects") for e in resume[sec]]

    def keeps_one_per_entry(b):
        entry = next(e for e in entries if b in e["bullets"])
        return len(included_bullets(entry)) > 1

    pdf = None
    while True:
        for i, level in enumerate(LEVELS):
            pdf = build_pdf(resume, level)
            if page_count(pdf) == 1:
                return pdf, i, True
        candidate = next((b for b in droppable if not b["dropped"] and keeps_one_per_entry(b)), None)
        if candidate is None:
            candidate = next((b for b in droppable if not b["dropped"]), None)
        if candidate is None:
            return pdf, len(LEVELS) - 1, False
        candidate["dropped"] = True


def preview_png(pdf: bytes, zoom: float = 1.6) -> str:
    with pymupdf.open(stream=pdf, filetype="pdf") as d:
        pix = d[0].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
        return "data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode()


# ---------------------------------------------------------------- DOCX

def _add_runs(par, text, size, base_bold=False, italic=False):
    pos = 0
    for m in BOLD_RE.finditer(text):
        if m.start() > pos:
            _run(par, text[pos:m.start()], size, base_bold, italic)
        _run(par, m.group(1), size, True, italic, color=HIGHLIGHT_RGB)
        pos = m.end()
    if pos < len(text):
        _run(par, text[pos:], size, base_bold, italic)


def _run(par, text, size, bold=False, italic=False, color=None):
    r = par.add_run(text)
    r.font.name = DOCX_FONT
    r.font.size = Pt(size)
    r.bold = bold
    r.italic = italic
    if color is not None:
        r.font.color.rgb = color
    return r


def _tight(par, before=0, after=0):
    pf = par.paragraph_format
    pf.space_before, pf.space_after, pf.line_spacing = Pt(before), Pt(after), 1.0


def _bottom_border(par):
    pPr = par._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for k, v in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", "000000")):
        bottom.set(qn(k), v)
    bdr.append(bottom)
    pPr.append(bdr)


def build_docx(resume: dict, level: dict) -> bytes:
    L = level
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    sec.left_margin = sec.right_margin = Inches(L["margin"])
    sec.top_margin = sec.bottom_margin = Inches(L["margin"] * 0.8)
    text_width = Inches(8.5 - 2 * L["margin"])
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = DOCX_FONT, Pt(L["font"])
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), DOCX_FONT)

    p = doc.paragraphs[0] if doc.paragraphs else doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _tight(p)
    _run(p, resume["name"], L["name"], bold=True)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _tight(p)
    _run(p, "  |  ".join(resume["contact"]), L["font"] - 0.5)

    def section(title):
        par = doc.add_paragraph()
        _tight(par, before=L["gap"], after=2)
        _run(par, title.upper(), L["font"] + 1, bold=True)
        _bottom_border(par)

    def two_col(left, right, bold=False, italic=False, before=0):
        par = doc.add_paragraph()
        _tight(par, before=before)
        par.paragraph_format.tab_stops.add_tab_stop(text_width, WD_TAB_ALIGNMENT.RIGHT)
        _run(par, left, L["font"], bold=bold, italic=italic)
        _run(par, "\t" + right, L["font"], italic=italic)

    def bullet(text):
        par = doc.add_paragraph(style="List Bullet")
        _tight(par)
        par.paragraph_format.left_indent = Inches(0.25)
        par.paragraph_format.first_line_indent = Inches(-0.15)
        _add_runs(par, text, L["font"])

    if resume["education"]:
        section("Education")
        for i, e in enumerate(resume["education"]):
            two_col(e["school"], e["dates"], bold=True, before=L["entry_gap"] / 2 if i else 0)
            if e["degree"] or e["location"]:
                two_col(e["degree"], e["location"], italic=True)
            for d in e["details"]:
                par = doc.add_paragraph()
                _tight(par)
                _run(par, d, L["font"])

    for key, title in (("experience", "Work Experience"), ("projects", "Projects")):
        if not resume[key]:
            continue
        section(title)
        for i, e in enumerate(resume[key]):
            two_col(e["title"], e["dates"], bold=True, before=L["entry_gap"] if i else 0)
            if e["organization"] or e["location"]:
                two_col(e["organization"], e["location"], italic=True)
            for b in included_bullets(e):
                bullet(final_text(b))

    if resume["skills"]:
        section("Technical Skills")
        for s in resume["skills"]:
            par = doc.add_paragraph()
            _tight(par)
            _run(par, s["category"] + ": ", L["font"], bold=True)
            _run(par, ", ".join(s["items"]), L["font"])

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
