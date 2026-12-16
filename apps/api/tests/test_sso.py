"""Sign-in from the Journal app: one ticket, once, and only ever a viewer."""

import base64
import time
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException, Response
from sqlalchemy import delete, select

from app.api.routes import auth as routes
from app.core.config import get_settings
from app.db.models import AuditLog, User, UserRole
from app.db.session import SessionLocal
from app.services import sso, user_admin

KEY = Ed25519PrivateKey.generate()
PUBLIC = base64.b64encode(
    KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
).decode()


def _ticket(key=KEY, lifetime=30, issued_ago=0, **claims) -> str:
    now = int(time.time()) - issued_ago
    body = {"iss": sso.ISSUER, "aud": sso.AUDIENCE, "iat": now, "exp": now + lifetime, "jti": uuid4().hex, **claims}
    return jwt.encode(body, key, algorithm="EdDSA")


def test_a_good_ticket_is_accepted():
    assert sso.verify_ticket(_ticket(jti="ticket-id-1"), PUBLIC) == "ticket-id-1"


@pytest.mark.parametrize(
    "ticket",
    [
        _ticket(key=Ed25519PrivateKey.generate()),
        _ticket(issued_ago=120),
        _ticket(lifetime=3600),
        _ticket(aud="someone-else"),
        _ticket(iss="someone-else"),
        _ticket(jti="short"),
        jwt.encode({"iss": sso.ISSUER}, "a-shared-secret-of-enough-length-000", algorithm="HS256"),
        "not-a-ticket-at-all-but-long-enough",
    ],
)
def test_bad_tickets_are_refused(ticket):
    with pytest.raises(sso.TicketError):
        sso.verify_ticket(ticket, PUBLIC)


@pytest.fixture
async def account():
    emails: list[str] = []

    async def make(role: UserRole) -> str:
        email = f"sso-{uuid4().hex[:10]}@test.invalid"
        emails.append(email)
        async with SessionLocal() as session:
            await user_admin.create_user(session, email, "correct horse battery", role)
            await session.commit()
        return email

    yield make
    async with SessionLocal() as session:
        ids = (await session.scalars(select(User.id).where(User.email.in_(emails)))).all()
        if ids:
            await session.execute(delete(AuditLog).where(AuditLog.user_id.in_(ids)))
            await session.execute(delete(User).where(User.id.in_(ids)))
        await session.commit()


async def _sign_in(email: str | None, ticket: str):
    settings = get_settings().model_copy(update={"sso_public_key": PUBLIC, "sso_viewer_email": email})
    request = SimpleNamespace(client=SimpleNamespace(host="10.0.0.9"), headers={})
    response = Response()
    async with SessionLocal() as session:
        result = await routes.sso_login(routes.SsoRequest(ticket=ticket), request, response, session, settings)
    return result, response


async def test_it_is_off_until_configured():
    with pytest.raises(HTTPException) as refused:
        await _sign_in(None, _ticket())
    assert refused.value.status_code == 404


async def test_a_viewer_is_signed_in_and_the_ticket_works_once(account):
    email = await account(UserRole.VIEWER)
    ticket = _ticket()
    result, response = await _sign_in(email, ticket)
    assert result.role == "VIEWER"
    assert any(value.startswith("access_token=") for value in response.headers.getlist("set-cookie"))
    with pytest.raises(HTTPException) as refused:
        await _sign_in(email, ticket)
    assert refused.value.status_code == 401


@pytest.mark.parametrize("role", [UserRole.ADMIN, UserRole.TRADER])
async def test_an_account_above_viewer_is_never_signed_in(account, role):
    with pytest.raises(HTTPException) as refused:
        await _sign_in(await account(role), _ticket())
    assert refused.value.status_code == 401
