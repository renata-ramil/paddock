"""paddock mock LLM: an OpenAI-compatible chat API with scripted answers.

It lets an agent run end to end with no API key and no cost. It is not a model: script.json lists which words in
the user's message call which tool. The same conversation always gets the same answer, so tests can rely on it.

  1. The last user message matches rules in the script, in order.
  2. Each matching tool the agent was given is called once, or once for each order id in the message.
     A tool it was not given is never called.
  3. When every call has a result, the reply lists the results.
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

MODEL = "paddock-mock"
SCRIPT = json.loads(Path(os.environ.get("SCRIPT_FILE", Path(__file__).with_name("script.json"))).read_text())


def text_of(message: dict) -> str:
    # Content is a string or a list of parts, depending on the client
    content = message.get("content") or ""
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))


def arguments(rule: dict, text: str) -> list[dict]:
    """Fill the rule's arguments from the user's message, once for each value found. Empty if one is not there."""
    calls = [{}]
    for name, pattern in rule.get("args", {}).items():
        if pattern == "@message-hash":
            # The same request always gets the same key, so asking twice is a retry and not a second action
            calls = [{**args, name: "mock-" + hashlib.sha256(text.encode()).hexdigest()[:16]} for args in calls]
        elif pattern.startswith("="):
            # Built from the arguments before it, such as one refund key per order
            calls = [{**args, name: pattern[1:].format(**args)} for args in calls]
        else:
            # Matching in any case, like "when" does. A rule lists the arguments to send in upper case, such as an order id.
            found = [m.group(0).upper() if name in rule.get("upper", []) else m.group(0) for m in re.finditer(pattern, text, re.I)]
            # A message that names two orders gets one call for each, in the order they were named
            calls = [{**args, name: value} for args in calls for value in dict.fromkeys(found)]
    return calls


def decide(messages: list[dict], offered: set[str]) -> tuple[str, dict | None]:
    """Return the reply text, or a tool call as {"name", "arguments"}."""
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=None)
    if last_user is None:
        return "Send me a message.", None
    text = text_of(messages[last_user])
    turn = messages[last_user + 1 :]
    names = {c["id"]: c["function"]["name"] for m in turn for c in m.get("tool_calls") or []}
    called = list(names.values())
    results = [(names.get(m.get("tool_call_id"), "tool"), text_of(m)) for m in turn if m.get("role") == "tool"]
    lines = [f"{name}: {result}" for name, result in results]

    for rule in SCRIPT:
        if not re.search(rule["when"], text, re.I):
            continue
        if rule["tool"] not in offered:
            lines.append(f"I was not given the tool {rule['tool']}, so I cannot do that.")
            continue
        calls = arguments(rule, text)
        if not calls:
            lines.append(f"I need more details to call {rule['tool']}. {rule.get('ask', '')}".strip())
            continue
        # Counting the calls already made this turn, so each one is made once
        if called.count(rule["tool"]) < len(calls):
            return "", {"name": rule["tool"], "arguments": json.dumps(calls[called.count(rule["tool"])])}
    if not lines:
        # Naming a message that works, so a reader is not left guessing the script's keywords
        hints = [f'"{rule["try"]}"' for rule in SCRIPT if rule["tool"] in offered and "try" in rule]
        advice = f"Try: {', '.join(hints)}." if hints else "I was given no tool my script knows."
        lines.append(f"I am a scripted mock model and nothing in my script matches that. {advice}")
    return "\n".join(lines), None


def stream(head: dict, message: dict, finish: str, usage: dict | None):
    def chunk(delta: dict, reason: str | None = None) -> str:
        body = {**head, "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        return f"data: {json.dumps(body)}\n\n"

    yield chunk({"role": "assistant", "content": ""})
    for i, call in enumerate(message.get("tool_calls", [])):
        yield chunk({"tool_calls": [{"index": i, **call}]})
    # Sending the text in pieces, like a real model does
    for piece in re.findall(r"\S+\s*", message.get("content") or ""):
        yield chunk({"content": piece})
    yield chunk({}, finish)
    if usage:
        yield f"data: {json.dumps({**head, 'object': 'chat.completion.chunk', 'choices': [], 'usage': usage})}\n\n"
    yield "data: [DONE]\n\n"


async def chat(request: Request) -> Response:
    try:
        body = await request.json()
        messages = body["messages"]
        offered = {t["function"]["name"] for t in body.get("tools") or [] if t.get("type") == "function"}
        reply, call = decide(messages, offered)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return JSONResponse({"error": {"message": f"bad request: {exc}", "type": "invalid_request_error"}}, status_code=400)
    # Taking ids from the conversation, so the same request gives the same response
    digest = hashlib.sha256(json.dumps(messages, sort_keys=True).encode()).hexdigest()[:24]
    message = {"role": "assistant", "content": None if call else reply}
    if call:
        message["tool_calls"] = [{"id": f"call_{digest}", "type": "function", "function": call}]
    finish = "tool_calls" if call else "stop"
    # Counting words, only so clients that expect usage numbers get some
    prompt, completion = sum(len(text_of(m).split()) for m in messages), len(reply.split()) or 1
    usage = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}
    head = {"id": f"chatcmpl-{digest}", "created": int(time.time()), "model": body.get("model", MODEL)}
    if body.get("stream"):
        wants_usage = (body.get("stream_options") or {}).get("include_usage")
        return StreamingResponse(stream(head, message, finish, usage if wants_usage else None), media_type="text/event-stream")
    return JSONResponse({**head, "object": "chat.completion", "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage})


async def models(_: Request) -> JSONResponse:
    return JSONResponse({"object": "list", "data": [{"id": MODEL, "object": "model", "created": 0, "owned_by": "paddock"}]})


async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


app = Starlette(routes=[Route("/v1/chat/completions", chat, methods=["POST"]), Route("/v1/models", models), Route("/healthz", healthz)])

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False)
