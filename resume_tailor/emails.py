"""Post-application email and follow-up drafts for a session, grounded in the resume and JD."""
import re
from datetime import datetime

from . import llm
from .tailor import NUM_RE, final_text, resume_plaintext, strip_bold

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
PRESENT_RE = re.compile(r"\b(present|current|now|ongoing|today)\b", re.I)
DATE_RE = re.compile(r"(?:\b([A-Za-z]{3})[a-z]*\.?\s+|\b(\d{1,2})/)?((?:19|20)\d{2})\b")
POSITION_LABELS = ["previous role", "role before that"]


def _date_points(dates: str) -> list[tuple[int, int]]:
    pts = []
    for mon_name, mon_num, year in DATE_RE.findall(dates or ""):
        month = MONTHS.get(mon_name.lower()[:3], 0) if mon_name else int(mon_num or 0)
        pts.append((int(year), month))
    return pts


def ordered_roles(resume: dict) -> list[tuple[str, dict]]:
    """Experience entries newest first (by end date, then start date), each with a position label.
    Roles whose dates say Present are current. Entries without readable dates keep resume order."""
    exp = resume["experience"]

    def key(item):
        i, e = item
        pts = _date_points(e["dates"])
        current = bool(PRESENT_RE.search(e["dates"] or ""))
        end = (9999, 12) if current else (max(pts) if pts else None)
        start = min(pts) if pts else (0, 0)
        return (end is not None, end or (0, 0), start, -i)

    ranked = [e for _, e in sorted(enumerate(exp), key=key, reverse=True)]
    if not any(_date_points(e["dates"]) or PRESENT_RE.search(e["dates"] or "") for e in exp):
        ranked = list(exp)
    out, past = [], 0
    for e in ranked:
        if PRESENT_RE.search(e["dates"] or ""):
            label = "current role" if not out else "also a current role"
        elif not out:
            label = "most recent role (ended)"
        else:
            label = POSITION_LABELS[past] if past < len(POSITION_LABELS) else "earlier role"
            past += 1
        out.append((label, e))
    return out


def resume_facts(resume: dict) -> str:
    """Plain-text resume for the email writer: roles labelled by position, newest first, exported wording."""
    lines = [f"Name: {resume['name']}", "\nEXPERIENCE (newest first; refer to roles by label + title, never by organization)"]
    for label, e in ordered_roles(resume):
        lines.append(f"- [{label}] {e['title']} | organization (do not name): {e['organization']} | {e['dates']}")
        for b in e["bullets"]:
            if b.get("status") == "rejected":
                continue  # failed the fact-check: not a usable fact
            lines.append(f"    * (JD relevance {b.get('relevance', 5)}/10) {strip_bold(final_text(b))}")
    if resume["projects"]:
        lines.append("\nPROJECTS (describe without naming any organization)")
        for e in resume["projects"]:
            lines.append(f"- {e['title']} | {e['dates']}")
            lines += [f"    * {strip_bold(final_text(b))}" for b in e["bullets"] if b.get("status") != "rejected"]
    if resume["education"]:
        lines.append("\nEDUCATION (name the degree, never the school)")
        for e in resume["education"]:
            lines.append(f"- {e['degree']} | school (do not name): {e['school']} | {e['dates']}")
            lines += [f"    * {d}" for d in e["details"]]
    if resume["skills"]:
        lines.append("\nSKILLS")
        lines += [f"- {s['category']}: {', '.join(s['items'])}" for s in resume["skills"]]
    return "\n".join(lines)


def _org_names(resume: dict) -> list[str]:
    """Employer/lab/school names that must not appear, including parenthesized parts:
    'Toshiba (KIOXIA America, Inc)' -> ['Toshiba (KIOXIA America, Inc)', 'Toshiba', 'KIOXIA America']."""
    names = []
    raw = [e["organization"] for e in resume["experience"] + resume["projects"]] + [e["school"] for e in resume["education"]]
    for org in raw:
        org = (org or "").strip()
        if not org:
            continue
        names.append(org)
        for piece in re.split(r"[()\[\],/|]| - ", org):
            piece = re.sub(r"\b(inc|llc|ltd|corp|co|plc|gmbh)\.?$", "", piece.strip(), flags=re.I).strip(" .,")
            if len(piece) >= 3 and piece not in names:
                names.append(piece)
    return names


def _named_orgs(text: str, names: list[str], company: str) -> list[str]:
    hit = []
    for n in names:
        if company and n.lower() == company.lower():
            continue  # the hiring company itself may be named
        if re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", text, re.I) and n not in hit:
            hit.append(n)
    return hit


def _tidy(text: str) -> str:
    text = re.sub(r"\s*[—–]\s*", ", ", text)        # no em/en dashes
    text = text.replace("**", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _unsupported_numbers(body: str, sources: str) -> list[str]:
    """Numbers in the email that appear nowhere in the resume, JD or notes (could be invented)."""
    have = {n.replace(",", "") for n in NUM_RE.findall(sources)}
    out = []
    for n in NUM_RE.findall(body):
        n = n.replace(",", "").rstrip(".")
        if n not in have and n not in out:
            out.append(n)
    return out


def generate(session: dict, kind: str, recipient: str, notes: str) -> dict:
    """Write the 'initial' or 'followup' email and return the session's updated emails dict."""
    result = session["result"]
    resume = result["resume"]
    emails = result.get("emails") or {}
    previous = None
    if kind == "followup":
        previous = emails.get("initial")
        if not previous:
            raise llm.LLMError("Generate the post-application email first; the follow-up builds on it.")
    first_name = (resume["name"].split() or [""])[0]
    facts = resume_facts(resume)
    args = dict(resume_facts=facts, jd_text=session["jd_text"], company=session["company"], role=session["role"],
                first_name=first_name, recipient=recipient.strip(), notes=notes.strip(), previous=previous)
    names = _org_names(resume)

    draft = llm.write_email(kind, **args)
    subject, body = _tidy(draft.subject), _tidy(draft.body)
    named = _named_orgs(subject + "\n" + body, names, session["company"])
    if named:  # one rewrite with explicit feedback
        draft = llm.write_email(kind, **args, feedback=(
            f"Your draft named these organizations: {', '.join(named)}. Rewrite it without naming any employer, "
            "lab, client, or school; refer to roles by position (\"In my current role\", \"In my previous role as a ...\")."))
        subject, body = _tidy(draft.subject), _tidy(draft.body)
        named = _named_orgs(subject + "\n" + body, names, session["company"])

    warnings = []
    if named:
        warnings.append(f"Still names: {', '.join(named)}. Edit those out before sending.")
    sources = "\n".join([resume_plaintext(resume), facts, session["jd_text"], notes])
    odd = _unsupported_numbers(subject + "\n" + body, sources)
    if odd:
        warnings.append(f"Double-check these numbers, they aren't in your resume or the JD: {', '.join(odd)}.")
    emails.update({"recipient": recipient.strip(), "notes": notes.strip()})
    emails[kind] = {
        "subject": subject,
        "body": body,
        "warning": " ".join(warnings),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    return emails
