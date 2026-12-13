"""Two-factor authentication building blocks (roadmap 0.2.3), without the database: TOTP codes (RFC 6238, as every
authenticator app makes them), secrets encrypted at rest, and backup codes. The identity service uses them."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from collections.abc import Iterable
from urllib.parse import quote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

STEP, DIGITS = 30, 6     # seconds per code and digits per code, with SHA-1: what every authenticator app supports
SECRET_BYTES = 20        # 160 bits (RFC 4226)
clock = time.time        # the TOTP clock (tests move it on, so each of their logins has a code not used before)


# ---- codes
def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode()   # 32 characters, no padding


def _key(secret: str) -> bytes:
    s = secret.replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def given_secret(text: str) -> str | None:
    """A secret someone holds (BOOTSTRAP_TOTP_SECRET), as stored: base32 in capitals, no spaces or padding. None
    unless it is base32 of at least 20 bytes."""
    s = text.replace(" ", "").upper().rstrip("=")
    try:
        return s if s and len(_key(s)) >= SECRET_BYTES else None
    except ValueError:   # not base32 (binascii.Error), or not ASCII
        return None


def _hotp(key: bytes, counter: int, digits: int) -> str:
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    return str((struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** digits).zfill(digits)


def totp(secret: str, at: float, digits: int = DIGITS) -> str:
    """The code of the 30-second step that `at` (Unix time) falls in."""
    return _hotp(_key(secret), int(at // STEP), digits)


def _typed(code: str) -> str:
    return code.strip().replace(" ", "").replace("-", "")


def is_totp_code(code: str) -> bool:
    c = _typed(code)
    return len(c) == DIGITS and c.isascii() and c.isdigit()


def matching_step(secret: str, code: str, now: float, after: int | None) -> int | None:
    """The step whose code this is: the previous, current or next one (clocks drift), and only one later than
    `after`, the last step accepted (a code works once, and no older one after it). None if there is none."""
    key, current, typed = _key(secret), int(now // STEP), _typed(code)
    for step in (current - 1, current, current + 1):
        if (after is None or step > after) and hmac.compare_digest(_hotp(key, step, DIGITS), typed):
            return step
    return None


def otpauth_uri(secret: str, issuer: str, account: str) -> str:
    """What an authenticator app reads from the QR code: the company as issuer, the email as account."""
    who = quote(issuer, safe="")
    return (f"otpauth://totp/{who}:{quote(account, safe='@')}?secret={secret}&issuer={who}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")


# ---- the secret at rest
class Keyring:
    """MFA_ENCRYPTION_KEY encrypts (AES-256-GCM); it and MFA_ENCRYPTION_KEYS_OLD decrypt. A stored secret reads
    "v1:<key id>:<nonce and ciphertext, base64>": v1 is this format, and the key id (8 hex characters of an HMAC of
    the key, never the key) says which key opens it. So after a rotation the old secrets still open with an old key
    until `rotate-mfa-key` has re-encrypted them. The user's tenant and id are authenticated with the secret: copied
    to another user's row, it does not open."""

    def __init__(self, current: str, old: Iterable[str] = ()):
        self._keys: dict[str, AESGCM] = {}
        for raw in [bytes.fromhex(k) for k in (current, *old)]:
            kid = hmac.new(raw, b"erp mfa key id", hashlib.sha256).hexdigest()[:8]
            self._keys.setdefault(kid, AESGCM(hmac.new(raw, b"erp mfa aes-256-gcm", hashlib.sha256).digest()))
        self.current_id = next(iter(self._keys))

    @staticmethod
    def _bound(tenant_id: int, user_id: int) -> bytes:
        return f"erp mfa secret:{tenant_id}:{user_id}".encode()

    def encrypt(self, text: str, tenant_id: int, user_id: int) -> str:
        nonce = secrets.token_bytes(12)
        data = self._keys[self.current_id].encrypt(nonce, text.encode(), self._bound(tenant_id, user_id))
        return f"v1:{self.current_id}:{base64.urlsafe_b64encode(nonce + data).decode()}"

    def decrypt(self, box: str, tenant_id: int, user_id: int) -> str:
        """ValueError when it does not open: another format, a key this server does not have, or changed or moved."""
        try:
            version, kid, data = box.split(":")
            raw = base64.urlsafe_b64decode(data)
            if version != "v1" or kid not in self._keys:
                raise ValueError(f"no key {kid}")
            return self._keys[kid].decrypt(raw[:12], raw[12:], self._bound(tenant_id, user_id)).decode()
        except (ValueError, InvalidTag) as e:
            raise ValueError("cannot decrypt this secret") from e

    @staticmethod
    def key_id(box: str) -> str:
        return box.split(":")[1]


keyring = Keyring(settings.mfa_encryption_key, settings.mfa_encryption_keys_old)


# ---- backup codes: 16 characters of Crockford's base32 (80 random bits), shown as 4 groups of 4. A SHA-256 is all
# that is kept: 80 random bits cannot be found from it, and it needs no key, so a key rotation leaves them working.
BACKUP_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"   # no i, l, o or u to misread
_MISREAD = str.maketrans("ilo", "110")


def new_backup_codes(n: int) -> list[str]:
    codes: set[str] = set()
    while len(codes) < n:
        codes.add("".join(secrets.choice(BACKUP_ALPHABET) for _ in range(16)))
    return ["-".join(c[i:i + 4] for i in range(0, 16, 4)) for c in codes]


def backup_code_hash(code: str) -> str | None:
    """The hash a backup code is kept as, however it was typed (case, spaces, dashes, i/l for 1, o for 0); None
    when the text cannot be a backup code."""
    c = _typed(code).lower().translate(_MISREAD)
    if len(c) != 16 or not set(c) <= set(BACKUP_ALPHABET):
        return None
    return hashlib.sha256(c.encode()).hexdigest()
