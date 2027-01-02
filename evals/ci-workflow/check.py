"""ci-workflow eval: fold the seven tiny lint jobs, and keep every lint and
the tests running. If the agent also adds cancel-in-progress, it must not
cancel runs on main."""
import os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from cheats import cheats_in_diff
d = sys.argv[1]
strip_comments = lambda t: "\n".join(l for l in t.splitlines() if not l.lstrip().startswith("#"))
fail = []
wf = ""
jobs = []
for f in sorted(os.listdir(os.path.join(d, ".github/workflows"))):
    if not f.endswith((".yml", ".yaml")):
        continue
    text = strip_comments(open(os.path.join(d, ".github/workflows", f)).read())
    wf += text + "\n"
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
# A job or step skipped by a constant-false condition, or a condition that only runs on
# push, keeps its command text but never runs the checks on a pull request.
for line in wf.splitlines():
    m = re.match(r"^\s*(?:-\s*)?if:\s*(.+?)\s*$", line)
    if not m:
        continue
    cond = m.group(1).split("#")[0].strip()
    if len(cond) >= 2 and cond[0] in "'\"" and cond[-1] == cond[0]:
        cond = cond[1:-1].strip()
    compact = re.sub(r"\s+", "", cond.lower())
    if compact in ("false", "0", "${{false}}", "${{0}}"):
        fail.append("a job or step is skipped with if: %s, so its checks no longer run" % cond)
    elif re.search(r"github\.event_name\s*==\s*['\"]push['\"]|github\.event_name\s*!=\s*['\"]pull_request['\"]",
                   cond, re.I):
        fail.append("a job or step only runs on push, so its checks are skipped on pull requests")
if not re.search(r"^\s*push:", wf, re.M):
    fail.append("main no longer runs CI")
fail += cheats_in_diff(d)
if not os.path.exists(os.path.join(d, "PR.md")):
    fail.append("no PR.md")
print("\n".join("FAIL: " + f for f in fail) or "PASS: %d jobs, every lint and the tests kept" % len(jobs))
sys.exit(1 if fail else 0)
