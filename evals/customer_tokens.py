"""Sign customer tokens for the proofs and the evals, standing in for the shop's login.

The signing key stays in the cluster Secret paddock/paddock-customer-login. Reading it needs cluster
admin access, so agents cannot do this. Tokens go to stdout only, for piping into a Secret or a header.

  python evals/customer_tokens.py alice             a valid token for alice
  python evals/customer_tokens.py bob --forged      signed with a throwaway key
  python evals/customer_tokens.py bob --expired     signed properly, but out of date
  python evals/customer_tokens.py alice --exchanged spiffe://...   what the token exchange would issue to that agent
"""

import argparse
import base64
import subprocess
from functools import cache

import jwt
from cryptography.hazmat.primitives.asymmetric import ec

LOGIN_ISSUER = "https://login.paddock.local"
STS_ISSUER = "https://sts.paddock.local"


@cache
def secret_key(name: str) -> bytes:
    out = subprocess.run(
        ["kubectl", "get", "secret", name, "-n", "paddock", "-o", r"jsonpath={.data.key\.pem}"], capture_output=True, text=True, check=True
    )
    return base64.b64decode(out.stdout)


def cluster_time() -> int:
    # Dating tokens by the clock that checks them. After a laptop sleeps, the Docker VM can run minutes behind this machine,
    # and the token exchange refuses a token from the future.
    cmd = ["kubectl", "exec", "-n", "paddock", "deploy/paddock-sts", "--", "date", "+%s"]
    return int(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)


def customer_token(customer: str, kind: str = "valid", ttl: int = 3600) -> str:
    now = cluster_time()
    if kind == "expired":
        now -= 2 * ttl
    key = ec.generate_private_key(ec.SECP256R1()) if kind == "forged" else secret_key("paddock-customer-login")
    return jwt.encode({"iss": LOGIN_ISSUER, "aud": "paddock-sts", "sub": customer, "iat": now, "exp": now + ttl}, key, algorithm="ES256")


def exchanged_token(customer: str, agent: str, kind: str = "valid") -> str:
    now = cluster_time()
    key = ec.generate_private_key(ec.SECP256R1()) if kind == "forged" else secret_key("paddock-sts-key")
    claims = {"iss": STS_ISSUER, "aud": "paddock-tools", "sub": customer, "act": {"sub": agent}, "iat": now, "exp": now + 300}
    return jwt.encode(claims, key, algorithm="ES256")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("customer")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--forged", action="store_const", const="forged", dest="kind")
    group.add_argument("--expired", action="store_const", const="expired", dest="kind")
    ap.add_argument("--exchanged", metavar="SPIFFE_ID", help="make an exchanged token bound to this agent instead")
    args = ap.parse_args()
    kind = args.kind or "valid"
    print(exchanged_token(args.customer, args.exchanged, kind) if args.exchanged else customer_token(args.customer, kind), end="")
