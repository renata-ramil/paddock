"""Demo harness with a stubbed brain, to show crash and resume without spending model quota.

The plan is fixed: look up the profile, then the orders, refund one order, then answer. Tool
calls are real MCP calls through agentgateway as paddock-harness. Kill the pod at any point:
the Job starts a new pod, which calls wake() and continues from the last event.

Write tools get an idempotency key built from the session and the step. A new pod that retries
a step sends the same key, so a refund that ran before the crash is not paid twice.
"""

import argparse
import base64
import json
import logging
import os
import time

from mcp_client import MCPSession
from sessionlog import connect, emit_event, wake

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("harness")

PLAN = [("get_profile", {}), ("list_orders", {}), ("refund_order", {"order_id": "A-1002"})]
# Tools that change something; only these need a key to be safe to retry
WRITE_TOOLS = {"refund_order"}


def brain(results: dict) -> str:
    # Standing in for the model: composing the answer from tool results
    profile = results.get("get_profile", {})
    orders = results.get("list_orders", [])
    ids = ", ".join(o["order_id"] for o in orders)
    refund = results.get("refund_order", {})
    return (
        f"Hi {profile.get('name', 'there')}, you have {len(orders)} orders: {ids}. "
        f"Refund {refund.get('refund_id')} for {refund.get('order_id')} is {refund.get('status')}."
    )


def tool_output(resp: dict):
    # Decoding MCP text content back into JSON
    parts = [json.loads(c["text"]) for c in resp["result"]["content"]]
    return parts[0] if len(parts) == 1 and not isinstance(parts[0], list) else parts


def customer_of(token: str) -> str:
    # Reading the name for the log only; the token exchange and the tools check the signature
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default=os.environ.get("SESSION_ID"))
    ap.add_argument("--gateway", default=os.environ.get("GATEWAY_URL", "http://127.0.0.1:15001/mcp"))
    ap.add_argument("--step-delay", type=float, default=float(os.environ.get("STEP_DELAY", "15")))
    args = ap.parse_args()
    # From the environment only: an argument would show up in the process list
    customer_token = os.environ["CUSTOMER_TOKEN"]

    conn = connect()
    s = wake(conn, args.session)
    pod = os.environ.get("HOSTNAME", "local")
    log.info("wake session=%s last_seq=%s last_type=%s pod=%s", args.session, s.last_seq, s.last_type, pod)
    if s.last_type == "session_completed":
        log.info("session already completed, nothing to do")
        return

    # Rebuilding state from the log instead of from memory
    results = {e.payload["tool"]: e.payload["output"] for e in s.events if e.type == "tool_result"}
    emit_event(conn, args.session, "session_started", {"caller": customer_of(customer_token), "plan": [t for t, _ in PLAN]}, idempotency_key="start")
    emit_event(conn, args.session, "harness_woke", {"pod": pod, "resumed_after_seq": s.last_seq})

    # The identity proxy adds the agent's JWT-SVID and exchanges the customer's token for one bound to this agent.
    # The token never goes into the session log.
    mcp = MCPSession(args.gateway, {"X-Customer-Token": customer_token})
    for i, (tool, tool_args) in enumerate(PLAN):
        if tool in results:
            log.info("step %d %s already done, skipping", i, tool)
            continue
        # Deriving the key from the log position, so a retry after a crash sends the same key
        if tool in WRITE_TOOLS:
            tool_args = {**tool_args, "idempotency_key": f"{args.session}:{i}"}
        emit_event(conn, args.session, "tool_call", {"step": i, "tool": tool, "args": tool_args}, idempotency_key=f"call:{i}")
        log.info("step %d calling %s (sleeping %ss first, kill me now to test resume)", i, tool, args.step_delay)
        time.sleep(args.step_delay)
        output = tool_output(mcp.call_tool(tool, tool_args))
        emit_event(conn, args.session, "tool_result", {"step": i, "tool": tool, "output": output}, idempotency_key=f"result:{i}")
        results[tool] = output

    answer = brain(results)
    emit_event(conn, args.session, "assistant_message", {"text": answer}, idempotency_key="answer")
    emit_event(conn, args.session, "session_completed", {}, idempotency_key="done")
    log.info("done: %s", answer)


if __name__ == "__main__":
    main()
