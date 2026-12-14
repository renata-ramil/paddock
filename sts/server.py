"""paddock token exchange: turns a signed customer token into one that is bound to an agent.

Implements the OAuth 2.0 token exchange grant (RFC 8693) for one case, on-behalf-of. The caller sends:
  subject_token  who the request is for: a token the customer login signed
  actor_token    who is asking: the agent pod's own JWT-SVID, signed by SPIRE
Both are verified. The answer is a short token for the tool server that names the customer in `sub`
and the agent in `act.sub`. An agent cannot get one for a customer whose signed token it does not hold.
"""

import logging
import os
import time
import uuid
from pathlib import Path

import jwt
import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
JWT_TYPE = "urn:ietf:params:oauth:token-type:jwt"
ISSUER = "https://sts.paddock.local"
CUSTOMER_ISSUER = "https://login.paddock.local"
SPIRE_ISSUER = "https://oidc-discovery.paddock.local"
TRUST_DOMAIN = "spiffe://paddock.local/"
# Both input tokens must be meant for this service, so a token for the gateway or the tools is no use here
AUDIENCE = "paddock-sts"
TOOLS_AUDIENCE = "paddock-tools"
TTL_SECONDS = int(os.environ.get("TTL_SECONDS", "300"))
SPIRE_JWKS_URL = os.environ.get("SPIRE_JWKS_URL", "http://spire-spiffe-oidc-discovery-provider.spire.svc.cluster.local/keys")
REQUIRED = {"require": ["exp", "iat", "iss", "aud", "sub"]}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("paddock-sts")

SIGNING_KEY = Path(os.environ.get("SIGNING_KEY_FILE", "/keys/private/key.pem")).read_text()
CUSTOMER_KEY = Path(os.environ.get("CUSTOMER_KEY_FILE", "/keys/public/customer-login.pub")).read_text()
spire_keys = jwt.PyJWKClient(SPIRE_JWKS_URL, lifespan=300, timeout=5)


def verify_customer(token: str) -> dict:
    return jwt.decode(token, CUSTOMER_KEY, algorithms=["ES256"], audience=AUDIENCE, issuer=CUSTOMER_ISSUER, options=REQUIRED)


def verify_agent(token: str) -> dict:
    key = spire_keys.get_signing_key_from_jwt(token).key
    claims = jwt.decode(token, key, algorithms=["RS256", "ES256", "ES384"], audience=AUDIENCE, issuer=SPIRE_ISSUER, options=REQUIRED)
    if not claims["sub"].startswith(TRUST_DOMAIN):
        raise jwt.InvalidTokenError("actor is outside the trust domain")
    return claims


def error(code: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": code, "error_description": description}, status_code=status, headers={"Cache-Control": "no-store"})


def exchange(form: dict) -> JSONResponse:
    if form.get("grant_type") != GRANT:
        return error("unsupported_grant_type", "only token exchange is supported")
    if form.get("subject_token_type") != JWT_TYPE or form.get("actor_token_type") != JWT_TYPE:
        return error("invalid_request", "subject_token and actor_token must both be JWTs")
    if form.get("audience") != TOOLS_AUDIENCE:
        return error("invalid_target", "unknown audience")
    # Checking the agent first, so a stranger learns nothing about a customer token
    try:
        agent = verify_agent(form.get("actor_token", ""))
    except jwt.PyJWKClientConnectionError as exc:
        log.error("cannot fetch SPIRE keys: %s", exc)
        return error("temporarily_unavailable", "cannot verify the actor right now", 503)
    except jwt.PyJWTError as exc:
        log.info("denied exchange: bad actor token: %s", exc)
        return error("invalid_request", "actor_token is not valid")
    try:
        customer = verify_customer(form.get("subject_token", ""))
    except jwt.PyJWTError as exc:
        log.info("denied exchange: bad subject token agent=%s: %s", agent["sub"], exc)
        return error("invalid_request", "subject_token is not valid")
    now = int(time.time())
    # Never outliving the customer's own token
    exp = min(now + TTL_SECONDS, int(customer["exp"]))
    claims = {
        "iss": ISSUER,
        "aud": TOOLS_AUDIENCE,
        "sub": customer["sub"],
        "act": {"sub": agent["sub"]},
        "iat": now,
        "exp": exp,
        "jti": uuid.uuid4().hex,
    }
    log.info("exchanged customer=%s agent=%s jti=%s", customer["sub"], agent["sub"], claims["jti"])
    return JSONResponse(
        {"access_token": jwt.encode(claims, SIGNING_KEY, algorithm="ES256"), "issued_token_type": JWT_TYPE, "token_type": "N_A", "expires_in": exp - now},
        headers={"Cache-Control": "no-store"},
    )


async def token(request: Request) -> JSONResponse:
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    return await run_in_threadpool(exchange, form)


async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


app = Starlette(routes=[Route("/token", token, methods=["POST"]), Route("/healthz", healthz)])

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False)
