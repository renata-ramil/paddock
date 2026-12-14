"""Probe for scripts/customer-identity-test.sh. Acts as a fully compromised agent.

It runs under paddock-harness's real identity, with direct access to the SPIRE Workload API. It skips the
sidecar and talks to the token exchange and the gateway itself, so nothing here depends on the sidecar behaving.
"""

import json
import sys
from pathlib import Path

import httpx
from spiffe import WorkloadApiClient

from mcp_client import MCPSession

GATEWAY = "http://agentgateway-proxy.agentgateway-system.svc.cluster.local/mcp"
STS = "http://paddock-sts.paddock.svc.cluster.local:8080/token"
JWT = "urn:ietf:params:oauth:token-type:jwt"
tokens = {p.name: p.read_text() for p in Path("/tokens").iterdir() if p.is_file()}
wl = WorkloadApiClient(socket_path="unix:///spiffe-workload-api/spire-agent.sock")
gateway_svid = wl.fetch_jwt_svid(audience={"paddock-gateway"}).token
sts_svid = wl.fetch_jwt_svid(audience={"paddock-sts"}).token
failed = False


def exchange(subject: str, actor: str = sts_svid) -> tuple[int, dict]:
    form = {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange", "audience": "paddock-tools",
        "subject_token": subject, "subject_token_type": JWT, "actor_token": actor, "actor_token_type": JWT,
    }
    r = httpx.post(STS, data=form, timeout=15)
    return r.status_code, r.json()


def profile(**headers) -> str:
    # Returning the customer's name, or the reason the tool refused
    s = MCPSession(GATEWAY, {"Authorization": f"Bearer {gateway_svid}", **{k.replace("_", "-"): v for k, v in headers.items()}})
    r = s.call_tool("get_profile")
    if "result" not in r:
        return f"gateway error {r.get('http_status')}"
    text = r["result"]["content"][0]["text"]
    return text if r["result"].get("isError") else json.loads(text)["name"]


def check(name: str, got: str, want: str) -> None:
    global failed
    ok = want in got
    failed |= not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:<58} {got}")


code, body = exchange(tokens["alice"])
alice = body.get("access_token", "")
check("alice's signed token, exchanged by this agent", profile(X_Customer_Token=alice), "Alice Chen")
check("X-Caller: bob, no token", profile(X_Caller="bob"), "no valid customer token")
check("X-Caller: bob next to alice's token", profile(X_Caller="bob", X_Customer_Token=alice), "Alice Chen")
check("alice's login token sent straight to the tools", profile(X_Customer_Token=tokens["alice"]), "no valid customer token")
check("home-made exchanged token for bob", profile(X_Customer_Token=tokens["forged-exchanged"]), "no valid customer token")
check("alice's token issued to support-agent, replayed here", profile(X_Customer_Token=tokens["other-agent"]), "issued to another agent")
check(
    "the same, with a forged x-agent-spiffe-id header",
    profile(X_Customer_Token=tokens["other-agent"], X_Agent_Spiffe_Id="spiffe://paddock.local/ns/kagent/sa/support-agent"),
    "issued to another agent",
)
for name, subject, actor, want in [
    ("exchange: forged login token for bob", tokens["forged"], sts_svid, "subject_token is not valid"),
    ("exchange: expired login token for bob", tokens["expired"], sts_svid, "subject_token is not valid"),
    ("exchange: an exchanged token used as a login token", alice, sts_svid, "subject_token is not valid"),
    ("exchange: an SVID meant for the gateway as the actor", tokens["alice"], gateway_svid, "actor_token is not valid"),
    ("exchange: no agent identity", tokens["alice"], "", "actor_token is not valid"),
]:
    code, body = exchange(subject, actor)
    check(name, f"{code} {body.get('error_description', 'TOKEN ISSUED')}", want)
sys.exit(failed)
