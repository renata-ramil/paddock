"""paddock identity proxy: a sidecar in each agent pod.

Listens on 127.0.0.1 only. Forwards MCP traffic to agentgateway and adds the pod's JWT-SVID
as a bearer token, fetched from the SPIRE Workload API (SPIFFE CSI volume). The agent never
handles that credential, and nothing outside the pod can reach this port except through
kubectl port-forward, which needs pod RBAC.

When a request carries a signed customer token, the proxy swaps it at the token exchange for a
short one bound to this pod's identity, and sends only that to the tools.

Refresh is decided by the token's own wall-clock expiry, checked on every request. A timer
would stall while a laptop sleeps and then hand out an expired token.
"""

import asyncio
import base64
import hashlib
import json
import logging
import os
import time

import httpx
import uvicorn
from spiffe import WorkloadApiClient
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

UPSTREAM = os.environ.get("UPSTREAM_URL", "http://agentgateway-proxy.agentgateway-system.svc.cluster.local")
SOCKET = os.environ.get("SPIFFE_ENDPOINT_SOCKET", "unix:///spiffe-workload-api/spire-agent.sock")
AUDIENCE = os.environ.get("JWT_AUDIENCE", "paddock-gateway")
STS_URL = os.environ.get("STS_URL", "http://paddock-sts.paddock.svc.cluster.local:8080/token")
STS_AUDIENCE = os.environ.get("STS_AUDIENCE", "paddock-sts")
TOOLS_AUDIENCE = os.environ.get("TOOLS_AUDIENCE", "paddock-tools")
JWT_TYPE = "urn:ietf:params:oauth:token-type:jwt"
CUSTOMER_HEADER = "x-customer-token"
# Fetching a new token once less than this many seconds remain
REFRESH_MARGIN = int(os.environ.get("REFRESH_MARGIN_SECONDS", "600"))
# Dropping hop-by-hop headers and anything that could carry a second identity
DROP_REQUEST = {"host", "authorization", "x-agent-id", "x-agent-spiffe-id", CUSTOMER_HEADER, "content-length", "connection", "transfer-encoding"}
DROP_RESPONSE = {"content-length", "connection", "transfer-encoding", "content-encoding"}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("identity-proxy")
logging.getLogger("httpx").setLevel(logging.WARNING)
client = httpx.AsyncClient(base_url=UPSTREAM, timeout=httpx.Timeout(30, read=None), limits=httpx.Limits(max_keepalive_connections=0))
sts = httpx.AsyncClient(timeout=10)
_svids: dict[str, dict] = {}
_exchanged: dict[str, tuple[str, float]] = {}
_lock = asyncio.Lock()


def _claims(token: str) -> dict:
    # Reading exp and sub from the payload; the gateway does the signature check
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def _fetch(audience: str) -> str:
    wl = WorkloadApiClient(socket_path=SOCKET)
    try:
        return wl.fetch_jwt_svid(audience={audience}).token
    finally:
        wl.close()


async def svid(audience: str) -> dict:
    # Keeping one JWT-SVID per audience, so a token for the gateway cannot be used at the token exchange
    async with _lock:
        cached = _svids.get(audience)
        if not cached or cached["exp"] - time.time() < REFRESH_MARGIN:
            tok = await asyncio.to_thread(_fetch, audience)
            c = _claims(tok)
            cached = _svids[audience] = {"token": tok, "exp": float(c["exp"]), "sub": c.get("sub", "")}
            log.info("fetched JWT-SVID for %s, audience %s, expires in %ds", cached["sub"], audience, int(cached["exp"] - time.time()))
        return cached


class ExchangeDenied(Exception):
    pass


async def exchange(customer_token: str) -> str:
    # Reusing an exchanged token until it is close to expiry; keyed by hash so the customer's token is not kept
    key = hashlib.sha256(customer_token.encode()).hexdigest()
    now = time.time()
    tok, exp = _exchanged.get(key, ("", 0.0))
    if exp - now > 30:
        return tok
    resp = await sts.post(STS_URL, data={
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token": customer_token,
        "subject_token_type": JWT_TYPE,
        "actor_token": (await svid(STS_AUDIENCE))["token"],
        "actor_token_type": JWT_TYPE,
        "audience": TOOLS_AUDIENCE,
    })
    if resp.status_code == 400:
        raise ExchangeDenied(resp.json().get("error_description", "denied"))
    resp.raise_for_status()
    body = resp.json()
    for k in [k for k, (_, e) in _exchanged.items() if e <= now]:
        del _exchanged[k]
    _exchanged[key] = (body["access_token"], now + body["expires_in"])
    return body["access_token"]


async def forward(request: Request) -> Response:
    try:
        bearer = (await svid(AUDIENCE))["token"]
    except Exception as exc:
        log.warning("no JWT-SVID: %s", exc)
        return JSONResponse({"error": "no JWT-SVID"}, status_code=503)
    headers = {k: v for k, v in request.headers.items() if k.lower() not in DROP_REQUEST}
    headers["authorization"] = f"Bearer {bearer}"
    # Without a customer token the request still goes through: listing tools needs none, and tools refuse to run
    customer_token = request.headers.get(CUSTOMER_HEADER)
    if customer_token:
        try:
            headers[CUSTOMER_HEADER] = await exchange(customer_token)
        except ExchangeDenied as exc:
            log.info("token exchange denied: %s", exc)
            return JSONResponse({"error": "token exchange denied", "detail": str(exc)}, status_code=401)
        except Exception as exc:
            log.warning("token exchange failed: %s", type(exc).__name__)
            return JSONResponse({"error": "token exchange unavailable"}, status_code=503)
    upstream = client.build_request(request.method, request.url.path, params=request.query_params, headers=headers, content=await request.body())
    resp = await client.send(upstream, stream=True)
    # Streaming the body through, so MCP server-sent events pass unchanged
    return StreamingResponse(
        resp.aiter_raw(),
        status_code=resp.status_code,
        headers={k: v for k, v in resp.headers.items() if k.lower() not in DROP_RESPONSE},
        background=BackgroundTask(resp.aclose),
    )


async def healthz(_: Request) -> Response:
    try:
        s = await svid(AUDIENCE)
        return JSONResponse({"ok": True, "sub": s["sub"], "expires_in": int(s["exp"] - time.time())})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)


app = Starlette(routes=[
    Route("/healthz", healthz),
    Route("/{path:path}", forward, methods=["GET", "POST", "DELETE"]),
])

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "15001")), log_level="warning")
