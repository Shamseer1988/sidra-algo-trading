"""Credentials saved under cryptography 45 still decrypt after the upgrade.

Broker tokens, TOTP secrets and the Telegram token are stored Fernet-encrypted
(credential_store, upstox_oauth, telegram_config, fyers_auth, zerodha_read).
The token below was written by cryptography 45.0.7 in the production image on
9 Dec 2026 with a throwaway test key; it is not a real credential.
"""

import cryptography
from cryptography.fernet import Fernet

KEY = b"c2lkcmEtdGVzdC1rZXktbm90LWEtc2VjcmV0LTAwMDE="
TOKEN_FROM_45 = (
    b"gAAAAABrGILEkOIb5YStxuOaDFQrZdd2WKF5gzgOAFbaW2jm4fVXc6o3SSdlKFLaw2iHtsJ0"
    b"z2XhvkN27cwOVNzsE6-jRw36DC4VmPehvcfpKu6g1Qb36eE="
)


def test_a_token_written_by_45_decrypts() -> None:
    assert Fernet(KEY).decrypt(TOKEN_FROM_45) == b"written by cryptography 45.0.7"


def test_the_installed_version_is_the_patched_one() -> None:
    major = int(cryptography.__version__.split(".")[0])
    assert major >= 50, cryptography.__version__


def test_round_trip() -> None:
    f = Fernet(Fernet.generate_key())
    assert f.decrypt(f.encrypt(b"x")) == b"x"
