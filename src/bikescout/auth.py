# BikeScout - Tactical Intelligence for Cyclists
# Copyright (C) 2026 hifly81 (https://github.com/hifly81/bikescout)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""Local-first account authentication for the Streamlit app.

Accounts live in the same SQLite database as the Ride Log. Passwords are stored
as salted PBKDF2-HMAC-SHA256 hashes using the standard library, so no new
dependency is required. The MCP server stays stateless and unauthenticated:
accounts protect the local UI, the Ride Log and the rider knowledge derived
from it. MCP tools may read the bound or single local account to apply that
same calibration, but they never accept credentials or expose account data.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from typing import Any

from bikescout.local_db import connect

PBKDF2_ITERATIONS = 600_000
SALT_BYTES = 16
HASH_NAME = "sha256"
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 1024
USERNAME_PATTERN = re.compile(r"^[a-z0-9_.-]{3,32}$")


def _now_precise() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _normalize_username(username: str) -> str:
    return username.strip().lower()


def _validate_username(username: str) -> str:
    normalized = _normalize_username(username)
    if not USERNAME_PATTERN.fullmatch(normalized):
        raise ValueError(
            "Username must be 3-32 characters using letters, numbers, dot, dash or underscore."
        )
    return normalized


def _validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters.")


def hash_password(password: str) -> str:
    """Return a salted PBKDF2 hash in a self-describing string format."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        HASH_NAME,
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_{HASH_NAME}${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """Check a password against a stored PBKDF2 hash in constant time."""
    try:
        algorithm, iterations_text, salt_hex, digest_hex = encoded.split("$")
        if algorithm != f"pbkdf2_{HASH_NAME}":
            return False
        iterations = int(iterations_text)
        if not 1 <= iterations <= 10_000_000:
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (TypeError, ValueError):
        return False

    actual = hashlib.pbkdf2_hmac(
        HASH_NAME,
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(actual, expected)


def _parse_disabled_keys(value: Any) -> list[str]:
    if isinstance(value, str) and value:
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            decoded = []
    elif isinstance(value, (list, tuple, set)):
        decoded = list(value)
    else:
        decoded = []
    return sorted({str(item) for item in decoded if isinstance(item, str) and item.strip()})


def _public_user(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "created_at": str(row["created_at"]),
        "knowledge_enabled": bool(row["knowledge_enabled"]),
        "knowledge_reset_at": row["knowledge_reset_at"],
        "knowledge_disabled_keys": _parse_disabled_keys(row["knowledge_disabled_keys"]),
    }


def create_user(username: str, password: str) -> dict[str, Any]:
    """Create a local account and return its public profile.

    The first account on a device removes rides saved before accounts existed,
    so a new account never inherits another person's ride history.
    """
    normalized = _validate_username(username)
    _validate_password(password)

    connection = connect()
    try:
        existing = connection.execute("SELECT COUNT(*) AS count FROM users").fetchone()
        first_account = int(existing["count"]) == 0
        if first_account:
            connection.execute("DELETE FROM rides WHERE user_id IS NULL")

        created_at = _now_precise()
        cursor = connection.execute(
            """
            INSERT INTO users (username, password_hash, created_at)
            VALUES (?, ?, ?)
            """,
            (normalized, hash_password(password), created_at),
        )
        connection.commit()
        user_id = cursor.lastrowid
        if user_id is None:
            raise RuntimeError("User insert did not return an id")
        return {
            "id": int(user_id),
            "username": normalized,
            "created_at": created_at,
            "knowledge_enabled": True,
            "knowledge_reset_at": None,
            "knowledge_disabled_keys": [],
        }
    except sqlite3.IntegrityError as exc:
        raise ValueError("Username already exists.") from exc
    finally:
        connection.close()


def authenticate(username: str, password: str) -> dict[str, Any] | None:
    """Return the public profile when the credentials are valid, else ``None``."""
    normalized = _normalize_username(username)
    if not normalized or not password:
        return None

    connection = connect()
    try:
        row = connection.execute("SELECT * FROM users WHERE username = ?", (normalized,)).fetchone()
        if row is None:
            return None
        if not verify_password(password, str(row["password_hash"])):
            return None
        return _public_user(row)
    finally:
        connection.close()


def get_user(user_id: int) -> dict[str, Any] | None:
    """Return a public account profile without the password hash."""
    connection = connect()
    try:
        row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _public_user(row) if row is not None else None
    finally:
        connection.close()


def reset_user_knowledge(user_id: int) -> bool:
    """Stop using feedback older than now and re-enable every learned value."""
    connection = connect()
    try:
        cursor = connection.execute(
            "UPDATE users SET knowledge_reset_at = ?, knowledge_disabled_keys = '[]' WHERE id = ?",
            (_now_precise(), user_id),
        )
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()


def set_user_knowledge_enabled(user_id: int, enabled: bool) -> bool:
    """Enable or disable learned calibration for an account."""
    connection = connect()
    try:
        cursor = connection.execute(
            "UPDATE users SET knowledge_enabled = ? WHERE id = ?",
            (1 if enabled else 0, user_id),
        )
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()


def set_user_knowledge_key_enabled(user_id: int, key: str, enabled: bool) -> bool:
    """Enable or disable one learned value without discarding the others."""
    normalized = str(key or "").strip()
    if not normalized:
        return False
    connection = connect()
    try:
        row = connection.execute(
            "SELECT knowledge_disabled_keys FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return False
        disabled = set(_parse_disabled_keys(row["knowledge_disabled_keys"]))
        if enabled:
            disabled.discard(normalized)
        else:
            disabled.add(normalized)
        cursor = connection.execute(
            "UPDATE users SET knowledge_disabled_keys = ? WHERE id = ?",
            (json.dumps(sorted(disabled)), user_id),
        )
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()
