"""Resolve credential *reference names* to secrets at process start (spec §6).

Convention (PROPOSED, shared with Windows B and Ubuntu):

* A reference name (``RefName`` in the config, e.g. ``LOCAL_MQTT_CREDENTIALS``)
  is an environment variable whose value is a **file path**.  The secret is
  in that file, never in the config, the environment value, logs or Git.
* MQTT credentials file: JSON ``{"username": "...", "password": "..."}``.
* WAMP ticket file: the ticket text (one line).  CA reference: the path to
  the PEM file itself.
* Per-process role references: ``<local_credential_ref>_<ROLE>``, e.g.
  ``LOCAL_MQTT_CREDENTIALS_SENSOR``; the username must equal the role's
  broker identity (``sensor-a``...), so one process cannot run with another
  role's account.

On POSIX the file must not be group/world readable.  On Windows, restrict the
file ACL to the running user (``icacls``); this module cannot check NTFS ACLs.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .validation import validate_ref_name

MAX_SECRET_FILE_BYTES = 4096


class SecretError(RuntimeError):
    """A reference could not be resolved. Messages never include secret values."""


@dataclass(frozen=True, slots=True)
class MqttCredentials:
    username: str
    password: str = field(repr=False)


def _path_for(ref: str, env: Mapping[str, str]) -> Path:
    name = validate_ref_name(ref)
    value = env.get(name)
    if not value:
        raise SecretError(f"environment variable {name} (credential reference) is not set")
    path = Path(value)
    if not path.is_file():
        raise SecretError(f"{name} does not point to a readable file")
    if os.name == "posix" and path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SecretError(f"{name}: file must not be group/world accessible (chmod 600)")
    if path.stat().st_size > MAX_SECRET_FILE_BYTES:
        raise SecretError(f"{name}: file is unexpectedly large")
    return path


def resolve_path(ref: str, env: Mapping[str, str] | None = None) -> Path:
    """Resolve a reference to a file path (e.g. a CA certificate)."""

    return _path_for(ref, os.environ if env is None else env)


def resolve_mqtt_credentials(
    ref: str, *, expected_username: str | None = None, env: Mapping[str, str] | None = None
) -> MqttCredentials:
    path = _path_for(ref, os.environ if env is None else env)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise SecretError(f"{ref}: credentials file is not valid UTF-8 JSON") from None
    if (
        not isinstance(data, dict)
        or set(data) != {"username", "password"}
        or not all(isinstance(v, str) and v for v in data.values())
    ):
        raise SecretError(f'{ref}: expected exactly {{"username": str, "password": str}}')
    if expected_username is not None and data["username"] != expected_username:
        raise SecretError(f"{ref}: username does not match the expected role identity")
    return MqttCredentials(username=data["username"], password=data["password"])


def resolve_text_secret(ref: str, env: Mapping[str, str] | None = None) -> str:
    path = _path_for(ref, os.environ if env is None else env)
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise SecretError(f"{ref}: secret file is not valid UTF-8") from None
    if not text or "\n" in text:
        raise SecretError(f"{ref}: expected one non-empty line")
    return text


def role_ref(base_ref: str, role: str) -> str:
    """``LOCAL_MQTT_CREDENTIALS`` + ``sensor`` -> ``LOCAL_MQTT_CREDENTIALS_SENSOR``."""

    return validate_ref_name(f"{base_ref}_{role.upper().replace('-', '_')}")
