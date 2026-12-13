"""scripts/smoke_e2e.py computes two-factor codes with the standard library only (it runs in the production image):
they must be the app's codes (roadmap 0.2.3). The script itself runs against a real API in
tests/db/test_postgres_hardening.py."""
import base64
import importlib.util

import pytest

from app.modules.identity import mfa

from tests.conftest import ROOT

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
