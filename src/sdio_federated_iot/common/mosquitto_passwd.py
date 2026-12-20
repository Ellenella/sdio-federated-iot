"""Write Mosquitto password files without ``mosquitto_passwd.exe``.

Mosquitto 2.1.4 on Windows sets a broken ACL on files it creates when the
account name equals the computer name (seen on PC A: ``ELLEN\\ellen`` gets the
principal ``Ellen\\``), so the second ``mosquitto_passwd -b`` call cannot reopen
its own file. This module writes the same ``$7$`` format (PBKDF2-HMAC-SHA512,
12-byte salt, base64) that Mosquitto reads, using only the standard library.

Passwords are never printed. The caller restricts access to the file.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
from collections.abc import Mapping
from pathlib import Path

ITERATIONS = 101  # mosquitto_passwd's default for $7$
_USERNAME = re.compile(r"^[^:\s]+$")


def hash_line(username: str, password: str, *, iterations: int = ITERATIONS) -> str:
    """Return one ``user:$7$...`` line (with newline) for a Mosquitto password file."""
    if not _USERNAME.match(username):
        raise ValueError("username must be non-empty and contain no ':' or whitespace")
    if not password:
        raise ValueError("password must not be empty")
    salt = os.urandom(12)
    digest = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    digest_b64 = base64.b64encode(digest).decode("ascii")
    return f"{username}:$7${iterations}${salt_b64}${digest_b64}\n"


def write_password_file(path: Path | str, users: Mapping[str, str]) -> Path:
    """Create or overwrite ``path`` with one hashed entry per user."""
    if not users:
        raise ValueError("at least one user is required")
    path = Path(path)
    text = "".join(hash_line(user, password) for user, password in users.items())
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def verify(line: str, password: str) -> bool:
    """Check ``password`` against one ``$7$`` line (used by tests)."""
    _, _, rest = line.strip().partition(":")
    parts = rest.split("$")
    if len(parts) != 5 or parts[1] != "7":
        return False
    iterations, salt, digest = int(parts[2]), base64.b64decode(parts[3]), base64.b64decode(parts[4])
    return hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations) == digest
