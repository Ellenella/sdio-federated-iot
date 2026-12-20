"""Unit tests for the Gate 2 WAMP smoke tool's own logic (no router)."""

from __future__ import annotations

import copy
import datetime as dt
import json
import ssl
from pathlib import Path

import pytest
import yaml

from sdio_federated_iot.common.config import DomainConfig, load_domain_config
from sdio_federated_iot.evaluation import wamp_smoke
from sdio_federated_iot.evaluation.wamp_smoke import answer_challenge, default_denials, tls_context

ROOT = Path(__file__).resolve().parents[2]


def throwaway_ca(tmp_path: Path) -> Path:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "throwaway test CA")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now)
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    path = tmp_path / "ca.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return path


def test_default_denials_are_the_other_domain_and_reconciler_uris() -> None:
    a = load_domain_config(ROOT / "configs" / "domain-a.example.yaml")
    b = load_domain_config(ROOT / "configs" / "domain-b.example.yaml")
    calls_a, regs_a = default_denials(a)
    assert "sdio.controller.sync" in calls_a and "sdio.domain.b.poll" in calls_a
    assert not any(".domain.a." in u for u in calls_a)
    assert regs_a == ["sdio.agent.b.read_local", "sdio.controller.sync"]
    calls_b, regs_b = default_denials(b)
    assert "sdio.domain.a.register" in calls_b and regs_b[0] == "sdio.agent.a.read_local"


def test_ticket_and_wampcra_answers() -> None:
    from autobahn.wamp import auth

    assert answer_challenge("ticket", "t-123", {}) == "t-123"
    challenge = json.dumps({"nonce": "abc", "authid": "intersection-a"})
    expected = auth.compute_wcs("k", challenge).decode()
    assert answer_challenge("wampcra", "k", {"challenge": challenge}) == expected
    salted = answer_challenge("wampcra", "k", {"challenge": challenge, "salt": "s", "iterations": 10, "keylen": 32})
    assert salted != expected
    with pytest.raises(ValueError):
        answer_challenge("anonymous", "k", {})


def test_tls_context_verifies_and_checks_hostname(tmp_path: Path) -> None:
    ctx = tls_context(throwaway_ca(tmp_path))
    assert ctx.check_hostname is True and ctx.verify_mode is ssl.CERT_REQUIRED
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_unreachable_router_fails_cleanly(tmp_path: Path, monkeypatch, capsys) -> None:
    data = yaml.safe_load((ROOT / "configs" / "domain-a.example.yaml").read_text(encoding="utf-8"))
    data = copy.deepcopy(data)
    data["wamp"]["url"] = "wss://127.0.0.1:9/ws"  # discard port: nothing listens
    cfg_path = tmp_path / "a.yaml"
    cfg_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    ticket = tmp_path / "ticket"
    ticket.write_text("not-a-real-ticket\n", encoding="utf-8")
    monkeypatch.setenv("WAMP_SECRET", str(ticket))
    monkeypatch.setenv("LAB_CA_PATH", str(throwaway_ca(tmp_path)))
    code = wamp_smoke.main(["--config", str(cfg_path), "--timeout", "1"])
    out = capsys.readouterr().out
    assert code == 1
    assert "not-a-real-ticket" not in out
    assert '"pass": false' in out


def test_missing_ca_ref_is_refused(tmp_path: Path) -> None:
    data = yaml.safe_load((ROOT / "configs" / "domain-a.example.yaml").read_text(encoding="utf-8"))
    del data["wamp"]["ca_ref"]
    config = DomainConfig.model_validate(data)
    lines = []
    ok = wamp_smoke.run(config, authmethod="ticket", calls_denied=[], registers_denied=[],
                        allowed_call=None, timeout=1, emit=lines.append)
    assert ok is False and lines == [{"check": "wamp.ca_ref configured", "pass": False}]
