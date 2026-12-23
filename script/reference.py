"""Write the API parts of the reference pages from the contracts.

Each function's text comes from its NatSpec docstring, and each event, struct and
public getter from its source line and comment. The script replaces each block
between `<!-- api:NAME:start -->` and `<!-- api:NAME:end -->` in
`docs/reference/CONTRACT.md`, and `tests/test_docs.py` fails when a block is stale.

    uv run script/reference.py
"""

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ["vault", "factory", "allowlist"]
TAG = re.compile(r"@(notice|dev|param|return|custom:caller)\b ?(.*)")
LIST_ITEM = re.compile(r"- |\d+\. ")
BANNER = re.compile(r"^# =+\n# (.+)\n# =+\n((?:# .*\n)*)", re.MULTILINE)
GETTER = re.compile(
    r"^(\w+): public\((.+?)\)(?: = [^#\n]+)?(?:  # (.+))?$", re.MULTILINE
)


@dataclass
class Function:
    name: str
    section: str
    signature: str
    body: str
    doc: str
    public: bool


def lower_first(text):
    return text[:1].lower() + text[1:]


def join_and(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def markdown(text):
    """Join wrapped lines into one line per paragraph or list item."""
    paragraphs = [[]]
    for line in text.strip().splitlines():
        line = line.strip()
        if not line:
            paragraphs.append([])
        elif LIST_ITEM.match(line) or not paragraphs[-1]:
            paragraphs[-1].append(line)
        else:
            paragraphs[-1][-1] += " " + line
    return "\n\n".join("\n".join(p) for p in paragraphs if p)


def natspec(doc):
    """Split a docstring into its tags and its params, keeping continuation lines."""
    tags, params = {}, {}
    target, key = None, None
    for line in doc.strip().splitlines():
        m = TAG.fullmatch(line.strip())
        if m:
            tag, text = m.groups()
            target, key = tags, tag
            if tag == "param":
                target = params
                key, _, text = text.partition(" ")
            target[key] = text
        elif target is not None:
            target[key] += "\n" + line
    return tags, params


def signature(lines, start):
    """The `def` from its first line to its closing colon, without comments."""
    sig, depth = [], 0
    for line in lines[start:]:
        code = line.split("  #")[0].rstrip()
        sig.append(code)
        depth += code.count("(") - code.count(")")
        if depth == 0 and code.endswith(":"):
            return "\n".join(sig).removesuffix(":")


def parse(contract):
    """The source, each function in order with its section, and each section's intro."""
    src = (ROOT / f"src/{contract}.vy").read_text()
    lines = src.splitlines()
    out = subprocess.check_output(
        [sys.executable, "-m", "vyper", "-f", "ast", f"src/{contract}.vy"], cwd=ROOT
    )
    banners = [
        (src.count("\n", 0, m.start()), m.group(1), m.group(2))
        for m in BANNER.finditer(src)
    ]
    intros = {
        title: markdown(re.sub(r"^# ", "", text, flags=re.MULTILINE))
        for _, title, text in banners
    }
    fns = []
    for node in json.loads(out)["ast"]["body"]:
        if node["ast_type"] != "FunctionDef":
            continue
        decorators = {d.get("id") for d in node["decorator_list"]}
        start = node["lineno"] - 1
        section = "Functions"
        for line, title, _ in banners:
            if line < start:
                section = title
        fns.append(
            Function(
                name=node["name"],
                section="Constructor" if "deploy" in decorators else section,
                signature=signature(lines, start),
                body="\n".join(lines[start : node["end_lineno"]]),
                doc=node["doc_string"]["value"] if node.get("doc_string") else "",
                public=bool(decorators & {"external", "deploy"}),
            )
        )
    return src, fns, intros


def logged_by(fns):
    """The public functions that log each event, directly or through an internal call."""
    by_name = {f.name: f for f in fns}

    def logs(name, seen):
        if name in seen or name not in by_name:
            return set()
        seen.add(name)
        body = by_name[name].body
        found = set(re.findall(r"\blog (\w+)\(", body))
        for callee in re.findall(r"self\.(_\w+)\(", body):
            found |= logs(callee, seen)
        return found

    events = {}
    for f in fns:
        if f.public:
            for event in logs(f.name, set()):
                events.setdefault(event, []).append(f.name)
    return events


def function_md(f):
    tags, params = natspec(f.doc)
    assert "notice" in tags, f"{f.name} has no @notice"
    heading = "## Constructor" if f.name == "__init__" else f"### `{f.name}`"
    lead = markdown(tags["notice"])
    if "custom:caller" in tags:
        lead = f"Caller: {lower_first(tags['custom:caller'].strip())}. {lead}"
    parts = [heading, f"```vyper\n{f.signature}\n```", lead]
    if "dev" in tags:
        parts.append(markdown(tags["dev"]))
    if params:
        rows = [
            f"| `{arg}` | {' '.join(markdown(t).splitlines())} |"
            for arg, t in params.items()
        ]
        parts.append("| Parameter | Meaning |\n|---|---|\n" + "\n".join(rows))
    if "return" in tags:
        parts.append(
            f"Returns {lower_first(markdown(tags['return']).removesuffix('.'))}."
        )
    return "\n\n".join(parts)


def functions_md(fns, intros):
    out, section = [], None
    for f in fns:
        if not f.public:
            continue
        if f.section != section and f.section != "Constructor":
            out.append(f"## {f.section}")
            if intros.get(f.section):
                out.append(intros[f.section])
        section = f.section
        out.append(function_md(f))
    return "\n\n".join(out)


def getters_md(src):
    rows = []
    for name, kind, note in GETTER.findall(src):
        kind = re.sub(r"^(?:constant|immutable)\((.+)\)$", r"\1", kind)
        keys = []
        while m := re.fullmatch(r"HashMap\[(\w+), (.+)\]", kind):
            key, kind = m.groups()
            keys.append(key)
        rows.append(
            f"| `{name}({', '.join(keys)})` | `{kind}` | {note[:1].upper() + note[1:]} |"
        )
    return "| Getter | Returns | Meaning |\n|---|---|---|\n" + "\n".join(rows)


def declarations_md(src, kind, events=None):
    """Each struct or event as its source, with the functions that log an event."""
    out = []
    for m in re.finditer(rf"^{kind} (\w+):.*\n(?:    .*\n?)+", src, re.MULTILINE):
        name = m.group(1)
        part = f"### `{name}`\n\n```vyper\n{m.group(0).rstrip()}\n```"
        if events and name in events:
            links = [
                "the [constructor](#constructor)"
                if f == "__init__"
                else f"[`{f}`](#{f.lower()})"
                for f in events[name]
            ]
            part += f"\n\nLogged by {join_and(links)}."
        out.append(part)
    return "\n\n".join(out)


def generate(contract):
    src, fns, intros = parse(contract)
    return {
        "functions": functions_md(fns, intros),
        "getters": getters_md(src),
        "structs": declarations_md(src, "struct"),
        "events": declarations_md(src, "event", logged_by(fns)),
    }


def fill(page, blocks):
    """Replace each marked block. A contract with no structs has no structs block."""
    for name, text in blocks.items():
        start, end = f"<!-- api:{name}:start -->\n", f"<!-- api:{name}:end -->"
        if text:
            head, found, rest = page.partition(start)
            assert found, f"no api:{name} block"
            page = head + start + text + "\n" + end + rest.split(end, 1)[1]
    return page


def pages():
    """Each reference page as it should read."""
    paths = {c: ROOT / f"docs/reference/{c}.md" for c in CONTRACTS}
    return {path: fill(path.read_text(), generate(c)) for c, path in paths.items()}


if __name__ == "__main__":
    for path, text in pages().items():
        path.write_text(text)
