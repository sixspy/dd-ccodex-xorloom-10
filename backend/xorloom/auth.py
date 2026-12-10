"""会话鉴权 — 默认织工 loom01 / loom01。"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

from xorloom import db

TOKEN_HEADER = "X-Xorloom-Token"

# token -> 会话身份。新格式为 dict（登录时固化，鉴权热路径不再查库）；
# 兼容历史的 token -> username 字符串。
_sessions: dict[str, object] = {}


@dataclass(slots=True)
class UserRow:
    id: int
    username: str
    display_name: str


def _hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def ensure_default_user(conn=None) -> None:
    c = conn or db.connect()
    own = conn is None
    row = c.execute("SELECT id FROM users WHERE username=?", ("loom01",)).fetchone()
    if not row:
        c.execute(
            "INSERT INTO users(username, password, display_name) VALUES (?,?,?)",
            ("loom01", _hash_password("loom01"), "主轴织工"),
        )
        c.commit()
    if own:
        c.close()


def authenticate(username: str, password: str) -> UserRow | None:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT id, username, display_name, password FROM users WHERE username=?",
            (username,),
        ).fetchone()
        if not row:
            return None
        if row["password"] != _hash_password(password):
            return None
        return UserRow(id=row["id"], username=row["username"], display_name=row["display_name"])
    finally:
        conn.close()


def issue_token(username: str, display_name: str | None = None) -> str:
    token = secrets.token_urlsafe(24)
    _sessions[token] = {
        "username": username,
        "display_name": display_name or username,
    }
    return token


def revoke_token(token: str) -> None:
    _sessions.pop(token, None)


def user_from_token(token: str | None) -> UserRow | None:
    if not token:
        return None
    session = _sessions.get(token)
    if isinstance(session, dict):
        return UserRow(
            id=0,
            username=str(session.get("username", "")),
            display_name=str(session.get("display_name", "")),
        )
    if isinstance(session, str):  # 兼容旧格式 token -> username
        username = session
    else:
        return None
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT id, username, display_name FROM users WHERE username=?",
            (username,),
        ).fetchone()
        if not row:
            return None
        return UserRow(id=row["id"], username=row["username"], display_name=row["display_name"])
    finally:
        conn.close()