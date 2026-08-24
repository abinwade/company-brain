"""Access control: who can *view* vs who can *edit*.

Design, deliberately scoped to what was actually asked ("I don't want
everyone to have edit access" — not "lock down reading too"):

  - Reading — ask, SQL SELECT, versions, browsing teams/stats/tools/the
    graph — stays open to anyone who can reach the server. No login wall
    on read access; that matches how most internal knowledge tools work
    (broad read access on the company network, edit rights gated).
  - Writing — upload, trade/replace/insert/instruction edits, revert,
    revert-all, graph link/unlink/clear, settings changes, feedback
    corrections — requires an authenticated session with role="editor".

Passwords are never stored in plaintext: PBKDF2-HMAC-SHA256 with a random
per-user salt, stdlib only (hashlib + secrets, no external dependency).
Sessions are a random token in an HttpOnly cookie, mapped server-side to
{username, role} in var/sessions.json — there's no JWT/crypto-signed
token here, which is a fine tradeoff for a local prototype and a real
gap if this ever left one trusted machine (see the note in ensure_seed_user).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

VAR_DIR = Path(__file__).resolve().parent.parent / "var"
USERS_PATH = VAR_DIR / "users.json"
SESSIONS_PATH = VAR_DIR / "sessions.json"
CREDENTIALS_NOTE_PATH = VAR_DIR / "INITIAL_EDITOR_CREDENTIALS.txt"

PBKDF2_ITERATIONS = 200_000
SESSION_COOKIE_NAME = "brain_session"
SESSION_TTL_SECONDS = 24 * 60 * 60
ROLES = {"viewer", "editor"}


def _load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: Path, data: dict) -> None:
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def _hash_password(password: str, salt_hex: str) -> str:
    salt = bytes.fromhex(salt_hex)
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS).hex()


def create_user(username: str, password: str, role: str = "editor") -> None:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    users = _load_json(USERS_PATH)
    salt_hex = secrets.token_hex(16)
    users[username] = {"salt": salt_hex, "hash": _hash_password(password, salt_hex), "role": role}
    _save_json(USERS_PATH, users)


def list_users() -> dict[str, str]:
    """username -> role, for every account. Never returns password data."""
    users = _load_json(USERS_PATH)
    return {name: u["role"] for name, u in users.items()}


def verify_password(username: str, password: str) -> str | None:
    """Returns the role on success, None on failure — never leaks *why*
    it failed (unknown user vs wrong password look identical to the caller)."""
    users = _load_json(USERS_PATH)
    u = users.get(username)
    if not u:
        return None
    if not hmac.compare_digest(_hash_password(password, u["salt"]), u["hash"]):
        return None
    return u["role"]


def ensure_seed_user() -> dict | None:
    """First run only: create one editor account. Returns None if accounts
    already exist — this only ever fires once per persistent var/ dir.

    On a host with an ephemeral filesystem (e.g. Render's free tier),
    var/ — and with it every account — gets wiped on every restart, which
    otherwise means a brand-new random password each time. Setting
    BRAIN_ADMIN_USERNAME + BRAIN_ADMIN_PASSWORD (as environment variables
    on the host, never in code) makes that account's credentials fixed
    across restarts instead. Without them, falls back to the original
    behavior: one random password, written to
    var/INITIAL_EDITOR_CREDENTIALS.txt (local file, never printed to a
    shared log) and returned so the caller can surface it once.
    """
    if USERS_PATH.exists():
        return None

    env_user = os.environ.get("BRAIN_ADMIN_USERNAME")
    env_pass = os.environ.get("BRAIN_ADMIN_PASSWORD")
    if env_user and env_pass:
        create_user(env_user, env_pass, role="editor")
        return {"username": env_user, "password": env_pass}

    password = secrets.token_urlsafe(9)
    create_user("editor", password, role="editor")
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    CREDENTIALS_NOTE_PATH.write_text(
        "Company Brain — initial test editor account\n"
        "(generated once; delete this file once you've noted the password,\n"
        "or replace it with real accounts via `python3 -m brain adduser`.)\n\n"
        f"username: editor\npassword: {password}\n",
        encoding="utf-8",
    )
    return {"username": "editor", "password": password}


def create_session(username: str, role: str) -> str:
    sessions = _load_json(SESSIONS_PATH)
    token = secrets.token_hex(24)
    sessions[token] = {"username": username, "role": role, "created": time.time()}
    _save_json(SESSIONS_PATH, sessions)
    return token


def get_session(token: str | None) -> dict | None:
    """None if the token is missing, unknown, or past SESSION_TTL_SECONDS
    since creation — an expired session is deleted on first use rather
    than lingering in sessions.json forever."""
    if not token:
        return None
    sessions = _load_json(SESSIONS_PATH)
    session = sessions.get(token)
    if session is None:
        return None
    if time.time() - session["created"] > SESSION_TTL_SECONDS:
        sessions.pop(token, None)
        _save_json(SESSIONS_PATH, sessions)
        return None
    return session


def delete_session(token: str | None) -> None:
    if not token:
        return
    sessions = _load_json(SESSIONS_PATH)
    if sessions.pop(token, None) is not None:
        _save_json(SESSIONS_PATH, sessions)


def role_for_token(token: str | None) -> str:
    """'anonymous' if there's no valid session — the read-only default."""
    session = get_session(token)
    return session["role"] if session else "anonymous"
