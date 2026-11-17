"""Local persistence: app data folder, settings, API key, and the sessions database."""
import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path

APP_NAME = "ResumeTailor"
KEYRING_SERVICE = "ResumeTailor"
KEYRING_USER = "anthropic_api_key"
DEFAULT_MODEL = "claude-opus-5-5"

DATA_DIR = Path(os.environ.get("RESUME_TAILOR_HOME", Path.home() / "Library" / "Application Support" / APP_NAME))
SESSIONS_DIR = DATA_DIR / "sessions"
DB_PATH = DATA_DIR / "sessions.db"
SETTINGS_PATH = DATA_DIR / "settings.json"
KEY_FALLBACK_PATH = DATA_DIR / ".api_key"

_lock = threading.Lock()


def ensure_dirs():
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- settings

def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_settings(settings: dict):
    ensure_dirs()
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2))


def get_model() -> str:
    return load_settings().get("model") or DEFAULT_MODEL


def get_engine() -> str:
    """'subscription' (Claude Code CLI with your Claude login) or 'api' (Anthropic API key)."""
    return load_settings().get("engine") or "subscription"


def set_setting(key: str, value):
    s = load_settings()
    s[key] = value
    save_settings(s)


# ---------------------------------------------------------------- API key
# Stored in the macOS Keychain; falls back to a 0600 file if the Keychain is unavailable.

def get_api_key() -> str:
    try:
        import keyring
        key = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
        if key:
            return key
    except Exception:
        pass
    try:
        return KEY_FALLBACK_PATH.read_text().strip()
    except FileNotFoundError:
        return os.environ.get("ANTHROPIC_API_KEY", "")


def set_api_key(key: str):
    key = key.strip()
    ensure_dirs()
    try:
        import keyring
        if key:
            keyring.set_password(KEYRING_SERVICE, KEYRING_USER, key)
        else:
            try:
                keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
            except Exception:
                pass
        KEY_FALLBACK_PATH.unlink(missing_ok=True)
        return
    except Exception:
        pass
    if key:
        KEY_FALLBACK_PATH.write_text(key)
        os.chmod(KEY_FALLBACK_PATH, 0o600)
    else:
        KEY_FALLBACK_PATH.unlink(missing_ok=True)


# ---------------------------------------------------------------- sessions

def _conn():
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            company TEXT DEFAULT '',
            role TEXT DEFAULT '',
            url TEXT DEFAULT '',
            jd_text TEXT DEFAULT '',
            state TEXT DEFAULT 'draft',
            result_json TEXT,
            pdf_path TEXT,
            docx_path TEXT
        )"""
    )
    return conn


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _row_to_dict(row) -> dict:
    d = dict(row)
    d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
    return d


def create_session(company="", role="", url="", jd_text="") -> dict:
    sid = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    now = _now()
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO sessions (id, created_at, updated_at, company, role, url, jd_text) VALUES (?,?,?,?,?,?,?)",
            (sid, now, now, company, role, url, jd_text),
        )
    (SESSIONS_DIR / sid).mkdir(parents=True, exist_ok=True)
    return get_session(sid)


def update_session(sid: str, **fields):
    if "result" in fields:
        fields["result_json"] = json.dumps(fields.pop("result"))
    fields["updated_at"] = _now()
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _lock, _conn() as conn:
        conn.execute(f"UPDATE sessions SET {cols} WHERE id = ?", (*fields.values(), sid))


def get_session(sid: str) -> dict | None:
    with _conn() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    return _row_to_dict(row) if row else None


def list_sessions() -> list[dict]:
    with _conn() as conn:
        rows = conn.execute(
            "SELECT id, created_at, company, role, url, state FROM sessions ORDER BY created_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def delete_session(sid: str):
    import shutil
    with _lock, _conn() as conn:
        conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
    shutil.rmtree(SESSIONS_DIR / sid, ignore_errors=True)


def session_dir(sid: str) -> Path:
    d = SESSIONS_DIR / sid
    d.mkdir(parents=True, exist_ok=True)
    return d
