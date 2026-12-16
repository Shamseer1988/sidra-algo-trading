"""One-click, view-only sign-in from the Journal app.

The Journal signs a ticket that lives for under a minute (Ed25519; it holds the
private key, this app only the public one). A ticket is good once, and only ever
signs in the one account named in ``SSO_VIEWER_EMAIL``, which must have the
VIEWER role. So a broken-into Journal can at worst look: it cannot place,
change or cancel an order, or alter a setting.

Off unless both ``SSO_PUBLIC_KEY`` and ``SSO_VIEWER_EMAIL`` are set.
"""

import base64
import binascii

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ISSUER = "sidra-journal"
AUDIENCE = "sidra-algo"
MAXIMUM_TICKET_SECONDS = 60
CLOCK_LEEWAY_SECONDS = 10
# Longer than any ticket can still be accepted, so a spent id cannot come back.
BURN_SECONDS = MAXIMUM_TICKET_SECONDS + 2 * CLOCK_LEEWAY_SECONDS + 30


class TicketError(Exception):
    """The ticket is not one this app accepts."""


def enabled(settings: object) -> bool:
    return bool(getattr(settings, "sso_public_key", None) and getattr(settings, "sso_viewer_email", None))


def verify_ticket(ticket: str, public_key: str) -> str:
    """Return the ticket's id. ``public_key`` is the raw 32-byte key in base64."""
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key.strip(), validate=True))
    except (binascii.Error, ValueError) as exc:
        raise TicketError("SSO_PUBLIC_KEY is not a base64 Ed25519 public key") from exc
    try:
        claims = jwt.decode(
            ticket,
            key,
            algorithms=["EdDSA"],
            audience=AUDIENCE,
            issuer=ISSUER,
            leeway=CLOCK_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "jti", "aud", "iss"]},
        )
    except jwt.InvalidTokenError as exc:
        raise TicketError(str(exc)) from exc
    if claims["exp"] - claims["iat"] > MAXIMUM_TICKET_SECONDS:
        raise TicketError("ticket lives too long")
    jti = claims["jti"]
    if not isinstance(jti, str) or not 8 <= len(jti) <= 128:
        raise TicketError("ticket id is malformed")
    return jti
