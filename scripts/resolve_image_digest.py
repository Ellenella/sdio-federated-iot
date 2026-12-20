#!/usr/bin/env python3
"""Resolve container image tags to immutable linux/amd64 digests (read-only).

    python3 scripts/resolve_image_digest.py docker.io/mdslab/iotronic-conductor:latest mariadb:10.6 ...

Prints ``<input>  <repo>@sha256:...`` for each image. Docker Hub and quay.io
anonymous pull tokens only; nothing is pulled. Used to pin kubernetes/s4t/.
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request

ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])


def split(ref: str) -> tuple[str, str, str]:
    name, _, tag = ref.partition(":") if "@" not in ref else (ref, "", "")
    tag = tag or "latest"
    parts = name.split("/")
    if "." in parts[0] or ":" in parts[0]:
        registry, repo = parts[0], "/".join(parts[1:])
    else:
        registry, repo = "docker.io", name
    if registry == "docker.io" and "/" not in repo:
        repo = "library/" + repo
    return registry, repo, tag


def token(registry: str, repo: str) -> str | None:
    if registry == "docker.io":
        url = f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repo}:pull"
    elif registry == "quay.io":
        url = f"https://quay.io/v2/auth?service=quay.io&scope=repository:{urllib.parse.quote(repo)}:pull"
    else:
        return None
    with urllib.request.urlopen(url, timeout=20) as r:
        d = json.load(r)
    return d.get("token") or d.get("access_token")


def head(registry: str, repo: str, ref: str, tok: str | None) -> tuple[str, dict]:
    host = "registry-1.docker.io" if registry == "docker.io" else registry
    req = urllib.request.Request(f"https://{host}/v2/{repo}/manifests/{ref}", headers={"Accept": ACCEPT})
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.headers["Docker-Content-Digest"], json.load(r)


def resolve(ref: str) -> str:
    registry, repo, tag = split(ref)
    tok = token(registry, repo)
    digest, body = head(registry, repo, tag, tok)
    plat = ""
    for m in body.get("manifests", []):  # multi-arch: pick linux/amd64 child
        p = m.get("platform", {})
        if p.get("os") == "linux" and p.get("architecture") == "amd64":
            plat = " (index; amd64 child " + m["digest"] + ")"
            break
    else:
        if body.get("manifests"):
            plat = " (index; NO linux/amd64 entry)"
    shown = repo[len("library/"):] if repo.startswith("library/") else repo
    prefix = "" if registry == "docker.io" else registry + "/"
    return f"{prefix}{shown}@{digest}{plat}"


if __name__ == "__main__":
    rc = 0
    for ref in sys.argv[1:]:
        try:
            print(f"{ref:48s} {resolve(ref)}")
        except Exception as exc:  # noqa: BLE001
            print(f"{ref:48s} ERROR {exc}")
            rc = 1
    raise SystemExit(rc)
