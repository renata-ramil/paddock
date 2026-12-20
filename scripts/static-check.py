"""Static checks that need no cluster: run by CI on every push and by `make static`.

Checks that every manifest parses and names its kind, every paddock image in a manifest
carries the tag the Makefile builds, every pinned tool version is the same in each place it repeats,
every Python file compiles, every shell script parses, every attack case in evals/cases.yaml is well formed,
and every example agent has a README and is listed in examples/README.md.
"""

import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
# Helm values and the eval cases are YAML but not Kubernetes manifests
NOT_MANIFESTS = {"deploy/kagent/values.yaml", "deploy/spire/values.yaml", "evals/cases.yaml"}
errors: list[str] = []


def check_yaml() -> int:
    files = sorted(p for d in ("agents", "deploy", "evals", "examples") for p in (ROOT / d).rglob("*.yaml"))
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


def images_in(node) -> list[str]:
    # Walking the whole document, so containers inside an Agent or a StatefulSet are found too
    if isinstance(node, dict):
        found = [v for k, v in node.items() if k == "image" and isinstance(v, str)]
        return found + [i for v in node.values() for i in images_in(v)]
    if isinstance(node, list):
        return [i for v in node for i in images_in(v)]
    return []


def check_images() -> int:
    # The Makefile is the one place the tag is set; a manifest with another tag would run a stale image
    makefile = (ROOT / "Makefile").read_text()
    tag = re.search(r"^IMAGE_TAG := (\S+)$", makefile, re.M)
    names = set(re.findall(r"^\w+_IMAGE := (paddock-[a-z-]+):\$\(IMAGE_TAG\)$", makefile, re.M))
    if not tag or not names:
        errors.append("Makefile: IMAGE_TAG or the *_IMAGE names were not found")
        return 0
    built = {f"{n}:{tag.group(1)}" for n in names}
    count = 0
    for path in sorted(p for d in ("agents", "deploy", "examples") for p in (ROOT / d).rglob("*.yaml")):
        rel = str(path.relative_to(ROOT))
        if rel in NOT_MANIFESTS:
            continue
        try:
            docs = list(yaml.safe_load_all(path.read_text()))
        except yaml.YAMLError:
            continue  # check_yaml reports it
        for image in images_in(docs):
            if not image.startswith("paddock-"):
                continue
            count += 1
            if image not in built:
                errors.append(f"{rel}: image {image} is not built by the Makefile (tag {tag.group(1)})")
    return count


def check_pins() -> int:
    # ruff, pyyaml, httpx, pyjwt and cryptography are pinned in the Makefile, the workflow, the proof scripts and the requirements files.
    # A pin that drifts in one place would make CI or a proof run another version than `make lint` or the images.
    files = [ROOT / "Makefile", *sorted((ROOT / ".github/workflows").glob("*.yml")), *sorted((ROOT / "scripts").glob("*.sh"))]
    files += sorted(p for p in ROOT.rglob("requirements.txt") if ".git" not in p.parts)
    pins: dict[str, dict[str, set[str]]] = {}
    for path in files:
        text = path.read_text()
        found = re.findall(r"\b(ruff|pyyaml|httpx|pyjwt|cryptography)==([\w.]+)", text)
        if path.name == "Makefile":
            # The Makefile sets the ruff version as a variable and runs it with uvx
            found += [("ruff", v) for v in re.findall(r"^RUFF_VERSION := (\S+)$", text, re.M)]
        for name, version in found:
            pins.setdefault(name, {}).setdefault(version, set()).add(str(path.relative_to(ROOT)))
    if "ruff" not in pins:
        errors.append("Makefile: RUFF_VERSION was not found")
    for name, versions in sorted(pins.items()):
        if len(versions) > 1:
            where = "; ".join(f"{v} in {', '.join(sorted(fs))}" for v, fs in sorted(versions.items()))
            errors.append(f"{name} is pinned to more than one version: {where}")
    return sum(len(fs) for versions in pins.values() for fs in versions.values())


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


def check_examples() -> int:
    # A new reader starts at examples/README.md, so every example must be listed there and have its own README
    index = ROOT / "examples/README.md"
    listed = index.read_text() if index.exists() else ""
    if not listed:
        errors.append("examples/README.md is missing")
    names = sorted(p.parent.name for p in (ROOT / "examples").glob("*/agent.yaml"))
    for name in names:
        if not (ROOT / "examples" / name / "README.md").exists():
            errors.append(f"examples/{name}: has no README.md")
        if f"]({name}/README.md)" not in listed:
            errors.append(f"examples/README.md: does not link to {name}/README.md")
    return len(names)


if __name__ == "__main__":
    counts = {
        "YAML files": check_yaml(),
        "paddock image references": check_images(),
        "version pins": check_pins(),
        "Python files": check_python(),
        "shell scripts": check_shell(),
        "attack cases": check_cases(),
        "examples": check_examples(),
    }
    print(", ".join(f"{n} {name}" for name, n in counts.items()))
    for e in errors:
        print("FAIL", e)
    if errors:
        sys.exit(1)
    print("PASS: static checks")
