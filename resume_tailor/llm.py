"""Claude calls. Every call is stateless: no memory carries over between sessions.

Two engines:
- "subscription" (default): the Claude Code CLI (`claude -p`) using your Claude Pro/Max login.
- "api": the Anthropic API with an API key (billed separately).
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Literal, Optional

import anthropic
from pydantic import BaseModel

from . import storage


class LLMError(Exception):
    pass


# ---------------------------------------------------------------- schemas

class EducationEntry(BaseModel):
    school: str
    degree: str
    location: str
    dates: str
    details: list[str]


class ExperienceEntry(BaseModel):
    title: str
    organization: str
    location: str
    dates: str
    bullets: list[str]


class SkillCategory(BaseModel):
    category: str
    items: list[str]


class ParsedResume(BaseModel):
    name: str
    contact: list[str]
    education: list[EducationEntry]
    experience: list[ExperienceEntry]
    projects: list[ExperienceEntry]
    skills: list[SkillCategory]


class JobInfo(BaseModel):
    is_job_posting: bool
    company: str
    role: str


class TailoredBullet(BaseModel):
    id: str
    action: Literal["keep", "rephrase", "remove"]
    text: str
    relevance: int


class NewBullet(BaseModel):
    entry_id: str
    replaces: str
    text: str
    evidence: str
    relevance: int


class TailorOutput(BaseModel):
    jd_keywords: list[str]
    bullets: list[TailoredBullet]
    new_bullets: list[NewBullet]
    skills: list[SkillCategory]


class Verdict(BaseModel):
    id: str
    faithful: bool
    problem: str


class FactCheckOutput(BaseModel):
    verdicts: list[Verdict]


# ---------------------------------------------------------------- client

def _client() -> anthropic.Anthropic:
    key = storage.get_api_key()
    if not key:
        raise LLMError("No Anthropic API key set. Open Settings and paste your key.")
    return anthropic.Anthropic(api_key=key, timeout=600, max_retries=3)


def _parse(output_format, system: str, user: str, effort: str, max_tokens: int = 16000):
    if storage.get_engine() == "subscription":
        return _parse_cli(output_format, system, user, effort)
    return _parse_api(output_format, system, user, effort, max_tokens)


# ---------------------------------------------------------------- engine: Claude Code CLI

CLI_CANDIDATES = [
    "/opt/homebrew/bin/claude", "/usr/local/bin/claude",
    str(Path.home() / ".local/bin/claude"), str(Path.home() / ".claude/local/claude"),
    str(Path.home() / ".npm-global/bin/claude"),
]


def find_cli() -> str:
    """GUI apps don't inherit the shell PATH, so check the usual install locations too."""
    custom = storage.load_settings().get("claude_path")
    if custom and os.access(custom, os.X_OK):
        return custom
    found = shutil.which("claude")
    if found:
        return found
    for c in CLI_CANDIDATES:
        if os.access(c, os.X_OK):
            return c
    return ""


def _parse_cli(output_format, system: str, user: str, effort: str):
    cli = find_cli()
    if not cli:
        raise LLMError("Claude Code isn't installed (the `claude` command was not found). "
                       "Install it from claude.com/claude-code and log in, or use an API key in Settings.")
    cmd = [
        cli, "-p",
        "--model", storage.get_model(),
        "--effort", effort,
        "--output-format", "json",
        "--json-schema", json.dumps(output_format.model_json_schema()),
        "--system-prompt", system,
        "--tools", "",
        # isolation: no saved session, no user/project settings, MCP servers, or skills
        "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
    ]
    env = {**os.environ, "PATH": os.environ.get("PATH", "") + ":/opt/homebrew/bin:/usr/local/bin"}
    # Claude Code reads its login from the Keychain, which needs the user identity in the environment.
    import getpass
    env.setdefault("USER", getpass.getuser())
    env.setdefault("LOGNAME", env["USER"])
    with tempfile.TemporaryDirectory() as cwd:  # empty dir: no CLAUDE.md or project context
        try:
            proc = subprocess.run(cmd, input=user, capture_output=True, text=True, cwd=cwd, env=env, timeout=900)
        except subprocess.TimeoutExpired:
            raise LLMError("Claude took too long to respond (15 min). Try again.")
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        detail = (proc.stderr or proc.stdout).strip()[:400]
        if "login" in detail.lower() or "auth" in detail.lower():
            raise LLMError("Claude Code is not logged in. Open Terminal, run `claude`, and log in with your Claude account.")
        raise LLMError(f"Claude Code failed: {detail or 'no output'}")
    if out.get("is_error") or out.get("subtype") != "success":
        msg = str(out.get("result") or out.get("subtype") or "unknown error")
        low = msg.lower()
        if "limit" in low:
            raise LLMError(f"Claude usage limit reached for your plan: {msg}")
        if "login" in low or "auth" in low or "api key" in low:
            raise LLMError(f"Claude Code is not logged in. Open Terminal, run `claude`, and log in. ({msg})")
        raise LLMError(f"Claude returned an error: {msg}")
    data = out.get("structured_output")
    if data is None:
        try:
            data = json.loads(out.get("result") or "")
        except json.JSONDecodeError:
            raise LLMError("Claude returned an unreadable response. Try again.")
    try:
        return output_format.model_validate(data)
    except Exception as e:
        raise LLMError(f"Claude's response didn't match the expected format: {e}")


def test_cli() -> str:
    """Returns '' if the CLI works with the configured model, else a problem description."""
    try:
        r = _parse_cli(JobInfo, "Extract the company and role.", "Data Scientist at Acme Corp. We need SQL and Python.", "low")
        return "" if r.company else "Claude Code responded, but the test output was empty."
    except LLMError as e:
        return str(e)


# ---------------------------------------------------------------- engine: Anthropic API

def _parse_api(output_format, system: str, user: str, effort: str, max_tokens: int):
    try:
        resp = _client().messages.parse(
            model=storage.get_model(),
            max_tokens=max_tokens,
            thinking={"type": "adaptive"},
            output_config={"effort": effort},
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=output_format,
        )
    except anthropic.AuthenticationError:
        raise LLMError("The Anthropic API key was rejected. Check it in Settings.")
    except anthropic.PermissionDeniedError as e:
        raise LLMError(f"API key lacks permission for this model: {e.message}")
    except anthropic.NotFoundError as e:
        raise LLMError(f"Model not found ({storage.get_model()}): {e.message}")
    except anthropic.RateLimitError:
        raise LLMError("Rate limited by the Anthropic API. Wait a minute and try again.")
    except anthropic.APIStatusError as e:
        raise LLMError(f"Anthropic API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        raise LLMError("Could not reach the Anthropic API. Check your internet connection.")
    if resp.stop_reason == "refusal":
        raise LLMError("The model declined this request.")
    if resp.stop_reason == "max_tokens":
        raise LLMError("The model response was cut off (too long). Try again.")
    if resp.parsed_output is None:
        raise LLMError("The model returned an unreadable response. Try again.")
    return resp.parsed_output


def test_key(key: str) -> str:
    try:
        client = anthropic.Anthropic(api_key=key.strip(), timeout=60, max_retries=1)
        client.models.retrieve(storage.get_model())
        return ""
    except anthropic.AuthenticationError:
        return "Key rejected (authentication failed)."
    except anthropic.NotFoundError:
        return f"Key works, but model {storage.get_model()} is not available to it."
    except anthropic.APIConnectionError:
        return "Could not reach the Anthropic API."
    except anthropic.APIStatusError as e:
        return f"API error {e.status_code}: {e.message}"


# ---------------------------------------------------------------- calls

PARSE_SYSTEM = """You convert the extracted text of a resume PDF into structured JSON.

Rules:
- Copy all text VERBATIM. Do not fix typos, rephrase, shorten, merge, or add anything.
- The only allowed cleanups: join lines that were wrapped mid-sentence, remove bullet glyphs (●, •, -, ▪) and stray zero-width/odd whitespace characters.
- Each bullet point becomes one string in `bullets`, in the original order.
- `contact`: each contact item (phone, email, LinkedIn, GitHub, website, location) as a separate string, as written. If a list of hyperlink targets is provided, you may use the full URL for an item whose visible text is a shortened version of it.
- `experience`: jobs/positions. `organization` is the company/employer. `projects`: project entries (title = project name, organization = affiliation or "" ). Leave lists empty if the section does not exist.
- `education.details`: extra lines under a degree (GPA, coursework, honors), verbatim; empty list if none.
- `skills`: each category line as {category, items}; split items on commas, but keep parenthesized groups together, e.g. "AWS (S3, Sagemaker)" is ONE item. If skills have no categories, use a single category named "Skills".
- IGNORE any summary / objective / profile section entirely.
- Use "" for any field that is missing."""


def parse_resume(raw_text: str, links: list[str]) -> ParsedResume:
    user = f"<resume_text>\n{raw_text}\n</resume_text>"
    if links:
        user += "\n<hyperlink_targets>\n" + "\n".join(links) + "\n</hyperlink_targets>"
    return _parse(ParsedResume, PARSE_SYSTEM, user, effort="low")


JOB_SYSTEM = """You receive a job description pasted by the user.

- `is_job_posting`: false if the text is clearly not a job description (e.g. empty, random text, a resume).
- `company`: the hiring company's name in its short common form (e.g. "Stripe", not "Stripe, Inc."). "" if not stated.
- `role`: the job title as posted. "" if not stated."""


def extract_job(jd_text: str) -> JobInfo:
    return _parse(JobInfo, JOB_SYSTEM, f"<job_description>\n{jd_text[:150000]}\n</job_description>", effort="low")


TAILOR_SYSTEM = """You tailor a resume to a job description (JD) so a recruiter immediately sees the JD's requirements in it. The resume is the GROUND TRUTH: you never invent experience. But you SHOULD actively use the JD's language wherever the resume genuinely supports it; a tailored resume that barely changes is a failure.

Step 1. Read the JD and list its key requirements (responsibilities, skills, tools, qualifications), in the JD's own wording.

Step 2. For EVERY existing bullet (by id), choose an `action`:
- "rephrase" (the default for any bullet in an ML/technical role that relates to the JD): rewrite it so it speaks the JD's language.
  * Lead with the part most relevant to the JD; restructure the sentence freely.
  * Use JD phrases that ACCURATELY describe what the bullet states, including fair generalizations: e.g. "39M+ point LIDAR" -> "large-scale 3D point cloud processing"; "multimodal data (RGB, thermal, 3D point cloud)" -> "diverse sensor inputs (RGB, thermal, 3D point clouds)"; "YOLOv8, Mask R-CNN" pipeline -> "object detection and segmentation pipeline"; "computer vision systems" -> "perception systems" when the JD says perception.
  * Keep every number exactly as written and keep the bullet's facts (what was built, with which tools, what result). Do not inflate verbs or scope ("contributed" never becomes "led"; one city is not "global").
  * Keep it to roughly the same length (at most ~25% longer).
- "keep": the bullet is already well aligned, or it has nothing to do with the JD.
- "remove": ONLY to make room for a new bullet in the SAME role (see step 3) that serves the JD better; pick the least JD-relevant bullet of that role. Its `text` should be the original text.

Step 3. `new_bullets` (0 to 3 in total, at most 1 per role): add a new bullet only for a key JD requirement that NO existing bullet covers but the resume clearly supports. Valid evidence: the same role's bullets, tools listed in the Skills section that fit that role's work, and work that is a necessary, standard part of what that role's bullets already describe (e.g. training detection/segmentation models on client inspection imagery means curating and annotating training data; MLflow/W&B in Skills plus model training in that role supports experiment tracking and model versioning).
  * `entry_id`: the role it belongs to. `replaces`: the id of the bullet you marked "remove" in that role (required: new bullets always take a removed bullet's place).
  * `evidence`: one sentence naming the exact resume facts it is based on.
  * The new bullet must contain NO numbers or metrics, NO outcomes that aren't stated elsewhere, NO tools absent from the resume, and must not claim seniority, team leadership, or scope beyond the resume. Write it in the same style as the other bullets: concrete verb first, what was done, with which tools.
  * Never add a bullet to a role whose work doesn't support it (e.g. no ML bullets in a firmware role).

For all bullet text:
- Highlight the 1 to 3 phrases that most directly match the JD's important keywords by wrapping them in **double asterisks**. Bold a keyword or short key phrase (1-4 words), never whole clauses. Bold 0 if nothing matches.
- `relevance`: integer 1-10, how relevant the bullet is to this job (10 = directly demonstrates a core requirement). Used to decide which bullets to drop if the resume exceeds one page.

Also return:
- `jd_keywords`: the 15-30 most important skills/tools/concepts/qualifications from the JD, as short phrases in the JD's wording.
- `skills`: the skills section with the SAME categories and EXACTLY the same items (same spelling), but within each category reorder items so the most JD-relevant come first; you may also reorder the categories by relevance. Never add, remove, or rename items or categories.

Never reorder bullets (new bullets take the place of the bullet they replace). Do not write a summary. Return every existing bullet id exactly once."""


def tailor(resume_for_llm: dict, jd_text: str) -> TailorOutput:
    user = (
        f"<job_description>\n{jd_text}\n</job_description>\n\n"
        f"<resume>\n{json.dumps(resume_for_llm, indent=1)}\n</resume>"
    )
    return _parse(TailorOutput, TAILOR_SYSTEM, user, effort="high", max_tokens=32000)


FACTCHECK_SYSTEM = """You are a fact-checker for tailored resume bullets. <resume> (original wording, plus the Skills section) is the ground truth. Your job is to stop fabrication, not to stop good tailoring.

Each item has a `kind`:

kind "rephrase": `original` is the bullet as written; `tailored` is a rewrite.
- FAITHFUL: synonym swaps; using the job's terminology for the same thing; accurate generalizations (e.g. "39M+ point LIDAR" -> "large-scale 3D point cloud processing", "RGB, thermal, 3D point cloud" -> "diverse sensor inputs", "YOLOv8 + Mask R-CNN pipeline" -> "object detection and segmentation pipeline"); restructuring, reordering clauses, shortening.
- NOT FAITHFUL: changes or adds any number; adds a tool, method, outcome, metric, domain, or responsibility the original doesn't state; inflates the claim ("assisted" -> "led", "a city" -> "global", "prototype" -> "production system"); drops a qualifier in a way that changes meaning.

kind "new": `tailored` is a NEW bullet added to `role`, and `evidence` is the tailor's justification.
- FAITHFUL only if every claim is directly supported by that role's bullets in <resume>, by tools in the Skills section that plausibly fit that role's work, or is a necessary, standard part of work that role's bullets already state (e.g. training supervised detection models implies preparing/annotating training data).
- NOT FAITHFUL: any number or metric; any outcome not stated in the resume; any tool not in the resume; seniority, leadership, team size, or scope the resume doesn't show; work unrelated to what that role did.

`problem`: one short sentence naming the unsupported claim (empty string if faithful). Return one verdict per id."""


def fact_check(pairs: list[dict], resume_context: dict) -> FactCheckOutput:
    user = (f"<resume>\n{json.dumps(resume_context, indent=1)}\n</resume>\n\n"
            "<items>\n" + json.dumps(pairs, indent=1) + "\n</items>")
    return _parse(FactCheckOutput, FACTCHECK_SYSTEM, user, effort="medium")


class EmailDraft(BaseModel):
    subject: str
    body: str


STYLE_SAMPLE = """Hi Jordan,

I hope you are doing well and it's a lovely day in Detroit. I wanted to follow up on my application for the Edge AI/Computer Vision Engineer role. Just wanna make sure it landed. I know these things can get buried!

I'd love the opportunity to interview for this role and make my case. For reference,

In my current role, I built object detection and segmentation pipelines (YOLOv8, RF-DETR) on real field inspection data and cut false detections by 40%. Right now I'm working on getting those models running reliably on edge hardware.
In my previous role as a Software Engineer, I spent 4 years shipping C++ code, managing release branches with Git, and keeping our Jenkins CI/CD pipelines stable.
I have an M.S. in Data Science and a B.E. in Electronics and Communication, work daily on Linux with Python and Docker, and I'm happy to travel regularly to client sites.

If this falls outside of your team's scope, I'd still appreciate some pointers on the right POC. Thanks for your time. Resume is attached here as well.

Best regards,
Nishant"""

EMAIL_COMMON = """You write short emails a job applicant sends to a recruiter or hiring manager after applying. They must read like a real person typed them: professional, warm, a bit of personality, never quirky, never salesy.

FACTS: Everything you say about the applicant must come from <resume> or <applicant_notes>. Never invent or round numbers, tools, titles, employers, degrees, outcomes, or willingness (e.g. to travel or relocate) that are not stated there. Years at a job may be stated only when they follow plainly from the dates. Facts about the company or role must come from <job_description>. Never claim to know anything about the recipient personally. Never invent the applicant's feelings, preferences, or motivations ("the part of my work I enjoy most", "I've always loved ...") unless <applicant_notes> states them. Don't make anything up: if a sentence needs a fact you don't have, drop the sentence.

HIGHLIGHT POINTS (how the applicant's experience is described):
- NEVER name an employer, lab, client, or school anywhere in the email. Refer to roles by position: "In my current role, ...", "In my previous role as a <title>, ...", "Before that, as a <title>, ...", "Earlier, as a <title>, ...". Degrees are named without the school ("an M.S. in Data Science").
- Roles are labelled in <resume> as [current role], [previous role], [role before that], [earlier role]. Points about roles must appear in exactly that order (current first, then going back in time). Skip a role if it isn't relevant, but never reorder. A role may get more than one point (e.g. two from the current role when it's clearly the best match); a role's points stay together. Don't include an older role just to cover it. A final point about degrees/skills (or a project, described without an organization) may come after the role points.
- The [current role] point must END with a short present-tense clause about what the applicant is doing now, so it's clear they're still working and building (e.g. "and I'm currently extending that pipeline to new sensor types", "Right now I'm focused on ..."). It must describe continuing work the resume already states for that role (e.g. "Right now I'm still building out those drift checks"), never a new task, project, or plan. No numbers at all in that clause, no outcomes, no tools absent from the resume. If no role is marked [current role], use "In my most recent role" in past tense instead.
- Write each point the way a person talks about their own work, not like a resume line: first person, one clear thing they did and why it mattered, at most 2 to 3 tools named per point, no stacked jargon, no "actionable insights", "end-to-end", "from scratch", "robust", "cutting-edge", "scalable solutions".
CHOOSING POINTS (the reader asks "why should I care?"; every point must answer it):
- First identify the JD's top responsibilities and requirements, most central first. Each highlight point must answer one of them; choose resume facts by how directly they show what this reader needs, not by how impressive they sound. Lead each point with the part that matches the JD (e.g. drift checks = monitoring data health), not with the project's backstory.
- Keep numbers the reader can appreciate without domain knowledge (counts, % improvements, speedups: "100+ releases", "15x faster", "35% fewer build failures"). Drop metrics that only make sense in the applicant's old domain (e.g. "energy and phase error", "LoD2 accuracy"); describe that result in plain words or leave it out.
- If the JD asks for communicating findings to stakeholders/leadership, reporting, or visualization, include a point showing it when the resume supports it.
- If the JD lists a degree as required or preferred, mention the applicant's matching degree.
- Don't claim fit ("I'd be a great fit", "my work carries over"); show it through the points.

- GENERIC JD / WEAK MATCH: if the JD's requirements are mostly the generic duties of a typical data scientist, ML engineer, etc., or few resume facts match the JD directly, use common sense to connect the applicant's real work to what the role does. Pick the resume facts that are the closest real-world equivalent of each JD duty and say plainly how they carry over (e.g. tracking ML model performance with SQL and statistical analysis -> "the same kind of monitoring you do on production data"; validating firmware releases for data-center storage -> checking correctness before anything reaches production). The connection is framing only: the facts themselves still come only from <resume>, and you never claim experience in the JD's domain (e.g. finance or trading) unless the resume shows it.

VOICE (match the style sample's tone and structure, not its facts, which belong to a different application):
- Plain, conversational sentences; contractions are fine; vary sentence length.
- Nothing weird or awkward: no forced personal touches, no mentioning the job's city or location in the body or greeting (it is only in the subject), no guesses about where the recipient is. If a sentence would sound odd said out loud to a recruiter, cut it. No jokes, no puns, no emoji.
- At most one exclamation mark in the whole email.
- Banned: em dashes (use commas or periods), semicolons, "I hope this email finds you well", "I am writing to", "passionate", "thrilled", "excited to leverage", "leverage", "synergy", "delve", "esteemed", "align perfectly", "perfect fit", "I believe I would be a great fit", "proven track record", "dynamic", "fast-paced", "rest assured", "at your earliest convenience".
- Plain text only: no markdown, no bold, no bullet symbols. Each highlight point goes on its own line, like the sample.

GREETING/SIGN-OFF: "Hi <recipient first name>," if a recipient is given, otherwise "Hi there,". Sign off with "Best regards," and the applicant's first name on the next line.

SUBJECT: short and specific, include the role title, no clickbait. Always try to include the job location in parentheses at the end, taken from <job_description> or <applicant_notes> (all listed offices joined with "/", short city names), e.g. "Following up: Data Scientist application (Berkeley/NYC)". "Remote" counts as a location. If no location is stated anywhere, leave the parentheses out; never guess one (e.g. "Following up: Data Scientist application")."""

INITIAL_EMAIL_SYSTEM = EMAIL_COMMON + """

THIS EMAIL: sent a few days after applying, to make sure the application was seen and to ask for an interview.
- Opening: a friendly line, then say you applied for <role> and want to make sure it landed, and that you'd love the chance to interview.
- Then a short line like "For reference," followed by 3 to 5 highlight points (each 1 to 2 sentences, max ~40 words), following HIGHLIGHT POINTS and CHOOSING POINTS. Use 4 or 5 only when each extra point covers a different top JD requirement; never pad. If the match is weak or the JD is generic, follow GENERIC JD / WEAK MATCH.
- WHY THIS COMPANY (right AFTER the highlight points, as its own short paragraph): one or two sentences on why this job interests the applicant. Use <applicant_notes> if they give a reason. Otherwise tie the points just made to something specific the JD says about the work, stated as a fact about the work, not a feeling you can't back up (e.g. "That's the kind of work this role is built around, and I like that data insights sit at the center of how Voleon runs its business."). Sound like a person, not the JD: don't list the JD's duties back to them. Never start with or use "What drew me" or "I was drawn to". No flattery ("industry leader", "renowned"), and never claim a personal history with the company or its domain that the resume and notes don't show.
- Close: if it's not their area, ask to be pointed to the right person; thank them; mention the resume is attached.
- 150 to 260 words in the body."""

FOLLOWUP_EMAIL_SYSTEM = EMAIL_COMMON + """

THIS EMAIL: a polite nudge sent about a week after the <previous_email> got no reply. It goes in the same thread.
- Subject: "Re: " plus the previous email's subject.
- Briefly reference the earlier note without guilt-tripping (no "just bumping this", no "as per my last email").
- Add ONE new, relevant point from the resume that the previous email did not use (one sentence), so the nudge carries some value. Describe it by role position ("In my previous role as ..."), never by employer name.
- Restate interest in one sentence, offer to share more or hop on a quick call, and ask again (lightly) for the right contact if it's not them.
- Different opening line from the previous email. 60 to 110 words in the body. Do not repeat the previous email's highlight points."""


def write_email(kind: str, *, resume_facts: str, jd_text: str, company: str, role: str,
                first_name: str, recipient: str, notes: str, previous: dict | None = None,
                feedback: str = "") -> EmailDraft:
    system = INITIAL_EMAIL_SYSTEM if kind == "initial" else FOLLOWUP_EMAIL_SYSTEM
    user = (
        f"<style_sample>\n{STYLE_SAMPLE}\n</style_sample>\n\n"
        f"<application>\ncompany: {company}\nrole: {role}\napplicant first name: {first_name}\n"
        f"recipient first name: {recipient or '(unknown)'}\n</application>\n\n"
        f"<applicant_notes>\n{notes or '(none)'}\n</applicant_notes>\n\n"
        f"<resume>\n{resume_facts}\n</resume>\n\n"
        f"<job_description>\n{jd_text[:60000]}\n</job_description>"
    )
    if previous:
        user += f"\n\n<previous_email>\nSubject: {previous['subject']}\n\n{previous['body']}\n</previous_email>"
    if feedback:
        user += f"\n\n<revision_required>\n{feedback}\n</revision_required>"
    return _parse(EmailDraft, system, user, effort="medium", max_tokens=8000)


def model_dump(obj: Optional[BaseModel]):
    return obj.model_dump() if obj is not None else None
