"""Sign-in for tests: tokens signed with keys made here, and the stand-in for the JWKS endpoint."""

from __future__ import annotations

import json
import time
import uuid

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient

from app.api import deps
from app.auth.tokens import TokenVerifier
from app.config import Settings
from app.db.models import Member, Org
from app.db.org import bind_org
from app.db.session import make_sessionmaker
from app.main import create_app
from tests.factories import NOW, ORG, OTHER_ORG

SUPABASE = "https://project.supabase.test"
ISSUER = f"{SUPABASE}/auth/v1"
ANA, BEN, NOBODY = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
EC_KEY = ec.generate_private_key(ec.SECP256R1())
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = ec.generate_private_key(ec.SECP256R1())


def jwk(key, kid: str, algorithm: str) -> dict:
    cls = jwt.algorithms.ECAlgorithm if algorithm == "ES256" else jwt.algorithms.RSAAlgorithm
    return {**json.loads(cls.to_jwk(key.public_key())), "kid": kid, "alg": algorithm, "use": "sig"}


JWKS = {"keys": [jwk(EC_KEY, "ec", "ES256"), jwk(RSA_KEY, "rsa", "RS256")]}


def token(sub=ANA, *, key=EC_KEY, algorithm="ES256", kid="ec", drop=(), **claims) -> str:
    body = {"sub": str(sub), "iss": ISSUER, "aud": "authenticated", "exp": int(time.time()) + 3600}
    body.update(claims)
    for name in drop:
        del body[name]
    return jwt.encode(body, key, algorithm=algorithm, headers={"kid": kid})


def bearer(sub=ANA, **claims) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(sub, **claims)}"}


class Keys:
    """A stand-in for the JWKS endpoint."""

    def __init__(self) -> None:
        self.document, self.down, self.fetches, self.now = JWKS, False, 0, 1000.0

    def fetch(self, url: str) -> dict:
        assert url == f"{ISSUER}/.well-known/jwks.json"
        self.fetches += 1
        if self.down:
            raise OSError("unreachable")
        return self.document

    def verifier(self) -> TokenVerifier:
        return TokenVerifier(SUPABASE, fetch=self.fetch, clock=lambda: self.now)


def client_for(factory, keys: Keys, **env: str) -> TestClient:
    """The real app with sign-in checked against the test keys and the clock at NOW."""
    settings = Settings.from_env({"SUPABASE_URL": SUPABASE, **env})
    app = create_app(settings)
    verifier = keys.verifier()

    def session():
        with factory() as s:
            yield s

    app.dependency_overrides = {
        deps.get_settings: lambda: settings,
        deps.get_session: session,
        deps.get_verifier: lambda: verifier,
        deps.get_clock: lambda: lambda: NOW,
    }
    return TestClient(app)


def add_test_members(engine) -> None:
    """Ana in ORG and Ben in OTHER_ORG, written directly: no audit rows for tests to count."""
    with make_sessionmaker(engine)() as s:
        for user, org in ((ANA, ORG), (BEN, OTHER_ORG)):
            bind_org(s, org)
            s.add(Org(org_id=org, name=org))
            s.flush()
            s.add(Member(user_id=user, org_id=org, role="reviewer"))
            s.commit()
