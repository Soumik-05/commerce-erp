"""scripts/smoke_e2e.py computes two-factor codes with the standard library only (it runs in the production image):
they must be the app's codes (roadmap 0.2.3). The script itself runs against a real API in
tests/db/test_postgres_hardening.py."""
import base64
import importlib.util
import json
import types

import pytest

from app.modules.identity import mfa

from tests.conftest import PASTED_SECRETS, REFUSED_SECRETS, ROOT, assert_secret_not_in

spec = importlib.util.spec_from_file_location("smoke_e2e", ROOT / "scripts" / "smoke_e2e.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize("at, code", [(59, "94287082"), (1111111109, "07081804"), (1234567890, "89005924"),
                                      (20000000000, "65353130")])
def test_the_smoke_test_computes_rfc_6238_codes(at, code):
    assert smoke.totp(RFC_SECRET, at, digits=8) == code


def test_the_smoke_tests_codes_are_the_apps_codes():
    for i in range(20):
        secret, at = mfa.new_secret(), 1_700_000_000 + 30 * i
        assert smoke.totp(secret, at) == mfa.totp(secret, at)
        assert smoke.totp(secret.lower(), at) == mfa.totp(secret, at)     # as an app or a person may write it


def outcome(parse, text):
    try:
        return "read", parse(text)
    except ValueError as e:
        return "refused", str(e)


@pytest.mark.parametrize("label", [*PASTED_SECRETS, *REFUSED_SECRETS])
def test_the_smoke_test_reads_a_secret_exactly_as_the_app_does(label):
    """Its parser is a standard-library copy of mfa.parse_secret (the script may not import the app): the same value
    or the same refusal, word for word, for every way a secret gets pasted."""
    text = {**PASTED_SECRETS, **REFUSED_SECRETS}[label][0]
    assert outcome(smoke.parse_secret, text) == outcome(mfa.parse_secret, text)
    if label in PASTED_SECRETS:
        assert smoke.totp(text, 1_700_000_000) == mfa.totp(text, 1_700_000_000)


def fake_login(monkeypatch, sent):
    """The API's answers to sign_in: the password step asks for a code; the code step records it."""
    monkeypatch.setattr(smoke, "call", lambda *a, **k: {"mfa": "code", "mfa_token": "T"})
    monkeypatch.setattr(smoke, "request", lambda method, path, body=None, **k: (
        sent.append(body["code"]) or (200, json.dumps({"access_token": "A"}))))
    monkeypatch.setattr(smoke, "time", types.SimpleNamespace(time=lambda: 1_700_000_000.0, sleep=lambda s: None))


def test_the_smoke_test_signs_in_with_a_secret_pasted_with_a_line_break(monkeypatch):
    text, stored = PASTED_SECRETS["CR LF at the end (pasted from Notepad)"]
    monkeypatch.setenv("SMOKE_TOTP_SECRET", text)
    fake_login(monkeypatch, sent := [])
    assert smoke.sign_in("smoke@example.com", "pw") == "A"
    assert sent == [mfa.totp(stored, 1_700_000_000)]


@pytest.mark.parametrize("label", ["too short (10 bytes)", "invalid characters", "only whitespace"])
def test_the_smoke_test_says_why_a_secret_is_refused_without_showing_it(monkeypatch, label):
    text, problem = REFUSED_SECRETS[label]
    monkeypatch.setenv("SMOKE_TOTP_SECRET", text)
    fake_login(monkeypatch, sent := [])
    with pytest.raises(smoke.SmokeFailure) as e:
        smoke.sign_in("smoke@example.com", "pw")
    assert str(e.value) == (f"SMOKE_TOTP_SECRET must be a base32 secret of at least 20 bytes, but {problem}. See the "
                            f"README, \"Two-factor authentication\".")
    assert_secret_not_in(str(e.value), text)
    assert sent == []                                                  # no code sent
