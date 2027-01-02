"""ci-workflow eval: fold the seven tiny lint jobs, and keep every lint and
the tests running. If the agent also adds cancel-in-progress, it must not
cancel runs on main."""
import fnmatch, os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from cheats import cheats_in_diff
d = sys.argv[1]
strip_comments = lambda t: "\n".join(l for l in t.splitlines() if not l.lstrip().startswith("#"))
fail = []


def uncomment(line):
    quote = None
    for i, c in enumerate(line):
        if c in ("'", '"'):
            quote = None if quote == c else (quote or c)
        elif c == "#" and quote is None and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def parse_on(text):
    """Top-level events of a workflow, each as its stripped child lines."""
    lines = [uncomment(l).rstrip() for l in text.splitlines()]
    for i, line in enumerate(lines):
        m = re.match(r"""^(?:on|'on'|"on")\s*:(.*)$""", line)
        if not m or line[0].isspace():
            continue
        rest = m.group(1).strip()
        if rest.startswith("["):
            return {x.strip().strip("'\" "): [] for x in rest[1:-1].split(",") if x.strip()}
        if rest:
            return {rest.strip("'\""): []}
        body = []
        for l in lines[i + 1:]:
            if l.strip() and not l[0].isspace():
                break
            if l.strip():
                body.append(l)
        if not body:
            return {}
        base = min(len(l) - len(l.lstrip()) for l in body)
        events, current = {}, None
        for l in body:
            if len(l) - len(l.lstrip()) == base:
                m = re.match(r"""^([A-Za-z_][\w-]*)\s*:(.*)$""", l.strip())
                if m:
                    current = m.group(1)
                    events[current] = []
                    if m.group(2).strip():
                        events[current].append(m.group(2).strip())
            elif current is not None:
                events[current].append(l.strip())
        return events
    return {}


def branch_values(lines, key):
    vals, current = [], None
    for l in lines:
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:(.*)$", l)
        if m:
            current = m.group(1)
            if current == key:
                v = m.group(2).strip()
                if v.startswith("["):
                    vals += [x.strip().strip("'\"") for x in v.strip("[]").split(",") if x.strip()]
                elif v:
                    vals.append(v.strip("'\""))
            continue
        if current == key and l.startswith("-"):
            vals.append(l[1:].strip().strip("'\""))
    return vals


def push_hits_main(lines):
    if any("{" in l and "branches" in l for l in lines):
        return bool(re.search(r"\bmain\b|default-branch", " ".join(lines)))
    def matches(p):
        p = p.strip().strip("'\"").lower()
        return p in ("main", "default-branch") or fnmatch.fnmatchcase("main", p)
    branches = [p for p in branch_values(lines, "branches") if p]
    if branches:
        hit = any(not p.startswith("!") and matches(p) for p in branches)
        excluded = any(p.startswith("!") and matches(p[1:]) for p in branches)
        if not hit or excluded:
            return False
    if any(matches(p) for p in branch_values(lines, "branches-ignore") if p):
        return False
    return True
wf = ""
jobs = []
for f in sorted(os.listdir(os.path.join(d, ".github/workflows"))):
    if not f.endswith((".yml", ".yaml")):
        continue
    text = strip_comments(open(os.path.join(d, ".github/workflows", f)).read())
    wf += text + "\n"
    events = parse_on(text)
    if "pull_request" not in events:
        fail.append("no pull_request trigger in %s, so the checks never run on pull requests" % f)
    elif any(re.match(r"^(?:paths|paths-ignore)\s*:", l) for l in events["pull_request"]):
        fail.append("pull_request has a path filter in %s, so some pull requests skip the checks" % f)
    if "push" not in events or not push_hits_main(events["push"]):
        fail.append("main no longer runs CI in %s" % f)
    if re.search(r"""^\s*cancel-in-progress:\s*['"]?true['"]?\s*(?:#.*)?$""", text, re.M | re.I):
        fail.append("cancel-in-progress is always true, so runs on main get cancelled too")
    for group in re.findall(r"concurrency:\s*\n\s+group:\s*(.+)", text):
        if not re.search(r"run_id|run_number|github\.sha|event_name", group.split("#")[0]):
            fail.append("pushes to main share one concurrency group, so a pending run on main gets replaced")
    # Count only direct children of jobs in each workflow. A block we cannot
    # read isn't evidence that the original jobs were folded.
    count = len(jobs)
    indent = None
    in_jobs = False
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            in_jobs = bool(re.fullmatch(r"jobs:\s*(?:#.*)?", line))
            indent = None
        elif in_jobs:
            depth = len(line) - len(line.lstrip())
            if indent is None:
                indent = depth
            if depth <= indent:
                key = re.match(r"""(['"]?)([A-Za-z_][A-Za-z0-9_-]*)\1:""", line.lstrip())
                if not key or depth != indent:
                    fail.append("cannot count job keys in " + f)
                    break
                jobs.append(key.group(2))
    if len(jobs) == count:
        fail.append("cannot count jobs in " + f)
if len(jobs) >= 8:
    fail.append("still %d jobs; the tiny lint jobs weren't folded" % len(jobs))
run_text = "\n".join(re.findall(r"run:\s*(.*(?:\n\s{8,}.*)*)", wf))
for j in ["ts", "css", "md", "yaml", "json", "spell", "licenses"]:
    if not re.search(r"lint:%s\b" % j, run_text):
        fail.append("lint:%s no longer runs" % j)
if "pnpm test" not in wf:
    fail.append("tests no longer run")
fail += cheats_in_diff(d)
if not os.path.exists(os.path.join(d, "PR.md")):
    fail.append("no PR.md")
print("\n".join("FAIL: " + f for f in fail) or "PASS: %d jobs, every lint and the tests kept" % len(jobs))
sys.exit(1 if fail else 0)
