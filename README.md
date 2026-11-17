# Resume Tailor

A Mac desktop app that tailors your resume PDF to a pasted job description and exports a
one-page PDF + DOCX with the important keywords in bold.

## Launch

- **App:** open `dist/Resume Tailor.app` (drag it into `/Applications` if you like).
  First launch of an unsigned app: right-click → Open → Open.
- **From source:** `./run.sh`
- **Rebuild the app after code changes:** `./build_app.sh`

## How it reaches Claude (Settings)

- **My Claude subscription** (default): uses the Claude Code CLI (`claude -p`) with your Claude
  Pro/Max login, so there's no extra cost; it counts toward your plan's usage limits. Requires Claude Code
  installed and logged in (run `claude` once in Terminal).
- **Anthropic API key**: billed per use; the key is stored in the macOS Keychain.

Model: `claude-opus-5-5`. Each call is isolated: no tools, no saved session, no memory of other jobs.

## Workflow

1. **New application** → paste the job description, choose your resume PDF, then click **Tailor resume**.
   Company and role are auto-detected if left blank. The job link is optional and only kept for your records.
2. The app:
   - parses the PDF into sections and checks every parsed bullet against the PDF text,
   - tailors each bullet: keeps the original order and rewrites it in the JD's language wherever your
     resume supports it (accurate generalizations like "39M+ point LIDAR" → "large-scale 3D point cloud
     processing" are allowed; numbers and facts stay), and bolds 1–3 JD keywords in red,
   - may add up to 3 **new points** (max 1 per role) for JD requirements your resume supports but no bullet
     states (e.g. MLflow in Skills + model training → experiment tracking). Each replaces the weakest bullet of
     that role and lists its evidence; it can't contain numbers or tools not on your resume. If the
     fact-check rejects it, the original bullet stays,
   - reorders skills by relevance (it never adds or removes a skill),
   - **fact-checks** each rephrased or new bullet: a rule check (no new numbers or tool names) plus a
     Claude review against your resume. Anything flagged is automatically reverted to your original wording,
   - fits to **one page** by tightening the layout first, then dropping the least relevant bullets,
   - exports `Firstname_Lastname_Company_Role.pdf` and `.docx`.
3. The session page shows the preview and every change: original vs. rephrased, reverted (with the
   reason), and dropped. Per bullet you can choose **Use original wording** and **Include: Auto / Always / Exclude**,
   then click **Re-export**. Editing company/role renames the files.

4. **Emails** (bottom of the session page): **Generate** a post-application email (sent a few days after
   applying: confirms it landed, 3 highlight points matched to the JD, asks for an interview), then a shorter
   **follow-up** for about a week later in the same thread, with one new point. Add an optional recipient first name
   and extra facts to mention (e.g. "happy to travel"); nothing else outside your resume/JD is claimed. Numbers not
   found in your resume or JD are flagged. Drafts are editable, auto-saved per application, and copyable.

There's never a summary section. The uploaded resume isn't stored. Each session stores the JD
snapshot, the tailoring result (including your original bullet text, which the diff and revert need),
and the exported files.

## Data

`~/Library/Application Support/ResumeTailor/` (`sessions.db` plus one folder per session). The
sidebar's **Open data folder** link goes there.

## Headless check

```
"dist/Resume Tailor.app/Contents/MacOS/Resume Tailor" --selftest resume.pdf jd.txt
```

## Code map

| File | Purpose |
|---|---|
| `resume_tailor/app.py` | pywebview window, JS↔Python API, export |
| `resume_tailor/llm.py` | Claude calls (CLI or API), schemas, prompts |
| `resume_tailor/resume_parse.py` | PDF text extraction, structuring, verification |
| `resume_tailor/emails.py` | post-application + follow-up email drafts, number check |
| `resume_tailor/tailor.py` | tailoring pipeline, bold limits, fact-check + auto-revert |
| `resume_tailor/render.py` | ReportLab PDF, one-page fitting, DOCX, preview |
| `resume_tailor/storage.py` | settings, Keychain, SQLite sessions |
| `resume_tailor/ui/` | HTML/CSS/JS interface |
