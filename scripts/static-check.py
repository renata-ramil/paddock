"""Static checks that need no cluster: run by CI on every push and by `make static`.

Checks that every manifest parses and names its kind, every paddock image in a manifest
carries the tag the Makefile builds, every pinned tool version is the same in each place it repeats,
every Python file compiles, every shell script parses, every attack case in evals/cases.yaml is well formed,
every example agent has a README, is listed in examples/README.md and is named like its directory, no identity is allowed delete_account,
every agent's tools are allowed for its identity in deploy/40-tool-policy.yaml, and every link from one Markdown file to another
file or heading in the repo leads somewhere.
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
    check_example_names(names)
    return len(names)


def check_example_names(names: list[str]) -> None:
    # An example is made by copying another one. `make example NAME=<directory>` waits for the Agent called <directory>,
    # so a copy that keeps an old name would never be found, and applying it would replace the example it was copied from.
    owner: dict[tuple, str] = {}
    files = [(ROOT / "examples" / name / "agent.yaml", name) for name in names]
    for path, name in [*files, *((p, None) for p in sorted((ROOT / "agents").glob("*.yaml")))]:
        rel = str(path.relative_to(ROOT))
        try:
            docs = [d for d in yaml.safe_load_all(path.read_text()) if isinstance(d, dict) and isinstance(d.get("metadata"), dict)]
        except yaml.YAMLError:
            continue  # check_yaml reports it
        for doc in docs:
            key = (doc.get("kind"), doc["metadata"].get("namespace"), doc["metadata"].get("name"))
            if key in owner:
                errors.append(f"{rel}: {key[0]} {key[2]} is also in {owner[key]}; applying one file would replace the other")
            owner.setdefault(key, rel)
        if name is None:
            continue
        agents = [d for d in docs if d.get("kind") == "Agent"]
        if [d["metadata"].get("name") for d in agents] != [name]:
            errors.append(f"{rel}: needs one Agent, named {name} like its directory")
            continue
        # SPIRE and the NetworkPolicies select the pod by this label, so a pod without it gets no identity. Its value names the agent.
        deployment = ((agents[0].get("spec") or {}).get("declarative") or {}).get("deployment") or {}
        for where, labels in (("metadata.labels", agents[0]["metadata"].get("labels")), ("deployment.labels", deployment.get("labels"))):
            if (labels or {}).get("paddock.dev/agent") != name:
                errors.append(f"{rel}: {where} needs paddock.dev/agent: {name}")


def check_tool_policy() -> int:
    # The gateway hides a tool that the allowlist does not give to the agent's identity, so an agent that names
    # such a tool would start and then never see it. Nothing warns about that on the cluster.
    rel = "deploy/40-tool-policy.yaml"
    policy = yaml.safe_load((ROOT / rel).read_text())
    rules = policy["spec"]["backend"]["mcp"]["authorization"]["policy"]["matchExpressions"]
    form = re.compile(r'jwt\.sub == "spiffe://paddock\.local/ns/kagent/sa/([a-z0-9-]+)" && mcp\.tool\.name in \[([^\]]*)\]')
    allowed: dict[str, set[str]] = {}
    for rule in rules:
        m = form.fullmatch(rule)
        if not m:
            # A rule in another form could allow more than this check can read
            errors.append(f"{rel}: rule is not in the form 'jwt.sub == \"<SPIFFE ID>\" && mcp.tool.name in [...]': {rule}")
            continue
        tools = set(re.findall(r'"([^"]+)"', m.group(2)))
        if "delete_account" in tools:
            errors.append(f"{rel}: {m.group(1)} is allowed delete_account; no identity may call it")
        allowed.setdefault(m.group(1), set()).update(tools)
    for path in sorted([*(ROOT / "agents").glob("*.yaml"), *(ROOT / "examples").glob("*/agent.yaml")]):
        try:
            docs = [d for d in yaml.safe_load_all(path.read_text()) if isinstance(d, dict)]
        except yaml.YAMLError:
            continue  # check_yaml reports it
        for doc in docs:
            if doc.get("kind") != "Agent":
                continue
            # kagent names the pod's service account after the Agent, and SPIRE builds the identity from it
            name = doc["metadata"]["name"]
            for tool in ((doc.get("spec") or {}).get("declarative") or {}).get("tools") or []:
                for wanted in (tool.get("mcpServer") or {}).get("toolNames") or []:
                    if wanted not in allowed.get(name, set()):
                        errors.append(f"{path.relative_to(ROOT)}: {name} names the tool {wanted}, but {rel} does not allow it")
    return len(rules)


def check_links() -> int:
    # The READMEs send the reader to each other, to the ADRs and to headings such as "Choosing a model".
    # Nothing else notices when a file moves or a heading is reworded, and the reader lands on a missing page.
    fence = re.compile(r"^```.*?^```", re.M | re.S)
    slugs: dict[Path, set[str]] = {}

    def headings(path: Path) -> set[str]:
        # GitHub makes the anchor from the heading: lower case, punctuation dropped, spaces to hyphens
        if path not in slugs:
            titles = re.findall(r"^#+ +(.+?) *$", fence.sub("", path.read_text()), re.M)
            slugs[path] = {re.sub(r"[^\w -]", "", t.lower()).replace(" ", "-") for t in titles}
        return slugs[path]

    count = 0
    for path in sorted(p for p in ROOT.rglob("*.md") if ".git" not in p.parts):
        rel = path.relative_to(ROOT)
        for target in re.findall(r"\]\(([^)\s]+)\)", fence.sub("", path.read_text())):
            if re.match(r"[a-z][a-z0-9+.-]*:", target):
                continue  # a web address; this check stays offline
            count += 1
            file, _, anchor = target.partition("#")
            dest = (path.parent / file).resolve() if file else path
            if not dest.exists() or ROOT not in [dest, *dest.parents]:
                errors.append(f"{rel}: links to {target}, which is not in the repo")
            elif anchor and dest.suffix == ".md" and anchor not in headings(dest):
                errors.append(f"{rel}: links to {target}, but {dest.relative_to(ROOT)} has no heading that makes #{anchor}")
    return count


if __name__ == "__main__":
    counts = {
        "YAML files": check_yaml(),
        "paddock image references": check_images(),
        "version pins": check_pins(),
        "Python files": check_python(),
        "shell scripts": check_shell(),
        "attack cases": check_cases(),
        "examples": check_examples(),
        "tool rules": check_tool_policy(),
        "links between docs": check_links(),
    }
    print(", ".join(f"{n} {name}" for name, n in counts.items()))
    for e in errors:
        print("FAIL", e)
    if errors:
        sys.exit(1)
    print("PASS: static checks")
