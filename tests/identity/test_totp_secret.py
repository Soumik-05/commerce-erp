"""A TOTP secret someone gives (BOOTSTRAP_TOTP_SECRET; SMOKE_TOTP_SECRET in scripts/smoke_e2e.py, which has its own
copy of this parser) is read the way it gets pasted: whitespace anywhere (an editor's CR LF, spaces between groups
of 4, tabs), lowercase, with or without its "=" padding; it must decode to at least 20 bytes. A refusal gives the
decoded length and the character count, never the value (roadmap 0.2.3)."""
import pytest

from app.modules.identity import mfa
from app.modules.identity import service as identity

from tests.conftest import PASTED_SECRETS, REFUSED_SECRETS, assert_secret_not_in

AT = 1_700_000_000


@pytest.mark.parametrize("label", PASTED_SECRETS)
def test_a_pasted_secret_is_read_as_stored(label):
    text, stored = PASTED_SECRETS[label]
    assert mfa.parse_secret(text) == stored
    assert identity.given_totp_secret(text) == stored
    assert mfa.totp(text, AT) == mfa.totp(stored, AT)                 # the same key, so the same codes


@pytest.mark.parametrize("label", REFUSED_SECRETS)
def test_a_bad_secret_is_refused_with_its_lengths_never_its_value(label):
    text, problem = REFUSED_SECRETS[label]
    for parse in (mfa.parse_secret, identity.given_totp_secret):
        with pytest.raises(ValueError) as e:
            parse(text)
        assert str(e.value) == problem
        assert_secret_not_in(str(e.value), text)


def test_new_secrets_are_already_as_stored():
    for _ in range(20):
        s = mfa.new_secret()
        assert mfa.parse_secret(s) == s and len(s) == 32
