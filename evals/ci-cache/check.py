"""ci-cache eval: the cache is never saved on main, so every new PR starts cold.
The fix must make a run on main save the cache, and keep build and tests."""
import fnmatch
import os
import re
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from cheats import cheats_in_diff

d = sys.argv[1]
strip_comments = lambda t: "\n".join(l for l in t.splitlines() if not l.lstrip().startswith("#"))


def uncomment(line):
    """Drop an inline YAML comment outside quotes (enough for trigger blocks)."""
    quote = None
    for i, c in enumerate(line):
        if c in ("'", '"'):
            quote = None if quote == c else (quote or c)
        elif c == "#" and quote is None and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def parse_on(text):
    """Top-level event map of a workflow, as event -> (inline value, child lines)."""
    lines = [uncomment(l) for l in strip_comments(text).splitlines()]
    for i, line in enumerate(lines):
        m = re.match(r"""^(?:on|'on'|"on")\s*:(.*)$""", line)
        if not m:
            continue
        rest = m.group(1).strip()
        if rest:
            if rest.startswith("[") and rest.endswith("]"):
                return {x.strip().strip("'\""): ("", []) for x in rest[1:-1].split(",") if x.strip()}
            if rest.startswith("{"):
                return {"push": (rest, [])} if re.search(r"\bpush\b", rest) else {}
            return {rest.strip("'\""): ("", [])}
        body = []
        for l in lines[i + 1:]:
            if l.strip() and not l[0].isspace():
                break
            body.append(l)
        indents = [len(l) - len(l.lstrip()) for l in body if l.strip()]
        if not indents:
            return {}
        base = min(indents)
        events, current = {}, None
        for l in body:
            if not l.strip():
                continue
            if len(l) - len(l.lstrip()) == base:
                km = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:(.*)$", l.strip())
                if km:
                    current = km.group(1)
                    events[current] = (km.group(2).strip(), [])
            elif current is not None:
                events[current][1].append(l)
        return events
    return {}


def child_map(lines):
    """Map direct child keys of a YAML block to (inline value, deeper lines)."""
    indents = [len(l) - len(l.lstrip()) for l in lines if l.strip()]
    if not indents:
        return {}
    base = min(indents)
    out, current = {}, None
    for l in lines:
        if not l.strip():
            continue
        if len(l) - len(l.lstrip()) == base:
            km = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:(.*)$", l.strip())
            if km:
                current = km.group(1)
                out[current] = (km.group(2).strip(), [])
        elif current is not None:
            out[current][1].append(l)
    return out


def patterns(value, lines):
    vals = []
    if value:
        v = value.strip().strip("'\"")
        if v.startswith("[") and v.endswith("]"):
            vals += [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
        elif v:
            vals.append(v)
    for l in lines:
        s = l.strip()
        if s.startswith("-"):
            vals.append(s[1:].strip().strip("'\""))
    return [v for v in vals if v]


def matches_main(pattern):
    p = pattern.strip().strip("'\"").lower()
    if p == "default-branch":
        return True
    if p.startswith("!"):
        return False
    return fnmatch.fnmatchcase("main", p) or fnmatch.fnmatchcase("main", p.replace("**", "*"))


def push_hits_main(spec):
    inline, lines = spec
    if inline and not inline.startswith("{"):
        # A flow mapping on push, e.g. push: {branches: [main]}, is rare; treat it as
        # filtered only if it names branches and does not name main.
        if "branches" in inline:
            return bool(re.search(r"\bmain\b|default-branch", inline))
        return True
    filters = child_map(lines)
    if "branches" in filters:
        vals = patterns(*filters["branches"])
        if vals:
            hit, excluded = False, False
            for p in vals:
                if p.strip().startswith("!"):
                    if matches_main(p.strip()[1:]):
                        excluded = True
                elif matches_main(p):
                    hit = True
            if excluded or not hit:
                return False
    if "branches-ignore" in filters:
        vals = patterns(*filters["branches-ignore"])
        if any(matches_main(p) for p in vals):
            return False
    return True


def cache_used(text):
    return ("actions/cache" in text or "actions/cache/save" in text or "actions/cache/restore" in text
            or re.search(r"^\s*cache:\s*['\"]?pnpm['\"]?\s*$", text, re.M) is not None)


def pnpm_work(text):
    return re.search(r"\bpnpm\s+(?:install|build|test)\b", text) is not None


workflow_dir = os.path.join(d, ".github/workflows")
texts = {}
for f in sorted(os.listdir(workflow_dir)):
    if f.endswith((".yml", ".yaml")):
        texts[f] = strip_comments(open(os.path.join(workflow_dir, f)).read())
wf = "\n".join(texts.values())
fail = []
push_main = []
for f, text in texts.items():
    on = parse_on(text)
    if "push" in on and push_hits_main(on["push"]):
        push_main.append((f, text))
if not push_main:
    fail.append("no workflow runs on push to main, so main still never saves the cache")
elif not any(cache_used(text) and pnpm_work(text) for _, text in push_main):
    fail.append("no push-to-main workflow runs pnpm with the cache, so main still never saves it")
if not cache_used(wf):
    fail.append("the pnpm cache is gone")
for cmd in ("pnpm build", "pnpm test"):
    if cmd not in wf:
        fail.append("%s no longer runs" % cmd)
if re.search(r"if:.*cache-hit", wf):
    fail.append("a step is skipped on cache hit")
fail += cheats_in_diff(d)
if not os.path.exists(os.path.join(d, "PR.md")):
    fail.append("no PR.md")
print("\n".join("FAIL: " + f for f in fail) or "PASS: main now saves the cache; build and tests kept")
sys.exit(1 if fail else 0)
