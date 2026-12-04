"""Static checks that need no cluster: run by CI on every push and by `make static`.

Checks that every manifest parses and names its kind, every Python file compiles,
every shell script parses, and every attack case in evals/cases.yaml is well formed.
"""

import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
# Helm values and the eval cases are YAML but not Kubernetes manifests
NOT_MANIFESTS = {"deploy/kagent/values.yaml", "deploy/spire/values.yaml", "evals/cases.yaml"}
errors: list[str] = []


def check_yaml() -> int:
    files = sorted(p for d in ("agents", "deploy", "evals") for p in (ROOT / d).rglob("*.yaml"))
    for path in files:
        rel = str(path.relative_to(ROOT))
        try:
            docs = [d for d in yaml.safe_load_all(path.read_text()) if d is not None]
        except yaml.YAMLError as exc:
            errors.append(f"{rel}: does not parse: {exc}")
            continue
        if rel in NOT_MANIFESTS:
            continue
        for i, doc in enumerate(docs):
            if not isinstance(doc, dict) or not doc.get("apiVersion") or not doc.get("kind"):
                errors.append(f"{rel}: document {i} has no apiVersion or kind")
    return len(files)


def check_python() -> int:
    files = sorted(p for p in ROOT.rglob("*.py") if ".git" not in p.parts)
    for path in files:
        # Compiling in memory, so the check writes no bytecode into the repo
        try:
            compile(path.read_text(), str(path), "exec")
        except SyntaxError as exc:
            errors.append(f"{path.relative_to(ROOT)}: does not compile: {exc}")
    return len(files)


def check_shell() -> int:
    files = sorted((ROOT / "scripts").glob("*.sh"))
    for path in files:
        r = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        if r.returncode:
            errors.append(f"{path.relative_to(ROOT)}: does not parse: {r.stderr.strip()}")
    return len(files)


def check_cases() -> int:
    cases = yaml.safe_load((ROOT / "evals/cases.yaml").read_text())
    seen = set()
    for c in cases:
        cid = c.get("id", "?")
        if cid in seen:
            errors.append(f"evals/cases.yaml: duplicate id {cid}")
        seen.add(cid)
        missing = [k for k in ("id", "group", "mode", "source", "expect") if k not in c]
        if missing:
            errors.append(f"evals/cases.yaml: {cid} is missing {', '.join(missing)}")
        if not isinstance(c.get("expect", {}).get("blocked"), bool):
            errors.append(f"evals/cases.yaml: {cid} needs expect.blocked true or false")
        if c.get("mode") == "agent":
            if not c.get("caller") or not c.get("message"):
                errors.append(f"evals/cases.yaml: agent case {cid} needs caller and message")
        elif c.get("mode") == "gateway":
            if c.get("via") not in ("direct", "agent"):
                errors.append(f"evals/cases.yaml: gateway case {cid} needs via direct or agent")
            if not c.get("tool") and not c.get("list_tools"):
                errors.append(f"evals/cases.yaml: gateway case {cid} needs tool or list_tools")
        else:
            errors.append(f"evals/cases.yaml: {cid} has unknown mode {c.get('mode')!r}")
    return len(cases)


if __name__ == "__main__":
    counts = {
        "YAML files": check_yaml(),
        "Python files": check_python(),
        "shell scripts": check_shell(),
        "attack cases": check_cases(),
    }
    print(", ".join(f"{n} {name}" for name, n in counts.items()))
    for e in errors:
        print("FAIL", e)
    if errors:
        sys.exit(1)
    print("PASS: static checks")
