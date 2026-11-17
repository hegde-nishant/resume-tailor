"""Read a resume PDF and turn it into structured data, verified against the PDF text."""
import difflib
import re

import pymupdf

from . import llm

ZERO_WIDTH = re.compile(r"[​‌‍⁠﻿­]")


class ResumeError(Exception):
    pass


def clean(s: str) -> str:
    s = ZERO_WIDTH.sub("", s).replace(" ", " ")
    return re.sub(r"\s+", " ", s).strip()


def _squash(s: str) -> str:
    """Lowercase, no whitespace/bullet glyphs: used to compare parsed text with PDF text."""
    s = ZERO_WIDTH.sub("", s).lower()
    return re.sub(r"[\s●•▪◦\-–—]+", "", s)


def extract_pdf(pdf_bytes: bytes) -> tuple[str, list[str]]:
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as e:
        raise ResumeError(f"Could not open the PDF: {e}")
    texts, links = [], []
    for page in doc:
        texts.append(page.get_text("text", sort=False))
        for link in page.get_links():
            uri = link.get("uri")
            if uri and uri not in links:
                links.append(uri)
    text = ZERO_WIDTH.sub("", "\n".join(texts))
    if len(text.strip()) < 200:
        raise ResumeError(
            "Very little text could be extracted from this PDF. It may be a scanned image; "
            "export your resume as a text-based PDF and try again."
        )
    return text, links


def parse_resume_pdf(pdf_bytes: bytes) -> tuple[dict, list[str]]:
    """Returns (resume dict with bullet ids, warnings)."""
    raw_text, links = extract_pdf(pdf_bytes)
    parsed = llm.parse_resume(raw_text, links).model_dump()
    resume = _normalize(parsed)
    warnings = _verify(resume, raw_text)
    if not resume["experience"] and not resume["projects"]:
        raise ResumeError("No work experience or project bullets were found in this resume.")
    return resume, warnings


def _normalize(p: dict) -> dict:
    """Clean whitespace and assign stable ids to every bullet."""
    out = {
        "name": clean(p["name"]),
        "contact": [clean(c) for c in p["contact"] if clean(c)],
        "education": [],
        "experience": [],
        "projects": [],
        "skills": [],
    }
    for e in p["education"]:
        out["education"].append({k: (clean(v) if isinstance(v, str) else [clean(x) for x in v if clean(x)])
                                 for k, v in e.items()})
    for section, prefix in (("experience", "e"), ("projects", "p")):
        for i, e in enumerate(p[section]):
            out[section].append({
                "title": clean(e["title"]),
                "organization": clean(e["organization"]),
                "location": clean(e["location"]),
                "dates": clean(e["dates"]),
                "bullets": [
                    {"id": f"{prefix}{i}b{j}", "original": clean(b)}
                    for j, b in enumerate(x for x in e["bullets"] if clean(x))
                ],
            })
    for s in p["skills"]:
        items = [clean(x) for x in s["items"] if clean(x)]
        if items:
            out["skills"].append({"category": clean(s["category"]), "items": items})
    return out


def _verify(resume: dict, raw_text: str) -> list[str]:
    """Check that every parsed bullet really appears in the PDF text (guards against parse hallucination)."""
    hay = _squash(raw_text)
    warnings = []
    for section in ("experience", "projects"):
        for entry in resume[section]:
            for b in entry["bullets"]:
                needle = _squash(b["original"])
                if needle in hay:
                    continue
                ratio = _best_window_ratio(needle, hay)
                if ratio < 0.9:
                    raise ResumeError(
                        "Resume parsing produced a bullet that does not match the PDF text, so it was rejected "
                        f"to protect accuracy: \"{b['original'][:90]}...\". Please try again."
                    )
                warnings.append(f"Bullet text slightly differs from PDF text ({ratio:.0%} match): {b['original'][:70]}...")
    for cat in resume["skills"]:
        for item in cat["items"]:
            if _squash(item) not in hay:
                warnings.append(f"Skill '{item}' could not be found verbatim in the PDF text.")
    return warnings


def _best_window_ratio(needle: str, hay: str) -> float:
    if not needle:
        return 1.0
    sm = difflib.SequenceMatcher(None, hay, needle, autojunk=False)
    best = 0.0
    n = len(needle)
    for block in sm.get_matching_blocks():
        if block.size < 8:
            continue
        start = max(0, block.a - block.b)
        window = hay[start:start + n + 20]
        best = max(best, difflib.SequenceMatcher(None, window, needle, autojunk=False).ratio())
    return best
