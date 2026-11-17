"""Desktop app: a pywebview window whose JavaScript UI calls the `Api` methods below."""
import json
import re
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

import webview

from . import emails, llm, render, storage
from .resume_parse import ResumeError, parse_resume_pdf
from .tailor import all_bullets, tailor_resume

UI_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "resume_tailor" / "ui"


def _safe(s: str) -> str:
    s = re.sub(r"[^\w]+", "_", s or "", flags=re.UNICODE).strip("_")
    return re.sub(r"_+", "_", s)


def file_base(resume: dict, company: str, role: str) -> str:
    parts = resume["name"].split()
    name = "_".join(_safe(p) for p in ([parts[0], parts[-1]] if len(parts) > 1 else parts))
    return "_".join(x for x in (name or "Resume", _safe(company), _safe(role)) if x)


def export(sid: str) -> dict:
    """(Re)build the one-page PDF + DOCX for a session from its stored result."""
    s = storage.get_session(sid)
    result = s["result"]
    resume = result["resume"]
    pdf, level_idx, fits = render.fit_one_page(resume)
    docx = render.build_docx(resume, render.LEVELS[level_idx])
    d = storage.session_dir(sid)
    for old in (s.get("pdf_path"), s.get("docx_path")):
        if old:
            Path(old).unlink(missing_ok=True)
    base = file_base(resume, s["company"], s["role"])
    pdf_path, docx_path = d / f"{base}.pdf", d / f"{base}.docx"
    pdf_path.write_bytes(pdf)
    docx_path.write_bytes(docx)
    result["fits_one_page"] = fits
    storage.update_session(sid, result=result, pdf_path=str(pdf_path), docx_path=str(docx_path), state="done")
    return storage.get_session(sid)


class Api:
    def __init__(self):
        self.window = None

    # ------------------------------------------------------------ helpers
    def _progress(self, msg: str):
        if self.window:
            self.window.evaluate_js(f"window.onProgress({json.dumps(msg)})")

    @staticmethod
    def _ok(**data):
        return {"ok": True, **data}

    @staticmethod
    def _err(msg):
        return {"ok": False, "error": str(msg)}

    def _session_view(self, s: dict) -> dict:
        if s and s.get("pdf_path") and Path(s["pdf_path"]).exists():
            s["preview"] = render.preview_png(Path(s["pdf_path"]).read_bytes())
            s["pdf_name"] = Path(s["pdf_path"]).name
            s["docx_name"] = Path(s["docx_path"]).name
        return s

    # ------------------------------------------------------------ settings
    def get_state(self):
        return {
            "engine": storage.get_engine(),
            "has_key": bool(storage.get_api_key()),
            "cli_path": llm.find_cli(),
            "engine_problem": self._engine_problem(),
            "model": storage.get_model(),
            "data_dir": str(storage.DATA_DIR),
            "sessions": storage.list_sessions(),
        }

    @staticmethod
    def _engine_problem() -> str:
        if storage.get_engine() == "subscription":
            if not llm.find_cli():
                return "Claude Code isn't installed, so your Claude subscription can't be used. Install Claude Code, or switch to an API key in Settings."
            return ""
        return "" if storage.get_api_key() else "No Anthropic API key saved. Add one in Settings, or switch to your Claude subscription."

    def set_engine(self, engine):
        if engine not in ("subscription", "api"):
            return self._err("Unknown engine.")
        storage.set_setting("engine", engine)
        return self._ok(state=self.get_state())

    def test_engine(self):
        problem = llm.test_cli() if storage.get_engine() == "subscription" else llm.test_key(storage.get_api_key())
        return self._err(problem) if problem else self._ok()

    def save_api_key(self, key):
        key = (key or "").strip()
        if not key:
            return self._err("Paste an API key first.")
        problem = llm.test_key(key)
        if problem:
            return self._err(problem)
        storage.set_api_key(key)
        return self._ok()

    def clear_api_key(self):
        storage.set_api_key("")
        return self._ok()

    # ------------------------------------------------------------ files
    def pick_resume(self):
        paths = self.window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                                               file_types=("PDF files (*.pdf)",))
        if not paths:
            return None
        p = paths[0] if isinstance(paths, (list, tuple)) else paths
        return {"path": p, "name": Path(p).name}

    def open_path(self, path):
        subprocess.run(["open", path], check=False)

    def reveal_path(self, path):
        subprocess.run(["open", "-R", path], check=False)

    def open_data_folder(self):
        storage.ensure_dirs()
        subprocess.run(["open", str(storage.DATA_DIR)], check=False)

    def save_copy(self, sid, kind):
        s = storage.get_session(sid)
        src = Path(s["pdf_path"] if kind == "pdf" else s["docx_path"])
        dest = self.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=src.name,
                                              directory=str(Path.home() / "Downloads"))
        if not dest:
            return self._ok(saved="")
        dest = dest[0] if isinstance(dest, (list, tuple)) else dest
        shutil.copyfile(src, dest)
        return self._ok(saved=dest)

    # ------------------------------------------------------------ sessions
    def list_sessions(self):
        return storage.list_sessions()

    def get_session(self, sid):
        return self._session_view(storage.get_session(sid))

    def delete_session(self, sid):
        storage.delete_session(sid)
        return self._ok()

    def tailor(self, payload):
        jd = (payload.get("jd_text") or "").strip()
        path = payload.get("resume_path") or ""
        if len(jd) < 200:
            return self._err("Paste the full job description (it looks too short).")
        if not path or not Path(path).exists():
            return self._err("Choose your resume PDF.")
        problem = self._engine_problem()
        if problem:
            return self._err(problem)
        sid = None
        try:
            pdf_bytes = Path(path).read_bytes()  # used in memory only; the upload is not stored
            company, role = (payload.get("company") or "").strip(), (payload.get("role") or "").strip()
            if not company or not role:
                self._progress("Reading company and role from the job description…")
                info = llm.extract_job(jd)
                if not info.is_job_posting:
                    return self._err("That text doesn't look like a job description.")
                company, role = company or info.company, role or info.role
            self._progress("Reading your resume PDF…")
            resume, warnings = parse_resume_pdf(pdf_bytes)
            result = tailor_resume(resume, jd, progress=self._progress)
            result["warnings"] = warnings
            self._progress("Fitting to one page and exporting PDF + DOCX…")
            sid = storage.create_session(company=company, role=role, url=(payload.get("url") or "").strip(), jd_text=jd)["id"]
            storage.update_session(sid, result=result)
            export(sid)
            return self._ok(id=sid)
        except (llm.LLMError, ResumeError) as e:
            if sid:
                storage.delete_session(sid)
            return self._err(e)
        except Exception as e:
            traceback.print_exc()
            if sid:
                storage.delete_session(sid)
            return self._err(f"Unexpected error: {e}")

    # ------------------------------------------------------------ emails
    def generate_email(self, sid, kind, recipient="", notes=""):
        """kind = 'initial' (post-application) or 'followup'."""
        if kind not in ("initial", "followup"):
            return self._err("Unknown email type.")
        problem = self._engine_problem()
        if problem:
            return self._err(problem)
        try:
            s = storage.get_session(sid)
            new = emails.generate(s, kind, recipient or "", notes or "")
            s = storage.get_session(sid)  # re-read: keep any change made while Claude was writing
            s["result"]["emails"] = {**(s["result"].get("emails") or {}), **new}
            storage.update_session(sid, result=s["result"])
            return self._ok(emails=s["result"]["emails"])
        except llm.LLMError as e:
            return self._err(e)
        except Exception as e:
            traceback.print_exc()
            return self._err(f"Could not write the email: {e}")

    def save_email(self, sid, kind, subject, body, recipient="", notes=""):
        """Persist the user's edits to a draft (and the recipient/notes fields)."""
        s = storage.get_session(sid)
        em = s["result"].get("emails") or {}
        em.update({"recipient": (recipient or "").strip(), "notes": (notes or "").strip()})
        if kind in ("initial", "followup") and em.get(kind):
            em[kind].update({"subject": subject, "body": body})
        s["result"]["emails"] = em
        storage.update_session(sid, result=s["result"])
        return self._ok()

    def copy_text(self, text):
        subprocess.run(["pbcopy"], input=text, text=True, check=False)
        return self._ok()

    def apply_changes(self, sid, changes):
        """changes = {company, role, bullets: {id: {use_original: bool, include: true|false|null}}}"""
        try:
            s = storage.get_session(sid)
            result = s["result"]
            for b in all_bullets(result["resume"]):
                c = (changes.get("bullets") or {}).get(b["id"])
                if c:
                    b["use_original"] = bool(c.get("use_original"))
                    b["include"] = c.get("include")
            storage.update_session(sid, result=result,
                                   company=(changes.get("company") or s["company"]).strip(),
                                   role=(changes.get("role") or s["role"]).strip())
            export(sid)
            return self._ok(session=self.get_session(sid))
        except Exception as e:
            traceback.print_exc()
            return self._err(f"Could not re-export: {e}")


def main():
    storage.ensure_dirs()
    api = Api()
    window = webview.create_window(
        "Resume Tailor", url=str(UI_DIR / "index.html"), js_api=api,
        width=1280, height=860, min_size=(980, 640),
    )
    api.window = window
    webview.start(debug="--debug" in sys.argv)


if __name__ == "__main__":
    main()


def selftest(resume_pdf: str, jd_file: str) -> int:
    """Headless end-to-end run (no window): `Resume Tailor --selftest resume.pdf jd.txt`."""
    api = Api()
    api._progress = lambda m: print("..", m, flush=True)
    print("engine:", storage.get_engine(), "| claude:", llm.find_cli() or "not found", "| key saved:", bool(storage.get_api_key()))
    r = api.tailor({"jd_text": Path(jd_file).read_text(), "resume_path": resume_pdf})
    if not r["ok"]:
        print("FAILED:", r["error"])
        return 1
    s = storage.get_session(r["id"])
    bullets = list(all_bullets(s["result"]["resume"]))
    counts = {k: sum(b["status"] == k for b in bullets) for k in ("unchanged", "rephrased", "reverted", "added", "rejected")}
    counts["removed"] = sum(bool(b.get("removed")) for b in bullets)
    print("OK:", s["company"], "|", s["role"], "|", s["pdf_path"])
    print("bullets:", counts, "| dropped:", sum(b["dropped"] for b in bullets), "| one page:", s["result"]["fits_one_page"])
    return 0
