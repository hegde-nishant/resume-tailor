"""Tailoring pipeline: tailor -> validate bolding/skills -> fact-check (rules + LLM) -> auto-revert."""
import re

from . import llm

BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
MAX_BOLD = 3


def strip_bold(s: str) -> str:
    return s.replace("**", "")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


# ---------------------------------------------------------------- bolding

def clean_bolding(text: str) -> str:
    """Enforce the highlighting limits: at most MAX_BOLD phrases per bullet, each a short phrase.
    Which phrases matter is the model's call (it judges relevance semantically, e.g. "statistical
    analysis" for a JD asking for "statistics"), so no string matching against the JD here."""
    kept = 0

    def repl(m):
        nonlocal kept
        phrase = m.group(1).strip()
        if kept < MAX_BOLD and phrase and len(phrase.split()) <= 5:
            kept += 1
            return f"**{phrase}**"
        return phrase

    out = BOLD_RE.sub(repl, text)
    return out.replace("**", "") if out.count("**") % 2 else out


def bold_original(original: str, candidate_phrases: list[str], keywords: list[str]) -> str:
    """Bold up to MAX_BOLD JD phrases inside unmodified original text (used for reverted/unchanged bullets)."""
    text = original
    used = 0
    seen = set()
    for phrase in candidate_phrases + sorted(keywords, key=len, reverse=True):
        phrase = phrase.strip()
        if used >= MAX_BOLD or not phrase or phrase.lower() in seen:
            continue
        m = re.search(r"(?<![\w*])" + re.escape(phrase) + r"(?![\w*])", text, flags=re.IGNORECASE)
        if not m:
            continue
        # skip if overlapping an existing bold span
        if any(s <= m.start() < e or s < m.end() <= e for s, e in _bold_spans(text)):
            continue
        text = text[:m.start()] + "**" + m.group(0) + "**" + text[m.end():]
        seen.add(phrase.lower())
        used += 1
    return text


def _bold_spans(text):
    return [(m.start(), m.end()) for m in BOLD_RE.finditer(text)]


# ---------------------------------------------------------------- rule-based fact check

# Numbers/metrics. Digits inside a term are not numbers: 3D, 2D, LoD2, YOLOv8, S3, DINOv2.
NUM_RE = re.compile(r"(?<![A-Za-z\d.])\d[\d,]*(?:\.\d+)?(?![\d,]*[Dd]\b)")
SUFFIXES = ("ful", "ing", "ed", "es", "s")


def _numbers(s):
    return {n.replace(",", "").rstrip(".") for n in NUM_RE.findall(s)}


def _tokens(s):
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9+#./-]*[A-Za-z0-9+#]|[A-Za-z0-9]", s)


def _looks_technical(tok: str) -> bool:
    """Tool-name-like tokens: PyTorch, C++, S3, CI/CD, Node.js. All-caps acronyms (APIs, ML, AWS)
    are left to the LLM fact-check, since they are often legitimate terminology swaps."""
    return bool(re.search(r"\d|[+#/]|\.\w|[a-z][A-Z]", tok))


def _stem(t):
    t = t.lower().strip(".")
    for suf in SUFFIXES:
        if t.endswith(suf) and len(t) - len(suf) >= 3:
            return t[: -len(suf)]
    return t


def rule_check(original: str, tailored: str, resume_text_lower: str) -> str:
    """Returns a problem description, or '' if no rule is violated."""
    added_nums = _numbers(tailored) - _numbers(original)
    if added_nums:
        return f"Adds or changes numbers not in the original: {', '.join(sorted(added_nums))}"
    orig_lower = original.lower()
    for tok in _tokens(tailored):
        if tok.lower() in orig_lower:
            continue
        if not _looks_technical(tok):
            continue
        if _stem(tok) in resume_text_lower:
            continue
        return f"Introduces a term not in your resume: {tok}"
    return ""


# ---------------------------------------------------------------- pipeline

def all_bullets(resume: dict):
    for section in ("experience", "projects"):
        for entry in resume[section]:
            yield from entry["bullets"]


def resume_for_llm(resume: dict) -> dict:
    def entries(section, prefix):
        return [
            {"entry_id": f"{prefix}{i}", "title": e["title"], "organization": e["organization"], "dates": e["dates"],
             "bullets": [{"id": b["id"], "text": b["original"]} for b in e["bullets"] if b.get("status") not in ("added", "rejected")]}
            for i, e in enumerate(resume[section])
        ]
    return {"experience": entries("experience", "e"), "projects": entries("projects", "p"), "skills": resume["skills"]}


def resume_plaintext(resume: dict) -> str:
    parts = [resume["name"], *resume["contact"]]
    for e in resume["education"]:
        parts += [e["school"], e["degree"], *e["details"]]
    for b in all_bullets(resume):
        parts.append(b["original"])
    for e in resume["experience"] + resume["projects"]:
        parts += [e["title"], e["organization"]]
    for s in resume["skills"]:
        parts += [s["category"], *s["items"]]
    return "\n".join(parts)


def _validate_skills(original: list[dict], proposed: list[dict]) -> list[dict]:
    """Accept the reordered skills only if it is an exact permutation of the original."""
    orig = {s["category"]: s["items"] for s in original}
    prop = {s["category"]: s["items"] for s in proposed}
    if set(orig) != set(prop) or len(proposed) != len(original):
        return original
    for cat, items in orig.items():
        if sorted(items) != sorted(prop[cat]):
            return original
    return [{"category": s["category"], "items": list(s["items"])} for s in proposed]


MAX_NEW = 3


def _entries_by_id(resume: dict) -> dict:
    return {f"{prefix}{i}": e for section, prefix in (("experience", "e"), ("projects", "p"))
            for i, e in enumerate(resume[section])}


def tailor_resume(resume: dict, jd_text: str, progress=lambda msg: None) -> dict:
    """Mutates `resume` with tailoring results and returns the full session result.

    Bullet statuses: unchanged / rephrased / reverted (rephrase failed the fact-check, original kept) /
    added (new bullet built from resume evidence) / rejected (new bullet failed the fact-check, not used).
    `removed` marks a bullet taken out to make room for an accepted new bullet in the same role."""
    progress("Tailoring bullets to the job description…")
    context = resume_for_llm(resume)
    out = llm.tailor(context, jd_text)

    keywords = [k for k in out.jd_keywords if k.strip()]
    by_id = {b.id: b for b in out.bullets}
    resume_lower = resume_plaintext(resume).lower()
    entries = _entries_by_id(resume)

    to_judge = []
    for b in all_bullets(resume):
        t = by_id.get(b["id"])
        wants_remove = bool(t) and t.action == "remove"
        tailored = clean_bolding(t.text.strip()) if t and not wants_remove else b["original"]
        bold_phrases = [m.group(1) for m in BOLD_RE.finditer(tailored)]
        b.update({
            "tailored": tailored,
            "original_bold": bold_original(b["original"], bold_phrases, keywords),
            "relevance": max(1, min(10, t.relevance)) if t else 5,
            "status": "unchanged",
            "problem": "",
            "use_original": False,
            "include": None,   # None = automatic; True/False = user's choice
            "dropped": False,
            "removed": False,
            "remove_requested": wants_remove,
        })
        if wants_remove or _norm(strip_bold(tailored)) == _norm(b["original"]):
            b["tailored"] = b["original_bold"] if wants_remove else bold_original(b["original"], bold_phrases, [])
            continue
        b["status"] = "rephrased"
        problem = rule_check(b["original"], strip_bold(tailored), resume_lower)
        if problem:
            b["status"], b["problem"] = "reverted", problem
        else:
            to_judge.append({"id": b["id"], "kind": "rephrase", "original": b["original"], "tailored": strip_bold(tailored)})

    # New bullets: each takes the place of a bullet the model marked "remove" in the same role.
    new_items, used_slots = [], set()
    for k, nb in enumerate(out.new_bullets):
        entry = entries.get(nb.entry_id)
        if entry is None or len(new_items) >= MAX_NEW or not nb.text.strip():
            continue
        slot = next((b for b in entry["bullets"] if b["id"] == nb.replaces and b["status"] not in ("added", "rejected")), None)
        if slot is None or slot["id"] in used_slots:
            continue
        used_slots.add(slot["id"])
        text = clean_bolding(nb.text.strip())
        nbd = {
            "id": f"{nb.entry_id}n{k}", "original": "", "original_bold": "", "tailored": text,
            "relevance": max(1, min(10, nb.relevance)), "status": "added", "problem": "",
            "evidence": nb.evidence.strip(), "replaces": slot["id"], "use_original": False,
            "include": None, "dropped": False, "removed": False,
        }
        problem = rule_check("", strip_bold(text), resume_lower)
        if problem:
            nbd["status"], nbd["problem"] = "rejected", problem
        else:
            to_judge.append({"id": nbd["id"], "kind": "new", "role": f"{entry['title']} ({entry['dates']})",
                             "evidence": nbd["evidence"], "tailored": strip_bold(text)})
        entry["bullets"].insert(entry["bullets"].index(slot) + 1, nbd)
        new_items.append(nbd)

    if to_judge:
        progress(f"Fact-checking {len(to_judge)} rewritten and new bullets against your resume…")
        verdicts = {v.id: v for v in llm.fact_check(to_judge, context).verdicts}
        for b in all_bullets(resume):
            if b["status"] not in ("rephrased", "added"):
                continue
            v = verdicts.get(b["id"])
            failed = "reverted" if b["status"] == "rephrased" else "rejected"
            if v is None:
                b["status"], b["problem"] = failed, "Fact-check returned no verdict; not used to be safe."
            elif not v.faithful:
                b["status"], b["problem"] = failed, v.problem or "Fact-check flagged an unsupported claim."

    # A bullet is only removed if its replacement survived the fact-check; otherwise it stays.
    accepted = {nb["replaces"] for nb in new_items if nb["status"] == "added"}
    for b in all_bullets(resume):
        if b.get("remove_requested"):
            b["removed"] = b["id"] in accepted
        b.pop("remove_requested", None)

    skills_tailored = _validate_skills(resume["skills"], [s.model_dump() for s in out.skills])
    resume["skills_original"] = resume["skills"]
    resume["skills"] = skills_tailored
    return {"resume": resume, "jd_keywords": keywords}


def auto_excluded(b: dict) -> bool:
    """Left out unless the user picks 'Always include': removed to make room, or a rejected new bullet."""
    return bool(b.get("removed")) or b.get("status") == "rejected"


def final_text(b: dict) -> str:
    """The text that goes into the exported resume for a bullet."""
    if b["status"] in ("added", "rejected"):
        return b["tailored"]
    if b["status"] == "reverted" or b["use_original"]:
        return b["original_bold"]
    return b["tailored"]
