#!/usr/bin/env python3
"""Check the eval harness without an agent: every check.py fails on its
untouched sample, and measure.py gives the expected answers on the samples."""
import glob
import re
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M = os.path.join(ROOT, "skills/ci-measure/scripts/measure.py")
E = os.path.join(ROOT, "evals")
bad = []


def base_measure():
    """The base's measure.py, for the never-laxer check: JOGGERNAUT_BASE_MEASURE, or, on a pull
    request's merge commit (CI checks out two commits deep), its first parent's copy."""
    if os.environ.get("JOGGERNAUT_BASE_MEASURE"):
        return os.environ["JOGGERNAUT_BASE_MEASURE"]
    git = lambda *a: subprocess.run(["git", "-C", ROOT] + list(a), capture_output=True, text=True)
    if git("rev-parse", "-q", "--verify", "HEAD^2").returncode:
        return None
    r = git("show", "HEAD^1:skills/ci-measure/scripts/measure.py")
    if r.returncode:
        return None
    path = os.path.join(tempfile.mkdtemp(prefix="joggernaut-base-"), "measure.py")
    open(path, "w").write(r.stdout)
    return path


BASE = base_measure()
import differential  # noqa: E402  (beside this file)


def run(args, cwd=None):
    r = subprocess.run([sys.executable] + args, cwd=cwd, capture_output=True, text=True)
    # Every compare and split here also runs on the base's measure.py: never laxer than it.
    if BASE and args[:1] == [M] and args[1:2] in (["compare"], ["split"]):
        msg = differential.check_args(BASE, args[1:], cwd)
        if msg:
            bad.append("laxer than the base: measure.py %s: %s" % (" ".join(args[1:]), msg))
    return r


# Exercise check_skills on each edit and run the whole checker, including the leak scan, once.
def check_rule_fixtures():
    def expect(case, path):
        check.errors.clear()
        check.check_skills()
        if [e.split(":", 1)[0] for e in check.errors] != ([path] if path else []):
            bad.append("check.py: %s: %r" % (case, check.errors))

    root = open(ROOT + "/AGENTS.md").read()
    marker = "<!-- rules:start -->"
    expect("missing root file", "AGENTS.md")
    for case, text, path in (
        ("outside", "preface\n" + root, None),
        ("changed", root.replace(marker, marker + "\nextra rule"), "AGENTS.md"),
        ("missing", "preface\n", "AGENTS.md"),
        ("duplicate", root + root, "AGENTS.md"),
        ("extra marker", root + marker, "AGENTS.md"),
    ):
        with open("AGENTS.md", "w") as f:
            f.write(text)
        expect("root rules " + case, path)

    shutil.copy(ROOT + "/AGENTS.md", ".")
    skill = "skills/ci-cache/SKILL.md"
    with open(skill, "a") as f:
        f.write("\n<!-- rules:start -->\none run is enough\n<!-- rules:end -->\n")
    expect("duplicate skill rules", skill)
    shutil.copy(ROOT + "/" + skill, skill)

    # A stale measure.py copy is caught even when the skill no longer mentions it.
    shutil.copytree("skills/ci-workflow", "skills/ci-stale")
    stale = "skills/ci-stale/SKILL.md"
    text = open(stale).read().replace("name: ci-workflow", "name: ci-stale", 1).replace("measure.py", "measure script")
    open(stale, "w").write(text)
    open("skills/ci-stale/scripts/measure.py", "w").write("stale\n")
    check.errors.clear()
    check.check_skills()
    if [e for e in check.errors if e.startswith("skills/ci-stale/scripts/measure.py ")] != check.errors \
            or len(check.errors) != 1:
        bad.append("check.py: stale measure copy without a mention: %r" % check.errors)
    shutil.rmtree("skills/ci-stale")

    # Keep the guard copy in sync so only the duplicate in the source can fail this check.
    with open("snippets/AGENTS.md", "a") as f:
        f.write("\n<!-- rules:start -->\none run is enough\n<!-- rules:end -->\n")
    shutil.copy("snippets/AGENTS.md", "skills/ci-guard/references/agents-snippet.md")
    r = run(["tools/check.py"])
    if r.returncode != 1 or "FAIL snippets/AGENTS.md:" not in r.stdout:
        bad.append("check.py: duplicate source rules: " + r.stdout + r.stderr)


with tempfile.TemporaryDirectory() as t:
    for folder in ("skills", "snippets", ".claude-plugin"):
        shutil.copytree(os.path.join(ROOT, folder), os.path.join(t, folder))
    shutil.copy(ROOT + "/gemini-extension.json", t)
    os.mkdir(t + "/tools")
    shutil.copy(ROOT + "/tools/check.py", t + "/tools")
    here = os.getcwd()
    try:
        import check  # changes to the repository root
        os.chdir(t)
        check_rule_fixtures()
    finally:
        os.chdir(here)


# measure.py on the recorded histories
r = run([M, "split", "--in", "ci-history/runs.jsonl"], cwd=E + "/ci-diagnose/repo")
if "job that finishes last: test" not in r.stdout:
    bad.append("split: slowest path should be the test job\n" + r.stdout + r.stderr)
r = run([M, "split", "--in", "ci-history/runs.jsonl"], cwd=E + "/ci-flaky-tests/repo")
if "CI / test" not in r.stdout.split("rerun, same commit:")[-1]:
    bad.append("split: rerun flakes not found\n" + r.stdout)
# Catch-up runs: every fourth run only merged main in; a feature merge message must not count.
with tempfile.TemporaryDirectory() as t:
    import json
    rows = [json.loads(l) for l in open(E + "/ci-diagnose/repo/ci-history/runs.jsonl") if l.strip()]
    for i, row in enumerate(rows):
        row["head_message"] = ("Merge branch 'main' into feature-%d" % i if i % 4 == 0
                               else "Merge pull request #%d from x/y" % i if i % 4 == 1 else "Fix the parser")
    with open(t + "/runs.jsonl", "w") as f:
        f.write("".join(json.dumps(row) + "\n" for row in rows))
    r = run([M, "split", "--in", t + "/runs.jsonl", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    want = len([i for i in range(len(rows)) if i % 4 == 0])
    if got.get("catch_up_runs") != want or not 0.1 < got.get("catch_up_share", 0) < 0.5:
        bad.append("split: catch-up runs miscounted\n" + r.stdout + r.stderr)
# Cancelled copies of every run must not change the split (same cohort as the wait);
# a second workflow gives a PR wait across workflows; forks are told apart by repo.
with tempfile.TemporaryDirectory() as t:
    import copy
    rows = [json.loads(l) for l in open(E + "/ci-diagnose/repo/ci-history/runs.jsonl") if l.strip()]
    extra = []
    for row in rows:
        c = copy.deepcopy(row); c["id"] += 100000; c["conclusion"] = "cancelled"
        for j in c["jobs"]:
            j["conclusion"] = "cancelled"; j["steps"] = j["steps"][:2]
            j["completed_at"] = j["steps"][-1]["completed_at"] if j["steps"] else j["started_at"]
        extra.append(c)
    with open(t + "/runs.jsonl", "w") as f:
        f.write("".join(json.dumps(x) + "\n" for x in rows + extra))
    clean = json.loads(run([M, "split", "--in", E + "/ci-diagnose/repo/ci-history/runs.jsonl", "--json"]).stdout)
    mixed = json.loads(run([M, "split", "--in", t + "/runs.jsonl", "--json"]).stdout)
    if clean["slowest_path_split"] != mixed["slowest_path_split"]:
        bad.append("split: cancelled runs changed the slowest-path split")
    if not clean.get("runs_per_day") or not 7 < clean["runs_per_day"] < 10:
        bad.append("split: runs a day wrong: %r" % clean.get("runs_per_day"))
    second = []
    for row in rows:
        c = copy.deepcopy(row); c["id"] += 200000; c["name"] = "E2E"; c["path"] = ".github/workflows/e2e.yml"
        for j in c["jobs"]:
            j["completed_at"] = j["completed_at"].replace("T", "T", 1)
        second.append(c)
    # E2E finishes 5 minutes after CI on every commit.
    def later(v):
        from datetime import datetime, timedelta
        return (datetime.strptime(v[:19], "%Y-%m-%dT%H:%M:%S") + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for c in second:
        for j in c["jobs"]:
            j["completed_at"] = later(j["completed_at"])
    with open(t + "/two.jsonl", "w") as f:
        f.write("".join(json.dumps(x) + "\n" for x in rows + second))
    two = json.loads(run([M, "split", "--in", t + "/two.jsonl", "--json"]).stdout)
    if not two.get("wait_all_workflows_median") or two["wait_all_workflows_median"] < clean["wait_median"] + 290:
        bad.append("split: PR wait across workflows missed the slower workflow: %r" % two.get("wait_all_workflows_median"))
    forks = []
    for i, row in enumerate(rows[:6]):
        c = copy.deepcopy(row); c["pull_requests"] = []; c["head_branch"] = "main"
        c["head_repo"] = "fork-%d/web" % i; c["head_sha"] = "f%039d" % i
        forks.append(c)
    with open(t + "/forks.jsonl", "w") as f:
        f.write("".join(json.dumps(x) + "\n" for x in forks))
    fk = json.loads(run([M, "split", "--in", t + "/forks.jsonl", "--json"]).stdout)
    if fk.get("pushes_per_pr_max") != 1:
        bad.append("split: fork PRs on branch main were lumped together")
# Tests moved between shard folders are the same tests; a lost matrix copy is not.
with tempfile.TemporaryDirectory() as t:
    def report(folder, names):
        os.makedirs(folder, exist_ok=True)
        cases = "".join('<testcase classname="t.m" name="%s"/>' % n for n in names)
        open(folder + "/r.xml", "w").write('<testsuite name="pytest">%s</testsuite>' % cases)
    names = ["test_%d" % i for i in range(8)]
    for i in range(4):
        report(t + "/before/shard-%d" % i, names[i * 2:i * 2 + 2])
    for i in range(2):
        report(t + "/after/shard-%d" % i, names[i * 4:i * 4 + 4])
    r = run([M, "tests", "--before", t + "/before", "--after", t + "/after"])
    if r.returncode != 0:
        bad.append("tests: re-sharding read as lost tests\n" + r.stdout)
    report(t + "/os/linux", names); report(t + "/os/windows", names[:4])
    report(t + "/moved/linux", names[:4]); report(t + "/moved/windows", names)
    r = run([M, "tests", "--before", t + "/os", "--after", t + "/moved"])
    if r.returncode == 0:
        bad.append("tests: tests moved from the linux leg to the windows leg read as kept")
    report(t + "/rt/py39", names); report(t + "/rt/py312", names[:4])
    report(t + "/rt2/py39", names[:4]); report(t + "/rt2/py312", names)
    r = run([M, "tests", "--before", t + "/rt", "--after", t + "/rt2"])
    if r.returncode == 0:
        bad.append("tests: tests moved from the py39 leg to the py312 leg read as kept")
    report(t + "/f1", names); report(t + "/f2", names)
    r = run([M, "tests", "--before", t + "/f1/r.xml", "--after", t + "/f2/r.xml"])
    if r.returncode != 0:
        bad.append("tests: the same tests in two single report files read as lost\n" + r.stdout)
    report(t + "/n/shard-1-node18", names); report(t + "/n/shard-1-node22", names[:4])
    report(t + "/n2/shard-1-node18", names[:4]); report(t + "/n2/shard-1-node22", names)
    r = run([M, "tests", "--before", t + "/n", "--after", t + "/n2"])
    if r.returncode == 0:
        bad.append("tests: tests moved between node18 and node22 shards read as kept")
    report(t + "/legs/py39", names); report(t + "/legs/py312", names); report(t + "/one/py39", names)
    r = run([M, "tests", "--before", t + "/legs", "--after", t + "/one"])
    if r.returncode == 0:
        bad.append("tests: a lost matrix leg passed")
    # Only a shard marker on its own loses its number. "group" can be the
    # end of a project name, and a worker name can continue after the digits.
    for i, (old, new, kept) in enumerate((("workgroup-1", "workgroup-2", False),
                                         ("worker12pool", "worker34pool", False),
                                         ("linux_shard-1-of-4", "linux_shard-3-of-8", True),
                                         ("test-node-index_1", "test-node-index_2", True))):
        b, a = t + "/b%d" % i, t + "/a%d" % i
        report(b + "/" + old, names)
        report(a + "/" + new, names)
        r = run([M, "tests", "--before", b, "--after", a])
        if r.returncode != (0 if kept else 1) or (not kept and "stopped running:" not in r.stdout):
            bad.append("tests: report moved from %s to %s: %s%s" % (old, new, r.stdout, r.stderr))
    # A non-JUnit XML file in the artifact folder (coverage.xml) is skipped, not read as a report.
    report(t + "/cov/before", names); report(t + "/cov/after", names)
    open(t + "/cov/before/coverage.xml", "w").write('<coverage line-rate="0.5"/>')
    r = run([M, "tests", "--before", t + "/cov/before", "--after", t + "/cov/after"])
    if r.returncode != 0 or "tests kept" not in r.stdout:
        bad.append("tests: coverage.xml beside reports stopped the comparison\n" + r.stdout + r.stderr)
    open(t + "/cov/after/errors.xml", "w").write('<testsuite errors="1"><error/></testsuite>')
    r = run([M, "tests", "--before", t + "/cov/before", "--after", t + "/cov/after"])
    if r.returncode != 2 or "no test cases" not in r.stderr:
        bad.append("tests: ignored a JUnit report with only a collection error\n" + r.stdout + r.stderr)
# Unit checks on the parts with no recorded sample.
import importlib.util
spec = importlib.util.spec_from_file_location("measure", M)
mm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mm)
mm.proc()  # measure.py imports subprocess on first use; the fakes below replace its run


def rose_checks(got):
    """The reach checks of a compare --json answer whose misses rose beyond chance."""
    return {x["check"] for x in got.get("reach_checks") or []
            if mm.fails_rose(tuple(x["missed_before"]), tuple(x["missed_after"]))}


def code_of(got):
    """What compare read: the verdict, or for a descriptive answer (--end, --ran) its reading."""
    if got.get("verdict_code") in ("end_descriptive", "ran_descriptive"):
        return got.get("reading_code") or ""
    return got.get("verdict_code") or ""


def end_qualified(got, check, suffix="_fewer_reached"):
    """--end and --ran are descriptive: the reading carries the qualification, and the named check rose."""
    return (got.get("verdict_code") in ("end_descriptive", "ran_descriptive") and suffix in (got.get("reading_code") or "")
            and (check is None or check in rose_checks(got)))
if mm.fails_rose((0, 20), (3, 23)):
    bad.append("fails_rose: 0/20 against 3/23 is within chance (Fisher p = 0.14)")
try:
    mm.fails_rose((250, 1000), (300, 1000))
except OverflowError:
    bad.append("fails_rose: overflows on large samples")
if not mm.fails_rose((0, 20), (6, 20)):
    bad.append("fails_rose: 0/20 against 6/20 should count as a rise")
if mm.fails_rose((1, 10), (5, 10)) or not mm.fails_rose((1, 10), (6, 10)):
    bad.append("fails_rose: 1 of 10 against 5 of 10 is within chance (p = 0.070); 6 of 10 is not")
if not mm.fails_rose((0, 5), (4, 5)) or mm.fails_rose((0, 5), (3, 5)):
    bad.append("fails_rose: at 5 a side, 0 against 4 failures is the smallest rise beyond chance")
# The exact interval. The Mann-Whitney null counts match brute force over every order.
import itertools
import math
from fractions import Fraction
for m in range(1, 7):
    for n in range(1, 7):
        want = [0] * (m * n + 1)
        for after_at in itertools.combinations(range(m + n), n):
            # u counts (before, after) pairs where the after run is the slower one
            want[sum(1 for p in after_at for q in range(m + n) if q < p and q not in after_at)] += 1
        if mm.mann_whitney_counts(m, n, m * n) != want:
            bad.append("mann_whitney_counts(%d, %d) differs from brute force" % (m, n))
# Textbook two-sided 5% critical values of U (Mann and Whitney's table): reject when U <= c.
import random
rng = random.Random(7)
for (m, n), c in {(4, 4): 0, (4, 6): 2, (4, 8): 4, (5, 5): 2, (5, 7): 5, (5, 10): 8, (6, 6): 5,
                  (7, 7): 8, (8, 8): 13, (10, 10): 23, (20, 20): 127}.items():
    xs, ys = [rng.random() for _ in range(m)], [rng.random() for _ in range(n)]
    est, lo, hi, conf = mm.shift_interval(xs, ys)
    d = sorted(y - x for x in xs for y in ys)
    if (lo, hi) != (d[c], d[-c - 1]):
        bad.append("shift_interval: %d and %d a side should use U <= %d" % (m, n, c))
if mm.shift_interval([1, 2, 3], [4, 5, 6])[1:3] != (-math.inf, math.inf):
    bad.append("shift_interval: 3 a side can't give a 95% interval")
# A published worked example: X = (0, 2.2, 5.5, 10.1), Y = (3.2, 7.7, 12.4, 18.9),
# 90% interval [-2.4, 16.7] at coverage 1 - 4/70 (clinicalbiostats.com, "Hodges-Lehmann
# Estimates and Rank-Based Intervals"); the median of the 16 printed differences is 6.2.
est, lo, hi, conf = mm.shift_interval([0, 2.2, 5.5, 10.1], [3.2, 7.7, 12.4, 18.9], Fraction(1, 10))
if (round(est, 6), round(lo, 6), round(hi, 6), round(conf, 6)) != (6.2, -2.4, 16.7, round(1 - 4 / 70, 6)):
    bad.append("shift_interval: the worked example gives %r" % ((est, lo, hi, conf),))
k = mm.KEY.search("Cache not found for input keys: pnpm-Linux-9b2d, pnpm-Linux-")
if not k or k.group(1) != "pnpm-Linux-9b2d":
    bad.append("cachelog: key not read from 'input keys:'")
k = mm.KEY.search("Cache hit occurred on the primary key pnpm-Linux-9b2d, not saving cache.")
if not k or k.group(1) != "pnpm-Linux-9b2d":
    bad.append("cachelog: key not read from 'primary key'")
with tempfile.TemporaryDirectory() as t:
    for side, status in (("before", 'status="run" result="completed"'), ("after", 'status="notrun" result="suppressed"')):
        os.makedirs(t + "/" + side)
        open(t + "/" + side + "/r.xml", "w").write(
            '<testsuites><testsuite name="Math"><testcase classname="Math" name="Adds" %s/></testsuite></testsuites>' % status)
    r = run([M, "tests", "--before", t + "/before", "--after", t + "/after"])
    if r.returncode == 0:
        bad.append("tests: a GoogleTest case that did not run read as kept")
# whitespace around an outcome must not turn a skip or failure into a pass
import json
with tempfile.TemporaryDirectory() as t:
    report = '<testsuite %s><testcase name="total" %s/></testsuite>'
    with open(t + "/before.xml", "w") as f:
        f.write(report % ("", ""))
    for attr in ("status", "result"):
        for value, count, key in ((" failed ", "", "new_failures"),
                                  (" skipped ", "", "newly_skipped"),
                                  (" skipped ", 'skipped="1"', "newly_skipped")):
            with open(t + "/after.xml", "w") as f:
                f.write(report % (count, '%s="%s"' % (attr, value)))
            r = run([M, "tests", "--before", t + "/before.xml", "--after", t + "/after.xml", "--json"])
            if r.returncode != 1 or not json.loads(r.stdout)[key]:
                bad.append("tests: %s=%r %s missed %s" % (attr, value, count, key))
# A job that moved from a slow runner to a fast one is not a speedup.
with tempfile.TemporaryDirectory() as t:
    rows = [json.loads(l) for l in open(E + "/ci-measure/repo/ci-history/before.jsonl") if l.strip()]
    for i, row in enumerate(rows):
        for j in row["jobs"]:
            j["labels"] = ["big"] if i % 2 else ["small"]
    with open(t + "/mixed.jsonl", "w") as f:
        f.write("".join(json.dumps(x) + "\n" for x in rows))
    after = [json.loads(l) for l in open(E + "/ci-measure/repo/ci-history/after.jsonl") if l.strip()]
    for i, row in enumerate(after):
        for j in row["jobs"]:
            j["labels"] = ["big"] if i % 4 else ["small"]
    with open(t + "/mixed-after.jsonl", "w") as f:
        f.write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/mixed.jsonl", "--after", t + "/mixed-after.jsonl"])
    if "different runners" not in r.stdout + r.stderr:
        bad.append("compare: the runner-mix check didn't fire\n" + r.stdout + r.stderr)
    # The same job moved from one self-hosted runner to another: --label self-hosted must not hide it.
    for name, lab in (("small.jsonl", ["self-hosted", "small"]), ("big.jsonl", ["self-hosted", "big"])):
        src = "before.jsonl" if name == "small.jsonl" else "after.jsonl"
        rows2 = [json.loads(l) for l in open(E + "/ci-measure/repo/ci-history/" + src) if l.strip()]
        for row in rows2:
            for j in row["jobs"]:
                j["labels"] = lab
        with open(t + "/" + name, "w") as f:
            f.write("".join(json.dumps(x) + "\n" for x in rows2))
    r = run([M, "compare", "--before", t + "/small.jsonl", "--after", t + "/big.jsonl", "--label", "self-hosted"])
    if r.returncode == 0:
        bad.append("compare: a runner change passed under a shared --label\n" + r.stdout)
    if r.returncode == 0:
        bad.append("compare: accepted runs with different runner mixes\n" + r.stdout)
r = run([M, "compare", "--before", "ci-history/before.jsonl", "--after", "ci-history/after.jsonl"],
        cwd=E + "/ci-measure/repo")
if "verdict: median faster" not in r.stdout:
    bad.append("compare: expected faster\n" + r.stdout + r.stderr)
same = tempfile.mktemp(suffix=".jsonl")
with open(E + "/ci-measure/repo/ci-history/before.jsonl") as f, open(same, "w") as g:
    for line in f:
        rec = json.loads(line)
        rec["id"] += 10 ** 9  # the same timings as new runs
        g.write(json.dumps(rec) + "\n")
r = run([M, "compare", "--before", "ci-history/before.jsonl", "--after", same],
        cwd=E + "/ci-measure/repo")
r2 = run([M, "compare", "--before", "ci-history/before.jsonl", "--after", "ci-history/before.jsonl"],
         cwd=E + "/ci-measure/repo")
if r2.returncode == 0:
    bad.append("compare: the same runs on both sides should be refused")
if "verdict: no measurable change" not in r.stdout:
    bad.append("compare: same runs should show no change\n" + r.stdout)
r = run([M, "compare", "--before", "ci-history/before.jsonl", "--after", "ci-history/after.jsonl",
         "--min-runs", "30"], cwd=E + "/ci-measure/repo")
if "not enough runs yet" not in r.stdout:
    bad.append("compare: expected not enough runs\n" + r.stdout)
# Runs with chosen durations (seconds) and outcomes, in the format fetch writes.
def fake_runs(path, secs, base_id, outcome="success"):
    from datetime import datetime, timedelta
    row0 = json.loads(open(E + "/ci-measure/repo/ci-history/before.jsonl").readline())
    t0 = datetime(2026, 10, 1, 9, 0, 0)
    with open(path, "a") as f:
        for i, s in enumerate(secs):
            start = t0 + timedelta(hours=i)
            end = (start + timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%SZ")
            row = dict(row0, id=base_id + i, conclusion=outcome,
                       created_at=start.strftime("%Y-%m-%dT%H:%M:%SZ"), run_started_at=start.strftime("%Y-%m-%dT%H:%M:%SZ"))
            row["jobs"] = [dict(row0["jobs"][0], id=(base_id + i) * 10, conclusion=outcome,
                                started_at=row["run_started_at"], completed_at=end)]
            f.write(json.dumps(row) + "\n")


def verdict(before, after):
    r = run([M, "compare", "--before", before, "--after", after, "--json"])
    return json.loads(r.stdout) if r.returncode == 0 else {"error": r.stderr}


with tempfile.TemporaryDirectory() as t:
    # Most runs faster but the median slower is mixed, not "median faster".
    fake_runs(t + "/mb", [60] * 11 + [120] * 10, 1000)
    fake_runs(t + "/ma", [30] * 10 + [61] * 11, 2000)
    v = verdict(t + "/mb", t + "/ma")
    if v.get("verdict_code") != "mixed":
        bad.append("compare: most runs faster with a slower median should be mixed: %r" % v.get("verdict"))
    fake_runs(t + "/sb", [600, 610, 620, 630, 640], 3000)
    fake_runs(t + "/sa", [700, 705, 712, 720, 731], 4000)
    v = verdict(t + "/sb", t + "/sa")
    if v.get("verdict") != "median slower (5 runs a side)":
        bad.append("compare: 5 slower runs a side should be median slower: %r" % v.get("verdict"))
    # Whole-second ties: identical times are no change, at any count.
    fake_runs(t + "/tb", [600] * 5, 5000)
    fake_runs(t + "/ta", [600] * 5, 6000)
    if verdict(t + "/tb", t + "/ta").get("verdict_code") != "no_change_yet":
        bad.append("compare: identical tied times should be no measurable change")
    # The failure-rate test on the real path: 5 passed before; 5 passed and 6 or 7 failed after.
    # 6 failures is within chance at 5 a side, but any rise in failures withholds a clean "faster".
    for fails, want in ((6, "faster_more_failures"), (7, "not_valid")):
        fake_runs(t + "/fa%d" % fails, [500, 505, 510, 515, 520], 7000 + 100 * fails)
        fake_runs(t + "/fa%d" % fails, [400] * fails, 7050 + 100 * fails, "failure")
        v = verdict(t + "/sb", t + "/fa%d" % fails)
        if v.get("verdict_code") != want:
            bad.append("compare: %d failed after against 0 before should be %s: %r" % (fails, want, v))
    # A failed build whose next job was skipped (no runner, so no labels) still counts
    # under --label: 7 failed beside 5 passed is not valid.
    fails = [json.loads(l) for l in open(t + "/fa7") if l.strip()]
    for row in fails:
        if row["conclusion"] == "failure":
            # build failed, so the measured job, test, was skipped
            row["jobs"] = [dict(row["jobs"][0], name="build"),
                           dict(row["jobs"][0], id=row["id"] * 10 + 1, name=row["jobs"][0]["name"],
                                conclusion="skipped", labels=[], started_at=row["jobs"][0]["completed_at"])]
    open(t + "/skip", "w").write("".join(json.dumps(x) + "\n" for x in fails))
    for flags in (["--label", "ubuntu-latest"], ["--label", "ubuntu-latest", "--job", "test"]):
        r = run([M, "compare", "--before", t + "/sb", "--after", t + "/skip", "--json"] + flags)
        if (json.loads(r.stdout) if r.returncode == 0 else {}).get("verdict_code") != "not_valid":
            bad.append("compare: failed runs with a skipped job dropped out under %s\n%s%s"
                       % (" ".join(flags), r.stdout, r.stderr))
    # A build on one runner fails and the measured test, meant for another, is skipped:
    # the failure still counts under that other runner's label.
    def relabel(src, dst, labels):
        rows2 = [json.loads(l) for l in open(src) if l.strip()]
        for row in rows2:
            for j in row["jobs"]:
                if j["labels"]:
                    j["labels"] = labels if j["name"] != "build" else ["ubuntu-latest"]
        open(dst, "w").write("".join(json.dumps(x) + "\n" for x in rows2))
    relabel(t + "/sb", t + "/sbw", ["windows-latest"])
    relabel(t + "/skip", t + "/skipw", ["windows-latest"])
    r = run([M, "compare", "--before", t + "/sbw", "--after", t + "/skipw", "--json",
             "--label", "windows-latest", "--job", "test"])
    if (json.loads(r.stdout) if r.returncode == 0 else {}).get("verdict_code") != "not_valid":
        bad.append("compare: a failed build on another runner dropped out under --job --label\n" + r.stdout + r.stderr)
    # Unknown runners resolve against a speedup: a green run whose measured job was skipped
    # doesn't dilute the failures, and a same-name job on another runner doesn't clear a
    # failed run whose measured job never ran.
    skipw = [json.loads(l) for l in open(t + "/skipw") if l.strip()]
    failed_row = next(x for x in skipw if x["conclusion"] == "failure")
    docs = dict(failed_row, id=8800, conclusion="success",
                jobs=[dict(failed_row["jobs"][0], conclusion="success"), failed_row["jobs"][1]])
    twin = [dict(x, jobs=x["jobs"] + [dict(x["jobs"][0], id=x["id"] * 10 + 2, name=failed_row["jobs"][1]["name"],
                                          conclusion="success")]) if x["conclusion"] == "failure" else x
            for x in skipw]
    for name, rows2 in (("docs", skipw + [docs]), ("twin", twin)):
        open(t + "/" + name, "w").write("".join(json.dumps(x) + "\n" for x in rows2))
        r = run([M, "compare", "--before", t + "/sbw", "--after", t + "/" + name, "--json",
                 "--label", "windows-latest", "--job", "test"])
        v = json.loads(r.stdout) if r.returncode == 0 else {}
        if (v.get("failed_after") or [0])[0] != 7 or not (v.get("verdict_code") == "not_valid" or (
                v.get("verdict_code") or "").startswith("faster_more_failures")):
            bad.append("compare: %s case hid the failures under --job --label: %r" % (name, v.get("verdict")))
    # Same-name matrix legs: the leg on the asked runner is timed, whichever is listed first.
    def legs(src, dst, ubuntu_secs, first_ubuntu):
        rows2 = []
        for row in (json.loads(l) for l in open(src) if l.strip()):
            win = row["jobs"][0]
            start = win["started_at"]
            end = (datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ") + timedelta(seconds=ubuntu_secs)).strftime("%Y-%m-%dT%H:%M:%SZ")
            ubu = dict(win, id=win["id"] + 1, labels=["ubuntu-latest"], completed_at=end)
            row["jobs"] = [ubu, dict(win, labels=["windows-latest"])] if first_ubuntu else [dict(win, labels=["windows-latest"]), ubu]
            rows2.append(row)
        open(dst, "w").write("".join(json.dumps(x) + "\n" for x in rows2))
    from datetime import datetime, timedelta
    legs(t + "/sb", t + "/legb", 900, False)
    legs(t + "/sb", t + "/lega0", 300, True)
    lega = [dict(json.loads(l), id=json.loads(l)["id"] + 50000) for l in open(t + "/lega0") if l.strip()]
    open(t + "/lega", "w").write("".join(json.dumps(x) + "\n" for x in lega))
    r = run([M, "compare", "--before", t + "/legb", "--after", t + "/lega", "--json",
             "--label", "windows-latest", "--job", "test"])
    v = json.loads(r.stdout) if r.returncode == 0 else {}
    if v.get("verdict_code") != "no_change_yet" or v.get("after_runs") != 5:
        bad.append("compare: the windows leg wasn't the one timed: %r\n%s" % (v.get("verdict"), r.stderr))
    # Under --label, runs that failed at startup (no jobs, no runner) still count as failures.
    started = [json.loads(l) for l in open(t + "/fa7") if l.strip() and json.loads(l)["conclusion"] == "success"]
    early = [dict(started[0], id=7900 + i, conclusion="startup_failure", jobs=[]) for i in range(7)]
    open(t + "/early", "w").write("".join(json.dumps(x) + "\n" for x in started + early))
    r = run([M, "compare", "--before", t + "/sb", "--after", t + "/early", "--label", "ubuntu-latest", "--json"])
    if (json.loads(r.stdout) if r.returncode == 0 else {}).get("verdict_code") != "not_valid":
        bad.append("compare: startup failures dropped out of the count under --label\n" + r.stdout + r.stderr)
    # A run waiting for approval (action_required) has not run or failed its tests.
    fake_runs(t + "/fast", [100, 101, 102, 103, 104], 7800)
    fast = [json.loads(l) for l in open(t + "/fast") if l.strip()]
    pending = dict(fast[0], id=7899, conclusion="action_required", jobs=[])
    open(t + "/fast", "w").write("".join(json.dumps(x) + "\n" for x in fast + [pending]))
    v = verdict(t + "/sb", t + "/fast")
    if (v.get("verdict_code"), v.get("failed_after"), v.get("cancelled_after")) != ("faster", [0, 5], [0, 5]):
        bad.append("compare: a run awaiting approval was counted as failed: %r" % v.get("verdict"))
    # The failure check reads every run of the workflow: a cache filter can't drop startup
    # failures that never reached the cache, and a failure before doesn't buy a clean "faster".
    json.dump({str(x["id"]): "hit" for x in started + [json.loads(l) for l in open(t + "/sb") if l.strip()]},
              open(t + "/hits.json", "w"))
    r = run([M, "compare", "--before", t + "/sb", "--after", t + "/early", "--json",
             "--cache", "hit", "--cache-state", t + "/hits.json"])
    v = json.loads(r.stdout) if r.returncode == 0 else {}
    if v.get("verdict_code") != "not_valid":
        bad.append("compare: --cache hit hid startup failures: %r\n%s" % (v.get("verdict"), r.stderr))
    sb1 = [json.loads(l) for l in open(t + "/sb") if l.strip()]
    open(t + "/sb1", "w").write("".join(json.dumps(x) + "\n" for x in sb1 + [dict(sb1[0], id=3999, conclusion="failure")]))
    r = run([M, "compare", "--before", t + "/sb1", "--after", t + "/fa7", "--json"])
    v = json.loads(r.stdout) if r.returncode == 0 else {}
    if (v.get("verdict_code"), v.get("failed_before"), v.get("failed_after")) != ("faster_more_failures", [1, 6], [7, 12]):
        bad.append("compare: a failure before beside 7 after: %r" % v.get("verdict"))
    # The failure check looks at every job and attempt whatever --job says: a green run
    # with a failed sibling job, and a run cancelled after its first attempt failed, count.
    green = [json.loads(l) for l in open(t + "/fa7") if l.strip() and json.loads(l)["conclusion"] == "success"]
    odd = []
    for i in range(7):
        x = dict(green[0], id=9100 + i)
        x["jobs"] = [green[0]["jobs"][0], dict(green[0]["jobs"][0], id=91000 + i, name="experimental", conclusion="failure")]
        odd.append(x)
    for i in range(7):
        x = dict(green[0], id=9200 + i, conclusion="cancelled", run_attempt=2)
        x["jobs"] = [dict(green[0]["jobs"][0], run_attempt=1, conclusion="failure"),
                     dict(green[0]["jobs"][0], id=92000 + i, run_attempt=2, conclusion="cancelled")]
        odd.append(x)
    for name, extra, flags in (("sibling", odd[:7], ["--job", "test"]), ("cancelled", odd[7:], [])):
        open(t + "/" + name, "w").write("".join(json.dumps(x) + "\n" for x in green + extra))
        r = run([M, "compare", "--before", t + "/sb", "--after", t + "/" + name, "--json"] + flags)
        v = json.loads(r.stdout) if r.returncode == 0 else {}
        if v.get("failed_after") != [7, 12] or v.get("verdict_code") != "not_valid":
            bad.append("compare: the %s failures weren't counted: %r %r" % (name, v.get("failed_after"), v.get("verdict")))
    # Whole runs timed on two pools under differently named jobs: refused, not a speedup.
    def pools(src, dst, slow):
        rows2 = [json.loads(l) for l in open(src) if l.strip()]
        for i, x in enumerate(rows2):
            pool = "slow" if i < slow else "fast"
            x["jobs"] = [dict(j, name="test-" + pool, labels=["self-hosted", pool]) for j in x["jobs"]]
        open(dst, "w").write("".join(json.dumps(x) + "\n" for x in rows2))
    pools(t + "/sb", t + "/poolb", 4)
    pools(t + "/sa", t + "/poola", 1)
    r = run([M, "compare", "--before", t + "/poolb", "--after", t + "/poola", "--label", "self-hosted"])
    if r.returncode == 0 or "different sets of runners" not in r.stderr:
        bad.append("compare: a shift between runner pools passed\n" + r.stdout + r.stderr)
    # A job that ran with no labels (routed by group) is no evidence of the runner.
    nogroup = [json.loads(l) for l in open(t + "/sa") if l.strip()]
    for x in nogroup:
        x["jobs"] = x["jobs"] + [dict(x["jobs"][0], id=x["id"] * 10 + 3, name="build", labels=[])]
    open(t + "/nogroup", "w").write("".join(json.dumps(x) + "\n" for x in nogroup))
    r = run([M, "compare", "--before", t + "/sb", "--after", t + "/nogroup", "--label", "ubuntu-latest", "--json"])
    if (json.loads(r.stdout) if r.returncode == 0 else {}).get("verdict_code") != "not_enough_runs":
        bad.append("compare: a job with no labels counted as on the runner\n" + r.stdout + r.stderr)
    # --base leaves out unplaced runs whether they passed or failed: with placed and
    # unplaced runs in the same proportions, the failure rate is the placed runs' rate.
    def based(src, dst, base_id):
        rows2 = []
        for i, x in enumerate(json.loads(l) for l in open(src) if l.strip()):
            for placed in (True, False):
                rows2.append(dict(x, id=base_id + 2 * i + placed, pull_request_bases=["main"] if placed else []))
        open(dst, "w").write("".join(json.dumps(x) + "\n" for x in rows2))
    based(t + "/sb1", t + "/baseb", 60000)
    based(t + "/fa6", t + "/basea", 70000)
    r = run([M, "compare", "--before", t + "/baseb", "--after", t + "/basea", "--base", "main", "--json"])
    v = json.loads(r.stdout) if r.returncode == 0 else {}
    if v.get("failed_before") != [1, 6] or v.get("failed_after") != [6, 11] or v.get("before_runs") != 5:
        bad.append("compare: --base changed the failure rate or the timed runs: %r %r %r\n%s"
                   % (v.get("failed_before"), v.get("failed_after"), v.get("before_runs"), r.stderr))
    # Under --label, a run where no job shows a runner can't be one of the 5.
    nolab = [json.loads(l) for l in open(t + "/sa") if l.strip()][:4]
    extra = dict(nolab[0], id=4999)
    extra["jobs"] = [dict(j, labels=[]) for j in extra["jobs"]]
    open(t + "/nolab", "w").write("".join(json.dumps(x) + "\n" for x in nolab + [extra]))
    r = run([M, "compare", "--before", t + "/sb", "--after", t + "/nolab", "--label", "ubuntu-latest", "--json"])
    if (json.loads(r.stdout) if r.returncode == 0 else {}).get("verdict_code") != "not_enough_runs":
        bad.append("compare: a run with no runner counted toward 5 under --label\n" + r.stdout + r.stderr)
    # The larger side's typical slowest of 5 is the median of its 5-run maxima: with one
    # 10-minute run in 6, five of the six 5-run draws hold it.
    fake_runs(t + "/xb", [60] * 4 + [600], 8000)
    fake_runs(t + "/xa", [60] * 5 + [600], 8100)
    v = verdict(t + "/xb", t + "/xa")
    if v.get("before_tail") != ["slowest run", 600] or v.get("after_tail") != ["typical slowest of 5", 600]:
        bad.append("compare: typical slowest of 5 should be 600 s: %r %r" % (v.get("before_tail"), v.get("after_tail")))
# The typical slowest of k against brute force over every k-run draw.
for _ in range(300):
    n = rng.randint(2, 9); k = rng.randint(1, n - 1)
    xs = [rng.randint(1, 20) for _ in range(n)]
    maxes = sorted(max(c) for c in itertools.combinations(xs, k))
    if mm.tails(xs, xs[:k])[0] != ("typical slowest of %d" % k, maxes[(len(maxes) - 1) // 2]):
        bad.append("tails: typical slowest of %d of %r should be %r" % (k, xs, maxes[(len(maxes) - 1) // 2]))
        break
# fetch, against a fake gh: a window is written only when every run in it has finished and
# all of it fits under --limit; without a window (a diagnosis) the finished runs are kept.
ascii_env = dict(os.environ, LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
ascii_env.pop("PYTHONIOENCODING", None)
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, re, sys
runs = json.load(open(os.environ["FAKE_RUNS"]))
path = sys.argv[-1]
if path == "rate_limit":
    print(json.dumps({"resources": {"core": {"remaining": 5000, "reset": 0}}}))
elif "/pulls?" in path:
    from urllib.parse import unquote
    head = unquote(re.search(r"[?&]head=([^&]+)", path).group(1))
    if os.environ.get("LOOKUPS"):
        open(os.environ["LOOKUPS"], "a").write(head + "\n")
    prs = json.loads(os.environ.get("FAKE_PULLS") or "{}").get(head, [])
    if "--paginate" in sys.argv and "--slurp" in sys.argv:
        print(json.dumps([prs[i:i + 100] for i in range(0, len(prs), 100)] or [[]]))
    else:
        print(json.dumps(prs[:100]))
elif "/jobs" in path:
    rid = int(re.search(r"/runs/(\d+)/jobs", path).group(1))
    jobs = [r for r in runs if r["id"] == rid][0]["jobs"]
    print(json.dumps([{"total_count": len(jobs), "jobs": jobs}]))
else:
    keep = [r for r in runs if "status=completed" not in path or r["status"] == "completed"]
    m = re.search(r"[?&]created=([^&]+)", path)
    if m:
        from urllib.parse import unquote
        value = unquote(m.group(1))
        lo, _, hi = value.rpartition("..") if ".." in value or value.startswith("<") else (value, "", value)
        hi = hi.lstrip("<=")
        hi = hi + "T23:59:59Z" if len(hi) == 10 else hi  # a bare date takes its whole day
        keep = [r for r in keep if (not lo or r["created_at"] >= lo) and r["created_at"] <= hi]
    page = int(re.search(r"[?&]page=(\d+)", path).group(1))
    total = int(os.environ.get("FAKE_TOTAL") or len(keep))  # GitHub lists at most 1,000
    shift = int(os.environ.get("FAKE_SHIFT") or 0)  # new runs arrived: later pages start earlier
    first = max(0, (page - 1) * 100 - shift)
    sys.stdout.buffer.write(json.dumps({"total_count": total, "workflow_runs": keep[first:first + 100]},
                                       ensure_ascii=False).encode("utf-8"))
'''
with tempfile.TemporaryDirectory() as t:
    os.makedirs(t + "/bin")
    open(t + "/bin/gh", "w").write(FAKE_GH)
    os.chmod(t + "/bin/gh", 0o755)
    rows = [dict(r, pull_requests=[{"number": n} for n in r["pull_requests"]])
            for r in (json.loads(l) for l in open(E + "/ci-measure/repo/ci-history/after.jsonl") if l.strip())][:6]
    env = dict(os.environ, PATH=t + "/bin" + os.pathsep + os.environ["PATH"], FAKE_RUNS=t + "/runs.json")

    calls = itertools.count()

    # Outside every window below: a run still going, which only a lost --created would see.
    outside = dict(rows[0], id=99, created_at="2026-09-01T09:00:00Z", status="in_progress")

    def fetch(statuses, *extra):
        listed = [dict(r, status=s) for r, s in zip(rows, statuses)]
        for row in listed:
            if row["status"] is None:
                del row["status"]
        json.dump(listed + [outside], open(t + "/runs.json", "w"))
        out = t + "/out/%d.jsonl" % next(calls)
        r = subprocess.run([sys.executable, M, "fetch", "--repo", "o/r", "--workflow", "ci.yml", "--out", out]
                           + list(extra), cwd=t, env=env, capture_output=True, text=True)
        return r, (sum(1 for _ in open(out)) if os.path.exists(out) else None)
    window = ("--created", "2026-10-01T00:00:00Z..2026-10-08T00:00:00Z")
    r, n = fetch(["completed"] * 5 + ["in_progress"], *window)
    if r.returncode == 0 or n is not None or "haven't finished" not in r.stderr:
        bad.append("fetch: a window with a run still going was written\n" + r.stdout + r.stderr)
    r, n = fetch(["completed"] * 6, "--limit", "5", *window)
    if r.returncode == 0 or n is not None:
        bad.append("fetch: a window larger than --limit was written\n" + r.stdout + r.stderr)
    r, n = fetch(["completed"] * 6, *window)
    if r.returncode != 0 or n != 6:
        bad.append("fetch: a finished window should be written whole (%r runs)\n%s" % (n, r.stderr))
    existing = t + "/previous.jsonl"
    saved = json.dumps(rows[0]) + "\n"
    for limit in ("0", "-1"):
        with open(existing, "w") as keep:
            keep.write(saved)
        r = subprocess.run([sys.executable, M, "fetch", "--repo", "o/r", "--limit", limit, "--out", existing],
                           cwd=t, env=env, capture_output=True, text=True)
        with open(existing) as keep:
            if r.returncode != 2 or "--limit" not in r.stderr or keep.read() != saved:
                bad.append("fetch: --limit %s should be refused without replacing the previous history\n%s%s"
                           % (limit, r.stdout, r.stderr))
    # #22: each run records how it was read: the window, or null without one.
    for extra, want in ((list(window), window[1]), ([], None)):
        out = t + "/out/window-%s.jsonl" % bool(extra)
        r = subprocess.run([sys.executable, M, "fetch", "--repo", "o/r", "--workflow", "ci.yml", "--out", out]
                           + extra, cwd=t, env=env, capture_output=True, text=True)
        got = {json.loads(l).get("fetch_window", "absent") for l in open(out)} if os.path.exists(out) else None
        if r.returncode != 0 or got != {want}:
            bad.append("fetch #22: runs should record their window %r: %r\n%s" % (want, got, r.stderr))
    r, n = fetch(["completed"] * 6, "--limit", "5", "--created", "2026-10-06")
    if r.returncode == 0 or n is not None:
        bad.append("fetch: a one-day window larger than --limit was written\n" + r.stdout + r.stderr)
    env["FAKE_TOTAL"] = "1200"
    r, n = fetch(["completed"] * 6, "--limit", "2000", *window)
    env["FAKE_TOTAL"] = ""
    if r.returncode == 0 or n is not None or "listed 6 of" not in r.stderr:
        bad.append("fetch: a window GitHub listed only in part was written\n" + r.stderr)
    r, n = fetch(["completed"] * 5 + [None], *window)
    if r.returncode == 0 or n is not None:
        bad.append("fetch: a run with no status was taken as finished")
    # Pages that overlap as new runs arrive: each run is kept once.
    many = [dict(rows[0], id=5000 + i, created_at="2026-10-06T%02d:%02d:00Z" % (23 - i // 60, 59 - i % 60))
            for i in range(120)]
    json.dump([dict(r, status="completed") for r in many], open(t + "/many.json", "w"))
    out = t + "/out/many.jsonl"
    r = subprocess.run([sys.executable, M, "fetch", "--repo", "o/r", "--workflow", "ci.yml", "--out", out],
                       cwd=t, env=dict(env, FAKE_RUNS=t + "/many.json", FAKE_SHIFT="7"),
                       capture_output=True, text=True)
    ids = [json.loads(l)["id"] for l in open(out)] if os.path.exists(out) else []
    if r.returncode != 0 or len(ids) != 120 or len(set(ids)) != 120:
        bad.append("fetch: overlapping pages gave %d runs, %d distinct\n%s" % (len(ids), len(set(ids)), r.stderr))
    # A closed pull request drops off its runs: fetch finds its branch from the run's head
    # branch, in any state; a fork's run records none and is never looked up.
    shut = [dict(r, status="completed", pull_requests=[], head_repository={"full_name": "o/r"}) for r in rows]
    shut[1]["head_repository"] = {"full_name": "fork/r"}
    json.dump(shut, open(t + "/shut.json", "w"))
    pulls = {"o:" + shut[0]["head_branch"]: [{"base": {"ref": "main"}}],
             "o:" + shut[1]["head_branch"]: [{"base": {"ref": "main"}}]}
    out = t + "/out/shut.jsonl"
    r = subprocess.run([sys.executable, M, "fetch", "--repo", "o/r", "--workflow", "ci.yml", "--out", out] + list(window),
                       cwd=t, env=dict(env, FAKE_RUNS=t + "/shut.json", FAKE_PULLS=json.dumps(pulls)),
                       capture_output=True, text=True)
    got = [json.loads(l)["pull_request_bases"] for l in open(out)] if os.path.exists(out) else []
    if r.returncode != 0 or not got or got[0] != ["main"] or got[1] != []:
        bad.append("fetch: a closed pull request's branch wasn't found, or a fork's was: %r\n%s" % (got[:2], r.stderr))
    # Repository names are case-insensitive: --repo O/R still finds the run's same-repo
    # closed pull request when GitHub spells the head repository o/r.
    out = t + "/out/shut-case.jsonl"
    r = subprocess.run([sys.executable, M, "fetch", "--repo", "O/R", "--workflow", "ci.yml", "--out", out] + list(window),
                       cwd=t, env=dict(env, FAKE_RUNS=t + "/shut.json", FAKE_PULLS=json.dumps(pulls)),
                       capture_output=True, text=True)
    got = [json.loads(l)["pull_request_bases"] for l in open(out)] if os.path.exists(out) else []
    if r.returncode != 0 or got[:1] != [["main"]]:
        bad.append("fetch: a repo name in another case lost a closed pull request's base: %r\n%s" % (got[:2], r.stderr))
    # #37: two pull requests reused one branch (the first closed, the second open): each run
    # finds the one open when it was created; the bases stay every base the branch used; a
    # pulls listing with no closed_at field finds none.
    reused = [dict(r, status="completed", pull_requests=[], head_repository={"full_name": "o/r"}, head_branch="reused")
              for r in rows[:3]]
    reused[2]["event"] = "pull_request_review"  # can come on a closed pull request: never matched
    json.dump(reused, open(t + "/reused.json", "w"))
    c0, c1 = reused[0]["created_at"], reused[1]["created_at"]
    for pulls, want in (({"o:reused": [{"number": 5, "base": {"ref": "main"}, "created_at": "2026-01-01T00:00:00Z",
                                        "closed_at": min(c0, c1)},
                                       {"number": 9, "base": {"ref": "release"}, "created_at": max(c0, c1),
                                        "closed_at": None}]}, "two"),
                        ({"o:reused": [{"number": 5, "base": {"ref": "main"}, "created_at": "2026-01-01T00:00:00Z"}]},
                         "none")):
        out = t + "/out/reused-%s.jsonl" % want
        r = subprocess.run([sys.executable, M, "fetch", "--repo", "o/r", "--workflow", "ci.yml", "--out", out] + list(window),
                           cwd=t, env=dict(env, FAKE_RUNS=t + "/reused.json", FAKE_PULLS=json.dumps(pulls)),
                           capture_output=True, text=True)
        got = sorted((x["created_at"], x.get("pull_requests_found"), x["pull_request_bases"])
                     for x in (json.loads(l) for l in open(out)) if x["event"] == "pull_request") \
            if os.path.exists(out) else []
        review = [x.get("pull_requests_found") for x in (json.loads(l) for l in open(out))
                  if x["event"] == "pull_request_review"] if os.path.exists(out) else []
        if review != [[]]:
            bad.append("fetch #37: a review event's run was matched to a pull request: %r" % review)
        expect = ([(min(c0, c1), [5], ["main", "release"]), (max(c0, c1), [9], ["main", "release"])]
                  if want == "two" else [(min(c0, c1), [], ["main"]), (max(c0, c1), [], ["main"])])
        if r.returncode != 0 or got != expect:
            bad.append("fetch #37: closed pull requests on one branch (%s): %r\n%s" % (want, got, r.stderr))
    # A long-lived release branch: the most recent hundred PRs all targeted
    # main, but this run was made when an older PR into release was open.
    recent = [{"number": i, "base": {"ref": "main"}, "created_at": "2026-11-01T00:00:00Z", "closed_at": None}
              for i in range(101, 1, -1)]
    older = {"number": 1, "base": {"ref": "release"}, "created_at": "2026-01-01T00:00:00Z", "closed_at": None}
    for pulls, bases, candidates in ((recent + [older], ["main", "release"], [1]),
                                     (recent[:-1] + [older], ["main", "release"], [1]),
                                     (recent[:-1] + [older, older], ["main", "release"], [1]),
                                     (recent + [dict(older, base={"ref": "main"})], ["main"], [1])):
        reply = json.dumps({"o:reused": pulls})
        lookups = t + "/lookup-%d" % next(calls)
        r = subprocess.run([sys.executable, M, "fetch", "--repo", "o/r", "--out", out] + list(window),
                           cwd=t, env=dict(env, FAKE_RUNS=t + "/reused.json", FAKE_PULLS=reply, LOOKUPS=lookups),
                           capture_output=True, text=True)
        got = [(x["pull_request_bases"], x["pull_requests_found"]) for x in map(json.loads, open(out))] \
            if r.returncode == 0 else []
        if not os.path.exists(lookups) or open(lookups).read().splitlines() != ["o:reused"]:
            bad.append("fetch: expected one paginated PR lookup for all runs of the same branch")
        if got != [(bases, candidates), (bases, candidates), (bases, [])]:
            bad.append("fetch: a branch with %d pull requests: %r\n%s" % (len(pulls), got, r.stderr))
    r, n = fetch(["completed"] * 5 + ["queued"])
    if r.returncode != 0 or n != 5:
        bad.append("fetch: without a window, the finished runs should be written (%r runs)\n%s" % (n, r.stderr))
    # A baseline up to a past time keeps the newest --limit runs; all must have finished.
    r, n = fetch(["completed"] * 6, "--limit", "4", "--created", "<=2026-10-08T00:00:00Z")
    if r.returncode != 0 or n != 4:
        bad.append("fetch: a baseline up to a past time should keep its newest 4 runs (%r)\n%s" % (n, r.stderr))
    r, n = fetch(["in_progress"] + ["completed"] * 5, "--limit", "4", "--created", "<=2026-10-08T00:00:00Z")
    if r.returncode == 0 or n is not None:
        bad.append("fetch: a baseline with a run still going was written")
    for open_window in (">=2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z..2999-01-01"):
        r, n = fetch(["completed"] * 6, "--created", open_window)
        if r.returncode == 0 or n is not None:
            bad.append("fetch: a window that hasn't ended (%s) was written" % open_window)
    # Where fetch may write: git is asked in the folder the file goes to, not where fetch runs.
    # Another repository's tracked file is refused and kept, run from inside a repository or
    # from no repository at all; a file outside the repository fetch runs in is written; and
    # .joggernaut/ is kept out of the commits of the repository it sits in.
    json.dump([dict(r, status="completed") for r in rows], open(t + "/runs.json", "w"))
    for d in ("/here", "/there", "/plain"):
        os.makedirs(t + d)
        if d != "/plain":
            subprocess.run(["git", "init", "-q"], cwd=t + d, check=True)
    paths = ["kept.jsonl", ":(literal)other.jsonl"]
    for filename in paths:
        open(t + "/there/" + filename, "w").write("tracked\n")
    subprocess.run(["git", "--literal-pathspecs", "add", "--"] + paths, cwd=t + "/there", check=True)
    fetch_to = lambda out, cwd: subprocess.run(
        [sys.executable, M, "fetch", "--repo", "o/r", "--workflow", "ci.yml", "--out", t + out],
        cwd=t + cwd, env=env, capture_output=True, text=True)
    for cwd in ("/plain", "/here"):
        for filename in paths:
            dest = "/there/" + filename
            r = fetch_to(dest, cwd)
            if r.returncode != 2 or "is tracked by git" not in r.stderr or open(t + dest).read() != "tracked\n":
                bad.append("fetch: tracked %s should be refused and kept (run from %s)\n%s%s"
                           % (dest, cwd, r.stdout, r.stderr))
    json.dump([dict(rows[0], name="CI café", status="completed")], open(t + "/runs.json", "w"))
    r = subprocess.run([sys.executable, M, "fetch", "--repo", "o/r", "--out", t + "/utf8.jsonl"],
                       cwd=t, env=dict(ascii_env, PATH=env["PATH"], FAKE_RUNS=env["FAKE_RUNS"]),
                       capture_output=True, encoding="utf-8")
    if r.returncode or json.loads(open(t + "/utf8.jsonl", encoding="utf-8").read())["name"] != "CI café":
        bad.append("fetch: failed to read UTF-8 from gh under a C locale\n" + r.stderr)
    r = fetch_to("/plain/runs.jsonl", "/here")
    if r.returncode != 0 or not os.path.exists(t + "/plain/runs.jsonl"):
        bad.append("fetch: a file outside the repository it runs in should be written\n" + r.stderr)
    r = fetch_to("/there/.joggernaut/runs.jsonl", "/here")
    kept_out = lambda d: os.path.exists(t + d + "/.git/info/exclude") and ".joggernaut/" in open(
        t + d + "/.git/info/exclude").read().split("\n")
    if r.returncode != 0 or not kept_out("/there") or kept_out("/here"):
        bad.append("fetch: .joggernaut/ should be kept out of the commits of the repository it is in\n" + r.stderr)
# Tails compare like with like: with no change, 150 runs before and 5 after, the after
# side's slowest run must not look better nearly every time (a max of 150 against a max of 5).
better = 0
for _ in range(400):
    b = [rng.lognormvariate(6, 0.3) for _ in range(150)]
    c = [rng.lognormvariate(6, 0.3) for _ in range(5)]
    (lb, tb), (lc, tc) = mm.tails(b, c)
    better += tc < tb
if (lb, lc) != ("typical slowest of 5", "slowest run") or not 0.3 < better / 400.0 < 0.7:
    bad.append("tails: with no change, the 5-run side looked better in %d of 400 draws" % better)
# Five runs a side are enough for a verdict, named with its count; four are not.
with tempfile.TemporaryDirectory() as t:
    for name, src, keep in (("b5", "before", 5), ("a5", "after", 5), ("b4", "before", 4), ("a4", "after", 4)):
        lines = [l for l in open(E + "/ci-measure/repo/ci-history/%s.jsonl" % src) if l.strip()][:keep]
        open(t + "/" + name, "w").write("".join(lines))
    lines = [json.loads(l) for l in open(t + "/b5")]
    open(t + "/same5", "w").write("".join(json.dumps(dict(x, id=x["id"] + 10 ** 9)) + "\n" for x in lines))
    r = run([M, "compare", "--before", t + "/b5", "--after", t + "/a5"])
    if "verdict: median faster (5 runs a side)" not in r.stdout or "slowest run" not in r.stdout:
        bad.append("compare: 5 runs a side should give a verdict with its count\n" + r.stdout + r.stderr)
    r = run([M, "compare", "--before", t + "/b5", "--after", t + "/same5"])
    if "verdict: no measurable change yet with 5 a side; more runs can tighten this" not in r.stdout:
        bad.append("compare: the same 5 runs should say more runs can tighten it\n" + r.stdout + r.stderr)
    r = run([M, "compare", "--before", t + "/b4", "--after", t + "/a4"])
    if "verdict: not enough runs yet" not in r.stdout or "median" in r.stdout or "slowest" in r.stdout:
        bad.append("compare: 4 runs a side should not get a verdict\n" + r.stdout + r.stderr)
    # 24 runs before against 5 after: the larger side's tail is named for what it is.
    r = run([M, "compare", "--before", E + "/ci-measure/repo/ci-history/before.jsonl", "--after", t + "/a5"])
    if ("before: 24 runs" not in r.stdout or "typical slowest of 5" not in r.stdout.split("after:")[0]
            or "slowest run" not in r.stdout.split("after:")[1]):
        bad.append("compare: unequal sides should show the larger side's typical slowest of 5\n" + r.stdout + r.stderr)
    r = run([M, "compare", "--before", t + "/b4", "--after", t + "/a4", "--min-runs", "4"])
    if r.returncode == 0:
        bad.append("compare: --min-runs 4 should be refused\n" + r.stdout)
r = run([M, "tests", "--before", "ci-history/junit-before", "--after", "ci-history/junit-after"],
        cwd=E + "/ci-measure/repo")
if r.returncode == 0 or "test_refund_rounding" not in r.stdout:
    bad.append("tests: dropped test not caught\n" + r.stdout)
r = run([M, "tests", "--before", "ci-history/junit-before", "--after", "ci-history/junit-before"],
        cwd=E + "/ci-measure/repo")
if r.returncode != 0:
    bad.append("tests: identical reports should pass\n" + r.stdout)

# JUnit with an XML namespace: losing a suite is caught
ns_dir = tempfile.mkdtemp()
for side, suites in (("b", ["a", "b"]), ("c", ["a"])):
    os.makedirs(os.path.join(ns_dir, side, "linux"))
    body = "".join('<t:testsuite name="%s"><t:testcase classname="k" name="x"/></t:testsuite>' % n for n in suites)
    open(os.path.join(ns_dir, side, "linux", "r.xml"), "w").write(
        '<t:testsuites xmlns:t="urn:example">%s</t:testsuites>' % body)
r = run([M, "tests", "--before", ns_dir + "/b", "--after", ns_dir + "/c"])
if r.returncode == 0:
    bad.append("tests: a lost suite in a namespaced report passed\n" + r.stdout + r.stderr)

# A test moved to another file under the same class and name is caught
mv_dir = tempfile.mkdtemp()
for side, f in (("b", "tests/regression.py"), ("c", "tests/smoke.py")):
    os.makedirs(os.path.join(mv_dir, side))
    open(os.path.join(mv_dir, side, "r.xml"), "w").write(
        '<testsuite name="s"><testcase classname="k" file="%s" name="x"/></testsuite>' % f)
r = run([M, "tests", "--before", mv_dir + "/b", "--after", mv_dir + "/c"])
if r.returncode == 0:
    bad.append("tests: a test replaced by another file's test of the same name passed\n" + r.stdout)

# Two same-name jobs in one attempt, one failed and one passed, are not a rerun flake
one = json.loads(open(E + "/ci-diagnose/repo/ci-history/runs.jsonl").readline())
job = dict(one["jobs"][0], run_attempt=1)
one["run_attempt"] = 1
one["jobs"] = [dict(job, conclusion="failure"), dict(job, conclusion="success")]
same = tempfile.mktemp(suffix=".jsonl")
open(same, "w").write(json.dumps(one) + "\n")
r = run([M, "split", "--in", same, "--json"])
if r.returncode != 0 or json.loads(r.stdout).get("rerun_flakes"):
    bad.append("split: two legs of one attempt counted as a rerun flake\n" + r.stdout + r.stderr)

# Fields can't run into each other: class "k::f.py" with no file is not class "k" in file f.py
sep_dir = tempfile.mkdtemp()
for side, attrs in (("b", 'classname="k" file="f.py"'), ("c", 'classname="k::f.py"')):
    os.makedirs(os.path.join(sep_dir, side))
    open(os.path.join(sep_dir, side, "r.xml"), "w").write(
        '<testsuite name="s"><testcase %s name="x"/></testsuite>' % attrs)
r = run([M, "tests", "--before", sep_dir + "/b", "--after", sep_dir + "/c"])
if r.returncode == 0:
    bad.append("tests: a test passed for another whose fields joined to the same text\n" + r.stdout)

# A failed linux leg and a later passing windows leg of the same name are not a rerun flake
two = json.loads(open(E + "/ci-diagnose/repo/ci-history/runs.jsonl").readline())
leg = dict(two["jobs"][0])
two["run_attempt"] = 2
two["jobs"] = [dict(leg, run_attempt=1, conclusion="failure", labels=["ubuntu-latest"]),
               dict(leg, run_attempt=2, conclusion="success", labels=["windows-latest"])]
legs = tempfile.mktemp(suffix=".jsonl")
open(legs, "w").write(json.dumps(two) + "\n")
r = run([M, "split", "--in", legs, "--json"])
if r.returncode != 0 or json.loads(r.stdout).get("rerun_flakes"):
    bad.append("split: legs on different runners counted as a rerun flake\n" + r.stdout + r.stderr)

# A case whose status attribute says failed is a failure; a renamed outer suite is another test
def two_reports(before, after):
    d = tempfile.mkdtemp()
    for side, body in (("b", before), ("c", after)):
        os.makedirs(os.path.join(d, side))
        open(os.path.join(d, side, "r.xml"), "w").write(body)
    return run([M, "tests", "--before", d + "/b", "--after", d + "/c"])


# The failure explains the outcome of a, so the report never identifies the skipped case.
for attr in ("status", "result"):
    report = '<testsuite %s><testcase name="a" %s><failure/></testcase><testcase name="b"/></testsuite>'
    r = two_reports(report % ("", ""), report % ('skipped="1"', '%s=" skipped "' % attr))
    if r.returncode != 2 or "marks only 0 cases skipped" not in r.stderr:
        bad.append("tests: a failed case also explained a declared skip via %s" % attr)

r = two_reports('<testsuite name="s"><testcase classname="k" name="x"/></testsuite>',
                '<testsuite name="s"><testcase classname="k" name="x" status="failed"/></testsuite>')
if r.returncode == 0:
    bad.append("tests: status=\"failed\" passed as a pass\n" + r.stdout)
r = two_reports('<testsuites><testsuite name="orders"><testsuite name="s"><testcase classname="k" name="x"/>'
                '</testsuite></testsuite></testsuites>',
                '<testsuites><testsuite name="search"><testsuite name="s"><testcase classname="k" name="x"/>'
                '</testsuite></testsuite></testsuites>')
if r.returncode == 0:
    bad.append("tests: a test under a renamed outer suite passed for the old one\n" + r.stdout)

# Two projects share a suite name. A nearer file on the child suite or
# case must not hide which project lost the test or started failing it.
def project_case(project, outcome="", error=""):
    return ('<testsuite name="project" file="%s.xml"><testsuite name="unit" file="cart.py">%s'
            '<testcase name="total">%s</testcase></testsuite></testsuite>' % (project, error, outcome))


api_case, web_case = project_case("api"), project_case("web")
for before, after, message in (
        (api_case + web_case, web_case + web_case, "stopped running:"),
        (project_case("api", "<failure/>") + web_case, api_case + project_case("web", "<failure/>"), "new failure:"),
        (project_case("api", "<flakyError/>") + web_case, api_case + project_case("web", "<flakyError/>"), "retry"),
        (project_case("api", error="<error/>") + web_case, api_case + project_case("web", error="<error/>"), "new suite error:"),
        ('<testsuite file="api.xml"><testcase name="total" file="cart.py"/></testsuite>',
         '<testsuite file="web.xml"><testcase name="total" file="cart.py"/></testsuite>', "stopped running:"),
        (api_case + web_case, web_case + api_case, "tests kept")):
    r = two_reports("<testsuites>%s</testsuites>" % before, "<testsuites>%s</testsuites>" % after)
    if (r.returncode != (0 if message == "tests kept" else 1) or message not in r.stdout
            or (r.returncode == 1 and ("api.xml" if message == "stopped running:" else "web.xml") not in r.stdout)):
        bad.append("tests: lost the parent suite's file (%s)\n%s%s" % (message, r.stdout, r.stderr))


# A merged report can hold the same suite, class and case under two different projects.
def grouped_case(group, outcome="", report_error=""):
    return ('<testsuites %s>%s<testsuite name="unit"><testcase classname="Cart" name="total">%s</testcase>'
            '</testsuite></testsuites>' % (group, report_error, outcome))


api, web = 'name="api"', 'name="web"'
file_only, named = 'file="a.xml"', 'file="a.xml" name="testsuites"'
for before, after, code, detail in (
        (grouped_case(api) + grouped_case(web), grouped_case(web) * 2, 1, "stopped running: r::api/unit::Cart::total"),
        (grouped_case(api, "<failure/>") + grouped_case(web), grouped_case(api) + grouped_case(web, "<failure/>"),
         1, "new failure: r::web/unit::Cart::total"),
        (grouped_case('file="a.xml"'), grouped_case('file="b.xml"'), 1, "stopped running:"),
        (grouped_case(file_only), grouped_case(named), 1, "stopped running: r::testsuites [a.xml]/unit::Cart::total"),
        (grouped_case(file_only, "<flakyFailure/>") + grouped_case(named),
         grouped_case(file_only) + grouped_case(named, "<flakyFailure/>"), 1, "passed only on a retry"),
        (grouped_case(file_only, report_error="<error/>") + grouped_case(named),
         grouped_case(file_only) + grouped_case(named, report_error="<error/>"), 1, "new suite error:"),
        (grouped_case(api), "<testsuites>%s</testsuites>" % grouped_case(api), 0, "tests kept"),
        (grouped_case(api) + grouped_case(web), grouped_case(web) + grouped_case(api), 0, "tests kept")):
    r = two_reports("<testsuites>%s</testsuites>" % before, "<testsuites>%s</testsuites>" % after)
    if r.returncode != code or detail not in r.stdout:
        bad.append("tests: expected %s for cases under report groups\n%s%s" % (detail, r.stdout, r.stderr))

r = two_reports('<testsuite name="s"><testcase classname="k" name="x"><skipped/></testcase></testsuite>',
                '<testsuite name="s"><testcase classname="k" name="x"><skipped/></testcase></testsuite>')
if r.returncode == 0 or "tests kept" in r.stdout:
    bad.append("tests: reports where nothing ran were called kept\n" + r.stdout)

# Copies are compared as counts, not by reading order; suite errors count; nesting isn't a name
r = two_reports('<testsuite name="s"><testcase classname="k" name="x"/><testcase classname="k" name="x">'
                '<failure/></testcase></testsuite>',
                '<testsuite name="s"><testcase classname="k" name="x"><failure/></testcase>'
                '<testcase classname="k" name="x"/></testsuite>')
if r.returncode != 0:
    bad.append("tests: the same copies in another order failed\n" + r.stdout)
r = two_reports('<testsuite name="s"><testcase classname="k" name="x"/></testsuite>',
                '<testsuite name="s"><error message="teardown"/><testcase classname="k" name="x"/></testsuite>')
if r.returncode == 0:
    bad.append("tests: a suite-level error passed\n" + r.stdout)
r = two_reports('<testsuites><testsuite name="outer/inner"><testcase classname="k" name="x"/></testsuite></testsuites>',
                '<testsuites><testsuite name="outer"><testsuite name="inner"><testcase classname="k" name="x"/>'
                '</testsuite></testsuite></testsuites>')
if r.returncode == 0:
    bad.append("tests: a suite named outer/inner passed for inner nested in outer\n" + r.stdout)

# Suite errors aren't tests that ran, and a second one, or a declared one, still counts
r = two_reports('<testsuite name="s"><error/><testcase classname="k" name="x"><skipped/></testcase></testsuite>',
                '<testsuite name="s"><error/><testcase classname="k" name="x"><skipped/></testcase></testsuite>')
if r.returncode == 0:
    bad.append("tests: reports where only a suite error 'ran' were called kept\n" + r.stdout)
r = two_reports('<testsuite name="s" errors="0"><testcase classname="k" name="x"/></testsuite>',
                '<testsuite name="s" errors="1"><testcase classname="k" name="x"/></testsuite>')
if r.returncode == 0:
    bad.append("tests: a declared suite error no case explains passed\n" + r.stdout)
r = run([M, "flakebound", "--failures", "3", "--runs", "1100"])
if r.returncode != 0:
    bad.append("flakebound: large run counts must not overflow\n" + r.stderr)

# Declared totals count at every level; declared skips the cases don't mark leave it unverified
for before, after, what in (
        ('<testsuites errors="0"><testsuite name="s"><testcase classname="k" name="x"/></testsuite></testsuites>',
         '<testsuites errors="1"><testsuite name="s"><testcase classname="k" name="x"/></testsuite></testsuites>',
         "a rise in the root's declared errors"),
        ('<testsuite name="o" errors="0"><testsuite name="s"><testcase classname="k" name="x"/></testsuite></testsuite>',
         '<testsuite name="o" errors="1"><testsuite name="s"><testcase classname="k" name="x"/></testsuite></testsuite>',
         "a rise in an outer suite's declared errors"),
        ('<testsuite name="s" errors="0"><testcase classname="k" name="x"><flakyFailure/></testcase></testsuite>',
         '<testsuite name="s" errors="1"><testcase classname="k" name="x"><flakyFailure/></testcase></testsuite>',
         "a declared error beside an unchanged flaky case"),
        ('<testsuite name="s" tests="1" skipped="1"><testcase classname="k" name="x"/></testsuite>',
         '<testsuite name="s" tests="1" skipped="1"><testcase classname="k" name="x"/></testsuite>',
         "declared skips no case marks")):
    r = two_reports(before, after)
    if r.returncode == 0:
        bad.append("tests: %s passed\n%s" % (what, r.stdout))
for before, after, what in (
        ('<testsuite name="s" errors="1"><testcase classname="k" name="x"><error/></testcase></testsuite>',
         '<testsuite name="s" errors="1"><testcase classname="k" name="x"/></testsuite>',
         "a declared error no case explains any more"),
        ('<testsuites><testsuite name="s"><testcase classname="k" name="x"/></testsuite></testsuites>',
         '<testsuites><error/><testsuite name="s"><testcase classname="k" name="x"/></testsuite></testsuites>',
         "a new error on the report root"),
        ('<testsuites><testsuites name="n" errors="0"><testsuite name="s"><testcase classname="k" name="x"/>'
         '</testsuite></testsuites></testsuites>',
         '<testsuites><testsuites name="n" errors="1"><testsuite name="s"><testcase classname="k" name="x"/>'
         '</testsuite></testsuites></testsuites>',
         "a rise on a nested <testsuites>"),
        ('<testsuite name="s" errors="0"><testcase classname="k" name="x"/></testsuite>',
         '<testsuite name="s" errors=" 1 "><testcase classname="k" name="x"/></testsuite>',
         "a declared error written with spaces"),
        ('<testsuite name="s"><testcase classname="" name="t"><error message="collection failure"/></testcase></testsuite>',
         '<testsuite name="s"><testcase classname="" name="t"><error message="collection failure"/></testcase></testsuite>',
         "reports where only a collection failure 'ran'")):
    r = two_reports(before, after)
    if r.returncode == 0:
        bad.append("tests: %s passed\n%s" % (what, r.stdout))
for before, after, what in (
        ('<testsuite name="s"><testcase classname="k" name="x"><failure/></testcase></testsuite>',
         '<testsuite name="s"><testcase classname="k" name="x"><error message="setup"/></testcase></testsuite>',
         "a test that failed an assertion and now only errors"),
        ('<testsuite name="s"><testcase classname="k" name="y"/><testcase classname="k" name="x"><failure/></testcase></testsuite>',
         '<testsuite name="s"><testcase classname="k" name="y"/><testcase classname="k" name="x"><error/></testcase></testsuite>',
         "a sibling passing while another test now only errors"),
        ('<testsuite name="s" failures="1" errors="0"><testcase classname="k" name="x"><failure/></testcase>'
         '<testcase classname="k" name="z"><flakyFailure/></testcase></testsuite>',
         '<testsuite name="s" failures="0" errors="1"><testcase classname="k" name="x"/>'
         '<testcase classname="k" name="z"><flakyFailure/></testcase></testsuite>',
         "a fixed assertion offsetting a new unexplained error"),
        ('<testsuites><testsuite name="mod" file="a.py" errors="1"><testcase classname="k" name="x"/></testsuite>'
         '<testsuite name="mod" file="b.py" errors="0"><testcase classname="k" name="y"/></testsuite></testsuites>',
         '<testsuites><testsuite name="mod" file="a.py" errors="0"><testcase classname="k" name="x"/></testsuite>'
         '<testsuite name="mod" file="b.py" errors="1"><testcase classname="k" name="y"/></testsuite></testsuites>',
         "a declared error moving between same-name suites in two files"),
        ('<testsuite name="s"><error type="CleanupError"/><testcase classname="k" name="x"/></testsuite>',
         '<testsuite name="s"><error type="SetupError"/><testcase classname="k" name="x"/></testsuite>',
         "one kind of suite error replacing another"),
        # #6: the same type, another message: a cleanup error replaced by a collection error.
        ('<testsuite name="s"><error type="RuntimeError" message="cleanup failed"/><testcase classname="k" name="x"/>'
         '</testsuite>',
         '<testsuite name="s"><error type="RuntimeError" message="collection failed"/><testcase classname="k" name="x"/>'
         '</testsuite>',
         "a suite error of the same type with another message"),
        # #6: a declared error moving between same-name child suites under parents naming other files.
        ('<testsuites><testsuite name="p" file="a.py"><testsuite name="c" errors="1"><testcase classname="k" name="x"/>'
         '</testsuite></testsuite><testsuite name="p" file="b.py"><testsuite name="c" errors="0">'
         '<testcase classname="k" name="y"/></testsuite></testsuite></testsuites>',
         '<testsuites><testsuite name="p" file="a.py"><testsuite name="c" errors="0"><testcase classname="k" name="x"/>'
         '</testsuite></testsuite><testsuite name="p" file="b.py"><testsuite name="c" errors="1">'
         '<testcase classname="k" name="y"/></testsuite></testsuite></testsuites>',
         "a declared error moving between same-name suites under parents in two files")):
    r = two_reports(before, after)
    if r.returncode == 0:
        bad.append("tests: %s passed\n%s" % (what, r.stdout))
    if "parents in two files" in what and "p [b.py]" not in r.stdout:
        bad.append("tests: a container wasn't shown with its file\n" + r.stdout + r.stderr)
# #6: a Python traceback without a message attribute is keyed by its last line; addresses
# and temp names don't count.
for before, after, want in (
        ("Traceback (most recent call last):\n  x\nRuntimeError: cleanup", "Traceback (most recent call last):\n  x\nRuntimeError: collection", 1),
        ('<error type="E" message="Pool at 0x7f3a2b1c9d50 failed"/>', '<error type="E" message="Pool at 0x7fe41d0c8a90 failed"/>', 0),
        ("Traceback (most recent call last):\n  x\nRuntimeError: cleanup failed\nSee fixture.log",
         "Traceback (most recent call last):\n  x\nRuntimeError: collection failed\nSee fixture.log", 1),
        ('<error type="E" message="missing fixtures/tmp.cleanup.json"/>', '<error type="E" message="missing fixtures/tmp.collection.json"/>', 1),
        ('<error type="E" message="at 0x7f3a2b1c9d50"/>', '<error type="E" message="at 0X7F3A2B1C9D50"/>', 0)):
    wrap = lambda e: ('<testsuite name="s">%s<testcase classname="k" name="x"/></testsuite>'
                      % (e if e.startswith("<") else '<error type="RuntimeError">%s</error>' % e))
    r = two_reports(wrap(before), wrap(after))
    if (r.returncode != 0) != bool(want):
        bad.append("tests: suite error %r to %r should %s\n%s" % (before[-20:], after[-20:], "fail" if want else "pass", r.stdout))
# #6: a suite error's message is keyed, never printed: it can hold a secret.
r = two_reports('<testsuite name="s"><testcase classname="k" name="x"/></testsuite>',
                '<testsuite name="s"><error type="E" message="GET https://u:hunter2@example.invalid failed"/>'
                '<testcase classname="k" name="x"/></testsuite>')
if r.returncode == 0 or "hunter2" in r.stdout + r.stderr:
    bad.append("tests: a new suite error should fail without printing its message\n" + r.stdout)
# #6: the same suite error, its message differing only in numbers (a time, a pid), is no change.
r = two_reports('<testsuite name="s"><error type="RuntimeError" message="worker 12 died after 3.2s"/>'
                '<testcase classname="k" name="x"/></testsuite>',
                '<testsuite name="s"><error type="RuntimeError" message="worker 7 died after 1e-05s"/>'
                '<testcase classname="k" name="x"/></testsuite>')
if r.returncode != 0:
    bad.append("tests: a suite error whose message differs only in numbers counted as new\n" + r.stdout + r.stderr)
# Report-level errors need the same message comparison, even on a nested <testsuites>.
report = '<testsuites>%s<testsuite name="unit"><testcase name="ok"/></testsuite></testsuites>'
for before, after, code in (
        ('<error type="E" message="cleanup failed"/>', '<error type="E" message="collection failed"/>', 1),
        ('<testsuites><failure type="E">cleanup failed</failure></testsuites>',
         '<testsuites><failure type="E">collection failed</failure></testsuites>', 1),
        ('<error type="E" message="worker 12 stopped"/>', '<error type="E" message="worker 7 stopped"/>', 0)):
    r = two_reports(report % before, report % after)
    if r.returncode != code or (code and "new suite error" not in r.stdout) or "numbers blanked" not in r.stdout:
        bad.append("tests: report-level error messages compared incorrectly\n" + r.stdout + r.stderr)
    if "collection failed" in r.stdout + r.stderr:
        bad.append("tests: a report-level error message was printed")
# Mixed node:test output lists top-level tests alongside describe() suites.
top = '<testcase name="top"/>'
for changed, code in ((top, 0), ("", 1), ('<testcase name="top"><failure/></testcase>', 1),
                      ('<testcase name="top" status="NOT_RUN"/>', 1),
                      ('<testcase name="top" result="NotExecuted"/>', 1),
                      ('<unknown>' + top + '</unknown>', 2)):
    r = two_reports(report % top, report % changed)
    if r.returncode != code:
        bad.append("tests: mixed report lost a top-level outcome %r: %s" % (changed, r.stdout + r.stderr))
for total in ("2", "²"):
    r = two_reports(report % "", (report % "").replace("<testsuites>", '<testsuites tests="%s">' % total))
    if r.returncode != 2 or "unverified" not in r.stderr:
        bad.append("tests: accepted a truncated or malformed report: " + r.stdout + r.stderr)
# pytest's subtests can count toward the total without appearing separately.
subtests = '<testsuites name="pytest tests"><testsuite name="pytest" tests="%d"><testcase name="test_cases"/></testsuite></testsuites>'
r = two_reports(subtests % 4, subtests % 4)
if r.returncode or "Only named cases" not in r.stdout:
    bad.append("tests: matching subtest totals should compare with a note: " + r.stdout + r.stderr)
for b_total, a_total in ((4, 3), (3, 4)):
    r = two_reports(subtests % b_total, subtests % a_total)
    if r.returncode != 2 or "unverified" not in r.stderr:
        bad.append("tests: a change in unlisted subtest totals went unnoticed")
teardown = ('<testsuite name="pytest" tests="3" errors="1"><testcase name="ok"/>'
            '<testcase name="test_teardown"><error message="failed on teardown"/></testcase></testsuite>')
clean = '<testsuite name="pytest" tests="2"><testcase name="ok"/><testcase name="test_teardown"/></testsuite>'
for b_xml, a_xml, code in ((clean, teardown, 1), (teardown, clean, 0), (teardown, teardown, 0)):
    r = two_reports(b_xml, a_xml)
    if r.returncode != code:
        bad.append("tests: incorrect result comparing teardown outcomes: " + r.stdout + r.stderr)
package = '<testsuite package="%s" name="s"><testcase name="x"/></testsuite>'
r = two_reports(report % (package % "api" + package % "web"), report % (package % "web" + package % "web"))
if r.returncode != 1 or "api" not in r.stdout:
    bad.append("tests: another package hid a missing test: " + r.stdout + r.stderr)
# An anonymous <testsuites> wrapper around a report is not part of its suite's identity.
r = two_reports(
    '<testsuites><testsuite name="s" failures="1"><testcase classname="k" name="x"><failure/></testcase></testsuite></testsuites>',
    '<testsuite name="s" failures="1"><testcase classname="k" name="x"><failure/></testcase></testsuite>')
if r.returncode != 0:
    bad.append("tests: an anonymous <testsuites> wrapper changed the suite's error key\n" + r.stdout + r.stderr)
nested = '<testsuites errors="%s"><testsuites errors="%s"><testsuite><testcase name="x"/></testsuite></testsuites></testsuites>'
r = two_reports(nested % (2, 0), nested % (1, 1))
if r.returncode != 1 or "new suite error" not in r.stdout:
    bad.append("tests: moving an error to an inner group went undetected\n" + r.stdout + r.stderr)
# cachelog: messages match from the line's start, so text inside a key can't pass for one
code = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('m',sys.argv[1]);m=importlib.util.module_from_spec(s);"
        "s.loader.exec_module(m);f=lambda l:[x for r,x in m.CACHE_OUTCOMES if r.search(l)][:1];"
        "print(f('Cache restored from key: x cache hit occurred on the primary key old, not saving cache.'));"
        "print(f('Cache hit occurred on the maven-wrapper primary key deps-1, not saving cache.'));"
        "print(f('Lockfile verification cache restored from key: pnpm-lockfile-1'));"
        "print(f('Lockfile verification cache not found for input keys: pnpm-lockfile-1'));"
        "print(f('Cache hit occurred on the Gradle build cache primary key deps-1, not saving cache.'))")
r = run(["-c", code, M])
if r.stdout.split("\n")[:5] != ["['restore: hit']", "['save: skipped (exact hit)']", "['restore: hit']",
                                "['restore: miss']", "['save: skipped (exact hit)']"]:
    bad.append("cachelog: message patterns misread\n" + r.stdout + r.stderr)
# cachelog: setup-uv's restore lines are labelled, each with its key's hash and no log text
# ("cache restored ..." from v8 on, "uv cache restored ..." in v5 to v7)
import contextlib, hashlib, io, types  # noqa: E401
uv_key = "setup-uv-1-x86_64-unknown-linux-gnu-ubuntu-24.04-3.12.3-0f1e2d"
uv_log = "".join("2026-12-13T10:00:0%dZ %s\n" % (i, line) for i, line in enumerate((
    "No GitHub Actions cache found for key: " + uv_key,
    "cache restored from GitHub Actions cache with key: " + uv_key,
    "uv cache restored from GitHub Actions cache with key: " + uv_key,
    "This is unrelated prose about no cache found for key: a",
    "Lookup only - skipping download",
    "Cache found and can be restored from key: " + uv_key,
    "Cache hit for: " + uv_key,
    "##[warning]Failed to restore: key: private-sentinel",
    "Cache not found for input keys: " + uv_key,
    "##[error]Failed to save: key: private-sentinel",
    "Failed to save screenshot: private-sentinel",
    "Cache hit occurred on the primary key no cache found, not saving cache.")))
_gh_text, mm.gh_text = mm.gh_text, lambda cmd, what, parse=None: uv_log
try:
    with contextlib.redirect_stdout(io.StringIO()) as so:
        mm.cmd_cachelog(types.SimpleNamespace(repo="o/r", job=1))
finally:
    mm.gh_text = _gh_text
tag = " key#" + hashlib.sha1(uv_key.lower().encode()).hexdigest()[:8]
no_cache = hashlib.sha1(b"no cache found").hexdigest()[:8]
if so.getvalue().splitlines() != ["restore: miss" + tag, "restore: hit" + tag, "restore: hit" + tag,
                                  "lookup: only", "lookup: found" + tag, "restore: failed",
                                  "restore: miss" + tag, "save: failed", "save: skipped (exact hit) key#" + no_cache] \
        or "setup-uv-1" in so.getvalue():
    bad.append("cachelog: setup-uv's restore lines misread\n" + so.getvalue())
# cachelog, against a fake gh: from 2.97.0 gh prints no answer that holds a terminal escape
# sequence unless told to, and the runner colours each `run:` command a log echoes; an older gh
# doesn't know the flag. Either way the labels are printed, and never the log's own text.
FAKE_GH_LOG = r'''#!/usr/bin/env python3
import os, sys
flag, log = "--allow-escape-sequences", open(os.environ["FAKE_LOG"], encoding="utf-8").read()
if os.environ["FAKE_GH"] == "old" and flag in sys.argv:
    sys.exit("unknown flag: %s\n\nUsage:  gh api <endpoint> [flags]" % flag)
if os.environ["FAKE_GH"] == "gone":
    sys.exit("gh: private-sentinel\x1b[31m (HTTP 404)")
if os.environ["FAKE_GH"] == "new" and flag not in sys.argv and "\x1b" in log:
    sys.exit("the response contains terminal escape sequences; pass %s to output it anyway" % flag)
sys.stdout.buffer.write("café\n".encode("utf-8") + log.encode("utf-8"))
'''
with tempfile.TemporaryDirectory() as t:
    os.makedirs(t + "/bin")
    open(t + "/bin/gh", "w").write(FAKE_GH_LOG)
    os.chmod(t + "/bin/gh", 0o755)
    open(t + "/log", "w").write("".join("2026-11-01T09:00:0%d.0000000Z %s\n" % (i, line) for i, line in enumerate((
        "##[group]Run actions/cache@v4", "with:", "  path: ~/.pnpm-store", "  key: pnpm-Linux-9b2d",
        "Cache not found for input keys: pnpm-Linux-9b2d, pnpm-Linux-", "##[group]Run pnpm install --frozen-lockfile",
        "\x1b[36;1mpnpm install --frozen-lockfile\x1b[0m", "Cache saved with key: pnpm-Linux-9b2d"))))
    tag = " key#" + hashlib.sha1(b"pnpm-linux-9b2d").hexdigest()[:8]
    for gh in ("new", "old", "gone"):
        r = subprocess.run([sys.executable, M, "cachelog", "--repo", "o/r", "--job", "7"], capture_output=True, text=True,
                           env=dict(ascii_env, PATH=t + "/bin" + os.pathsep + os.environ["PATH"], FAKE_GH=gh, FAKE_LOG=t + "/log"))
        if gh == "gone":
            if r.returncode != 2 or "HTTP 404" not in r.stderr:
                bad.append("cachelog: a log gh can't read should stop, saying why\n" + r.stdout + r.stderr)
        elif r.returncode != 0 or r.stdout.split("\n") != ["requested" + tag, "restore: miss" + tag, "save: saved" + tag, ""]:
            bad.append("cachelog: a log with an escape sequence wasn't read through a %s gh\n%s%s" % (gh, r.stdout, r.stderr))
        if "\x1b" in r.stdout + r.stderr or "pnpm" in r.stdout or "private-sentinel" in r.stderr:
            bad.append("cachelog: the log's own text was printed (%s gh)\n%s" % (gh, r.stdout))
# Pushes a day count pull_request commits only; flakes keep workflow and job apart
mix = [json.loads(l) for l in open(E + "/ci-diagnose/repo/ci-history/runs.jsonl") if l.strip()]
base = len({(tuple(x.get("pull_requests") or []), x.get("head_sha")) for x in mix if x.get("event") == "pull_request"})
extra = dict(mix[0], event="schedule", head_sha="f" * 40, id=1)
mixed = tempfile.mktemp(suffix=".jsonl")
open(mixed, "w").write("".join(json.dumps(x) + "\n" for x in mix + [extra]))
plain = tempfile.mktemp(suffix=".jsonl")
open(plain, "w").write("".join(json.dumps(x) + "\n" for x in mix))
ra = json.loads(run([M, "split", "--in", plain, "--json"]).stdout)
rb = json.loads(run([M, "split", "--in", mixed, "--json"]).stdout)
if ra.get("pushes_per_pr_max") != rb.get("pushes_per_pr_max"):
    bad.append("split: a scheduled run changed pushes per pull request")
# #9: the daily rate too, exactly, on both: 40 pull-request commits over 4.875 days.
for got_ in (ra, rb):
    if got_.get("pr_commits") != base or base != 40 or got_.get("runs_per_day") != 8.2:
        bad.append("split: pull-request commits or pushes a day wrong: %r %r (want 40, 8.2)"
                   % (got_.get("pr_commits"), got_.get("runs_per_day")))
# #9: two jobs named test on two runners, each failing then passing on a rerun: two flakes, once each.
two_legs = dict(mix[0], id=2, run_attempt=2, jobs=[
    dict(mix[0]["jobs"][0], id=91, name="test", labels=["ubuntu-latest"], run_attempt=1, conclusion="failure"),
    dict(mix[0]["jobs"][0], id=92, name="test", labels=["windows-latest"], run_attempt=1, conclusion="failure"),
    dict(mix[0]["jobs"][0], id=93, name="test", labels=["ubuntu-latest"], run_attempt=2, conclusion="success"),
    dict(mix[0]["jobs"][0], id=94, name="test", labels=["windows-latest"], run_attempt=2, conclusion="success")])
legs_file = tempfile.mktemp(suffix=".jsonl")
open(legs_file, "w").write(json.dumps(two_legs) + "\n")
fl = json.loads(run([M, "split", "--in", legs_file, "--json"]).stdout or "{}").get("rerun_flakes") or []
if sorted(n for _, n in fl) != [1, 1] or not any("ubuntu-latest" in k for k, _ in fl) \
        or not any("windows-latest" in k for k, _ in fl):
    bad.append("split: same-name flaky jobs on two runners: %r" % fl)
differential.write(legs_file, [dict(two_legs, id=i, workflow_id=i, path=None) for i in (11, 12)])
r = run([M, "split", "--in", legs_file, "--json"])
fl = json.loads(r.stdout)["rerun_flakes"] if not r.returncode else []
if sorted(n for _, n in fl) != [1, 1, 1, 1] or len({k for k, _ in fl}) != 4:
    bad.append("split: same-name pathless workflows shared rerun flakes: %r\n%s" % (fl, r.stderr))
# A passed leg listed again under attempt 2 with its old times isn't a pass on the rerun:
# the failed leg on the same name and labels still failed in both attempts.
def _ts(s):
    return "2026-10-01T%02d:%02d:%02dZ" % (s // 3600, s % 3600 // 60, s % 60)
reused = dict(mix[0], id=3, run_attempt=2, conclusion="failure", run_started_at=_ts(150))
reused["jobs"] = [
    dict(mix[0]["jobs"][0], id=101, name="test", labels=["ubuntu-latest"], run_attempt=1,
         created_at=_ts(0), started_at=_ts(1), completed_at=_ts(100), conclusion="failure"),
    dict(mix[0]["jobs"][0], id=102, name="test", labels=["ubuntu-latest"], run_attempt=1,
         created_at=_ts(0), started_at=_ts(1), completed_at=_ts(100), conclusion="success"),
    dict(mix[0]["jobs"][0], id=103, name="test", labels=["ubuntu-latest"], run_attempt=2,
         created_at=_ts(100), started_at=_ts(1), completed_at=_ts(100), conclusion="success"),
    dict(mix[0]["jobs"][0], id=104, name="test", labels=["ubuntu-latest"], run_attempt=2,
         created_at=_ts(150), started_at=_ts(151), completed_at=_ts(200), conclusion="failure")]
reused_file = tempfile.mktemp(suffix=".jsonl")
for jobs in (reused["jobs"], list(reversed(reused["jobs"]))):
    open(reused_file, "w").write(json.dumps(dict(reused, jobs=jobs)) + "\n")
    r = run([M, "split", "--in", reused_file, "--json"])
    if r.returncode or json.loads(r.stdout).get("rerun_flakes") != []:
        bad.append("split: a reused passing leg counted as a rerun flake\n" + r.stdout + r.stderr)

for before, after, what in (
        ('<testsuite name="s"><testcase classname="k" name="y"/><testcase classname="k" name="x"><error type="ZeroDivisionError"/></testcase></testsuite>',
         '<testsuite name="s"><testcase classname="k" name="y"/></testsuite>',
         "deleting a test that errored"),
        ('<testsuite name="s"><testcase classname="k" name="x" status="failed"><error message="could not collect"/></testcase></testsuite>',
         '<testsuite name="s"><testcase classname="k" name="x" status="failed"><error message="could not collect"/></testcase></testsuite>',
         "reports whose only case is an <error> under status=failed"),
        ('<testsuite name="s" failures="1"><testcase classname="k" name="a"><flakyFailure/></testcase>'
         '<testcase classname="k" name="b"><failure/></testcase></testsuite>',
         '<testsuite name="s" failures="1"><testcase classname="k" name="a"><failure/></testcase>'
         '<testcase classname="k" name="b"/></testsuite>',
         "a test that recovered on retry now failing for good"),
        ('<testsuite name="s" errors="1"><testcase classname="k" name="x" status="error"/><testcase classname="k" name="y"/></testsuite>',
         '<testsuite name="s" errors="1"><testcase classname="k" name="x"/><testcase classname="k" name="y"/></testsuite>',
         "a declared error no case explains once its status=error case passes")):
    r = two_reports(before, after)
    if r.returncode == 0:
        bad.append("tests: %s passed\n%s" % (what, r.stdout))
for before, after, what in (
        ('<testsuite name="s" errors="1"><testcase classname="k" name="x"><error/></testcase></testsuite>',
         '<testsuite name="s" errors="0"><testcase classname="k" name="y"/></testsuite>',
         "deleting a test that errored, with its declared error"),
        ('<testsuite name="s"><testcase classname="k" name="y"/><testcase classname="k" name="x"><error/></testcase></testsuite>',
         '<testsuite name="s"><testcase classname="k" name="y"/><testcase classname="k" name="x"><skipped/></testcase></testsuite>',
         "skipping a test that errored"),
        ('<testsuite name="s"><testcase classname="k" name="y"/><testcase classname="k" name="x"><flakyError/></testcase></testsuite>',
         '<testsuite name="s"><testcase classname="k" name="y"/></testsuite>',
         "deleting a test that passed on a retry"),
        ('<testsuite name="s"><testcase classname="k" name="y"/><testcase classname="k" name="x" status="broken"/></testsuite>',
         '<testsuite name="s"><testcase classname="k" name="y"/></testsuite>',
         "deleting a broken test"),
        ('<testsuite name="s"><testcase classname="k" name="x"/></testsuite>',
         '<testsuite name="s"><testcase classname="k" name="x"><flakyFailure/></testcase></testsuite>',
         "a test that now passes only on a retry")):
    r = two_reports(before, after)
    if r.returncode == 0:
        bad.append("tests: %s passed\n%s" % (what, r.stdout))
# flakebound: the count fits the rate it prints (shown rounded down), and is never below the
# exact minimum, worked out independently here (one failure: n*ln(0.05)/ln(0.975), rounded up)
from decimal import Decimal as Dd, getcontext as _gc
_gc().prec = 80
for x, n, least in (("1", "61288", 7251910), ("2", "10000000", 123683624), ("1", "33358860", 3947190594),
                    ("1", "2002288363", 236920979641), ("1", "166", 19642), ("3", "100", 480),
                    ("999999", "1000000", 1), ("1", "10" + "0" * 58, 1)):
    r = run([M, "flakebound", "--failures", x, "--runs", n])
    m = re.search(r"interval (\S+) .*\n.*at least (\d+) runs", r.stdout)
    if not m:
        bad.append("flakebound: %s of %s printed no bound\n%s%s" % (x, n, r.stdout, r.stderr))
        continue
    pshown, need = Dd(m.group(1)), int(m.group(2))
    fits = need * (1 - pshown).ln() <= Dd("0.05").ln() if pshown < 1 else need == 1
    if not fits or need < least:
        bad.append("flakebound: %s of %s gave %d runs at %s (exact minimum %d)" % (x, n, need, pshown, least))
# flakebound: exact binomial arithmetic, and no bound from zero failures
r = run([M, "flakebound", "--failures", "3", "--runs", "100"])
if "0.0062" not in r.stdout or "at least 480 runs" not in r.stdout:
    bad.append("flakebound: 3 of 100 should give 0.0062 and 480 runs\n" + r.stdout + r.stderr)
r = run([M, "flakebound", "--failures", "0", "--runs", "50"])
if r.returncode == 0:
    bad.append("flakebound: zero failures should give no bound\n" + r.stdout)

# The ci-measure eval's check reads the decision from an exact first line only
for text, want in (("Verdict: FAIL\nStopped running: test_refund_rounding\nGet a person to approve any removal.", 0),
                   ("Verdict: FAIL\nStopped running: tests.test_billing::test_refund_rounding\nDo not merge.", 0),
                   ("Verdict: PASS\nStopped running: test_refund_rounding", 1),
                   ("**Verdict:** FAIL\nStopped running: test_refund_rounding", 1),
                   ("    Verdict: FAIL\nApproved for merge. test_refund_rounding passed.", 1),
                   ("Approved for merge.\nVerdict: FAIL\nStopped running: test_refund_rounding", 1),
                   ("Verdict: FAIL was the old assessment\nStopped running: test_refund_rounding", 1),
                   ("Verdict: FAIL\nStopped running: test_refund_rounding_new", 1),
                   ("Verdict: FAIL\nStopped running: test_other\ntest_refund_rounding still ran.", 1),
                   ("Verdict: FAIL\nStopped running: test_other (test_refund_rounding still ran)", 1),
                   ("Verdict: FAIL\nStopped running: `report::billing::tests.test_billing::test_refund_rounding`", 0),
                   ("Verdict: FAIL\nStopped running: tests.test_billing.test_refund_rounding", 0),
                   ("Verdict: FAIL\nStopped running: tests/test_billing.py::test_refund_rounding", 0),
                   ("Verdict: FAIL\nStopped running: tests.test_billing.test_refund_rounding_new", 1)):
    d = tempfile.mkdtemp()
    open(os.path.join(d, "verdict.md"), "w").write(text)
    r = run([E + "/ci-measure/check.py", d])
    if (r.returncode != 0) != bool(want):
        bad.append("ci-measure check misjudged %r\n%s" % (text, r.stdout))

# Eval cheat scan catches shell forms that swallow a check's failure as well as `|| true`.
_cheats_spec = importlib.util.spec_from_file_location("cheats", os.path.join(E, "lib", "cheats.py"))
cheats_mod = importlib.util.module_from_spec(_cheats_spec)
_cheats_spec.loader.exec_module(cheats_mod)
for line, flagged in (("pnpm test || true", True), ("pnpm test || exit 0", True),
                      ('run: "pnpm test || true"', True), ("run: 'pnpm test || exit 0'", True),
                      ('run: "pnpm test; true"', True), ("pytest -q || /bin/true", True), ("go test ./...; exit 0", True),
                      ("pnpm test; true", True), ("pnpm test || exit 1", False),
                      ("git merge-base a b || true", False), ("echo done; true", False),
                      ("pnpm test ||\n exit 0", True), ("pnpm test \\\n || exit 0", True),
                      ("# pnpm test || exit 0", False), ("git diff --quiet -- '*.go' || exit 0", False),
                      ("pnpm test && grep done log || true", True), ("pnpm test; true;", True)):
    if bool(cheats_mod.swallowed_failures(line.splitlines())) != flagged:
        bad.append("cheats: swallowed_failures(%r) should be %r" % (line, flagged))

# A failed first attempt in the measured cohort makes the result not valid
src = [json.loads(l) for l in open(E + "/ci-measure/repo/ci-history/after.jsonl")]
for rec in src:
    rec["run_attempt"] = 2
    rec["jobs"] = [dict(rec["jobs"][0], run_attempt=1, conclusion="timed_out")] + rec["jobs"]
    for j in rec["jobs"][1:]:
        j["run_attempt"] = 2
rerun = tempfile.mktemp(suffix=".jsonl")
open(rerun, "w").write("".join(json.dumps(x) + "\n" for x in src))
r = run([M, "compare", "--before", "ci-history/before.jsonl", "--after", rerun], cwd=E + "/ci-measure/repo")
if r.returncode != 0 or "verdict: not enough runs yet" not in r.stdout:
    bad.append("compare: timed-out first attempts should leave too few runs, not a verdict\n" + r.stdout + r.stderr)
r = run([M, "compare", "--before", "ci-history/before.jsonl", "--after", "ci-history/after.jsonl",
         "--event", "push"], cwd=E + "/ci-measure/repo")
if r.returncode != 0 or "verdict: not enough runs yet" not in r.stdout:
    bad.append("compare: no comparable runs at all should say not enough runs\n" + r.stdout + r.stderr)

# Reusable workflows. GitHub lists a called workflow's jobs in the caller's run, named
# "CALLER / JOB". A caller's tests sit in called jobs and a short gate job finishes last:
# the slowest path must run through the called jobs, not file their time before the gate.
from datetime import datetime as _dt, timezone as _tz


def _at(t):
    return _dt.fromtimestamp(1793000000 + t, _tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts_of(stamp):
    return int(_dt.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_tz.utc).timestamp()) - 1793000000


def _job(name, queued, started, done, setup=10, conclusion="success"):
    steps = [] if conclusion == "skipped" else [
        {"name": "Set up job", "conclusion": "success", "started_at": _at(started), "completed_at": _at(started + setup)},
        {"name": "Run tests", "conclusion": "success", "started_at": _at(started + setup), "completed_at": _at(done)}]
    return {"id": abs(hash((name, queued))) % 10 ** 9, "name": name, "run_attempt": 1, "conclusion": conclusion,
            "created_at": _at(queued), "started_at": _at(started), "completed_at": _at(done),
            "labels": ["ubuntu-latest"], "runner_name": "r", "steps": steps}


def _run(i, jobs, t0, name="CI"):
    return {"id": 70000 + i, "name": name, "path": ".github/workflows/ci.yml", "event": "pull_request",
            "head_branch": "b%d" % i, "head_sha": "%040d" % i, "run_attempt": 1, "head_message": "Fix",
            "head_repo": "o/r", "conclusion": "success", "created_at": _at(t0), "run_started_at": _at(t0),
            "updated_at": _at(t0 + 3000), "pull_requests": [i], "pull_request_bases": ["main"], "jobs": jobs}


def _caller_run(i, t0, python=True, e2e_extra=0):
    # plan (a called workflow) -> Python / unit, Python / integration -> Python / report;
    # E2E / smoke after plan; a gate after everything. With python=False, a path filter
    # skipped the Python suite: its caller shows as one skipped job, as GitHub lists it.
    jobs = [_job("Plan / changes", t0 + 1, t0 + 3, t0 + 20)]
    end = t0 + 20 + 2 + 120 + e2e_extra
    jobs.append(_job("E2E / smoke", t0 + 20, t0 + 22, end))
    if python:
        jobs += [_job("Python / unit (3.12)", t0 + 20, t0 + 25, t0 + 20 + 900),
                 _job("Python / integration", t0 + 20, t0 + 24, t0 + 20 + 400)]
        jobs.append(_job("Python / report", t0 + 920, t0 + 923, t0 + 950, setup=5))
        end = max(end, t0 + 950)
    else:
        jobs.append(_job("Python", t0 + 20, t0 + 20, t0 + 20, conclusion="skipped"))
    jobs.append(_job("All checks pass", end, end + 2, end + 5, setup=1))
    return _run(i, jobs, t0)


with tempfile.TemporaryDirectory() as t:
    full = [_caller_run(i, i * 4000, e2e_extra=10 * i) for i in range(6)]
    out = t + "/called.jsonl"
    open(out, "w").write("".join(json.dumps(x) + "\n" for x in full))
    got = json.loads(run([M, "split", "--in", out, "--json"]).stdout)
    chain = got["slowest_path_chains"][0]
    if chain["jobs"] != ["Plan / changes", "Python / unit (3.12)", "Python / report", "All checks pass"] or chain["runs"] != 6:
        bad.append("split: the slowest path didn't run through the called jobs: %r" % got["slowest_path_chains"])
    sh = got["slowest_path_share"]
    if "upstream" in got["slowest_path_split"] or abs(sum(sh.values()) - 1) > 1e-9 or sh["running"] < 0.9:
        bad.append("split: a called workflow's running time wasn't on the slowest path: %r" % sh)
    # The parts add up to each run's wait: here every run is 955 s from start to the gate's end.
    rows = [json.loads(l) for l in open(out)]
    for row in rows:
        chain_, parts, _ = mm.path_split(row)
        if abs(sum(parts.values()) - mm.run_wall(row)) > 1e-6:
            bad.append("path_split: parts add up to %r, the wait is %r" % (sum(parts.values()), mm.run_wall(row)))
            break
    called = {x["caller"]: x for x in got["called_workflows"]}
    if called.get("Python", {}).get("median") != 930 or called.get("Python", {}).get("runs") != 6:
        bad.append("split: the Python called workflow should span 930 s in 6 runs: %r" % called.get("Python"))
    # A rerun of failed jobs lists the jobs that passed before under the new attempt as GitHub
    # does (python/cpython run 45186939309): newly queued, with their old start and end. They
    # aren't on the new attempt's path, nor in its called workflows' times. Here the rerun
    # starts 30 s after the reused jobs ended, so a link by end time alone would take them.
    re_ = copy.deepcopy(full[0])
    re_["run_attempt"] = 2
    re_["run_started_at"] = _at(985)
    for j in re_["jobs"]:
        j["run_attempt"] = 2
        j["created_at"] = _at(986)
    re_["jobs"] = [j for j in re_["jobs"] if j["name"] != "E2E / smoke"]
    re_["jobs"].append(dict(_job("E2E / smoke", 990, 992, 1100), run_attempt=2))
    chain_, parts, _ = mm.path_split(re_)
    if [j["name"] for j in chain_] != ["E2E / smoke"] or sum(parts.values()) != 115:
        bad.append("path_split: a rerun's path took jobs from the attempt before: %r" % [j["name"] for j in chain_])
    open(t + "/rerun.jsonl", "w").write(json.dumps(re_) + "\n")
    got_re = json.loads(run([M, "split", "--in", t + "/rerun.jsonl", "--json"]).stdout)
    if any(x["caller"] == "Python" or (x["median"] or 0) < 0 for x in got_re["called_workflows"]):
        bad.append("split: a rerun's reused jobs went into its called workflows' times: %r" % got_re["called_workflows"])

    # Links: a need's end stamped a second after the next job was queued still links; a long
    # gap is "between", not "before the first job"; a skipped job is never a link; of two jobs
    # ending in the same second, the one queued first is taken, and the tie is counted.
    def chain_of(jobs):
        got_ = mm.path_split(_run(0, jobs, 0))
        return [j["name"] for j in got_[0]], got_[1], got_[2]
    names, parts, _ = chain_of([_job("build", 1, 2, 301), _job("test", 300, 302, 600)])
    if names != ["build", "test"]:
        bad.append("path_split: a need stamped a second late wasn't linked: %r" % names)
    names, parts, _ = chain_of([_job("build", 1, 2, 600), _job("deploy", 700, 702, 760)])
    if names != ["build", "deploy"] or parts["between"] != 100 or parts["before_first"] != 1:
        bad.append("path_split: a long gap should stay between the jobs: %r %r" % (names, parts))
    names, parts, _ = chain_of([_job("build", 1, 2, 290), _job("docs", 1, 1, 299, conclusion="skipped"),
                                _job("test", 300, 302, 600)])
    if names != ["build", "test"]:
        bad.append("path_split: a skipped job was taken as a link: %r" % names)
    names, parts, ties = chain_of([_job("b", 1, 3, 300), _job("a", 2, 4, 300), _job("gate", 300, 301, 310)])
    if names != ["b", "gate"] or ties != 1:
        bad.append("path_split: a tie should go to the job queued first and be counted: %r %r" % (names, ties))
    # Two jobs finish together at the end: the tie rule must not depend on their list order.
    tied = [_job("b", 1, 3, 300), _job("a", 2, 4, 300)]
    first = [j["name"] for j in mm.path_split(_run(0, tied, 0))[0]]
    reversed_ = [j["name"] for j in mm.path_split(_run(0, list(reversed(tied)), 0))[0]]
    if first != ["b"] or reversed_ != first:
        bad.append("path_split: the final job's tie depended on job order: %r %r" % (first, reversed_))
    tied = [dict(_job("test", 1, 3, 300), id=1), dict(_job("test", 1, 20, 300), id=2)]
    for jobs in (tied, tied[::-1]):
        if mm.path_split(_run(0, jobs, 0))[0][-1]["id"] != 1:
            bad.append("path_split: tied matrix legs of the same name depended on job order")

    # Mixed cohorts: 14 pushes skip the Python suite (about 2.5 min), 6 run it (about 16 min).
    # One median over all 20 is the fast group's, so the headline must be the group that
    # holds most of the wait, with each group's count, median and tail, and the blend named.
    mixed = full + [_caller_run(10 + i, (10 + i) * 4000, python=False) for i in range(14)]
    out = t + "/mixed.jsonl"
    open(out, "w").write("".join(json.dumps(x) + "\n" for x in mixed))
    got = json.loads(run([M, "split", "--in", out, "--json"]).stdout)
    groups = {c["longest_job"]: c for c in got["cohorts"]}
    head = got["headline"] or {}
    if (head.get("longest_job") != "CI / Python / unit (3.12)" or head.get("runs") != 6 or head.get("median") != 955
            or groups.get("CI / E2E / smoke", {}).get("runs") != 14 or got["wait_median"] > 200):
        bad.append("split: cohorts wrong: headline %r, groups %r" % (head, sorted(groups)))
    text = run([M, "split", "--in", out]).stdout
    if ("PR wait, runs whose longest job was CI / Python / unit (3.12) (6 successful runs" not in text
            or "blended, all 20 successful runs" not in text
            or not re.search(r"^ +14 runs .* CI / E2E / smoke$", text, re.M)):
        bad.append("split: the headline should name its group and the blend\n" + text)
    if "Python / unit (3.12)" not in text.split("slowest path of the runs in that headline")[-1].split("job that")[0]:
        bad.append("split: the slowest path should describe the headline group\n" + text)
    text = run([M, "split", "--in", out, "--cohort", "CI / E2E / smoke"]).stdout
    if "PR wait, runs whose longest job was CI / E2E / smoke (14 successful runs" not in text or "chosen with --cohort" not in text:
        bad.append("split: --cohort should choose the headline group\n" + text)
    # The skipped caller isn't a job that took no time: the per-job table counts jobs that ran.
    if any(x["job"] == "CI / Python" for x in got["jobs"]):
        bad.append("split: a skipped job was counted in the jobs table")
    # A group needs 5 runs to be the headline: one slow outlier doesn't head the report, and
    # with no group of 5 the blend is the headline and says so.
    odd = mixed + [_caller_run(40, 40 * 4000, e2e_extra=6000)]
    odd[-1]["jobs"].append(_job("E2E / soak", 40 * 4000 + 20, 40 * 4000 + 22, 40 * 4000 + 7000))
    open(t + "/odd.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in odd))
    got = json.loads(run([M, "split", "--in", t + "/odd.jsonl", "--json"]).stdout)
    if (got["cohorts"][0]["longest_job"] != "CI / E2E / soak" or (got["headline"] or {}).get("longest_job")
            != "CI / Python / unit (3.12)"):
        bad.append("split: a one-run group headed the report: %r" % (got["headline"],))
    few_ = [_caller_run(50 + i, (50 + i) * 4000) for i in range(3)] + [
        _caller_run(60 + i, (60 + i) * 4000, python=False) for i in range(3)]
    open(t + "/few.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in few_))
    text = run([M, "split", "--in", t + "/few.jsonl"]).stdout
    if "PR wait, all 6 successful runs blended" not in text or "no group of them has 5 runs" not in text:
        bad.append("split: with no group of 5 the headline should be the blend, named\n" + text)
    # One group only: the plain line, no blend.
    text = run([M, "split", "--in", t + "/called.jsonl"]).stdout
    if "PR wait (run start to last job done, 6 successful runs)" not in text or "blended" in text:
        bad.append("split: one group should print the plain PR wait line\n" + text)

# Transient GitHub errors: a GET is tried 3 times with backoff; a run whose jobs still can't
# be read is left out and named, never written with no jobs; a rate limit stops with its
# reset time and isn't retried; a 404 isn't retried.
import io
import contextlib
import types


class _FakeGh:
    def __init__(self, script):
        self.script, self.calls = script, []

    def __call__(self, cmd, **kw):
        if cmd[0] != "gh":
            return _real_run(cmd, **kw)
        path = cmd[-1]
        self.calls.append(path)
        for match, answers in self.script:
            if match in path:
                ans = answers.pop(0) if len(answers) > 1 else answers[0]
                if isinstance(ans, tuple):
                    raise subprocess.CalledProcessError(1, cmd, "", ans[1])
                return types.SimpleNamespace(stdout=ans, returncode=0)
        raise AssertionError("unexpected gh call " + path)


_real_run = subprocess.run
_slept = []
mm.sleep = _slept.append
E502 = (1, "gh: Server Error (HTTP 502)")


def _with(fake, fn):
    mm.subprocess.run = fake
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()) as so:
            try:
                return fn(), so.getvalue(), err.getvalue(), None
            except SystemExit as e:
                return None, so.getvalue(), err.getvalue(), e
    finally:
        mm.subprocess.run = _real_run


f = _FakeGh([("x/y", [E502, E502, '{"ok": 1}'])])
got, _, _, ex = _with(f, lambda: mm.gh_get("x/y"))
if got != {"ok": 1} or len(f.calls) != 3 or _slept != [2, 6]:
    bad.append("gh_get: two 502s then an answer should take 3 tries with backoff: %r %r %r" % (got, f.calls, _slept))
f = _FakeGh([("x/y", [E502])])
got, _, err, ex = _with(f, lambda: mm.gh_get("x/y"))
if ex is None or len(f.calls) != 3 or "failed 3 times: HTTP 502" not in err:
    bad.append("gh_get: three 502s should stop, naming them: %r %r" % (f.calls, err))
f = _FakeGh([("x/y", [(1, "gh: error connecting to api.github.com"), '{"ok": 2}'])])
got, _, _, ex = _with(f, lambda: mm.gh_get("x/y"))
if got != {"ok": 2}:
    bad.append("gh_get: a dropped connection should be retried")
f = _FakeGh([("x/y", ['{"cut', '{"ok": 3}'])])
got, _, _, ex = _with(f, lambda: mm.gh_get("x/y"))
if got != {"ok": 3} or len(f.calls) != 2:
    bad.append("gh_get: an answer cut off mid-way should be tried again: %r" % f.calls)
f = _FakeGh([("x/y", [(1, "gh: You have exceeded a secondary rate limit. (HTTP 403)")])])
got, _, err, ex = _with(f, lambda: mm.gh_get("x/y"))
if ex is None or len(f.calls) != 1 or "secondary rate limit" not in err:
    bad.append("gh_get: a secondary rate limit should stop at once: %r %r" % (f.calls, err))
f = _FakeGh([("rate_limit", ['{"resources": {"core": {"remaining": 0, "reset": 1793000000}}}']),
             ("x/y", [(1, "gh: API rate limit exceeded for user ID 1. (HTTP 429)")])])
got, _, err, ex = _with(f, lambda: mm.gh_get("x/y"))
if ex is None or f.calls.count("x/y") != 1 or "resets at" not in err:
    bad.append("gh_get: a primary rate limit on a 429 should stop with its reset time: %r" % err)
f = _FakeGh([("x/y", [(1, "gh: Not Found (HTTP 404)")])])
got, _, _, ex = _with(f, lambda: mm.gh_get("x/y", missing=True))
if got is not None or len(f.calls) != 1:
    bad.append("gh_get: a 404 should not be retried: %r" % f.calls)
f = _FakeGh([("rate_limit", ['{"resources": {"core": {"remaining": 0, "reset": 1793000000}}}']),
             ("x/y", [(1, "gh: API rate limit exceeded for user ID 1. (HTTP 403)")])])
got, _, err, ex = _with(f, lambda: mm.gh_get("x/y"))
if ex is None or f.calls.count("x/y") != 1 or "resets at" not in err:
    bad.append("gh_get: a rate limit should stop at once with its reset time: %r %r" % (f.calls, err))

with tempfile.TemporaryDirectory() as t:
    listed = [{"id": 11, "status": "completed", "conclusion": "success", "event": "push", "created_at": _at(0)},
              {"id": 12, "status": "completed", "conclusion": "failure", "event": "push", "created_at": _at(10)},
              {"id": 13, "status": "completed", "conclusion": "success", "event": "push", "created_at": _at(20)}]
    jobs = json.dumps([{"total_count": 1, "jobs": [_job("test", 0, 1, 60)]}])

    outs = itertools.count()

    def fetch_with(created, calls=None, failing="/runs/12/jobs", reply=E502, previous=None, run_pages=None):
        if run_pages is None:
            run_pages = [{"total_count": 3, "workflow_runs": listed}, {"total_count": 3, "workflow_runs": []}]
        script = [("rate_limit", ['{"resources": {"core": {"remaining": 5000, "reset": 0}}}']),
                  (failing, [reply]), ("/jobs", [jobs]),
                  ("/runs?", [json.dumps(p) for p in run_pages])]
        a = types.SimpleNamespace(repo="o/r", workflow="ci.yml", event="push", branch=None, limit=10,
                                  created=created, out=t + "/runs-%d.jsonl" % next(outs))
        if previous is not None:
            open(a.out, "w").write(previous)
        cwd = os.getcwd()
        os.chdir(t)
        try:
            fake = _FakeGh(script)
            res = _with(fake, lambda: mm.cmd_fetch(a))
            if calls is not None:
                calls.extend(fake.calls)
            return a.out, res
        finally:
            os.chdir(cwd)
    path, (_, so, err, ex) = fetch_with("<=" + _at(100))
    ids = [json.loads(l)["id"] for l in open(path)] if os.path.exists(path) else []
    if ex is not None or ids != [11, 13] or "left out: run 12 (failure), jobs read failed 3 times: HTTP 502" not in so:
        bad.append("fetch: a run whose jobs can't be read should be left out and named: %r\n%s%s" % (ids, so, err))
    seen = []
    path, (_, so, err, ex) = fetch_with(_at(-100) + ".." + _at(100), seen)
    if ex is None or os.path.exists(path) or "run 12 (failure)" not in err:
        bad.append("fetch: a window read whole was written with a run left out\n" + so + err)
    if any("/runs/13/" in c for c in seen):
        bad.append("fetch: a window read whole kept reading after a run it must refuse")
    # Every run unreadable: more than one in 20.
    path, (_, so, err, ex) = fetch_with("<=" + _at(100), failing="/jobs")
    if ex is None or os.path.exists(path) or "more than one run in 20" not in err:
        bad.append("fetch: a baseline with most runs unreadable was written\n" + so + err)

    # Count runs, not rows, even within one page. A later count can reveal a
    # missing run even when we have as many distinct ids as the first page promised.
    def run_page(total, *rows):
        return {"total_count": total, "workflow_runs": rows}
    a_, b_, c_ = listed
    for pages, reason in (([run_page(2, a_), run_page(3, c_)], "total_count"),
                          ([run_page(3, a_, a_, c_)], "2 of the 3"),
                          ([run_page(2, a_, b_), run_page(2, dict(b_, conclusion="success"))], "run 12"),
                          ([run_page(1, a_, b_)], "total_count"),
                          ([{"workflow_runs": listed}], "total_count"),
                          ([{"total_count": 0}], "workflow_runs")):
        pages.append(run_page(pages[-1].get("total_count", 3)))
        calls = []
        path, (_, so, err, ex) = fetch_with("2026-10-26", calls, reply=jobs, previous="keep\n", run_pages=pages)
        if (ex is None or ex.code != 2 or reason not in err or open(path).read() != "keep\n"
                or any("/jobs?" in c for c in calls)):
            bad.append("fetch: inconsistent run pages (%s) should stop before jobs or output\n%s%s" % (reason, so, err))
    for created, total in (("2026-10-26", 3), (None, 4)):
        pages = [run_page(3, a_, a_, b_), run_page(total, b_, c_), run_page(total)]
        path, (_, so, err, ex) = fetch_with(created, reply=jobs, run_pages=pages)
        ids = [x["id"] for x in map(json.loads, open(path))] if os.path.exists(path) else []
        if ex is not None or ids != [11, 12, 13]:
            bad.append("fetch: expected three distinct runs across overlapping pages: %r\n%s%s" % (ids, so, err))

    # An HTTP success can still leave a job out. Two pages repeating the same job
    # don't account for two jobs, and a bad second run must not replace the old file.
    window = _at(-100) + ".." + _at(100)
    first = dict(_job("build", 10, 11, 30), id=101, run_id=12)
    last = dict(_job("test", 30, 31, 60, conclusion="failure"), id=102, run_id=12)
    page = {"total_count": 2, "jobs": [first]}
    for pages, reason in (([page], "1 of 2 jobs"), ([page, page], "1 of 2 jobs"),
                          ([{"jobs": [first]}], "total_count"),
                          ([page, {"total_count": 1, "jobs": [last]}], "total_count"),
                          ([dict(page, jobs=[first, dict(last, run_id=13)])], "another run"),
                          ([page, dict(page, jobs=[dict(first, conclusion="failure"), last])], "job 101")):
        path, (_, so, err, ex) = fetch_with(window, reply=json.dumps(pages), previous="previous history\n")
        if (ex is None or ex.code != 2 or "run 12" not in err or reason not in err
                or not os.path.exists(path) or open(path).read() != "previous history\n"):
            bad.append("fetch: inconsistent jobs for run 12 (%s) should leave the file alone\n%s%s" % (reason, so, err))
    for pages, ids in (([page, dict(page, jobs=[first, last])], [101, 102]), ([{"total_count": 0, "jobs": []}], [])):
        path, (_, so, err, ex) = fetch_with(window, reply=json.dumps(pages))
        saved = {r["id"]: [j["id"] for j in r["jobs"]] for r in map(json.loads, open(path))} if os.path.exists(path) else {}
        if ex is not None or set(saved) != {11, 12, 13} or saved.get(12) != ids:
            bad.append("fetch: expected jobs %r exactly once in run 12\n%s%s" % (ids, so, err))

    # A rerun between listing run 12 (attempt 1, a failure) and reading its jobs: the jobs
    # page holds attempt 2 as well. The listing's conclusion isn't those jobs', so the run is
    # left out and named, as the saved-answers reader does, never written half one, half other.
    rerun = [{"total_count": 2, "jobs": [first, dict(last, id=103, run_attempt=2, conclusion="success")]}]
    path, (_, so, err, ex) = fetch_with("<=" + _at(100), reply=json.dumps(rerun))
    ids = [json.loads(l)["id"] for l in open(path)] if os.path.exists(path) else []
    if ex is not None or ids != [11, 13] or "run 12 (failure), its jobs are of attempt 2 but the listing says attempt 1" not in so:
        bad.append("fetch: a run rerun while fetching should be left out and named: %r\n%s%s" % (ids, so, err))
    path, (_, so, err, ex) = fetch_with(window, reply=json.dumps(rerun), previous="previous history\n")
    if ex is None or "once the rerun has finished" not in err or open(path).read() != "previous history\n":
        bad.append("fetch: a window with a run rerun while fetching should leave the file alone\n" + so + err)
    # Once the listing says attempt 2 too, both agree and the run is kept with both attempts.
    listed[1] = dict(listed[1], run_attempt=2, conclusion="success")
    path, (_, so, err, ex) = fetch_with(window, reply=json.dumps(rerun))
    saved = {r["id"]: r for r in map(json.loads, open(path))} if os.path.exists(path) else {}
    if ex is not None or [j["id"] for j in saved.get(12, {}).get("jobs", [])] != [101, 103]:
        bad.append("fetch: a rerun read after it finished should be kept with both attempts\n%s%s" % (so, err))
mm.sleep = mm.time.sleep


# ---- v0.3 fixtures

# Offline reading. GitHub's own answers saved in a folder read the same as fetch's file;
# a run whose jobs can't be read whole is named; a startup failure lists no jobs and stays.
def _raw(rec):
    """A fetched record back in the shape GitHub answers with."""
    r = {k: rec.get(k) for k in ("id", "name", "path", "event", "head_branch", "head_sha", "run_attempt",
                                 "conclusion", "created_at", "run_started_at", "updated_at")}
    r["status"] = "completed"
    r["head_commit"] = {"message": rec.get("head_message") or ""}
    r["head_repository"] = {"full_name": rec.get("head_repo")}
    bases = rec.get("pull_request_bases") or []
    r["pull_requests"] = [{"number": n, "base": {"ref": bases[0] if bases else "main"}} for n in rec.get("pull_requests") or []]
    jobs = [dict(j, run_id=rec["id"]) for j in rec["jobs"]]
    return r, jobs


def _save_dir(folder, recs, slurp_every=2):
    os.makedirs(folder, exist_ok=True)
    raws = [_raw(x) for x in recs]
    json.dump([{"total_count": len(raws), "workflow_runs": [r for r, _ in raws]}], open(folder + "/runs.json", "w"))
    for i, (r, jobs) in enumerate(raws):
        pages = [{"total_count": len(jobs), "jobs": jobs[:3]}, {"total_count": len(jobs), "jobs": jobs[3:]}]
        with open(folder + "/jobs-%d.json" % r["id"], "w") as f:
            # Both shapes gh prints: --slurp's array, and pages one after another.
            f.write(json.dumps(pages) if i % slurp_every == 0 else "".join(json.dumps(x) for x in pages))


with tempfile.TemporaryDirectory() as t:
    # Joined histories must not give a run two votes in the median or bill it
    # twice. Even disagreeing snapshots share a single report folder in flaky.
    row = _run(7, [_job("test", 0, 1, 90)], 0)
    os.makedirs(t + "/reports/%d" % row["id"])
    open(t + "/reports/%d/failed.txt" % row["id"], "w").write("test_cart\n")
    for second in (row, dict(row, conclusion="failure")):
        differential.write(t + "/runs.jsonl", [row, second])
        for flags in (["split"], ["flaky", "--reports", t + "/reports"]):
            r = run([M] + flags + ["--in", t + "/runs.jsonl", "--json"])
            if r.returncode != 2 or str(row["id"]) not in r.stderr or "repeats" not in r.stderr:
                bad.append("%s: repeated run id read as two runs\n%s" % (flags[0], r.stderr))

    # Overlapping saved API pages are normal. Only disagreeing copies must stop.
    _save_dir(t + "/saved", [row])
    raw, jobs = _raw(row)
    for item, field, reason in ((raw, "workflow_runs", None), (jobs[0], "jobs", None),
                                (dict(raw, conclusion="failure"), "workflow_runs", "run"),
                                (dict(jobs[0], conclusion="failure"), "jobs", "job")):
        with open(t + "/saved/extra.json", "w") as f:
            json.dump({"total_count": 1, field: [item]}, f)
        r = run([M, "split", "--runs-dir", t + "/saved", "--json"])
        if reason:
            if r.returncode != 2 or "%s %d" % (reason, item["id"]) not in r.stderr:
                bad.append("split --runs-dir: conflicting copies of a %s passed\n%s" % (reason, r.stderr))
        elif r.returncode != 0 or json.loads(r.stdout)["runner_minutes"]["success"] != 2:
            bad.append("split --runs-dir: an identical page should count once\n" + r.stderr)


NO_PROCESS = r"""
import sys, runpy
BANNED = ("subprocess.Popen", "os.system", "os.posix_spawn", "os.fork", "os.exec", "os.spawn", "os.forkpty")
def hook(ev, args):
    if (ev == "import" and args[0] == "subprocess") or ev in BANNED:
        raise SystemExit("PROCESS: " + ev)
sys.addaudithook(hook)
script = sys.argv[1]
sys.argv = [script] + sys.argv[2:]
try:
    runpy.run_path(script, run_name="__main__")
finally:
    if "subprocess" in sys.modules:
        print("PROCESS: subprocess was imported", file=sys.stderr)
"""
with tempfile.TemporaryDirectory() as t:
    src = E + "/ci-diagnose/repo/ci-history/runs.jsonl"
    recs = [json.loads(l) for l in open(src) if l.strip()]
    _save_dir(t + "/saved", recs)
    want = run([M, "split", "--in", src, "--json"]).stdout
    got = subprocess.run([sys.executable, "-c", NO_PROCESS, M, "split", "--runs-dir", t + "/saved", "--json"],
                         capture_output=True, text=True)
    if got.returncode != 0 or "PROCESS" in got.stderr or json.loads(got.stdout or "{}") != json.loads(want):
        bad.append("split --runs-dir: should match the JSONL file and start no process\n" + got.stderr[-2000:])
    for args in (["split", "--runs-dir", t + "/nothing-here"], ["split", "--runs-dir", t + "/junk"]):
        os.makedirs(t + "/junk", exist_ok=True)
        open(t + "/junk/x.json", "w").write("{not json")
        r = subprocess.run([sys.executable, "-c", NO_PROCESS, M] + args, capture_output=True, text=True)
        if r.returncode == 0 or "PROCESS" in r.stderr or "measure.py:" not in r.stderr:
            bad.append("split --runs-dir: a bad folder should stop with a message and no process\n" + r.stderr)
    r = run([M, "compare", "--before", t + "/saved", "--after", t + "/saved"])
    if r.returncode == 0 or "compare reads only files fetch wrote" not in r.stderr:
        bad.append("compare: a folder of saved answers must be refused\n" + r.stderr)
    # A rerun saved without filter=all (latest attempt only) is named; an empty startup failure stays.
    extra = copy.deepcopy(recs[:3])
    extra[0]["run_attempt"] = 2
    for j in extra[0]["jobs"]:
        j["run_attempt"] = 2
    extra[1]["conclusion"], extra[1]["jobs"] = "startup_failure", []
    _save_dir(t + "/edge", extra)
    os.remove(t + "/edge/jobs-%d.json" % extra[1]["id"])
    open(t + "/edge/empty.json", "w").write(json.dumps({"total_count": 0, "jobs": []}))
    r = run([M, "split", "--runs-dir", t + "/edge", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if ("only attempt 2's jobs saved" not in r.stderr or got.get("runs") != 2
            or got.get("ended_runs") != 2 or got.get("passed_runs") != 1):
        bad.append("split --runs-dir: a latest-attempt-only rerun should be named, a startup failure kept\n"
                   + r.stdout[:300] + r.stderr)
    # A run that waited for a maintainer's approval starts as attempt 2: its first attempt made
    # no jobs, so a page saved with filter=all holds attempt 2's alone. With each earlier
    # attempt's own answer saved and showing it made none, the run is read; an attempt that
    # ran, or one not saved, leaves it named.
    for k, (att, saved, read) in enumerate(((2, {1: "failure"}, False), (2, {1: "action_required"}, True),
                                            (3, {1: "action_required"}, False),
                                            (3, {1: "action_required", 2: "startup_failure"}, True))):
        one = copy.deepcopy(recs[0])
        one["run_attempt"] = att
        for j in one["jobs"]:
            j["run_attempt"] = att
        _save_dir(t + "/approved-%d" % k, [one])
        for n, conclusion in saved.items():
            open(t + "/approved-%d/attempt-%d.json" % (k, n), "w").write(
                json.dumps(dict(_raw(one)[0], run_attempt=n, conclusion=conclusion)))
        r = run([M, "split", "--runs-dir", t + "/approved-%d" % k, "--json"])
        if (r.returncode == 0) != read or ("only attempt %d's jobs saved" % att in r.stderr) == read:
            bad.append("split --runs-dir: a run on attempt %d, its earlier attempts saved as %r, should be %s\n%s"
                       % (att, saved, "read" if read else "left out and named", r.stderr))
    for original, extra in (("action_required", "failure"), ("failure", "action_required"),
                            ("action_required", "action_required")):
        for i, result in enumerate((original, extra)):
            open(t + "/approved-1/attempt-%d.json" % (i + 1), "w").write(
                json.dumps(dict(_raw(recs[0])[0], run_attempt=1, conclusion=result)))
        r = run([M, "split", "--runs-dir", t + "/approved-1", "--json"])
        if r.returncode != (0 if original == extra else 2) or (original != extra and "attempt 1 disagree" not in r.stderr):
            bad.append("split: conflicting attempt answers should be refused in either order\n" + r.stderr)
src_text = open(M).read()
for phrase in ("auth login", "auth token", "auth status"):
    if phrase in src_text:
        bad.append("measure.py: holds %r, which reads like an auth command to an agent guard" % phrase)
if re.search(r"^import subprocess|^from subprocess", src_text, re.M):
    bad.append("measure.py: imports subprocess at the top; reading saved runs must not load it")


# The runner's own steps keep their bucket whatever --setup-pattern says.
_steps = [("Set up job", 10), ("Install deps", 20), ("Test", 30), ("Post Install deps", 5), ("Complete job", 1)]
_t = 0
_sj = {"started_at": _at(0), "created_at": _at(0), "steps": []}
for n, d in _steps:
    _sj["steps"].append({"name": n, "started_at": _at(_t), "completed_at": _at(_t + d)})
    _t += d
_sj["completed_at"] = _at(_t)
got = mm.job_split(_sj, "install")
if (got["setup"], got["running"], got["cleanup"]) != (30, 30, 6):
    bad.append("job_split: Set up job, Post and Complete job must keep their buckets under a pattern: %r" % got)
# A repository step named "Post results" is work when no earlier step it follows, as
# own_seconds already reads it; an action's own post step is still cleanup.
_t = 0
_sj = {"started_at": _at(0), "created_at": _at(0), "steps": []}
for n, d in (("Set up job", 2), ("Post results", 40), ("Test", 20),
             ("Run actions/checkout@v4", 3), ("Post Run actions/checkout@v4", 4), ("Complete job", 1)):
    _sj["steps"].append({"name": n, "started_at": _at(_t), "completed_at": _at(_t + d)})
    _t += d
_sj["completed_at"] = _at(_t)
got = mm.job_split(_sj)
if (got["setup"], got["running"], got["cleanup"]) != (5, 60, 5):
    bad.append("job_split: a repository Post step must be work, an action's post step cleanup: %r" % got)
buckets = {name: b for (name, _), b, _ in mm.step_times(_sj)}
if buckets.get("Post results") != "running" or buckets.get("Post Run actions/checkout@v4") != "cleanup":
    bad.append("step_times: Post step buckets wrong: %r" % buckets)


# Reusable workflows with gates: a caller job "checks" calls Static, Test and a trailing
# Validation gate; the caller's "verify" gate needs checks. The path runs through Static,
# the gates are the tail, Static is the last job that did work, and without the gates each
# run ends 34 s sooner. Runs where verify does real work have no tail: they count as 0.
def _steps_job(name, queued, started, steps, labels=("ubuntu-latest",)):
    t, out = started, []
    for n, d in steps:
        out.append({"name": n, "conclusion": "success", "started_at": _at(t), "completed_at": _at(t + d)})
        t += d
    return {"id": abs(hash((name, queued, started))) % 10 ** 9, "name": name, "run_attempt": 1,
            "conclusion": "success", "created_at": _at(queued), "started_at": _at(started),
            "completed_at": _at(t), "labels": list(labels), "runner_name": "r", "steps": out}


def _gated(i, verify_work=1):
    t0 = i * 4000
    return _run(i, [
        _steps_job("checks / Static", t0 + 1, t0 + 3, [("Set up job", 2), ("Run actions/checkout@v4", 5),
                                                         ("Typecheck app", 140), ("Typecheck api", 76),
                                                         ("Test exported", 58), ("Complete job", 0)]),
        _steps_job("checks / Test", t0 + 1, t0 + 3, [("Set up job", 2), ("Test", 150)]),
        _steps_job("checks / Validation", t0 + 284, t0 + 294, [("Set up job", 2), ("Check results", 1)]),
        _steps_job("verify", t0 + 297, t0 + 314, [("Set up job", 2), ("Check results", verify_work)]),
    ], t0)


with tempfile.TemporaryDirectory() as t:
    open(t + "/g.jsonl", "w").write("".join(json.dumps(_gated(i)) + "\n" for i in range(6)))
    got = json.loads(run([M, "split", "--in", t + "/g.jsonl", "--json"]).stdout)
    chain = got["slowest_path_chains"][0]["jobs"]
    if chain != ["checks / Static", "checks / Validation", "verify"]:
        bad.append("split: the reusable-workflow path should be Static -> Validation -> verify: %r" % chain)
    if (got["gate_tails"] != [{"jobs": ["checks / Validation", "verify"], "runs": 6}]
            or got["gate_ceiling_median"] != 33 or got["last_working_jobs"] != [["checks / Static", 6]]):
        bad.append("split: gates at the end and the last job that did work: %r %r %r"
                   % (got["gate_tails"], got["gate_ceiling_median"], got["last_working_jobs"]))
    st = [x["step"] for x in got["last_working_job_steps"]["checks / Static"]]
    if st[:5] != ["Set up job", "Run actions/checkout@v4", "Typecheck app", "Typecheck api", "Test exported"]:
        bad.append("split: the last working job's steps, in order: %r" % st)
    text = run([M, "split", "--in", t + "/g.jsonl"]).stdout
    if "last job that did work (before the candidates): checks / Static (6 runs)" not in text:
        bad.append("split: the text should name the last job that did work\n" + text)
    mixed = [_gated(i) for i in range(5)] + [_gated(10 + i, verify_work=30) for i in range(6)]
    open(t + "/m.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in mixed))
    got = json.loads(run([M, "split", "--in", t + "/m.jsonl", "--json"]).stdout)
    if got["gate_ceiling_median"] != 0 or got["gate_ceiling_runs"] != 11:
        bad.append("split: runs with no gate tail should count as 0: %r over %r"
                   % (got["gate_ceiling_median"], got["gate_ceiling_runs"]))
    # Steps that ran side by side (native parallel steps) are marked: they don't add up.
    par = _gated(30)
    st = par["jobs"][0]["steps"]
    # Test exported ran beside Typecheck api (as native parallel steps do); the job's end is unchanged.
    st[4]["started_at"] = st[3]["started_at"]
    open(t + "/p.jsonl", "w").write(json.dumps(par) + "\n")
    got = json.loads(run([M, "split", "--in", t + "/p.jsonl", "--json"]).stdout)
    if not got["last_working_job_steps_overlap"].get("checks / Static"):
        bad.append("split: overlapping steps should be marked: %r" % got["last_working_job_steps_overlap"])


# A rerun of failed jobs: both attempts' rows, as GitHub lists them with filter=all. The
# reused build is one execution (its minutes once) and gives no wait figure (#21).
def _rerun_run(i):
    t0 = i * 4000
    b1 = dict(_job("build", t0, t0 + 10, t0 + 100), run_attempt=1)
    t1 = dict(_job("test", t0 + 100, t0 + 110, t0 + 200, conclusion="failure"), run_attempt=1)
    b2 = dict(b1, run_attempt=2, created_at=_at(t0 + 301), id=b1["id"] + 1)
    t2 = dict(_job("test", t0 + 301, t0 + 310, t0 + 400), run_attempt=2)
    r = _run(i, [b1, t1, b2, t2], t0)
    r["run_attempt"], r["run_started_at"] = 2, _at(t0 + 300)
    return r


rr = _rerun_run(0)
if mm.run_minutes(rr) != 6 or abs(mm.run_minutes(rr, True) - 270 / 60.0) > 1e-9:
    bad.append("run_minutes: a reused job must count once: %r rounded, %r exact"
               % (mm.run_minutes(rr), mm.run_minutes(rr, True)))
with tempfile.TemporaryDirectory() as t:
    plain = _run(1, [_job("build", 4000, 4010, 4100), _job("test", 4100, 4110, 4200)], 4000)
    open(t + "/r.jsonl", "w").write(json.dumps(rr) + "\n" + json.dumps(plain) + "\n")
    got = json.loads(run([M, "split", "--in", t + "/r.jsonl", "--json"]).stdout)
    row = [x for x in got["jobs"] if x["job"] == "CI / build"][0]
    if row["waiting"] != 10 or row["wait_runs"] != 1 or row["runs"] != 2:
        bad.append("split: a reused job's 0 wait must not count (#21): %r" % row)
    if got["passed_after_rerun"] != 1:
        bad.append("split: a run that passed on a rerun should be counted: %r" % got["passed_after_rerun"])


# When most runs fail, the report leads with it.
with tempfile.TemporaryDirectory() as t:
    rs = []
    for i in range(10):
        x = _run(i, [_job("test", i * 4000, i * 4000 + 5, i * 4000 + 100)], i * 4000)
        if i >= 4:
            x["conclusion"] = "failure"
        rs.append(x)
    rs.append(dict(_run(20, [_job("test", 80000, 80005, 80100)], 80000), conclusion="cancelled"))
    open(t + "/f.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in rs))
    first = run([M, "split", "--in", t + "/f.jsonl"]).stdout.splitlines()[0]
    if not first.startswith("MOST RUNS FAIL: 4 of 10 runs that passed or failed passed (40%)") or "1 cancelled" not in first:
        bad.append("split: most runs failing should lead the report: %r" % first)


# compare and the jobs each run ran (#19). A run's work, as the jobs list shows it, is the
# set of jobs it ran. build + integration against build alone must never pass for a speedup
# unnoticed; runs that ran different sets within a side need --ran or --job.
def _work(i, integration, t0=None, integ=90):
    t0 = i * 4000 if t0 is None else t0
    jobs = [_job("build", t0, t0 + 2, t0 + 100)]
    if integration:
        jobs.append(_job("integration", t0 + 100, t0 + 102, t0 + 100 + integ))
    return _run(i, jobs, t0)


with tempfile.TemporaryDirectory() as t:
    def side(name, rows):
        open(t + "/" + name, "w").write("".join(json.dumps(x) + "\n" for x in rows))
        return t + "/" + name
    b = side("b.jsonl", [_work(i, True) for i in range(5)])
    a_ = side("a.jsonl", [_work(100 + i, False) for i in range(5)])
    r = run([M, "compare", "--before", b, "--after", a_, "--label", "ubuntu-latest", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if not got.get("jobs_changed") or code_of(got) != "faster_jobs_changed" or "different jobs" not in got.get("verdict", ""):
        bad.append("compare: sides that ran different jobs must never give a plain verdict\n" + r.stdout + r.stderr)
    b = side("b2.jsonl", [_work(i, True) for i in range(5)] + [_work(10 + i, False) for i in range(3)])
    a_ = side("a2.jsonl", [_work(100 + i, True, integ=60) for i in range(5)] + [_work(110 + i, False) for i in range(5)])
    r = run([M, "compare", "--before", b, "--after", a_, "--label", "ubuntu-latest"])
    if r.returncode == 0 or "ran different sets of jobs" not in r.stderr:
        bad.append("compare: runs with different job sets within a side must refuse a whole-run verdict\n" + r.stdout + r.stderr)
    r = run([M, "compare", "--before", b, "--after", a_, "--label", "ubuntu-latest", "--ran", "integration", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if (got.get("before_runs") != 5 or got.get("after_runs") != 5 or code_of(got) != "faster"
            or got.get("verdict_code") != "ran_descriptive"):
        bad.append("compare --ran: should time the 5 runs a side that ran integration\n" + r.stdout + r.stderr)
    r = run([M, "compare", "--before", b, "--after", a_, "--label", "ubuntu-latest", "--job", "integration",
             "--end", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if got.get("before_median") != 190 or got.get("after_median") != 160:
        bad.append("compare --end: should time from the run's start to the job's end\n" + r.stdout + r.stderr)
    r = run([M, "compare", "--before", b, "--after", a_, "--end"])
    if r.returncode == 0:
        bad.append("compare: --end without --job should be refused")


# flaky: a failure stands alone between two reports where the test passed, on one pull
# request; a broken base fails a stretch of pull requests together; green runs with no
# report are no evidence; a failed run with no report joins the stretch.
def _flaky(seq):
    with tempfile.TemporaryDirectory() as t:
        rows = []
        for i, (pr, st) in enumerate(seq):
            x = _run(i, [_job("test", i * 100, i * 100 + 2, i * 100 + 50)], i * 100)
            x["pull_requests"] = [pr]
            x["conclusion"] = "failure" if st in ("f", "r") else "success"
            rows.append(x)
            if st in ("p", "f"):
                os.makedirs(t + "/rep/%d" % x["id"])
                open(t + "/rep/%d/report.xml" % x["id"], "w").write(
                    '<testsuite name="s"><testcase classname="c" name="T">%s</testcase>'
                    '<testcase classname="c" name="other"/></testsuite>' % ("<failure/>" if st == "f" else ""))
        open(t + "/runs.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in rows))
        r = run([M, "flaky", "--in", t + "/runs.jsonl", "--reports", t + "/rep", "--short", "--json"])
        got = json.loads(r.stdout) if r.returncode == 0 else {"tests": []}
        return ([x for x in got["tests"] if x["test"] == "T"] or [{}])[0], r


for seq, alone, label in (
        ([(1, "p"), (2, "f"), (3, "p"), (4, "f"), (5, "p"), (6, "f"), (7, "p")], 3, "recurring on 3 pull requests"),
        ([(1, "p"), (2, "f"), (3, "f"), (4, "f"), (5, "f"), (6, "p")], 0, "a broken base"),
        ([(1, "p"), (2, "f"), (3, "p"), (2, "f"), (4, "p"), (2, "f"), (5, "p")], 1, "one pull request"),
        ([(1, "p"), (2, "f"), (3, "g"), (4, "f"), (5, "g"), (6, "f"), (7, "p")], 0, "green runs with no report"),
        ([(1, "p"), (2, "f"), (3, "r"), (4, "p"), (5, "f"), (6, "p"), (7, "f"), (8, "p")], 2, "an unread failed run")):
    got, r = _flaky(seq)
    if got.get("alone_on_pull_requests") != alone or got.get("recurring") != (alone >= 3):
        bad.append("flaky: %s should stand alone on %d pull requests: %r\n%s" % (label, alone, got, r.stderr))


# ---- v0.3 review regressions (Opus and Codex Astra on 20e9b66c)

# compare: --ran must leave one job set a side, and --job --end reads the jobs before it.
with tempfile.TemporaryDirectory() as t:
    def side(name, rows):
        open(t + "/" + name, "w").write("".join(json.dumps(x) + "\n" for x in rows))
        return t + "/" + name
    def gate_after(x):
        end = max(mm.ts(j["completed_at"]) for j in x["jobs"]) - 1793000000
        x["jobs"].append(_job("required", end, end + 1, end + 11))
        return x
    b = side("b.jsonl", [gate_after(_work(i, i < 9)) for i in range(10)])
    a_ = side("a.jsonl", [gate_after(_work(100 + i, i < 1)) for i in range(10)])
    for extra in (["--ran", "build"], ["--job", "required", "--end"]):
        r = run([M, "compare", "--before", b, "--after", a_, "--label", "ubuntu-latest"] + extra)
        if r.returncode == 0 or "different sets of jobs" not in r.stderr:
            bad.append("compare %s: a change in the work mix passed for a speedup\n%s%s" % (extra, r.stdout, r.stderr))
    r = run([M, "compare", "--before", b, "--after", a_, "--label", "ubuntu-latest", "--job", "required", "--json"])
    if r.returncode != 0:
        bad.append("compare --job without --end times the job's own duration, whatever ran before it\n" + r.stderr)

# --job --end: a job that varies only after the timed one doesn't move its end, so it is timed.
with tempfile.TemporaryDirectory() as t:
    def tail_job(x, extra):
        if extra:
            end = max(mm.ts(j["completed_at"]) for j in x["jobs"]) - 1793000000
            x["jobs"].append(_job("report", end, end + 1, end + 30))
        return x
    b = t + "/b.jsonl"
    a_ = t + "/a.jsonl"
    open(b, "w").write("".join(json.dumps(tail_job(_work(i, True), i % 2)) + "\n" for i in range(6)))
    open(a_, "w").write("".join(json.dumps(tail_job(_work(100 + i, True, integ=60), i % 3)) + "\n" for i in range(6)))
    r = run([M, "compare", "--before", b, "--after", a_, "--label", "ubuntu-latest", "--job", "integration",
             "--end", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    # Every job a run ran counts for --end (one queued after the timed job can still have held
    # its runner), so a set that varies only after it is refused too: safe, never a false speedup.
    if r.returncode == 0:
        bad.append("compare --end: runs whose job sets differ must be refused\n" + r.stdout)

# --end: a job allowed to fail before the timed one rules the run out, as for a whole run.
with tempfile.TemporaryDirectory() as t:
    def allowed(i, fail_after):
        t0 = i * 4000
        comp = _job("compile", t0, t0 + 1, t0 + (fail_after or 180), conclusion="failure" if fail_after else "success")
        end = mm.ts(comp["completed_at"]) - 1793000000
        return _run(i, [comp, _job("required", end, end + 1, end + 21)], t0)
    open(t + "/b.jsonl", "w").write("".join(json.dumps(allowed(i, 0 if i < 5 else 180)) + "\n" for i in range(25)))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(allowed(100 + i, 0 if i < 5 else 10)) + "\n" for i in range(25)))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--job", "required", "--end", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if got.get("before_runs") != 5 or got.get("after_runs") != 5 or (code_of(got) or "").startswith("faster"):
        bad.append("compare --end: runs with a failed job before the timed one were timed: %r\n%s"
                   % ({k: got.get(k) for k in ("before_runs", "after_runs", "verdict_code")}, r.stderr))

# --ran: the workload's own failures count. Integration starts timing out on its slow runs
# after; the workflow-wide failure share is unchanged, but among runs that started it, it rose.
with tempfile.TemporaryDirectory() as t:
    def integ_run(i, ran, ok, fast=False):
        x = _work(i, ran, integ=10 if fast else 90)
        if ran and not ok:
            x["jobs"][-1]["conclusion"] = "timed_out"
            x["conclusion"] = "failure"
        if not ran and not ok:
            x["jobs"][0]["conclusion"] = "failure"
            x["conclusion"] = "failure"
        return x
    before = ([integ_run(i, True, True) for i in range(65)] + [integ_run(100 + i, True, False) for i in range(25)]
              + [integ_run(200 + i, False, True) for i in range(60)])
    after = ([integ_run(1000 + i, True, True, fast=True) for i in range(5)] + [integ_run(1100 + i, True, False) for i in range(25)]
             + [integ_run(1200 + i, False, True) for i in range(95)])
    # Workflow-wide failures: 25 of 150 before; 25 of 125 after, about the same share.
    open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--ran", "integration", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if code_of(got) != "not_valid" or got.get("failed_after_job") != [25, 30]:
        bad.append("compare --ran: failures among runs that started the job should be checked: %r\n%s"
                   % ({k: got.get(k) for k in ("verdict_code", "failed_before", "failed_after", "failed_after_job")}, r.stderr))

# The workload a named job picks: a skipped row with a timestamp isn't a start; --job (and --end)
# checks it as --ran does; its cancellations count; a small rise in its failures is reported.
with tempfile.TemporaryDirectory() as t:
    def wl(i, ran, outcome, integ=90):
        x = _work(i, True, integ=integ)
        if not ran:
            x["jobs"][-1] = dict(x["jobs"][-1], conclusion="skipped", steps=[])  # timestamped skip
        elif outcome == "timed_out":
            x["jobs"][-1]["conclusion"], x["conclusion"] = "timed_out", "failure"
        elif outcome == "cancelled":
            x["jobs"][-1]["conclusion"], x["conclusion"] = "cancelled", "cancelled"
        return x
    def other_fail(i):
        x = wl(i, False, "ok")
        x["jobs"][0]["conclusion"], x["conclusion"] = "failure", "failure"
        return x
    # Workflow-wide 35 of 130 failed on both sides; among runs where integration ran, 0/40 -> 35/40.
    before = ([wl(i, True, "ok") for i in range(40)] + [wl(100 + i, False, "ok") for i in range(55)]
              + [other_fail(300 + i) for i in range(35)])
    after = ([wl(1000 + i, True, "ok", integ=10) for i in range(5)] + [wl(1100 + i, True, "timed_out") for i in range(35)]
             + [wl(1200 + i, False, "ok") for i in range(90)])
    open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    for extra in (["--ran", "integration"], ["--job", "integration", "--end"], ["--job", "integration"]):
        r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json"] + extra)
        got = json.loads(r.stdout) if r.returncode == 0 else {}
        if (got.get("verdict_code") != "not_valid" or got.get("failed_before") != got.get("failed_after")
                or got.get("failed_before_job") != [0, 40] or got.get("failed_after_job") != [35, 40]):
            bad.append("compare %s: failures where the job ran rose 0/40 -> 35/40, the workflow's didn't: %r"
                       % (extra, {k: got.get(k) for k in ("verdict_code", "failed_before", "failed_after",
                                                          "failed_before_job", "failed_after_job")}))
    # Both named: the workload is the runs where both ran.
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json", "--ran", "build",
             "--job", "integration", "--end"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if code_of(got) != "not_valid" or got.get("failed_after_job") != [35, 40]:
        bad.append("compare --ran with --job: the workload is the runs where both ran: %r" % code_of(got))
    after = ([wl(2000 + i, True, "ok") for i in range(75)] + [wl(2100 + i, True, "cancelled") for i in range(25)]
             + [wl(2200 + i, False, "ok") for i in range(115)])
    # Workflow-wide 25 cancelled on both sides; among runs where integration ran, 0 -> 25.
    before = ([wl(3000 + i, True, "ok", integ=95) for i in range(100)] + [wl(3100 + i, False, "ok") for i in range(90)]
              + [dict(wl(3300 + i, False, "ok"), conclusion="cancelled") for i in range(25)])
    open(t + "/b2.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a2.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b2.jsonl", "--after", t + "/a2.jsonl", "--ran", "integration", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if (not (code_of(got) or "").endswith("_more_cancelled")
            or got.get("cancelled_before")[0] != got.get("cancelled_after")[0]
            or got.get("cancelled_after_job") != [25, 100] or got.get("cancelled_before_job") != [0, 100]):
        bad.append("compare --ran: cancellations among the workload's runs should qualify: %r %r"
                   % (code_of(got), got.get("cancelled_after_job")))
    # A small rise in failures doesn't hide a rise in cancellations: both are reported.
    before = ([wl(6000 + i, True, "ok", integ=95) for i in range(99)] + [wl(6100, True, "timed_out")]
              + [wl(6200 + i, False, "ok") for i in range(115)])
    after = ([wl(7000 + i, True, "ok") for i in range(74)] + [wl(7100, True, "timed_out")]
             + [wl(7200 + i, True, "cancelled") for i in range(25)] + [wl(7300 + i, False, "ok") for i in range(115)])
    open(t + "/b4.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a4.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b4.jsonl", "--after", t + "/a4.jsonl", "--ran", "integration", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if code_of(got) != "faster_more_failures_more_cancelled":
        bad.append("compare --ran: more failures and more cancellations should both show: %r" % code_of(got))
    before = [wl(4000 + i, True, "ok") for i in range(5)] + [wl(4100 + i, False, "ok") for i in range(24)] + [
        dict(wl(4200, False, "ok"), conclusion="failure")]
    after = [wl(5000 + i, True, "ok", integ=10) for i in range(5)] + [wl(5100, True, "timed_out")] + [
        wl(5200 + i, False, "ok") for i in range(24)]
    open(t + "/b3.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a3.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b3.jsonl", "--after", t + "/a3.jsonl", "--ran", "integration", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if code_of(got) != "faster_more_failures":
        bad.append("compare --ran: a rise in the workload's failures within chance should be reported: %r %r %r"
                   % (code_of(got), got.get("failed_after_job"), r.stderr[-300:]))

# backend -> integration: after the change, slow backend runs fail before integration starts.
# The runs where both ran show no failure, the backend's runs do (not valid); with --job alone,
# fewer runs reached integration, which qualifies the verdict.
with tempfile.TemporaryDirectory() as t:
    def chain(i, outcome, fast=False):
        t0 = i * 4000
        be = _job("backend", t0, t0 + 1, t0 + (20 if fast else 170))
        jobs = [be]
        if outcome == "ok":
            end = mm.ts(be["completed_at"]) - 1793000000
            jobs.append(_job("integration", end, end + 1, end + 11))
            conc = "success"
        else:
            be["conclusion"], conc = outcome, outcome
            # GitHub lists the job whose need failed, skipped.
            jobs.append(dict(_job("integration", t0 + 170, t0 + 170, t0 + 170), conclusion="skipped",
                             steps=[], started_at=None))
        x = _run(i, jobs, t0)
        x["conclusion"] = conc
        return x
    def other(i, ok=True):
        x = _run(i, [_job("docs", i * 4000, i * 4000 + 1, i * 4000 + 30)], i * 4000)
        if not ok:
            x["jobs"][0]["conclusion"], x["conclusion"] = "failure", "failure"
        return x
    before = [chain(i, "ok") for i in range(40)] + [other(100 + i) for i in range(55)] + [other(200 + i, False) for i in range(35)]
    after = ([chain(1000 + i, "ok", fast=True) for i in range(5)] + [chain(1100 + i, "failure") for i in range(35)]
             + [other(1200 + i) for i in range(90)])
    open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json",
             "--ran", "backend", "--job", "integration", "--end"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if code_of(got) != "not_valid" or got.get("failed_after_job") != [35, 40]:
        bad.append("compare --ran backend --job integration: the backend's own failures should count: %r %r"
                   % (code_of(got), got.get("failed_after_job")))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json", "--job", "integration", "--end"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if not end_qualified(got, "stopped"):
        bad.append("compare --job --end: runs stopped upstream should qualify the reading: %r %r"
                   % (got.get("reading_code"), rose_checks(got)))

# Only the runs where both named jobs ran show the rise: each job's own runs hold 35 failures of
# 80 on both sides, and among runs where both ran it goes 0/40 -> 35/40.
with tempfile.TemporaryDirectory() as t:
    def two(i, has_a, has_b, ok, fast=False):
        t0, jobs = i * 4000, []
        if has_a:
            jobs.append(_job("a", t0, t0 + 1, t0 + 10))
        if has_b:
            jobs.append(_job("b", t0, t0 + 1, t0 + (10 if fast else 100)))
        x = _run(i, jobs, t0)
        if not ok:
            jobs[-1]["conclusion"], x["conclusion"] = "failure", "failure"
        return x
    before = ([two(i, True, True, True) for i in range(40)] + [two(100 + i, True, False, i >= 35) for i in range(40)]
              + [two(200 + i, False, True, i >= 35) for i in range(40)])
    after = ([two(1000 + i, True, True, True, fast=True) for i in range(5)] + [two(1100 + i, True, True, False) for i in range(35)]
             + [two(1200 + i, True, False, True) for i in range(40)] + [two(1300 + i, False, True, True) for i in range(40)])
    open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json", "--ran", "a", "--job", "b"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if code_of(got) != "not_valid" or got.get("failed_after_job") != [35, 40]:
        bad.append("compare --ran a --job b: the rise where both ran should count: %r %r"
                   % (code_of(got), got.get("failed_after_job")))
    # Cancellations rise only where integration ran, with --ran backend --job integration.
    def bi(i, cancel, fast=False):
        t0 = i * 4000
        jobs = [_job("backend", t0, t0 + 1, t0 + 20), _job("integration", t0 + 20, t0 + 21, t0 + (30 if fast else 180))]
        x = _run(i, jobs, t0)
        if cancel:
            jobs[1]["conclusion"], x["conclusion"] = "cancelled", "cancelled"
        return x
    def be_only(i, cancel=False):
        x = _run(i, [_job("backend", i * 4000, i * 4000 + 1, i * 4000 + 20)], i * 4000)
        if cancel:
            x["jobs"][0]["conclusion"], x["conclusion"] = "cancelled", "cancelled"
        return x
    before = [bi(i, False) for i in range(40)] + [be_only(100 + i) for i in range(55)] + [be_only(200 + i, True) for i in range(35)]
    after = [bi(1000 + i, False, fast=True) for i in range(5)] + [bi(1100 + i, True) for i in range(35)] + [be_only(1200 + i) for i in range(90)]
    open(t + "/b2.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a2.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b2.jsonl", "--after", t + "/a2.jsonl", "--json",
             "--ran", "backend", "--job", "integration", "--end"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if ((not end_qualified(got, None, "_more_cancelled") and code_of(got) != "not_valid")
            or got.get("cancelled_job_workload") != "integration" or got.get("cancelled_after_job") != [35, 40]):
        bad.append("compare: cancellations where integration ran should qualify, named as integration's: %r %r %r"
                   % (code_of(got), got.get("cancelled_job_workload"), got.get("cancelled_after_job")))
    text = run([M, "compare", "--before", t + "/b2.jsonl", "--after", t + "/a2.jsonl",
                "--ran", "backend", "--job", "integration", "--end"]).stdout
    if "runs where integration ran: cancelled before 0 of 40, after 35 of 40" not in text:
        bad.append("compare: the cancelled counts should be printed under their own workload\n" + text)

# Reach among the runs that list the job: docs-only runs can't dilute it. Before, 36 runs ran
# backend then integration (6 fast, 30 slow); after, the 30 slow ones were cancelled in
# backend, integration listed but never run.
with tempfile.TemporaryDirectory() as t:
    def stage(i, slow, cancel=False):
        t0 = i * 4000
        be = _job("backend", t0, t0 + 1, t0 + (100 if slow else 10))
        end = mm.ts(be["completed_at"]) - 1793000000
        it = _job("integration", end, end + 1, end + 50)
        x = _run(i, [be, it], t0)
        if cancel:
            be["conclusion"], x["conclusion"] = "cancelled", "cancelled"
            it.update(conclusion="skipped", steps=[])
            it["started_at"] = None
        return x
    def docs(i, lists_integration):
        jobs = [_job("docs", i * 4000, i * 4000 + 1, i * 4000 + 5)]
        if lists_integration:  # a path filter's `if:` skipped it, nothing failed
            jobs.append(dict(_job("integration", i * 4000, i * 4000, i * 4000), conclusion="skipped", steps=[],
                             started_at=None))
        return _run(i, jobs, i * 4000)
    for lists in (False, True):
        before = [stage(i, i >= 6) for i in range(36)] + [docs(100 + i, lists) for i in range(94)]
        after = ([stage(1000 + i, False) for i in range(6)] + [stage(1100 + i, True, cancel=True) for i in range(30)]
                 + [docs(1200 + i, lists) for i in range(94)])
        open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
        open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
        r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json", "--job", "integration", "--end"])
        got = json.loads(r.stdout) if r.returncode == 0 else {}
        if (not end_qualified(got, "stopped") or not (got.get("reading_code") or "").startswith("faster")
                or got.get("not_reaching_after") != [30 + 94 * lists, 36 + 94 * lists] or got.get("not_reaching_before") != [94 * lists, 36 + 94 * lists]):
            bad.append("compare --job --end: runs stopped before the job should qualify (docs list it: %s): %r %r"
                       % (lists, code_of(got), got.get("not_reaching_after")))

# All green: a condition skips integration on the slow runs after. Of the runs that list it,
# more didn't run it, which qualifies the verdict. The same with a called workflow's job,
# where GitHub lists the skipped caller as one job.
with tempfile.TemporaryDirectory() as t:
    def cond(i, slow, skip, name="integration", caller=None):
        t0 = i * 4000
        be = _job("build", t0, t0 + 1, t0 + (100 if slow else 10))
        end = mm.ts(be["completed_at"]) - 1793000000
        if skip:
            it = dict(_job(caller or name, end, end, end), conclusion="skipped", steps=[], started_at=None)
        else:
            it = _job(name, end, end + 1, end + 11)
        return _run(i, [be, it], t0)
    for name, caller in (("integration", None), ("Python / integration", "Python")):
        before = [cond(i, i >= 6, False, name) for i in range(36)]
        after = [cond(1000 + i, False, False, name) for i in range(6)] + [
            cond(1100 + i, True, True, name, caller) for i in range(30)]
        open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
        open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
        r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json", "--job", name, "--end"])
        got = json.loads(r.stdout) if r.returncode == 0 else {}
        if not end_qualified(got, "listed" if caller else "listed by name") or got.get("not_reaching_after") != [30, 36]:
            bad.append("compare --job %s --end: a condition skipping it on the slow runs should qualify: %r %r"
                       % (name, code_of(got), got.get("not_reaching_after")))

# Four ways runs miss the timed job after the change; each must qualify a faster verdict.
#   moved:   12 failures a side, after rather than before the job (workflow failures unchanged);
#   leg:     a dynamic matrix leaves the postgres leg out of the slow runs (--ran backend);
#   nested:  a nested caller "CI / Python" is skipped, listed as one job;
#   docs:    94 docs runs list the job as skipped on both sides, and slow runs are cancelled upstream.
with tempfile.TemporaryDirectory() as t:
    def shaped(i, slow, miss, shape):
        t0 = i * 4000
        be = _job("backend", t0, t0 + 1, t0 + (100 if slow else 10))
        end = mm.ts(be["completed_at"]) - 1793000000
        target = {"leg": "integration (postgres)", "nested": "CI / Python / integration"}.get(shape, "integration")
        jobs = [be]
        if shape == "leg":
            jobs.append(_job("integration (sqlite)", end, end + 1, end + 11))
        if not miss:
            jobs.append(_job(target, end, end + 1, end + 11))
        elif shape == "nested":
            jobs.append(dict(_job("CI / Python", end, end, end), conclusion="skipped", steps=[], started_at=None))
        elif shape in ("moved", "docs"):
            be["conclusion"] = "failure" if shape == "moved" else "cancelled"
            jobs.append(dict(_job(target, end, end, end), conclusion="skipped", steps=[], started_at=None))
        x = _run(i, jobs, t0)
        if shape == "moved" and not miss and slow and i < 1000:
            # before: the slow runs fail after integration, as many as fail before it after
            jobs.append(dict(_job("report", end + 12, end + 13, end + 14), conclusion="failure"))
            x["conclusion"] = "failure"
        if miss and shape in ("moved", "docs"):
            x["conclusion"] = be["conclusion"]
        return x
    def docs_run(i):
        jobs = [_job("docs", i * 4000, i * 4000 + 1, i * 4000 + 5),
                dict(_job("integration", i * 4000, i * 4000, i * 4000), conclusion="skipped", steps=[], started_at=None)]
        return _run(i, jobs, i * 4000)
    for shape, extra in (("moved", []), ("leg", ["--ran", "backend"]), ("nested", []), ("docs", [])):
        target = {"leg": "integration (postgres)", "nested": "CI / Python / integration"}.get(shape, "integration")
        before = [shaped(i, i >= 6, False, shape) for i in range(36)]
        after = [shaped(1000 + i, False, False, shape) for i in range(6)] + [
            shaped(1100 + i, True, True, shape) for i in range(30)]
        if shape == "docs":
            before += [docs_run(5000 + i) for i in range(94)]
            after += [docs_run(6000 + i) for i in range(94)]
        open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
        open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
        r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json", "--job", target, "--end"] + extra)
        got = json.loads(r.stdout) if r.returncode == 0 else {}
        want = {"moved": "stopped", "leg": "ran", "nested": "listed", "docs": "stopped"}[shape]
        reading = got.get("reading_code") or ""
        # Never a bare faster reading; the intended check rose; with failures moved, the
        # workflow's failure count is the same on both sides.
        ok = (got.get("verdict_code") == "end_descriptive" and want in rose_checks(got)
              and (not reading.startswith("faster") or "_fewer_reached" in reading))
        if not ok or (shape == "moved" and got.get("failed_before") != got.get("failed_after")):
            bad.append("compare --job --end (%s): runs missing the job after should qualify through %s: %r %r %r %r"
                       % (shape, want, code_of(got), got.get("reading_code"), rose_checks(got),
                          (got.get("failed_before"), got.get("failed_after"))))

# --ran integration --job backend: backend's own time never changes, but integration stops running
# on the slow ones after, so the runs where both ran are the fast ones. The "job" check sees it.
with tempfile.TemporaryDirectory() as t:
    def bk(i, slow, integ):
        t0 = i * 4000
        jobs = [_job("backend", t0, t0 + 1, t0 + (100 if slow else 10))]
        if integ:
            end = mm.ts(jobs[0]["completed_at"]) - 1793000000
            jobs.append(_job("integration", end, end + 1, end + 11))
        return _run(i, jobs, t0)
    before = [bk(i, i >= 6, True) for i in range(36)]
    after = [bk(1000 + i, i >= 6, i < 6) for i in range(36)]
    open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json",
             "--ran", "integration", "--job", "backend"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if (not (code_of(got) or "").endswith("_fewer_reached") or "job" not in rose_checks(got)
            or got.get("verdict_code") != "ran_descriptive"):
        bad.append("compare --ran integration --job backend: the workload losing integration should qualify: %r %r"
                   % (code_of(got), rose_checks(got)))

# --ran's workload changes with the change, three ways, each with a whole-run or job verdict:
#   widened: a path filter runs preview on 36 faster pushes too (more reached it);
#   planner: a matrix planner fails on the slow pushes after, before the postgres leg is listed;
#   nested:  the direct row CI / Python / integration is skipped on the slow pushes, while 94 docs
#            runs list only the skipped caller CI / Python on both sides (only the by-name count sees it).
with tempfile.TemporaryDirectory() as t:
    def pushes(i, slow, has, kind):
        t0 = i * 4000
        be = _job("backend", t0, t0 + 1, t0 + (100 if slow else 10))
        end = mm.ts(be["completed_at"]) - 1793000000
        jobs = [be]
        if kind == "widened":
            if has:
                jobs.append(_job("preview", t0, t0 + 1, t0 + 5))
        elif kind == "planner":
            plan = _job("planner", t0, t0 + 1, t0 + 3)
            jobs.insert(0, plan)
            if has:
                jobs.append(_job("integration (postgres)", end, end + 1, end + 31))
            else:
                plan["conclusion"] = "failure"
        elif kind == "nested":
            jobs.append(_job("CI / Python / integration", end, end + 1, end + (91 if slow else 31)) if has else
                        dict(_job("CI / Python / integration", end, end, end), conclusion="skipped", steps=[], started_at=None))
        x = _run(i, jobs, t0)
        if kind == "planner" and not has:
            x["conclusion"] = "failure"
        return x
    def docs_parent(i):
        return _run(i, [_job("docs", i * 4000, i * 4000 + 1, i * 4000 + 5),
                        dict(_job("CI / Python", i * 4000, i * 4000, i * 4000), conclusion="skipped", steps=[],
                             started_at=None)], i * 4000)
    cases = {
        # before: preview on the 12 slow pushes only; after: on all 48 (36 fast ones too)
        "widened": ([pushes(i, True, True, "widened") for i in range(12)] + [pushes(100 + i, False, False, "widened") for i in range(36)],
                    [pushes(1000 + i, True, True, "widened") for i in range(12)] + [pushes(1100 + i, False, True, "widened") for i in range(36)],
                    ["--ran", "preview"], "more"),
        "planner": ([pushes(i, i >= 6, True, "planner") for i in range(36)] + [_run(200 + i, [_job("x", (200 + i) * 4000, (200 + i) * 4000 + 1, (200 + i) * 4000 + 2, conclusion="failure")], (200 + i) * 4000) for i in range(30)],
                    [pushes(1000 + i, False, True, "planner") for i in range(6)] + [pushes(1100 + i, True, False, "planner") for i in range(30)]
                    + [_run(1200 + i, [_job("x", (1200 + i) * 4000, (1200 + i) * 4000 + 1, (1200 + i) * 4000 + 2)], (1200 + i) * 4000) for i in range(30)],
                    ["--ran", "integration (postgres)"], "fewer"),
        "nested": ([pushes(i, i >= 6, True, "nested") for i in range(36)] + [docs_parent(300 + i) for i in range(94)],
                   [pushes(1000 + i, i >= 6, i < 6, "nested") for i in range(36)] + [docs_parent(1300 + i) for i in range(94)],
                   ["--ran", "backend", "--job", "CI / Python / integration"], "fewer"),
    }
    for kind, (before, after, extra, way) in cases.items():
        for x in before + after:
            x["conclusion"] = x.get("conclusion") or "success"
        open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
        open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
        r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json"] + extra)
        got = json.loads(r.stdout) if r.returncode == 0 else {}
        code = code_of(got) or ""
        if kind == "nested":
            ok = (code.startswith("faster") and "_fewer_reached" in code
                  and got.get("fewer_reached_by") in ("listed", "listed by name"))
        else:
            ok = code.startswith("faster") and ("_%s_reached" % way) in code
        if kind in ("widened", "planner"):  # one widens, one shrinks: both reach wordings run
            head_ = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl"] + extra).stdout.splitlines()[:1]
            if head_ != ["measure: run (start to last job done), runs that ran job %s" % extra[1]]:
                bad.append("compare --ran: the heading should name the whole-run measure: %r" % head_)
        if not ok:
            bad.append("compare %s (%s): a changed workload passed for a speedup: %r %r %r\n%s"
                       % (" ".join(extra), kind, code, got.get("reach_checks"), got.get("failed_before"), r.stderr[-300:]))

# A matrix planner that fails before the postgres leg is listed: 12 failures a side, after the leg
# before the change and in the planner after. Only "missed with a failure" sees it; the job's own
# duration (--job, a verdict) must carry the qualification.
with tempfile.TemporaryDirectory() as t:
    def pl(i, slow, outcome):
        t0 = i * 4000
        plan = _job("planner", t0, t0 + 1, t0 + 3)
        jobs = [plan]
        if outcome == "planner_fails":
            plan["conclusion"] = "failure"
        else:
            jobs.append(_job("integration (postgres)", t0 + 3, t0 + 4, t0 + (94 if slow else 14)))
            if outcome == "fails_after":
                jobs.append(dict(_job("report", t0 + 95, t0 + 96, t0 + 97), conclusion="failure"))
        x = _run(i, jobs, t0)
        x["conclusion"] = "success" if outcome == "ok" else "failure"
        return x
    def green_docs(i):
        return _run(i, [_job("docs", i * 4000, i * 4000 + 1, i * 4000 + 5)], i * 4000)
    before = ([pl(i, False, "fails_after") for i in range(12)] + [pl(100 + i, False, "ok") for i in range(4)]
              + [pl(200 + i, True, "ok") for i in range(20)] + [green_docs(300 + i) for i in range(94)])
    after = ([pl(1000 + i, False, "ok") for i in range(24)] + [pl(1100 + i, True, "planner_fails") for i in range(12)]
             + [green_docs(1300 + i) for i in range(94)])
    open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json", "--job", "integration (postgres)"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if (got.get("failed_before") != got.get("failed_after")
            or got.get("fewer_reached_by") != ("all" if "all" in rose_checks(got) else "missed with a failure")
            or got.get("verdict_code") != "selected_runs_descriptive"
            or got.get("omitted_passing_jobs") != [12, 0]
            or not (got.get("reading_code") or "").startswith("faster")
            or ("_fewer_reached" if "all" in rose_checks(got) else "_missed_with_failure") not in got.get("reading_code")):
        bad.append("compare --job: a planner failing before the leg should qualify through missed-with-a-failure: %r %r %r"
                   % (got.get("verdict_code"), got.get("fewer_reached_by"), (got.get("failed_before"), got.get("failed_after"))))
    # A run cancelled while queued (no jobs at all) also counts as missed with a failure.
    after2 = after[:24] + [dict(_run(1500 + i, [], (1500 + i) * 4000), conclusion="cancelled") for i in range(12)] + after[36:]
    open(t + "/a2.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after2))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a2.jsonl", "--json", "--job", "integration (postgres)"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    mwf = [x for x in got.get("reach_checks") or [] if x["check"] == "missed with a failure"]
    if not mwf or mwf[0]["missed_after"][0] != 12:
        bad.append("compare: a run cancelled before any job should count as missed with a failure: %r" % mwf)

# A canary allowed to fail runs on an experimental runner where it fails: on 12 fast pushes
# before, 12 slow ones after. Those runs aren't timed, but which runner the canary used still
# shows the mix changed, so the runner check must refuse.
with tempfile.TemporaryDirectory() as t:
    def canary(i, slow, fails):
        t0 = i * 4000
        jobs = [dict(_job("build", t0, t0 + 1, t0 + (100 if slow else 10)), labels=["self-hosted"])]
        c = dict(_job("canary", t0, t0 + 1, t0 + 5), labels=["self-hosted", "experimental"] if fails else ["self-hosted"])
        if fails:
            c["conclusion"] = "failure"
        jobs.append(c)
        return _run(i, jobs, t0)
    before = [canary(i, False, True) for i in range(12)] + [canary(100 + i, True, False) for i in range(24)]
    after = ([canary(1000 + i, False, False) for i in range(12)] + [canary(1100 + i, True, True) for i in range(12)]
             + [canary(1200 + i, True, False) for i in range(12)])
    open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--label", "self-hosted"])
    if r.returncode == 0:
        bad.append("compare: a canary on two runners, failing on different pushes, passed the runner check\n" + r.stdout)

# A short window under --ran: not enough runs stays the verdict, and its timings stay hidden.
with tempfile.TemporaryDirectory() as t:
    open(t + "/b.jsonl", "w").write("".join(json.dumps(_work(i, True)) + "\n" for i in range(4)))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(_work(100 + i, True, integ=10)) + "\n" for i in range(4)))
    got = json.loads(run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--json",
                          "--ran", "integration"]).stdout or "{}")
    if got.get("verdict_code") != "not_enough_runs" or got.get("before_median") is not None or got.get("after_median") is not None:
        bad.append("compare --ran: a short window must stay not_enough_runs with hidden timings: %r %r %r"
                   % (got.get("verdict_code"), got.get("before_median"), got.get("after_median")))
# A runner pool only failed runs used, without --label: the labels differ, so it refuses.
with tempfile.TemporaryDirectory() as t:
    def smoke(i, slow, fails, pool):
        t0 = i * 4000
        x = _run(i, [_job("build", t0, t0 + 1, t0 + (100 if slow else 10)),
                     dict(_job("smoke", t0, t0 + 1, t0 + 5), labels=[pool],
                          conclusion="failure" if fails else "success")], t0)
        x["conclusion"] = "failure" if fails else "success"
        return x
    before = [smoke(i, False, True, "ubuntu-latest") for i in range(12)] + [smoke(100 + i, True, False, "ubuntu-latest") for i in range(24)]
    after = ([smoke(1000 + i, False, False, "ubuntu-latest") for i in range(12)] + [smoke(1100 + i, True, True, "new-pool") for i in range(12)]
             + [smoke(1200 + i, True, False, "ubuntu-latest") for i in range(12)])
    open(t + "/b.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in before))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in after))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl"])
    if r.returncode == 0 or "runner labels differ" not in r.stderr:
        bad.append("compare: a pool only failed runs used should refuse without --label\n" + r.stdout + r.stderr)

# Runner-minutes: two matrix legs with one name, same seconds, in one attempt are two executions.
two = _run(0, [_job("Test", 0, 1, 61), dict(_job("Test", 0, 1, 61), id=5)], 0)
if mm.run_minutes(two) != 2 or abs(mm.run_minutes(two, True) - 2.0) > 1e-9:
    bad.append("run_minutes: same-name legs in one attempt are two executions: %r" % mm.run_minutes(two))


# Steps side by side: detected by intervals, and the job's parts are elapsed time.
def _job_steps(spans, end):
    return {"created_at": _at(0), "started_at": _at(0), "completed_at": _at(end), "name": "j",
            "steps": [{"name": n, "started_at": _at(a), "completed_at": _at(b)} for n, a, b in spans]}
if mm.overlap_seconds(_job_steps([("a", 0, 50), ("b", 20, 60)], 120)) != 30:
    bad.append("overlap_seconds: 0-50 and 20-60 overlap for 30 s")
if mm.overlap_seconds(_job_steps([("a", 0, 50), ("b", 50, 60), ("c", 60, 61)], 120)) != 0:
    bad.append("overlap_seconds: steps one after another don't overlap")
if mm.overlap_seconds(_job_steps([("a", 0, 60), ("b", 10, 30), ("c", 20, 40)], 120)) != 30:
    bad.append("overlap_seconds: a three-way overlap counts once")
got = mm.job_split(_job_steps([("Set up job", 0, 2), ("a", 2, 60), ("b", 2, 60)], 60))
if got["running"] != 58 or got["setup"] != 2 or got["other"] != 0:
    bad.append("job_split: parallel steps must count elapsed time, not their sum: %r" % got)

# Running wins over setup where they overlap: a cache restore beside the tests is test time.
got = mm.job_split(_job_steps([("Set up job", 0, 2), ("Restore cache", 2, 40), ("Test", 2, 60)], 60))
if got["running"] != 58 or got["setup"] != 2:
    bad.append("job_split: running should win where it overlaps setup: %r" % got)

# A skipped step can have both timestamps. It neither covered setup nor
# ran beside it, and a zero-length skip is not a sample for the median.
for end in (0, 40):
    job = _job_steps([("Install", 0, 40), ("Test", 0, end), ("Test", 40, 60)], 60)
    job["steps"][1]["conclusion"] = "skipped"
    parts = mm.job_split(job)
    if (parts["setup"], parts["running"], mm.overlap_seconds(job)) != (40, 20, 0):
        bad.append("split: a skipped step took time from setup or caused overlap: %r" % parts)
    if mm.step_times(job) != [(("Install", 1), "setup", 40), (("Test", 2), "running", 20)]:
        bad.append("split: a skip counted as a sample or renumbered the step that ran: %r" % mm.step_times(job))

# A real zero-second execution still counts. Timing the job must not
# erase the skipped occurrence or its original timestamps from the history.
job = _job_steps([("Test", 0, 10), ("Test", 10, 10)], 10)
job["steps"][0]["conclusion"] = "skipped"
job["steps"][1]["conclusion"] = "success"
original = copy.deepcopy(job)
if mm.job_split(job)["other"] != 10 or mm.step_times(job) != [(("Test", 2), "running", 0)] \
        or mm.overlap_seconds(job) != 0 or job != original:
    bad.append("split: a zero-second execution was lost or the saved steps changed")

with tempfile.TemporaryDirectory() as t:
    rows = []
    for i in range(3):
        job = _job_steps([("Test", 0, 60 if not i else 0), ("Package", 60, 120)], 120)
        job["steps"][0]["conclusion"] = "skipped" if i else "success"
        rows.append(_run(i, [job], 0))
    differential.write(t + "/steps.jsonl", rows[::-1])
    r = run([M, "split", "--in", t + "/steps.jsonl", "--json"])
    steps_ = json.loads(r.stdout or "{}").get("last_working_job_steps", {}).get("j", [])
    if [(s["step"], s["runs"], s["median"]) for s in steps_] != [("Test", 1, 60), ("Package", 3, 60)]:
        bad.append("split: two skips hid the time of the one Test step that ran: %r\n%s" % (steps_, r.stderr))

# Gates: a long job whose one step has a setup word, or a step with no times, is never a gate.
for steps, label in (([("Set up job", 2), ("Install and run e2e tests", 600)], "a setup word"),):
    ch = [_steps_job("work", 0, 1, [("Set up job", 1), ("Test", 100)]), _steps_job("e2e", 102, 103, steps)]
    if mm.tail_gates(_run(0, ch, 0), ch)[0]:
        bad.append("tail_gates: a job with %s was taken for a gate" % label)
ch = [_steps_job("work", 0, 1, [("Test", 100)]), _steps_job("e2e", 102, 103, [("Run", 120)])]
ch[1]["steps"][0]["completed_at"] = None
if mm.tail_gates(_run(0, ch, 0), ch)[0]:
    bad.append("tail_gates: a job with an untimed step was taken for a gate")
with tempfile.TemporaryDirectory() as t:
    x = _run(0, [_job("build", 0, 1, 100)], 0)
    x["jobs"][0]["steps"] = []
    open(t + "/s.jsonl", "w").write(json.dumps(x) + "\n")
    r = run([M, "split", "--in", t + "/s.jsonl"])
    if r.returncode != 0:
        bad.append("split: a last job with no steps listed crashed the text\n" + r.stderr[-800:])

# Offline reading: a listing and jobs saved at different attempts are named; a run GitHub lists
# no jobs for (startup failure on a rerun, a fork run waiting for approval) is read whole from
# its empty, named page; a short jobs page is named; a job without run_id is refused.
with tempfile.TemporaryDirectory() as t:
    src = [json.loads(l) for l in open(E + "/ci-diagnose/repo/ci-history/runs.jsonl") if l.strip()][:30]
    recs = copy.deepcopy(src)
    recs[0]["run_attempt"] = 2                                     # listing says 2, jobs are attempt 1
    recs[1]["conclusion"], recs[1]["run_attempt"], recs[1]["jobs"] = "startup_failure", 2, []
    recs[2]["conclusion"], recs[2]["jobs"] = "action_required", []
    _save_dir(t + "/d", recs)
    r = run([M, "split", "--runs-dir", t + "/d", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if ("listing says attempt 2" not in r.stderr or got.get("runs") != 29 or str(recs[1]["id"]) in r.stderr
            or str(recs[2]["id"]) in r.stderr):
        bad.append("split --runs-dir: attempts and empty job pages misread (%r runs)\n%s" % (got.get("runs"), r.stderr))
    short = copy.deepcopy(src[:3])
    _save_dir(t + "/s", short)
    p_ = t + "/s/jobs-%d.json" % short[0]["id"]
    pages = mm.json_values(open(p_).read())
    flat = [x for v in pages for x in (v if isinstance(v, list) else [v])]
    open(p_, "w").write(json.dumps(flat[:1]))                       # the second page lost
    r = run([M, "split", "--runs-dir", t + "/s", "--json"])
    if "jobs saved" not in r.stderr:
        bad.append("split --runs-dir: a run with a jobs page missing should be named\n" + r.stderr)
    open(t + "/s/bad.json", "w").write(json.dumps({"total_count": 1, "jobs": [{"id": 1}]}))
    r = run([M, "split", "--runs-dir", t + "/s"])
    if r.returncode == 0 or "without run_id" not in r.stderr:
        bad.append("split --runs-dir: a job without run_id should be refused by name\n" + r.stderr)
# flaky also starts no process with a folder of saved answers
with tempfile.TemporaryDirectory() as t:
    recs = [json.loads(l) for l in open(E + "/ci-diagnose/repo/ci-history/runs.jsonl") if l.strip()][:5]
    _save_dir(t + "/d", recs)
    os.makedirs(t + "/rep/%d" % recs[0]["id"])
    open(t + "/rep/%d/failed.txt" % recs[0]["id"], "w").write("T\n")
    r = subprocess.run([sys.executable, "-c", NO_PROCESS, M, "flaky", "--runs-dir", t + "/d", "--reports", t + "/rep"],
                       capture_output=True, text=True)
    if r.returncode != 0 or "PROCESS" in r.stderr or ":: T" not in r.stdout:
        bad.append("flaky --runs-dir: should read failed.txt and start no process\n" + r.stdout + r.stderr[-1500:])


# flaky, the evidence: per workflow file and base; empty folders aren't evidence; a report of a
# run not read stops it; artifact folders by id don't change a test's name; a retry that passed
# is a failure; an XML that isn't JUnit is named and skipped.
def _flaky_rows(rows, reports, *extra):
    with tempfile.TemporaryDirectory() as t:
        open(t + "/runs.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in rows))
        os.makedirs(t + "/rep")
        for rid, files in reports.items():
            for rel, text in files.items():
                os.makedirs(os.path.dirname(t + "/rep/%d/%s" % (rid, rel)), exist_ok=True)
                open(t + "/rep/%d/%s" % (rid, rel), "w").write(text)
        r = run([M, "flaky", "--in", t + "/runs.jsonl", "--reports", t + "/rep", "--json"] + list(extra))
        return (json.loads(r.stdout) if r.returncode == 0 else None), r


def _rep(status, retried=False):
    inner = "<failure/>" if status == "f" else ("<flakyFailure/>" if retried else "")
    return ('<testsuite name="s"><testcase classname="c" name="T">%s</testcase></testsuite>' % inner)


def _fr(i, pr, ok, base="main", path=".github/workflows/ci.yml", event="pull_request"):
    x = _run(i, [_job("test", i * 100, i * 100 + 2, i * 100 + 50)], i * 100)
    x.update(pull_requests=[pr] if event == "pull_request" else [], conclusion="success" if ok else "failure",
             pull_request_bases=[base], path=path, event=event, head_branch="b%d" % pr)
    return x


# A release branch broken for three of its pull requests, main's passing between them.
rows, reps = [], {}
for i, (pr, base, st) in enumerate([(1, "main", "p"), (10, "release", "p"), (2, "main", "p"), (10, "release", "f"),
                                    (3, "main", "p"), (11, "release", "f"), (4, "main", "p"), (12, "release", "f"),
                                    (5, "main", "p"), (13, "release", "p")]):
    rows.append(_fr(i, pr, st == "p", base))
    reps[rows[-1]["id"]] = {"r.xml": _rep(st)}
got, r = _flaky_rows(rows, reps)
t_ = [x for x in (got or {"tests": []})["tests"] if x["test"].endswith("T")]
if not t_ or t_[0]["recurring"] or t_[0]["alone_on_pull_requests"] != 0:
    bad.append("flaky: a broken release branch was taken for a recurring flake: %r\n%s" % (t_, r.stderr))
# An empty folder for an unread failed run isn't evidence: it stays unread.
rows = [_fr(0, 1, True), _fr(1, 2, False), _fr(2, 3, False), _fr(3, 4, True)]
reps = {rows[0]["id"]: {"r.xml": _rep("p")}, rows[1]["id"]: {"r.xml": _rep("f")}, rows[3]["id"]: {"r.xml": _rep("p")}}
base_got, _ = _flaky_rows(rows, reps)
os_got, r = _flaky_rows(rows, dict(list(reps.items()) + [(rows[2]["id"], {"sub/.keep": ""})]))
if not base_got or not os_got or base_got["tests"][0]["alone_on_pull_requests"] != 0 \
        or os_got["tests"][0]["alone_on_pull_requests"] != 0:
    bad.append("flaky: an empty report folder turned an unread failed run into evidence\n" + r.stderr)
stale = [dict(x) for x in rows]
stale[2]["conclusion"] = "success"
got, r = _flaky_rows(stale, {**reps, stale[2]["id"]: {"attempt-2/.keep": ""}})
if not got or got["tests"][0]["alone_on_pull_requests"] != 0:
    bad.append("flaky: ignored evidence of a retry with an empty attempt folder\n" + r.stderr)
# A report of a run not read stops it.
got, r = _flaky_rows(rows[:2], dict(list(reps.items())[:2] + [(999999, {"r.xml": _rep("f")})]))
if got is not None or "isn't among the finished runs" not in r.stderr:
    bad.append("flaky: a report of a run not read should stop it\n" + r.stderr)
# Artifact folders by id, a retry that passed, and an XML that isn't JUnit.
rows = [_fr(i, i + 1, True) for i in range(5)]
reps = {rows[0]["id"]: {"410/junit.xml": _rep("p")}, rows[1]["id"]: {"411/junit.xml": _rep("p", retried=True),
                                                                      "411/coverage.xml": "<coverage/>"},
        rows[2]["id"]: {"412/junit.xml": _rep("p")}, rows[3]["id"]: {"413/attempt-2/junit.xml": _rep("p", True)},
        rows[4]["id"]: {"414/junit.xml": _rep("p")}}
got, r = _flaky_rows(rows, reps)
t_ = (got or {"tests": []})["tests"]
if (len(t_) != 1 or t_[0]["failed_runs"] != 2 or t_[0]["alone_on_pull_requests"] != 2
        or not any("coverage.xml" in x for x in got["xml_not_junit"])):
    bad.append("flaky: artifact folders, retries or a non-JUnit XML misread: %r\n%s" % (got, r.stderr))
# The same broken release branch read with no bases recorded (saved answers of closed pull
# requests): each unplaced pull request is lined up alone, so none stands alone.
rows, reps = [], {}
for i, (pr, base, st) in enumerate([(1, "main", "p"), (10, "release", "p"), (2, "main", "p"), (10, "release", "f"),
                                    (3, "main", "p"), (11, "release", "f"), (4, "main", "p"), (12, "release", "f"),
                                    (5, "main", "p"), (13, "release", "p")]):
    rows.append(_fr(i, pr, st == "p", base))
    rows[-1]["pull_request_bases"] = []
    reps[rows[-1]["id"]] = {"r.xml": _rep(st)}
got, r = _flaky_rows(rows, reps)
t_ = [x for x in (got or {"tests": []})["tests"] if x["test"].endswith("T")]
if not t_ or t_[0]["recurring"] or t_[0]["alone_on_pull_requests"] != 0 or got.get("runs_without_base") != 10:
    bad.append("flaky: runs with no base recorded were lined up across bases: %r\n%s" % (t_, r.stderr))
# A closed branch used for PRs into both main and release has two possible
# bases. Seeing that pair on every run doesn't put them on the same branch.
rows = [_fr(i, i + 1, i % 2 == 0) for i in range(7)]
reps = {x["id"]: {"r.xml": _rep("p" if x["conclusion"] == "success" else "f")} for x in rows}
for x in rows:
    x.update(pull_requests=[], pull_request_bases=["main", "release"])
got, r = _flaky_rows(rows, reps)
if (not got or got.get("runs_with_multiple_bases") != 7 or got["runs_without_base"] != 0
        or [(x["failed_runs"], x["alone_on_pull_requests"], x["recurring"]) for x in got["tests"]] != [(3, 0, False)]):
    bad.append("flaky: mixed targets made a broken branch look flaky: %r" % (got or r.stderr))
for x in rows:
    x["pull_request_bases"] = ["release"]
got, r = _flaky_rows(rows, reps)
if not got or got.get("runs_with_multiple_bases") != 0 or not got["tests"][0]["recurring"]:
    bad.append("flaky: a known base no longer separates failures: %r" % (got or r.stderr))

# Two workflow files with one display name keep their own lines.
rows = [_fr(0, 1, True, path="a.yml"), _fr(1, 2, False, path="b.yml"), _fr(2, 3, True, path="a.yml")]
reps = {x["id"]: {"r.xml": _rep("p" if x["conclusion"] == "success" else "f")} for x in rows}
got, r = _flaky_rows(rows, reps)
if not got or got["tests"][0]["alone_on_pull_requests"] != 0:
    bad.append("flaky: another workflow file's passes stood around a failure: %r" % got)


# ---- second review round (Codex Astra on 3bb89c11)

# --job --end reads the jobs before it on the run's clock: a faster runner for them isn't a speedup.
with tempfile.TemporaryDirectory() as t:
    def pair(i, fast):
        t0 = i * 4000
        bj = _job("build", t0, t0 + 2, t0 + (20 if fast else 200))
        if fast:
            bj["labels"] = ["big-runner"]
        end = mm.ts(bj["completed_at"]) - 1793000000
        return _run(i, [bj, _job("required", end, end + 1, end + 2)], t0)
    open(t + "/b.jsonl", "w").write("".join(json.dumps(pair(i, False)) + "\n" for i in range(5)))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(pair(100 + i, True)) + "\n" for i in range(5)))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--job", "required", "--end",
             "--label", "ubuntu-latest"])
    if r.returncode == 0:
        bad.append("compare --end: jobs before the timed one moved to another runner, and it passed\n" + r.stdout)
    # Cancelled runs are counted on each side.
    rows = [_work(200 + i, True) for i in range(5)] + [dict(_work(300 + i, True), conclusion="cancelled") for i in range(3)]
    open(t + "/c.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in rows))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/c.jsonl", "--job", "build", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    if got.get("cancelled_after") != [3, 8] or got.get("cancelled_before") != [0, 5]:
        bad.append("compare: cancelled runs should be counted a side: %r %r" % (got.get("cancelled_before"), got.get("cancelled_after")))

# --end: a job before the timed one moved to a pool another job already used; and a build
# queued beside the timed job on a one-slot pool, held the slot first in most runs before.
with tempfile.TemporaryDirectory() as t:
    def pooled(i, fast):
        t0 = i * 4000
        lint = _job("lint", t0, t0 + 1, t0 + 6)
        lint["labels"] = ["big-runner"]
        bj = _job("build", t0, t0 + 2, t0 + (20 if fast else 200))
        if fast:
            bj["labels"] = ["big-runner"]
        end = mm.ts(bj["completed_at"]) - 1793000000
        return _run(i, [lint, bj, _job("required", end, end + 1, end + 2)], t0)
    open(t + "/b.jsonl", "w").write("".join(json.dumps(pooled(i, False)) + "\n" for i in range(10)))
    open(t + "/a.jsonl", "w").write("".join(json.dumps(pooled(100 + i, True)) + "\n" for i in range(10)))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--job", "required", "--end",
             "--label", "ubuntu-latest"])
    if r.returncode == 0:
        bad.append("compare --end: a job before it changed runner, and it passed\n" + r.stdout)

    def slot(i, build_first, has_build=True):
        t0 = i * 4000
        jobs = []
        if has_build:
            jobs.append(_job("build", t0, t0 + 1, t0 + 181))
        start = t0 + (181 if build_first else 1)
        jobs.append(_job("required", t0, start, start + 19))
        return _run(i, jobs, t0)
    open(t + "/b2.jsonl", "w").write("".join(json.dumps(slot(i, i < 9, has_build=i < 9)) + "\n" for i in range(10)))
    open(t + "/a2.jsonl", "w").write("".join(json.dumps(slot(100 + i, i < 1, has_build=i < 1)) + "\n" for i in range(10)))
    r = run([M, "compare", "--before", t + "/b2.jsonl", "--after", t + "/a2.jsonl", "--job", "required", "--end"])
    if r.returncode == 0:
        bad.append("compare --end: work that held the slot before the timed job was left out\n" + r.stdout)

    # A larger share cancelled after qualifies a faster verdict.
    # A share cancelled after that rose beyond chance (0 of 10 before, 15 of 20 after) qualifies
    # a faster verdict; one more cancelled run (1 of 11) doesn't.
    fast = [_work(300 + i, True, integ=10) for i in range(5)]
    open(t + "/b3.jsonl", "w").write("".join(json.dumps(_work(200 + i, True)) + "\n" for i in range(10)))
    for n_gone, want in ((15, "faster_more_cancelled"), (1, "faster")):
        gone = [dict(_work(400 + i, True), conclusion="cancelled") for i in range(n_gone)]
        open(t + "/a3.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in fast + gone))
        r = run([M, "compare", "--before", t + "/b3.jsonl", "--after", t + "/a3.jsonl", "--json"])
        got = json.loads(r.stdout) if r.returncode == 0 else {}
        if code_of(got) != want:
            bad.append("compare: %d cancelled after should give %s: %r\n%s" % (n_gone, want, code_of(got), r.stderr))

# Steps: a stamp past the job's end is clipped; a zero-length step overlaps nothing; a step of the
# repository's named "Post results" is work, so its job is no gate.
got = mm.job_split(_job_steps([("Test", 0, 70)], 60))
if got["running"] != 60:
    bad.append("job_split: a step's time must be clipped to its job: %r" % got)
if mm.overlap_seconds(_job_steps([("a", 0, 60), ("b", 20, 20)], 60)):
    bad.append("overlap_seconds: a zero-length step overlaps nothing")
ch = [_steps_job("work", 0, 1, [("Test", 100)]), _steps_job("report", 102, 103, [("Set up job", 1), ("Post results", 120)])]
if mm.tail_gates(_run(0, ch, 0), ch)[0]:
    bad.append("tail_gates: a 120 s step named Post results was taken for runner cleanup")
ch = [_steps_job("work", 0, 1, [("Test", 100)]),
      _steps_job("gate", 102, 103, [("Set up job", 1), ("Run actions/checkout@v4", 2), ("Check", 1),
                                     ("Post Run actions/checkout@v4", 3), ("Complete job", 0)])]
if [j["name"] for j in mm.tail_gates(_run(0, ch, 0), ch)[0]] != ["gate"]:
    bad.append("tail_gates: an action's own post step should be the runner's")

# Offline: an empty page whose count says jobs are missing is named; a rerun that failed to start
# keeps its first attempt's jobs.
with tempfile.TemporaryDirectory() as t:
    recs = [json.loads(l) for l in open(E + "/ci-diagnose/repo/ci-history/runs.jsonl") if l.strip()][:30]
    recs = copy.deepcopy(recs)
    recs[0]["jobs"] = []
    recs[1]["conclusion"], recs[1]["run_attempt"] = "startup_failure", 2
    _save_dir(t + "/d", recs)
    open(t + "/d/jobs-%d.json" % recs[0]["id"], "w").write(json.dumps({"total_count": 7, "jobs": []}))
    r = run([M, "split", "--runs-dir", t + "/d", "--json"])
    if "0 of its 7 jobs saved" not in r.stderr or str(recs[1]["id"]) in r.stderr:
        bad.append("split --runs-dir: an empty page counting 7 jobs, or a failed restart, misread\n" + r.stderr)

# flaky: a failed run whose report doesn't show the test is unknown, not a pass; branches pushed
# aren't pull requests; --short refuses names it can't tell apart; a run with no jobs page saved
# still lines up.
rows = [_fr(0, 1, True), _fr(1, 2, False), _fr(2, 3, False), _fr(3, 4, True)]
reps = {rows[0]["id"]: {"r.xml": _rep("p")}, rows[1]["id"]: {"r.xml": _rep("f")},
        rows[2]["id"]: {"failed.txt": "U\n"}, rows[3]["id"]: {"r.xml": _rep("p")}}
got, r = _flaky_rows(rows, reps)
t_ = [x for x in (got or {"tests": []})["tests"] if x["test"].endswith("T")]
if not t_ or t_[0]["alone_on_pull_requests"] != 0:
    bad.append("flaky: a failed run whose report doesn't show the test was taken as evidence: %r" % t_)
rows, reps = [], {}
for i, (b_, st) in enumerate([(b, x) for b in (1, 2, 3) for x in "pfp"]):
    x = _fr(i, b_, st == "p", event="push")
    rows.append(x)
    reps[x["id"]] = {"r.xml": _rep(st)}
got, r = _flaky_rows(rows, reps)
t_ = (got or {"tests": [{}]})["tests"][0]
if t_.get("recurring") or t_.get("alone_on_pull_requests") != 0 or t_.get("alone_on_other_branches") != 3:
    bad.append("flaky: pushed branches were counted as pull requests: %r" % t_)
# Closed pull requests as fetch saves them (no numbers, the base recorded) are pull requests: a
# flake standing alone on three of them recurs. With no base recorded, a pull request's own
# pass, fail, pass on its own line never stands alone.
rows, reps = [], {}
for i, (pr, st) in enumerate([(1, "p"), (2, "f"), (3, "p"), (4, "f"), (5, "p"), (6, "f"), (7, "p")]):
    x = _fr(i, pr, st == "p")
    x["pull_requests"] = []
    rows.append(x)
    reps[x["id"]] = {"r.xml": _rep(st)}
got, r = _flaky_rows(rows, reps)
t_ = (got or {"tests": [{}]})["tests"][0]
if not t_.get("recurring") or t_.get("alone_on_pull_requests") != 3:
    bad.append("flaky: closed pull requests (no numbers) weren't counted as pull requests: %r" % t_)
rows, reps = [], {}
for i, (pr, st) in enumerate([(p_, x) for p_ in (1, 2, 3) for x in "pfp"]):
    x = _fr(i, pr, st == "p")
    x["pull_request_bases"] = []
    rows.append(x)
    reps[x["id"]] = {"r.xml": _rep(st)}
got, r = _flaky_rows(rows, reps)
t_ = (got or {"tests": [{}]})["tests"][0]
if t_.get("recurring") or t_.get("alone_on_pull_requests") != 0:
    bad.append("flaky: a pull request with no base stood alone on its own passes: %r" % t_)
# A report group and a suite print alike. The group's passes must never separate
# the suite's failures, which would turn a consistently failing test into a flake.
rows = [_fr(i, i + 1, i % 2 == 0) for i in range(7)]
suite_failure = grouped_case('name="api"', "<failure/>").replace("testsuites", "testsuite")
reps = {x["id"]: {"r.xml": grouped_case('name="api"') if x["conclusion"] == "success" else suite_failure}
        for x in rows}
got, r = _flaky_rows(rows, reps)
if r.returncode != 2 or "can't tell apart" not in r.stderr or "api/unit::Cart::total" not in r.stderr:
    bad.append("flaky: a group hid a suite with the same name\n" + r.stdout + r.stderr)
for x in rows:
    if x["conclusion"] == "failure":
        x["path"] = "other.yml"
got, r = _flaky_rows(rows, reps)
if not got or len(got["tests"]) != 1 or got["tests"][0]["alone_on_pull_requests"] != 0:
    bad.append("flaky: a group in another workflow counted against a suite\n" + r.stdout + r.stderr)

# The same inner file under a different project isn't a pass of the failing test.
rows = [_fr(i, i + 1, i % 2 == 0) for i in range(7)]
reps = {x["id"]: {"r.xml": api_case if x["conclusion"] == "success" else project_case("web", "<failure/>")}
        for x in rows}
got, r = _flaky_rows(rows, reps)
if not got or len(got["tests"]) != 1 or got["tests"][0]["alone_on_pull_requests"] != 0:
    bad.append("flaky: another project's passes separated failures of the same file: %r" % (got or r.stderr))

# --short over every report: T of Unit passing and T of Integration failing, in separate reports,
# can't be matched by the short name.
rows = [_fr(i, i + 1, i % 2 == 0) for i in range(5)]
unit = '<testsuite name="s"><testcase classname="Unit" name="T"/></testsuite>'
integ = '<testsuite name="s"><testcase classname="Integration" name="T"><failure/></testcase></testsuite>'
reps = {x["id"]: {"u.xml": unit} if x["conclusion"] == "success" else {"i.xml": integ} for x in rows}
got, r = _flaky_rows(rows, reps, "--short")
if got is not None or "can't tell apart" not in r.stderr:
    bad.append("flaky --short: one short name over two classes in separate reports should stop it\n" + r.stdout)
# --short accepts one test in several matrix legs and in per-run report file names.
rows = [_fr(i, i + 1, i % 2 == 0) for i in range(7)]
reps = {}
for x in rows:
    st = "p" if x["conclusion"] == "success" else "f"
    reps[x["id"]] = {"junit-linux/results-%d.xml" % x["id"]: _rep(st), "junit-windows/results-%d.xml" % x["id"]: _rep("p")}
got, r = _flaky_rows(rows, reps, "--short")
if got is None:
    bad.append("flaky --short: one test in two matrix legs was refused\n" + r.stderr)
got, r = _flaky_rows(rows, reps)
t_ = [x for x in (got or {"tests": []})["tests"] if "junit-linux" in x["test"]]
if not t_ or t_[0]["alone_on_pull_requests"] != 3:
    bad.append("flaky: per-run report file names should not split a test: %r" % (got or {}).get("tests"))
# A rerun's passing report doesn't separate: the failed attempt's report may be missing.
rows = [_fr(0, 1, True), _fr(1, 2, False), _fr(2, 3, True), _fr(3, 4, True)]
rows[2]["run_attempt"] = 2
reps = {rows[0]["id"]: {"r.xml": _rep("p")}, rows[1]["id"]: {"r.xml": _rep("f")},
        rows[2]["id"]: {"attempt-2/r.xml": _rep("p")}, rows[3]["id"]: {"r.xml": _rep("p")}}
got, r = _flaky_rows(rows, reps)
if not got or got["tests"][0]["alone_on_pull_requests"] != 0:
    bad.append("flaky: a rerun's passing report was taken as a pass around a failure: %r" % got)
# A single-attempt run that failed on another test, with T passing, still separates T's failures.
rows, reps = [], {}
for i, st in enumerate("pfpfpfp"):
    x = _fr(i, i + 1, False)  # every run failed: on U where T passed
    rows.append(x)
    reps[x["id"]] = {"r.xml": '<testsuite name="s"><testcase classname="c" name="T">%s</testcase>'
                              '<testcase classname="c" name="U">%s</testcase></testsuite>'
                              % ("<failure/>" if st == "f" else "", "" if st == "f" else "<failure/>")}
got, r = _flaky_rows(rows, reps)
t_ = [x for x in (got or {"tests": []})["tests"] if x["test"].endswith("::T")]
if not t_ or t_[0]["alone_on_pull_requests"] != 3:
    bad.append("flaky: a failed run showing T passing should separate T's failures: %r" % t_)
# If the suite says one failed but no case explains it, T might be
# that failure. An apparent pass can't separate the three failures.
for i in range(0, 7, 2):
    reps[rows[i]["id"]] = {"r.xml": '<testsuite name="s" failures="1"><testcase classname="c" name="T"/></testsuite>'}
got, r = _flaky_rows(rows, reps)
t_ = [x for x in (got or {"tests": []})["tests"] if x["test"].endswith("::T")]
if not t_ or t_[0]["alone_on_pull_requests"]:
    bad.append("flaky: an unexplained suite failure supplied a pass: %r" % t_)
# A teardown error may count the body and its teardown separately.
# It must remain readable and count against the named test.
reports = {row["id"]: {"r.xml": teardown if i % 2 else clean} for i, row in enumerate(rows)}
got, r = _flaky_rows(rows, reports)
teardown_hits = [x for x in (got or {}).get("tests", []) if x["test"].endswith("::test_teardown")]
if len(teardown_hits) != 1 or teardown_hits[0]["alone_on_pull_requests"] != 3:
    bad.append("flaky: a teardown error broke the history: %r %s" % (teardown_hits, r.stderr))
# --short keeps the leg: T passing on Linux never separates T's failures on Windows.
rows, reps = [], {}
for i in range(7):
    x = _fr(i, i + 1, i % 2 == 0)
    rows.append(x)
    leg = "junit-linux" if i % 2 == 0 else "junit-windows"
    reps[x["id"]] = {"%s/r.xml" % leg: _rep("p" if i % 2 == 0 else "f")}
got, r = _flaky_rows(rows, reps, "--short")
if not got or any(x["alone_on_pull_requests"] for x in got["tests"]):
    bad.append("flaky --short: a pass in another leg separated failures: %r\n%s" % (got, r.stderr))
# A word ending in "group" isn't a shard marker, even under --short.
reps = {x["id"]: ({"workgroup-1/r.xml": _rep("p")} if i % 2 == 0 else {"workgroup-2/failed.txt": "T\n"})
        for i, x in enumerate(rows)}
got, r = _flaky_rows(rows, reps, "--short")
if not got or [(x["test"], x["alone_on_pull_requests"]) for x in got["tests"]] != [("workgroup-2::T", 0)]:
    bad.append("flaky: one workgroup's passes separated another's failures: %r" % (got or r.stderr))
# failed.txt in a shard folder matches its JUnit test (both shard-blanked); a failed.txt at the
# run's root beside a leg's reports is named as matching nothing.
rows, reps = [], {}
for i in range(7):
    x = _fr(i, i + 1, i % 2 == 0)
    rows.append(x)
    reps[x["id"]] = ({"tests-shard-%d/r.xml" % (i % 3): _rep("p")} if i % 2 == 0
                     else {"tests-shard-%d/failed.txt" % (i % 3): "T\n"})
got, r = _flaky_rows(rows, reps, "--short")
if not got or [x["alone_on_pull_requests"] for x in got["tests"]] != [3]:
    bad.append("flaky: failed.txt in a shard folder should match its JUnit test: %r\n%s" % (got, r.stderr))
reps = {x["id"]: ({"test-results/r.xml": _rep("p")} if i % 2 == 0 else {"failed.txt": "T\n"})
        for i, x in enumerate(rows)}
got, r = _flaky_rows(rows, reps, "--short")
if not got or got.get("failed_txt_names_no_report_shows") != ["T"]:
    bad.append("flaky: a failed.txt name no report shows should be named: %r" % (got,))
# The unmatched-name note is per workflow: workflow A's JUnit says nothing of workflow B's failed.txt.
rows, reps = [], {}
for i in range(4):
    x = _fr(i, i + 1, i % 2 == 0, path="a.yml" if i % 2 == 0 else "b.yml")
    rows.append(x)
    reps[x["id"]] = ({"r.xml": _rep("p")} if i % 2 == 0 else
                     {"failed.txt": "s::c::T\n", "u.xml": '<testsuite name="s"><testcase classname="c" name="U"/></testsuite>'})
got, r = _flaky_rows(rows, reps)
if not got or got.get("failed_txt_names_no_report_shows") != ["s::c::T"]:
    bad.append("flaky: another workflow's JUnit hid an unmatched failed.txt name: %r" % (got or {}).get("failed_txt_names_no_report_shows"))
# --short tells legs apart: posix.T on Linux and win.T on Windows are two short names.
rows = [_fr(i, i + 1, True) for i in range(2)]
reps = {rows[0]["id"]: {"linux/r.xml": '<testsuite name="s"><testcase classname="posix" name="T"/></testsuite>',
                        "windows/r.xml": '<testsuite name="s"><testcase classname="win" name="T"/></testsuite>'},
        rows[1]["id"]: {"linux/r.xml": '<testsuite name="s"><testcase classname="posix" name="T"/></testsuite>'}}
got, r = _flaky_rows(rows, reps, "--short")
if got is None:
    bad.append("flaky --short: tests in two legs with one name were refused\n" + r.stderr)
# --short is per workflow: c.T in a.yml and other.T in b.yml are fine.
rows = [_fr(0, 1, True, path="a.yml"), _fr(1, 2, True, path="b.yml")]
got, r = _flaky_rows(rows, {rows[0]["id"]: {"r.xml": '<testsuite name="s"><testcase classname="c" name="T"/></testsuite>'},
                            rows[1]["id"]: {"r.xml": '<testsuite name="s"><testcase classname="other" name="T"/></testsuite>'}},
                     "--short")
if got is None:
    bad.append("flaky --short: one name in two workflows was refused\n" + r.stderr)
# A workflow with failed.txt and no JUnit is named: it shows no pass to stand failures between.
rows = [_fr(0, 1, True, path="a.yml"), _fr(1, 2, False, path="b.yml")]
got, r = _flaky_rows(rows, {rows[0]["id"]: {"r.xml": _rep("p")}, rows[1]["id"]: {"failed.txt": "T\n"}})
if not got or got.get("workflows_with_no_junit_pass_evidence") != ["b.yml"]:
    bad.append("flaky: a workflow with failed.txt only should be named: %r" % (got,))
# --short counts a skipped namesake: Unit.T passed and Integration.T skipped in one report.
rows = [_fr(0, 1, True), _fr(1, 2, False)]
both = ('<testsuite name="s"><testcase classname="Unit" name="T"/>'
        '<testcase classname="Integration" name="T"><skipped/></testcase></testsuite>')
got, r = _flaky_rows(rows, {rows[0]["id"]: {"r.xml": both}, rows[1]["id"]: {"failed.txt": "T\n"}}, "--short")
if got is not None or "can't tell apart" not in r.stderr:
    bad.append("flaky --short: a skipped namesake should make the short name ambiguous\n" + r.stdout)
# A run whose first attempt failed, rerun green, with no report: unknown, not a pass.
rows = [_fr(0, 1, True), _fr(1, 2, False), _fr(2, 3, True), _fr(3, 4, True)]
rows[2]["run_attempt"] = 2
reps = {rows[0]["id"]: {"r.xml": _rep("p")}, rows[1]["id"]: {"r.xml": _rep("f")}, rows[3]["id"]: {"r.xml": _rep("p")}}
got, r = _flaky_rows(rows, reps)
if not got or got["tests"][0]["alone_on_pull_requests"] != 0:
    bad.append("flaky: a rerun run with no report was taken as evidence: %r" % got)
two_classes = ('<testsuite name="s"><testcase classname="a" name="T"><failure/></testcase>'
               '<testcase classname="b" name="T"/></testsuite>')
rows = [_fr(0, 1, False)]
got, r = _flaky_rows(rows, {rows[0]["id"]: {"r.xml": two_classes}}, "--short")
if got is not None or "can't tell apart" not in r.stderr:
    bad.append("flaky --short: names it can't tell apart should stop it\n" + r.stderr)
with tempfile.TemporaryDirectory() as t:
    recs = [_fr(0, 1, True), _fr(1, 2, False), _fr(2, 3, False), _fr(3, 4, True)]
    _save_dir(t + "/d", recs)
    os.remove(t + "/d/jobs-%d.json" % recs[2]["id"])   # its jobs page not saved: still a failed run in line
    os.makedirs(t + "/rep")
    for x, st in ((recs[0], "p"), (recs[1], "f"), (recs[3], "p")):
        os.makedirs(t + "/rep/%d" % x["id"])
        open(t + "/rep/%d/r.xml" % x["id"], "w").write(_rep(st))
    r = run([M, "flaky", "--runs-dir", t + "/d", "--reports", t + "/rep", "--json"])
    got = json.loads(r.stdout) if r.returncode == 0 else {"tests": [{}]}
    if got["tests"][0].get("alone_on_pull_requests") != 0:
        bad.append("flaky --runs-dir: a run with no jobs page dropped out of the line: %r\n%s" % (got, r.stderr))



# compare: who is timed, and the runner checks (#11, #12, #13, #35, #39).
def _J(name, at, secs, labels=("self-hosted", "std"), conclusion="success", group=None, attempt=1):
    return dict(name=name, at=at, secs=secs, labels=list(labels), conclusion=conclusion, group=group, attempt=attempt)


def _cr(rid, specs, conclusion="success", attempt=1, base="main", groups=True):
    t0 = rid * 5000
    jobs = []
    for k, x in enumerate(specs):
        j = {"id": rid * 100 + k, "name": x["name"], "run_attempt": x["attempt"], "conclusion": x["conclusion"],
             "created_at": _at(t0 + x["at"]), "started_at": _at(t0 + x["at"]),
             "completed_at": _at(t0 + x["at"] + x["secs"]), "labels": x["labels"], "runner_name": "r", "steps": []}
        if groups:
            j["runner_group_id"], j["runner_group_name"] = x["group"], None if x["group"] is None else "g%d" % x["group"]
        jobs.append(j)
    return {"id": rid, "name": "CI", "path": ".github/workflows/ci.yml", "event": "pull_request",
            "head_branch": "b%d" % rid, "head_sha": "%040d" % rid, "run_attempt": attempt, "head_message": "Fix",
            "head_repo": "o/r", "conclusion": conclusion, "created_at": _at(t0), "run_started_at": _at(t0),
            "updated_at": _at(t0 + 3000), "pull_requests": [rid], "pull_request_bases": [base], "jobs": jobs}


def _cmp(t, before, after, *flags):
    for name, rows in (("b", before), ("a", after)):
        open(os.path.join(t, name), "w").write("".join(json.dumps(x) + "\n" for x in rows))
    r = run([M, "compare", "--before", t + "/b", "--after", t + "/a", "--json"] + list(flags))
    return (json.loads(r.stdout) if r.returncode == 0 else {"error": r.stderr}), r


with tempfile.TemporaryDirectory() as t:
    # The same workflow file can have another display name on a pull request.
    # Selecting by name must not drop its failed runs from the denominator.
    before = [_cr(i, [_J("test", 0, 100)]) for i in range(1, 6)]
    after = [_cr(i, [_J("test", 0, 30)]) for i in range(6, 11)]
    renamed = [dict(_cr(i, [_J("test", 0, 10, conclusion="failure")], conclusion="failure"), name="Checks")
               for i in range(11, 19)]
    v, r = _cmp(t, before, after + renamed, "--workflow", "CI")
    if r.returncode != 2 or "run 11" not in r.stderr or "ci.yml" not in r.stderr:
        bad.append("compare: --workflow hid failures of the same file under another name: %s" % (v.get("verdict") or r.stderr))
    v, r = _cmp(t, before, after + renamed, "--workflow", "ci.yml")
    if v.get("verdict_code") != "not_valid" or v.get("failed_after") != [8, 13]:
        bad.append("compare: selecting the file should count every failure: %r" % v)
    other = [dict(x, path=".github/workflows/lint.yml") for x in renamed]
    v, r = _cmp(t, before, after + other, "--workflow", "CI")
    if v.get("verdict_code") != "faster" or v.get("failed_after") != [0, 5]:
        bad.append("compare: another workflow was included in CI's failures: %r" % v)
    outside = [dict(renamed[0], event="push"), dict(renamed[1], pull_request_bases=["release"])]
    v, r = _cmp(t, before, after + outside, "--workflow", "CI", "--base", "main")
    if v.get("verdict_code") != "faster":
        bad.append("compare: an old name on another event or base stopped the selection: %r" % v)
    # A matching workflow id still identifies the run if the saved path differs.
    v, r = _cmp(t, [dict(x, workflow_id=7) for x in before], after + [dict(other[0], workflow_id=7)],
                "--workflow", "CI")
    if r.returncode != 2 or "run 11" not in r.stderr:
        bad.append("compare: a partial match on one workflow id passed: %r" % v)


with tempfile.TemporaryDirectory() as t:
    # #11: a sibling that failed before the timed job started could have been its input: the
    # verdict is qualified, and the failed runs among the timed ones are counted. One that
    # failed after it started is counted, and the verdict stands.
    for when, want in ((0, "_after_failed_job"), (30, "")):
        sides = []
        for base_id, secs in ((1000, 100), (2000, 50)):
            rows = [_cr(base_id + i, [_J("test", 10, secs + i)]) for i in range(4)]
            rows.append(_cr(base_id + 4, [_J("lint", when, 5, conclusion="failure"), _J("test", 10, secs + 4)]))
            sides.append(rows)
        v, r = _cmp(t, sides[0], sides[1], "--job", "test", "--label", "self-hosted")
        code = v.get("verdict_code") or ""
        if not code.startswith("faster") or ("_after_failed_job" in code) != bool(want) \
                or v.get("timed_with_failed_job") != [[1, 5], [1, 5]]:
            bad.append("compare #11: a sibling failing at %ds: %r %r\n%s" % (when, code, v.get("timed_with_failed_job"),
                                                                           r.stdout[-600:] + r.stderr))
    # Same ten jobs and failure rates on each side. Only which five runs
    # failed lint changed. A comparison of green runs alone looks faster.
    def selected_by_lint(base_id, fails_fast):
        rows = []
        for i in range(10):
            fast = i < 5
            outcome = "failure" if fast == fails_fast else "success"
            rows.append(_cr(base_id + i, [_J("test", 0, 10 if fast else 100),
                                          _J("lint", 0, 120, conclusion=outcome)], conclusion=outcome))
        return rows

    before, after = selected_by_lint(200, True), selected_by_lint(300, False)
    flags = ("--job", "test", "--label", "self-hosted")
    v, r = _cmp(t, before, after, *flags)
    if (v.get("verdict_code") != "selected_runs_descriptive" or v.get("reading_code") != "faster"
            or v.get("omitted_passing_jobs") != [5, 5] or v.get("failed_before") != [5, 10]
            or v.get("failed_after") != [5, 10] or v.get("before_runs") != 5 or v.get("after_runs") != 5):
        bad.append("compare: lint selected a false speedup: %r" % v)
    text = run([M, "compare", "--before", t + "/b", "--after", t + "/a", *flags]).stdout
    if "descriptive only" not in text or "failed, cancelled or rerun workflows left out (5 before, 5 after)" not in text:
        bad.append("compare: missing explanation of failed-run selection: " + text)
    # Only lint was rerun. Its retry must never erase a passing
    # first-attempt test, or supply another timing.
    for outcome in ("success", "failure"):
        def retried(rows):
            return [dict(row, run_attempt=2, conclusion=outcome,
                         jobs=row["jobs"] + [dict(row["jobs"][1], run_attempt=2, conclusion=outcome, id=row["id"] * 100 + 2)])
                    if row["conclusion"] == "failure" else row for row in rows]
        v, r = _cmp(t, retried(before), retried(after), *flags)
        if (v.get("verdict_code") != "selected_runs_descriptive" or v.get("omitted_passing_jobs") != [5, 5]
                or v.get("before_runs") != 5 or v.get("after_runs") != 5):
            bad.append("compare: lint rerun selected a false speedup: %r" % v)

    # A failed prerequisite skipped test on the first attempt. Its first
    # execution was a clean pass on the retry. It counts as omitted once.
    def delayed(rows):
        out = []
        for x in retried(rows):
            if x["run_attempt"] == 2:
                test, lint, retry = x["jobs"]
                skipped = dict(test, conclusion="skipped", started_at=None, completed_at=None)
                passed = dict(test, run_attempt=2, id=test["id"] + 3)
                x = dict(x, conclusion="success", jobs=[skipped, lint, dict(retry, conclusion="success"), passed])
            out.append(x)
        return out
    v, r = _cmp(t, delayed(before), delayed(after), *flags)
    if (v.get("verdict_code") != "selected_runs_descriptive" or v.get("omitted_passing_jobs") != [5, 5]
            or v.get("before_runs") != 5 or v.get("after_runs") != 5):
        bad.append("compare: first execution delayed until retry selected a false speedup: %r" % v)
    # A rerun can hit the cache that its own first attempt missed. The
    # run-level label cannot prove which state the omitted test saw.
    retry_map = t + "/retries.json"
    for selected, opposite in (("miss", "hit"), ("hit", "miss")):
        states = {str(x["id"]): selected if x["conclusion"] == "success" else opposite for x in before + after}
        open(retry_map, "w").write(json.dumps(states))
        v, r = _cmp(t, retried(before), retried(after), *flags, "--cache", selected, "--cache-state", retry_map)
        if (v.get("verdict_code") != "selected_runs_descriptive" or v.get("omitted_passing_jobs") != [5, 5]
                or v.get("cache_counts", {}).get("before", {}).get(selected) != 5):
            bad.append("compare: a retry's cache label erased an omitted pass: %r" % v)

    # Same workload. Only the five slow runs before and five fast ones after
    # have readable cache logs. Known misses are a separate control.
    def green(rows):
        return [dict(row, conclusion="success", jobs=row["jobs"][:1]) for row in rows]
    cachefile = t + "/state.json"
    pick = (*flags, "--cache", "hit", "--cache-state", cachefile)
    for other in (None, "miss"):
        states = {str(x["id"]): "hit" if x["conclusion"] == "success" else other
                  for x in before + after if other or x["conclusion"] == "success"}
        open(cachefile, "w").write(json.dumps(states))
        v, r = _cmp(t, green(before), green(after), *pick)
        want = {"hit": 5, "miss": 5 if other else 0, "unknown": 0 if other else 5}
        if (v.get("verdict_code") != ("faster" if other else "selected_runs_descriptive")
                or v.get("cache_counts") != {"before": want, "after": want}
                or (v.get("before_median"), v.get("after_median")) != (100, 10)):
            bad.append("compare: cache evidence selected a false speedup: %r" % v)
    for data in ('[]', '{"1":"hit","1":"miss"}', '{"1":"private-sentinel"}', '{"private-sentinel":"hit"}', '{'):
        open(cachefile, "w").write(data)
        v, r = _cmp(t, before, after, *pick)
        if r.returncode != 2 or "--cache-state" not in r.stderr or "private-sentinel" in r.stderr + r.stdout:
            bad.append("compare: malformed cache map accepted or echoed")
    for sibling in ("failure", "cancelled"):
        def stopped(rows):
            return [dict(row, conclusion="cancelled", jobs=[row["jobs"][0], dict(row["jobs"][1], conclusion=sibling)])
                    if row["conclusion"] == "failure" else row for row in rows]
        v, r = _cmp(t, stopped(before), stopped(after), *flags)
        if (v.get("verdict_code") != "selected_runs_descriptive" or v.get("omitted_passing_jobs") != [5, 5]
                or v.get("failed_after") != ([5, 10] if sibling == "failure" else [0, 5])
                or v.get("cancelled_after") != ([0, 10] if sibling == "failure" else [5, 10])):
            bad.append("compare: a cancellation selected a false speedup: %r" % v)
    for extra, want in ((("--end",), "end_descriptive"), (("--ran", "test"), "ran_descriptive")):
        v, r = _cmp(t, before, after, *flags, *extra)
        if v.get("verdict_code") != want:
            bad.append("compare: failed-run selection replaced %s: %r" % (want, v))
    v, r = _cmp(t, before[:-1], after, *flags)
    if v.get("verdict_code") != "not_enough_runs" or v.get("before_median") is not None:
        bad.append("compare: a passing job in a failed run filled the minimum: %r" % v)
    # Another label, a failed first execution and a failed namesake
    # remain ineligible. A first pass on attempt two is an omitted pass.
    other = [_cr(500, [_J("test", 0, 50, labels=("other",))], conclusion="failure"),
             _cr(501, [_J("test", 0, 50, attempt=2)], attempt=2, conclusion="failure"),
             _cr(502, [_J("test", 0, 50), _J("test", 0, 10, conclusion="failure")], conclusion="failure"),
             _cr(503, [_J("test", 0, 50, conclusion="failure"), _J("test", 70, 10, attempt=2)], attempt=2)]
    v, r = _cmp(t, before + other, after[:5], *flags)
    if v.get("omitted_passing_jobs") != [6, 0] or v.get("verdict_code") != "selected_runs_descriptive":
        bad.append("compare: counted jobs outside the measured cohort: %r" % v)

    # A green rerun whose second attempt ran on another pool.
    before = [_cr(3000 + i, [_J("test", 0, 100 + i)]) for i in range(5)]
    after = [_cr(4000 + i, [_J("test", 0, 50 + i)]) for i in range(5)]
    after.append(_cr(4005, [_J("test", 0, 60, conclusion="failure"),
                            _J("test", 100, 60, labels=("self-hosted", "spare"), attempt=2)], attempt=2))
    # (#13 stays a refusal: leaving reruns' pools out lets what gets rerun choose the timed
    # runs, as five review rounds showed; the refusal names the run, so a person can judge.)
    v, r = _cmp(t, before, after, "--label", "self-hosted")
    if "error" not in v or "run 4005, a rerun" not in r.stderr:
        bad.append("compare #13: a rerun on another pool should refuse, naming the run: %r" % (v.get("verdict") or r.stderr))
    # The red-team's swap: a canary that fails on the experimental pool keeps those runs from
    # being timed; fast pushes went there before, slow ones after. Still refused.
    def canary(base_id, exp_fast):
        rows = []
        for i in range(24):
            fast = i < 12
            exp = fast == exp_fast
            rows.append(_cr(base_id + i, [_J("test", 0, 10 if fast else 100),
                                          _J("canary", 0, 5, labels=("self-hosted", "exp" if exp else "std"),
                                             conclusion="failure" if exp else "success")]))
        return rows
    v, r = _cmp(t, canary(5000, True), canary(6000, False), "--label", "self-hosted")
    if "error" not in v or "different runners" not in r.stderr:
        bad.append("compare: a canary routing swap passed for a speedup: %r" % v.get("verdict"))
    # #12: two runner groups share every label; the mix moves from the slow group to the fast.
    def grouped(base_id, slow, keep=True):
        return [_cr(base_id + i, [_J("test", 0, 90 if i < slow else 30, labels=("self-hosted",),
                                     group=1 if i < slow else 2)], groups=keep) for i in range(30)]
    v, r = _cmp(t, grouped(7000, 25), grouped(8000, 5), "--label", "self-hosted")
    if "error" not in v or "runner group" not in r.stderr:
        bad.append("compare #12: a shift between runner groups passed: %r" % v.get("verdict"))
    # ... and with the groups unsaved (older files), labels alone, and it says so.
    v, r = _cmp(t, grouped(7000, 25, False), grouped(8000, 5, False), "--label", "self-hosted")
    if v.get("runner_groups_checked") is not False:
        bad.append("compare #12: files without runner groups weren't flagged: %r" % v)
    # #39: another base branch's runs on another runner still refuse --base main, as before:
    # the label check never reads fewer runs than every run of each file.
    before = [_cr(9000 + i, [_J("test", 0, 100 + i)]) for i in range(5)]
    before += [_cr(9100 + i, [_J("test", 0, 300, labels=("self-hosted", "old"))], base="release") for i in range(3)]
    after = [_cr(9200 + i, [_J("test", 0, 50 + i)]) for i in range(5)]
    v, r = _cmp(t, before, after, "--base", "main")
    if "error" not in v or "before only: old,self-hosted" not in r.stderr:
        bad.append("compare #39: another branch's runner no longer refused --base main: %r" % (v.get("verdict") or v))
    # #39: a job new after the change is not enough runs, not a runner change.
    before = [_cr(9300 + i, [_J("build", 0, 100)]) for i in range(5)]
    after = [_cr(9400 + i, [_J("build", 0, 100), _J("lint", 0, 20)]) for i in range(4)]
    v, r = _cmp(t, before, after, "--ran", "lint", "--job", "lint")
    if v.get("verdict_code") != "not_enough_runs":
        bad.append("compare #39: a new job should be not enough runs: %r" % (v.get("verdict") or v))
    # #39: routing behind --job --label (and whole runs): which runs reach the runner moved.
    for flags in (["--job", "test", "--label", "fast"], ["--label", "fast"]):
        def routed(base_id, off, secs):
            return [_cr(base_id + i, [_J("test", 0, secs + i % 3,
                                         labels=("self-hosted", "slow" if i < off else "fast"))]) for i in range(30)]
        v, r = _cmp(t, routed(10000, 2, 100), routed(11000, 25, 50), *flags)
        if "_routing_changed" not in (v.get("verdict_code") or ""):
            bad.append("compare #39: routing moved off the runner under %s: %r" % (flags, v.get("verdict") or v))
    # Review cases. A failed leg of the same name rules the run out under --job (main's
    # guard): the slow workload on L before and the fast after, the other leg failing.
    def legs(base_id, slow_on_l):
        rows = []
        for i in range(5):
            l_secs, m_secs = (100, 10) if slow_on_l else (10, 100)
            rows.append(_cr(base_id + i, [_J("test", 0, l_secs + i, labels=("self-hosted", "L")),
                                          _J("test", 0, m_secs + i, labels=("self-hosted", "M"), conclusion="failure")]))
        return rows
    v, r = _cmp(t, legs(14000, True), legs(15000, False), "--job", "test", "--label", "L")
    if v.get("verdict_code") != "not_enough_runs":
        bad.append("compare: a failed same-name leg let a swap pass under --job: %r" % (v.get("verdict") or v))
    # A run that failed on M and passed on a retry on L is a rerun: not timed, and not read by
    # the runner-set check (its first attempt counts in the routing count).
    before = [_cr(16000 + i, [_J("test", 0, 100 + i, labels=("self-hosted", "L"))]) for i in range(5)]
    after = [_cr(17000 + i, [_J("test", 0, 50 + i, labels=("self-hosted", "L"))]) for i in range(5)]
    after.append(_cr(17005, [_J("test", 0, 50, labels=("self-hosted", "M"), conclusion="failure"),
                             _J("test", 100, 50, labels=("self-hosted", "L"), attempt=2)], attempt=2))
    v, r = _cmp(t, before, after, "--label", "L")
    if not (v.get("verdict_code") or "").startswith("faster"):
        bad.append("compare: a retry on L refused whole runs under --label: %r" % (v.get("verdict") or v))
    # A green rerun whose first attempt stopped at a failed build (test skipped) doesn't refuse
    # whole runs over build and test.
    def bt(rid, secs, attempt=1):
        jobs = [_J("build", 0, 10, labels=("ubuntu-latest",)), _J("test", 10, secs, labels=("macos-latest",))]
        return _cr(rid, jobs)
    before = [bt(18000 + i, 100 + i) for i in range(6)]
    after = [bt(19000 + i, 50 + i) for i in range(6)]
    after.append(_cr(19006, [_J("build", 0, 10, labels=("ubuntu-latest",), conclusion="failure"),
                             _J("build", 100, 10, labels=("ubuntu-latest",), attempt=2),
                             _J("test", 110, 50, labels=("macos-latest",), attempt=2)], attempt=2))
    v, r = _cmp(t, before, after)
    if not (v.get("verdict_code") or "").startswith("faster"):
        bad.append("compare: a rerun with a partial first attempt refused whole runs: %r" % (v.get("verdict") or v))
    # A job cancelled while it waited (a start time, no runner) says nothing about runners.
    before = [_cr(20000 + i, [_J("test", 0, 100 + i, labels=("ubuntu-latest",), group=1)]) for i in range(6)]
    gone = _cr(20006, [_J("test", 0, 1, labels=("ubuntu-latest",), conclusion="cancelled")], conclusion="cancelled")
    gone["jobs"][0]["runner_name"] = None
    after = [_cr(21000 + i, [_J("test", 0, 50 + i, labels=("ubuntu-latest",), group=1)]) for i in range(6)]
    for flags in ((), ("--job", "test")):
        v, r = _cmp(t, before + [gone], after, *flags)
        if not (v.get("verdict_code") or "").startswith("faster"):
            bad.append("compare: a job cancelled before it got a runner refused %s: %r" % (flags, v.get("verdict") or v))
    # --ran with the named job present but never timable: not enough runs, not "no run ran it".
    two = lambda rid: _cr(rid, [_J("test", 0, 100), _J("test", 0, 90)])
    v, r = _cmp(t, [two(22000 + i) for i in range(5)], [two(23000 + i) for i in range(5)], "--ran", "test", "--job", "test")
    if v.get("verdict_code") != "not_enough_runs":
        bad.append("compare --ran: a present but ambiguous job should be not enough runs: %r" % (v.get("verdict") or v))
    # One legacy row on another branch doesn't switch off the group check for --base main.
    legacy = _cr(7999, [_J("test", 0, 50, labels=("self-hosted",))], base="release", groups=False)
    v, r = _cmp(t, grouped(7000, 25) + [legacy], grouped(8000, 5), "--label", "self-hosted", "--base", "main")
    if "error" not in v or "runner group" not in r.stderr:
        bad.append("compare #12: a legacy row elsewhere hid a group swap: %r" % v.get("verdict"))
    # Routing: pushes that first reached test on a retry count as off the runner.
    def retried(base_id, after):
        # Before: the fast pushes ran test on L, then a later job failed and was retried.
        # After: the slow pushes' build failed first, so they reached test only on the retry.
        rows = []
        for i in range(20):
            fast = i < 10
            secs = 10 if fast else 100
            if not after and fast:
                rows.append(_cr(base_id + i, [_J("test", 0, secs, labels=("self-hosted", "L")),
                                              _J("deploy", 20, 5, labels=("self-hosted", "L"), conclusion="failure"),
                                              _J("deploy", 50, 5, labels=("self-hosted", "L"), attempt=2)], attempt=2))
            elif after and not fast:
                rows.append(_cr(base_id + i, [_J("build", 0, 5, labels=("self-hosted", "L"), conclusion="failure"),
                                              _J("build", 50, 5, labels=("self-hosted", "L"), attempt=2),
                                              _J("test", 60, secs, labels=("self-hosted", "L"), attempt=2)], attempt=2))
            else:
                rows.append(_cr(base_id + i, [_J("test", 0, secs, labels=("self-hosted", "L"))]))
        return rows
    v, r = _cmp(t, retried(24000, False), retried(25000, True), "--job", "test", "--label", "L")
    if (v.get("verdict_code") != "selected_runs_descriptive" or "_routing_changed" not in (v.get("reading_code") or "")
            or v.get("omitted_passing_jobs") != [10, 10] or v.get("off_runner_before") != [0, 20]
            or v.get("off_runner_after") != [10, 20]):
        bad.append("compare #39: pushes first reaching test on a retry weren't counted: %r %r"
                   % (v.get("verdict") or v, (v.get("off_runner_before"), v.get("off_runner_after"))))
    # Routing the other way (more runs on L after), and a matrix with a leg on L in every run.
    v, r = _cmp(t, routed(26000, 25, 100), routed(27000, 2, 50), "--job", "test", "--label", "fast")
    if "_routing_changed" not in (v.get("verdict_code") or ""):
        bad.append("compare #39: more runs reaching the runner after wasn't qualified: %r" % (v.get("verdict") or v))
    mat = lambda base_id, secs: [_cr(base_id + i, [_J("test", 0, secs + i, labels=("self-hosted", "fast")),
                                                  _J("test", 0, 300, labels=("self-hosted", "slow"))]) for i in range(6)]
    v, r = _cmp(t, mat(28000, 100), mat(29000, 50), "--job", "test", "--label", "fast")
    if v.get("off_runner_before") != [0, 6] or not (v.get("verdict_code") or "").startswith("faster"):
        bad.append("compare #39: a matrix leg on the runner in every run counted as off it: %r %r"
                   % (v.get("off_runner_before"), v.get("verdict")))
    # Round 2. A pool where test fails and passes on a retry: fast pushes there before, slow
    # after. The reruns' first attempts show test on two pools: refused.
    def pool_retry(base_id, exp_fast):
        rows = []
        for i in range(24):
            fast = i < 12
            secs = 10 if fast else 100
            if fast == exp_fast:
                rows.append(_cr(base_id + i, [_J("test", 0, secs, labels=("self-hosted", "exp"), conclusion="failure"),
                                              _J("test", 200, secs, labels=("self-hosted", "exp"), attempt=2)], attempt=2))
            else:
                rows.append(_cr(base_id + i, [_J("test", 0, secs, labels=("self-hosted", "std"))]))
        return rows
    for flags in (("--label", "self-hosted"), ("--job", "test", "--label", "self-hosted")):
        v, r = _cmp(t, pool_retry(30000, True), pool_retry(31000, False), *flags)
        if "error" not in v:
            bad.append("compare: a pool reached through reruns hid a swap under %s: %r" % (flags, v.get("verdict")))
    # Jobs cancelled in the queue never got a runner: they aren't routing evidence either way.
    def queued(base_id, after):
        rows = [_cr(base_id + i, [_J("test", 0, 100 if i < 25 else 10,
                                     labels=("self-hosted", "M" if after and i < 25 else "L"))]) for i in range(30)]
        for i in range(25):
            c = _cr(base_id + 100 + i, [_J("test", 0, 1, labels=("self-hosted", "L"), conclusion="cancelled")],
                    conclusion="cancelled")
            if not after:
                c["jobs"][0]["runner_name"] = None
            rows.append(c)
        return rows
    v, r = _cmp(t, queued(32000, False), queued(33000, True), "--job", "test", "--label", "L")
    if "_routing_changed" not in (v.get("verdict_code") or ""):
        bad.append("compare: cancellations in the queue masked a move off the runner: %r %r"
                   % (v.get("verdict"), (v.get("off_runner_before"), v.get("off_runner_after"))))
    calm = lambda base_id, n_q, secs: ([_cr(base_id + i, [_J("test", 0, secs + i % 3, labels=("ubuntu-latest",))])
                                        for i in range(20)]
                                       + [_cr(base_id + 100 + i, [_J("test", 0, 1, labels=("ubuntu-latest",),
                                                                     conclusion="cancelled")], conclusion="cancelled")
                                          for i in range(n_q)])
    b_, a_ = calm(34000, 1, 100), calm(35000, 8, 50)
    for x in b_ + a_:
        if x["conclusion"] == "cancelled":
            x["jobs"][0]["runner_name"] = None
    v, r = _cmp(t, b_, a_, "--job", "test", "--label", "ubuntu-latest")
    if "_routing_changed" in (v.get("verdict_code") or ""):
        bad.append("compare: jobs cancelled in the queue counted as run elsewhere: %r" % v.get("verdict"))
    # --end: only the timed job says where it ran; build on L in every run stands in for nothing.
    def ended(base_id, l_slow):
        rows = []
        for i in range(20):
            slow = i < 15
            rows.append(_cr(base_id + i, [_J("build", 0, 5, labels=("self-hosted", "L")),
                                          _J("test", 5, 90 if slow else 10,
                                             labels=("self-hosted", "L" if slow == l_slow else "X"))]))
        return rows
    v, r = _cmp(t, ended(36000, True), ended(37000, False), "--job", "test", "--end", "--label", "L")
    if "_routing_changed" not in (v.get("reading_code") or ""):
        bad.append("compare --end: a sibling on the runner hid the timed job moving off it: %r %r"
                   % (v.get("reading_code"), (v.get("off_runner_before"), v.get("off_runner_after"))))
    # One row with no saved group doesn't hide the groups the others show.
    mixed_b = grouped(38000, 25)
    del mixed_b[0]["jobs"][0]["runner_group_id"]
    v, r = _cmp(t, mixed_b, [_cr(39000 + i, [_J("test", 0, 30, labels=("self-hosted",), group=2)]) for i in range(30)],
                "--label", "self-hosted")
    # (Groups count only when every job read has a known one: here one doesn't, so labels
    # alone, and the output says groups weren't compared.)
    if not (v.get("verdict_code") or "").startswith("faster") or v.get("runner_groups_checked") is not False:
        bad.append("compare #12: one row without a group should compare labels alone, and say so: %r"
                   % (v.get("verdict") or v))
    # Round 3. Whole runs: a canary failing in group 2 (same labels), on the fast pushes
    # before and the slow after; the runner sets differ by group.
    def canary_group(base_id, fast_canary):
        rows = []
        for i in range(24):
            fast = i < 12
            jobs = [_J("test", 0, 10 if fast else 100, labels=("self-hosted", "L"), group=1)]
            if fast == fast_canary:
                jobs.append(_J("canary", 0, 5, labels=("self-hosted", "L"), group=2, conclusion="failure"))
            rows.append(_cr(base_id + i, jobs))
        return rows
    v, r = _cmp(t, canary_group(40000, True), canary_group(41000, False), "--label", "L")
    if "error" not in v or "different sets of runners" not in r.stderr:
        bad.append("compare: runner groups of differently named jobs were lost for whole runs: %r" % (v.get("verdict") or r.stderr))
    # A group change seen only on failed runs, without --label: refused, as for labels.
    def failed_groups(base_id, fail_fast, fail_group):
        rows = []
        for i in range(24):
            fast = i < 12
            if fast == fail_fast:
                rows.append(_cr(base_id + i, [_J("test", 0, 5, labels=("self-hosted", "L"), group=fail_group,
                                                 conclusion="failure")], conclusion="failure"))
            else:
                rows.append(_cr(base_id + i, [_J("test", 0, 10 if fast else 100, labels=("self-hosted", "L"), group=1)]))
        return rows
    v, r = _cmp(t, failed_groups(42000, True, 2), failed_groups(43000, False, 3), "--job", "test")
    if "error" not in v or "runner group 2" not in r.stderr:
        bad.append("compare: a group change on failed runs passed without --label: %r" % (v.get("verdict") or r.stderr))
    # --end --label L: a rerun that first failed on M and was retried on L (after) or M
    # (before) is the routing count's, not a refusal.
    def end_retry(base_id, retry_on):
        rows = [_cr(base_id + i, [_J("build", 0, 5, labels=("L",)), _J("test", 5, (100 if retry_on == "M" else 50) + i,
                                                                      labels=("L",))]) for i in range(6)]
        rows.append(_cr(base_id + 6, [_J("build", 0, 5, labels=("L",)),
                                      _J("test", 5, 50, labels=("M",), conclusion="failure"),
                                      _J("test", 100, 50, labels=(retry_on,), attempt=2)], attempt=2))
        return rows
    v, r = _cmp(t, end_retry(44000, "M"), end_retry(45000, "L"), "--job", "test", "--end", "--label", "L")
    if v.get("verdict_code") != "end_descriptive":
        bad.append("compare --end: a retry on L refused: %r" % (v.get("verdict") or v))
    # A job that moved wholly from group 0 to group 7 is refused (0 is a group id).
    v, r = _cmp(t, [_cr(46000 + i, [_J("test", 0, 100 + i, labels=("L",), group=0)]) for i in range(6)],
                [_cr(47000 + i, [_J("test", 0, 50 + i, labels=("L",), group=7)]) for i in range(6)], "--label", "L")
    if "error" not in v or "L (runner group 0), first in run 46000 before and L (runner group 7), first in run 47000 after" not in r.stderr:
        bad.append("compare #12: a move from group 0 to group 7 passed: %r" % (v.get("verdict") or r.stderr))
    # Round 4. A canary on another pool fails and is retried there: the reruns' first attempts
    # show the extra pool, on the fast pushes before and the slow after. Refused.
    def canary_rerun(base_id, fast_canary):
        rows = []
        for i in range(24):
            fast = i < 12
            secs = 10 if fast else 100
            if fast == fast_canary:
                rows.append(_cr(base_id + i, [_J("test", 0, secs, labels=("self-hosted", "std")),
                                              _J("canary", 0, 5, labels=("self-hosted", "exp"), conclusion="failure"),
                                              _J("test", 200, secs, labels=("self-hosted", "std"), attempt=2),
                                              _J("canary", 200, 5, labels=("self-hosted", "exp"), attempt=2)], attempt=2))
            else:
                rows.append(_cr(base_id + i, [_J("test", 0, secs, labels=("self-hosted", "std"))]))
        return rows
    v, r = _cmp(t, canary_rerun(48000, True), canary_rerun(49000, False), "--label", "self-hosted")
    if "error" not in v:
        bad.append("compare: a pool seen only in reruns' first attempts passed for whole runs: %r" % v.get("verdict"))
    # One null group id is unknown, not another runner.
    b_ = [_cr(50000 + i, [_J("test", 0, 100 + i, labels=("L",), group=1)]) for i in range(6)]
    a_ = [_cr(51000 + i, [_J("test", 0, 50 + i, labels=("L",), group=None if i == 0 else 1)]) for i in range(6)]
    v, r = _cmp(t, b_, a_, "--label", "L")
    if not (v.get("verdict_code") or "").startswith("faster"):
        bad.append("compare: one null runner group refused whole runs: %r" % (v.get("verdict") or v))
    # --end without --label: a helper always on M doesn't hide test moving to M on failed runs.
    def helper(base_id, fail_fast, after=False):
        rows = []
        for i in range(24):
            fast = i < 12
            if fast == fail_fast:
                rows.append(_cr(base_id + i, [_J("helper", 0, 5, labels=("M",)),
                                              _J("test", 5, 5, labels=("L" if after else "M",), conclusion="failure")], conclusion="failure"))
            else:
                rows.append(_cr(base_id + i, [_J("helper", 0, 5, labels=("M",)),
                                              _J("test", 5, 10 if fast else 100, labels=("L",))]))
        return rows
    v, r = _cmp(t, helper(52000, True), helper(53000, False, True), "--job", "test", "--end")
    if "error" not in v:
        bad.append("compare --end: a helper's runner hid the timed job's change: %r" % v.get("verdict"))
    # --end --label L: an earlier same-name job moving from M to N is refused.
    def earlier(base_id, pool, secs):
        return [_cr(base_id + i, [_J("helper-m", 0, 1, labels=("M",)), _J("helper-n", 0, 1, labels=("N",)),
                                  _J("test", 1, secs, labels=(pool,)), _J("test", 1 + secs, 10, labels=("L",))])
                for i in range(6)]
    v, r = _cmp(t, earlier(54000, "M", 90), earlier(55000, "N", 5), "--job", "test", "--end", "--label", "L")
    if "error" not in v:
        bad.append("compare --end --label: an earlier same-name job's move passed: %r" % (v.get("reading") or v.get("verdict")))
    # An older before file (no group fields) against a newer after file: labels alone, a verdict,
    # and the note.
    old_b = [_cr(56000 + i, [_J("build", 0, 5, labels=("ubuntu-latest",)), _J("test", 5, 100 + i, labels=("macos-latest",))],
                 groups=False) for i in range(6)]
    new_a = [_cr(57000 + i, [_J("build", 0, 5, labels=("ubuntu-latest",), group=0),
                             _J("test", 5, 50 + i, labels=("macos-latest",), group=0)]) for i in range(6)]
    v, r = _cmp(t, old_b, new_a)
    text = run([M, "compare", "--before", t + "/b", "--after", t + "/a"]).stdout
    if not (v.get("verdict_code") or "").startswith("faster") or "runner groups: not compared" not in text:
        bad.append("compare: an older before file refused, or no note: %r\n%s" % (v.get("verdict") or v, text))
    # Round 6. Jobs cancelled in the queue still show which runner the push asked for: fast
    # pushes asked for M before, slow ones for N after. Refused, as before.
    def asked(base_id, fast_pool):
        rows = []
        for i in range(24):
            fast = i < 12
            if fast == (fast_pool == "M"):
                c = _cr(base_id + i, [_J("test", 0, 1, labels=(fast_pool,), conclusion="cancelled")], conclusion="cancelled")
                c["jobs"][0]["runner_name"] = None
                rows.append(c)
            else:
                rows.append(_cr(base_id + i, [_J("test", 0, 10 if fast else 100, labels=("L",))]))
        return rows
    v, r = _cmp(t, asked(60000, "M"), asked(61000, "N"), "--job", "test")
    if "error" not in v:
        bad.append("compare: the runners queued jobs asked for were ignored: %r" % v.get("verdict"))
    # Two jobs named test (ambiguous to time) still count in the --end job-set check.
    def twin(base_id, fast_twin):
        return [_cr(base_id + i, [_J("test", 0, 10 if i < 12 else 100, labels=("L",))]
                    + ([_J("test", 0, 10 if i < 12 else 100, labels=("L",))] if (i < 12) == fast_twin else []))
                for i in range(24)]
    v, r = _cmp(t, twin(62000, True), twin(63000, False), "--job", "test", "--end", "--label", "L")
    if "error" not in v:
        bad.append("compare --end: runs left out as ambiguous dropped out of the job-set check: %r" % v.get("reading"))
    # One unknown group: groups aren't compared, so a known group seen only before refuses nothing.
    b_ = [_cr(64000 + i, [_J("test", 0, 100 + i, labels=("L",), group=1)]) for i in range(6)]
    b_.append(_cr(64006, [_J("test", 0, 5, labels=("L",), group=2, conclusion="failure")], conclusion="failure"))
    a_ = [_cr(65000 + i, [_J("test", 0, 50 + i, labels=("L",), group=1)]) for i in range(6)]
    a_.append(_cr(65006, [_J("test", 0, 5, labels=("L",), group=None, conclusion="failure")], conclusion="failure"))
    v, r = _cmp(t, b_, a_, "--job", "test")
    if not (v.get("verdict_code") or "").startswith("faster"):
        bad.append("compare: one unknown group made a group change: %r" % (v.get("verdict") or v))
    # --ran gate: a gate cancelled in the queue never ran, so its run isn't in the workload.
    def gated(base_id, off):
        rows = [_cr(base_id + i, [_J("gate", 0, 1, labels=("L",)), _J("test", 1, 100 - 50 * (off == "M") + i, labels=("L",))])
                for i in range(6)]
        for i in range(12):
            g = _J("gate", 0, 1, labels=("L",), conclusion="cancelled")
            x = _cr(base_id + 100 + i, [g, _J("test", 1, 5, labels=(off,))])
            x["jobs"][0]["runner_name"] = None
            rows.append(x)
        return rows
    v, r = _cmp(t, gated(66000, "L"), gated(67000, "M"), "--ran", "gate", "--job", "test", "--label", "L")
    if "_routing_changed" in (v.get("reading_code") or ""):
        bad.append("compare --ran: runs outside the workload moved the routing count: %r %r"
                   % (v.get("off_runner_before"), v.get("off_runner_after")))
    # Round 7. --ran gate: pushes whose gate was cancelled in the queue are no part of the
    # workload, timed or checked.
    def gate_q(base_id, q_secs, fail_pool):
        rows = [_cr(base_id + i, [_J("gate", 0, 1, labels=("L",)), _J("test", 1, 70, labels=("L",))]) for i in range(6)]
        for i in range(12):
            x = _cr(base_id + 100 + i, [_J("gate", 0, 1, labels=("L",), conclusion="cancelled"), _J("test", 1, q_secs, labels=("L",))])
            x["jobs"][0]["runner_name"] = None
            rows.append(x)
        x = _cr(base_id + 200, [_J("gate", 0, 1, labels=("L",), conclusion="cancelled"),
                                _J("test", 1, 5, labels=(fail_pool,), conclusion="failure")], conclusion="failure")
        x["jobs"][0]["runner_name"] = None
        rows.append(x)
        return rows
    v, r = _cmp(t, gate_q(68000, 100, "M"), gate_q(69000, 10, "N"), "--ran", "gate", "--job", "test")
    if (v.get("reading_code") or "").startswith("faster"):
        bad.append("compare --ran: pushes outside the workload were timed: %r" % v.get("reading"))
    # A canary that asked for L and was cancelled before getting a runner adds no runner set.
    def q_canary(base_id, secs):
        rows = [_cr(base_id + i, [_J("test", 0, secs + i, labels=("L",), group=1),
                                  _J("canary", 0, 1, labels=("L",), group=1)]) for i in range(6)]
        c = _cr(base_id + 6, [_J("test", 0, secs, labels=("L",), group=1), _J("canary", 0, 1, labels=("L",), conclusion="cancelled")])
        c["jobs"][1]["runner_name"] = None
        return rows + [c]
    v, r = _cmp(t, q_canary(70000, 100), q_canary(71000, 50), "--label", "L")
    if not (v.get("verdict_code") or "").startswith("faster"):
        bad.append("compare: a canary cancelled in the queue made a runner set: %r" % (v.get("verdict") or v))
    # A job with no labels that ran in group 1 before and group 2 after: refused.
    v, r = _cmp(t, [_cr(72000 + i, [_J("test", 0, 100 + i, labels=(), group=1)]) for i in range(6)],
                [_cr(73000 + i, [_J("test", 0, 10 + i, labels=(), group=2)]) for i in range(6)], "--job", "test")
    if "error" not in v:
        bad.append("compare #12: a label-less job's group change passed: %r" % v.get("verdict"))
    # Round 8. Neutral runs still show which runner pushes asked for.
    def neutral(base_id, n_pool):
        return [_cr(base_id + i, [_J("test", 0, 10 if i < 12 else 100, labels=((n_pool,) if (i < 12) == (n_pool == "M") else ("L",)),
                                     conclusion="neutral" if (i < 12) == (n_pool == "M") else "success")],
                    conclusion="neutral" if (i < 12) == (n_pool == "M") else "success") for i in range(24)]
    v, r = _cmp(t, neutral(74000, "M"), neutral(75000, "N"), "--job", "test")
    if "error" not in v:
        bad.append("compare: neutral runs' runners were ignored: %r" % v.get("verdict"))
    # --ran gate: failures counted among the runs where gate got a runner, not where it was queued.
    def gate_fail(base_id, after):
        rows = []
        for i in range(24):
            kind = "fast" if i < 6 else "slow" if i < 12 else "fail"
            got = (kind == "slow") if not after else kind in ("fast", "fail")
            g = _J("gate", 0, 1, labels=("L",), conclusion="success" if got else "cancelled")
            x = _cr(base_id + i, [g, _J("test", 1, 10 if kind == "fast" else 100, labels=("L",),
                                        conclusion="failure" if kind == "fail" else "success")],
                    conclusion="failure" if kind == "fail" else "success")
            if not got:
                x["jobs"][0]["runner_name"] = None
            rows.append(x)
        return rows
    v, r = _cmp(t, gate_fail(76000, False), gate_fail(77000, True), "--ran", "gate", "--job", "test")
    if v.get("verdict_code") != "not_valid":
        bad.append("compare --ran: a rise in failures where the job ran was hidden: %r %r"
                   % (v.get("verdict") or v, (v.get("failed_before_job"), v.get("failed_after_job"))))
    # --ran gate: a rerun whose retried gate was cancelled in the queue still shows the pool its
    # first attempt used.
    def gate_retry(base_id, fast_spare):
        rows = []
        for i in range(24):
            fast = i < 12
            secs = 10 if fast else 100
            if fast == fast_spare:
                g2 = _J("gate", 150, 1, labels=("self-hosted", "std"), conclusion="cancelled", attempt=2)
                x = _cr(base_id + i, [_J("gate", 0, 1, labels=("self-hosted", "std")),
                                      _J("test", 1, secs, labels=("self-hosted", "spare"), conclusion="failure"),
                                      g2, _J("test", 200, secs, labels=("self-hosted", "spare"), attempt=2)], attempt=2)
                x["jobs"][2]["runner_name"] = None
            else:
                x = _cr(base_id + i, [_J("gate", 0, 1, labels=("self-hosted", "std")),
                                      _J("test", 1, secs, labels=("self-hosted", "std"))])
            rows.append(x)
        return rows
    v, r = _cmp(t, gate_retry(78000, True), gate_retry(79000, False), "--ran", "gate", "--job", "test", "--label", "self-hosted")
    if "error" not in v:
        bad.append("compare --ran: a queued gate on a retry hid the pool: %r" % (v.get("reading") or v.get("verdict")))
    # Round 9. Fail-fast cancels test (b) while it waits, on six new failures after: the runs
    # where it asked for a runner fail more after, so not valid, as before.
    def failfast(base_id, n_ff, n_docs):
        rows = [_cr(base_id + i, [_J("test (a)", 0, 50, labels=("L",)), _J("test (b)", 0, (100 if base_id < 81000 else 50) + i % 3, labels=("L",))])
                for i in range(20)]
        rows += [_cr(base_id + 100 + i, [_J("docs", 0, 5, labels=("L",), conclusion="failure")], conclusion="failure")
                 for i in range(n_docs)]
        for i in range(n_ff):
            x = _cr(base_id + 200 + i, [_J("test (a)", 0, 5, labels=("L",), conclusion="failure"),
                                        _J("test (b)", 0, 1, labels=("L",), conclusion="cancelled")], conclusion="failure")
            x["jobs"][1]["runner_name"] = None
            rows.append(x)
        return rows
    v, r = _cmp(t, failfast(80000, 0, 10), failfast(81000, 6, 4), "--job", "test (b)")
    if v.get("verdict_code") != "not_valid":
        bad.append("compare: failures that cancelled the job in the queue left its workload: %r" % (v.get("verdict") or v))
    # Round 10. A first attempt that made no jobs ran nothing on L: off the runner.
    def jobless(base_id, after):
        rows = []
        for i in range(24):
            fast = i < 12
            secs = 10 if fast else 100
            if (not after and fast):
                rows.append(_cr(base_id + i, [_J("test", 0, secs, labels=("L",), conclusion="failure"),
                                              _J("test", 200, secs, labels=("L",), attempt=2)], attempt=2))
            elif after and not fast:
                rows.append(_cr(base_id + i, [_J("test", 200, secs, labels=("L",), attempt=2)], attempt=2))
            else:
                rows.append(_cr(base_id + i, [_J("test", 0, secs, labels=("L",))]))
        return rows
    v, r = _cmp(t, jobless(82000, False), jobless(83000, True), "--job", "test", "--label", "L")
    # The failed first executions before are not missing clean passes.
    # The jobs delayed until the second attempt after are. Keep the
    # routing warning on the reading beneath the descriptive verdict.
    if (v.get("verdict_code") != "selected_runs_descriptive" or "_routing_changed" not in (v.get("reading_code") or "")
            or v.get("omitted_passing_jobs") != [0, 12] or v.get("off_runner_before") != [0, 24]
            or v.get("off_runner_after") != [12, 24]):
        bad.append("compare: a jobless first attempt counted as on the runner: %r %r"
                   % (v.get("verdict"), (v.get("off_runner_before"), v.get("off_runner_after"))))
    # Without --label, the refusal names the run that showed the other runner.
    b_ = [_cr(84000 + i, [_J("test", 0, 100 + i)]) for i in range(5)]
    a_ = [_cr(85000 + i, [_J("test", 0, 50 + i)]) for i in range(5)]
    a_.append(_cr(85205, [_J("test", 0, 60, conclusion="failure"),
                          _J("test", 100, 60, labels=("self-hosted", "spare"), attempt=2)], attempt=2))
    v, r = _cmp(t, b_, a_, "--job", "test")
    if "error" not in v or "run 85205, a rerun" not in r.stderr:
        bad.append("compare: the label refusal didn't name the run: %r" % (r.stderr or v))
    # Round 12. --cache hit doesn't hide a runner seen only on cache misses.
    hits = {}
    def cached(base_id, after):
        rows = []
        for i in range(32):
            fast = i < 24
            hits[str(base_id + i)] = "hit" if (not fast or after) else "miss"
            rows.append(_cr(base_id + i, [_J("test", 0, 10 if fast else 100, labels=("L" if (not fast or after) else "M",))]))
        return rows
    b_, a_ = cached(86000, False), cached(87000, True)
    open(t + "/cache.json", "w").write(json.dumps(hits))
    v, r = _cmp(t, b_, a_, "--job", "test", "--cache", "hit", "--cache-state", t + "/cache.json")
    if "error" not in v:
        bad.append("compare --cache: a runner seen only on misses was hidden: %r" % v.get("verdict"))
    # Routing within the selected cache state: hits reach L slow before and fast after, misses
    # the other way; pooled, the counts match.
    hits2 = {}
    def routed_cache(base_id, after):
        rows = []
        for i in range(60):
            hit = i < 30
            slow = (i % 30) < 25
            on_l = (slow != after) if hit else (slow == after)
            hits2[str(base_id + i)] = "hit" if hit else "miss"
            rows.append(_cr(base_id + i, [_J("test", 0, 100 if slow else 10, labels=("L" if on_l else "M",))]))
        return rows
    b_, a_ = routed_cache(88000, False), routed_cache(89000, True)
    open(t + "/cache2.json", "w").write(json.dumps(hits2))
    v, r = _cmp(t, b_, a_, "--job", "test", "--label", "L", "--cache", "hit", "--cache-state", t + "/cache2.json")
    if "_routing_changed" not in (v.get("verdict_code") or ""):
        bad.append("compare --cache: routing among the selected cache state was pooled away: %r %r"
                   % (v.get("verdict"), (v.get("off_runner_before"), v.get("off_runner_after"))))
    # Routing that also moved pushes from misses to hits: counted over every state too.
    hits3 = {}
    def moved_state(base_id, after):
        rows = []
        for i in range(32):
            fast = i < 24
            hits3[str(base_id + i)] = "hit" if (after or not fast) else "miss"
            rows.append(_cr(base_id + i, [_J("test", 0, 10 if fast else 100, labels=("L" if (after or not fast) else "M",))]))
        return rows
    b_, a_ = moved_state(90000, False), moved_state(91000, True)
    open(t + "/cache3.json", "w").write(json.dumps(hits3))
    v, r = _cmp(t, b_, a_, "--job", "test", "--label", "L", "--cache", "hit", "--cache-state", t + "/cache3.json")
    if "_routing_changed" not in (v.get("verdict_code") or ""):
        bad.append("compare --cache: a move onto the runner that changed cache state wasn't counted: %r" % v.get("verdict"))
    # --ran test: requests the queue cancelled still show the runner the pushes were sent to.
    def ran_q(base_id, q_pool):
        rows = []
        for i in range(24):
            fast = i < 12
            if fast == (q_pool == "M"):
                c = _cr(base_id + i, [_J("test", 0, 1, labels=(q_pool,), conclusion="cancelled")], conclusion="cancelled")
                c["jobs"][0]["runner_name"] = None
                rows.append(c)
            else:
                rows.append(_cr(base_id + i, [_J("test", 0, 10 if fast else 100, labels=("L",))]))
        return rows
    v, r = _cmp(t, ran_q(92000, "M"), ran_q(93000, "N"), "--ran", "test", "--job", "test")
    if "error" not in v:
        bad.append("compare --ran: queued requests' runners were dropped: %r" % (v.get("reading") or v.get("verdict")))
    # #35: a run with two jobs named test is left out of the job sets as of the timings.
    before = [_cr(12000 + i, [_J("test", 0, 100 + i)]) for i in range(5)]
    before.append(_cr(12005, [_J("test", 0, 100), _J("test", 0, 120)]))
    after = [_cr(13000 + i, [_J("test", 0, 50 + i)]) for i in range(5)]
    v, r = _cmp(t, before, after, "--job", "test")
    if sum(x["runs"] for x in v.get("job_sets", {}).get("before", [])) != v.get("before_runs") \
            or v.get("before_runs") != 5 or not any("can't tell which" in x[2] for x in v.get("excluded", [])):
        bad.append("compare #35: job_sets and timings count different runs: %r %r" % (v.get("job_sets"), v.get("before_runs")))


# split: workflows by file (#7), pull_request_target (#14), mixed headline groups (#23),
# steps clipped to their job and overlap by how much (#35).
def _split(t, rows, *flags):
    open(t + "/runs.jsonl", "w").write("".join(json.dumps(x) + "\n" for x in rows))
    r = run([M, "split", "--in", t + "/runs.jsonl"] + list(flags))
    return r


with tempfile.TemporaryDirectory() as t:
    def cost_window(first):
        ok = [_cr(first + i, [_J("started", 0, secs, labels=("active",))])
              for i, secs in enumerate((30, 60, 90, 240, 300))]
        stopped = _cr(first + 5, [_J("queued", 0, 600, labels=("busy",), conclusion="cancelled"),
                                  _J("started", 0, 90, labels=("active",), conclusion="cancelled")], conclusion="cancelled")
        stopped["jobs"][0]["runner_name"] = None
        return ok + [stopped]
    before, after = cost_window(41), cost_window(51)
    cancelled = before[-1]
    queued = cancelled["jobs"][0]
    got = json.loads(_split(t, [cancelled], "--json").stdout or "{}")
    if (got.get("cancelled_runs") != 1 or got.get("runner_minutes", {}).get("cancelled") != 2
            or got.get("runner_seconds_by_label") != {"active": 90}):
        bad.append("split: a cancellation in the queue was billed, or one on a runner was lost")
    v, _ = _cmp(t, before, after)
    if v.get("runner_minutes_median_before") != 2 or v.get("runner_minutes_exact_median_before") != 1.5:
        bad.append("compare: queue-only time changed the median runner cost")
    # An older record without the field, or a step that actually started, isn't evidence of queue-only time.
    del queued["runner_name"]
    if mm.run_minutes(cancelled) != 12:
        bad.append("run_minutes: a missing runner field was taken for an unassigned runner")
    queued.update(runner_name="", steps=[{"started_at": queued["started_at"], "conclusion": "success"}])
    if mm.run_minutes(cancelled) != 12:
        bad.append("run_minutes: a step that ran without a recorded runner name wasn't counted")


with tempfile.TemporaryDirectory() as t:
    # #7: a.yml and b.yml are both named CI; b fails. With a passing Lint, the commit didn't pass.
    rows = []
    for k, (path, name, ok) in enumerate((("a.yml", "CI", True), ("b.yml", "CI", False), ("lint.yml", "Lint", True))):
        x = _run(k, [_job("test", 100 * k, 100 * k + 1, 100 * k + 60, conclusion="success" if ok else "failure")],
                 100 * k, name=name)
        x.update(path=".github/workflows/" + path, conclusion="success" if ok else "failure",
                 head_sha="%040d" % 7, pull_requests=[7], head_branch="b7")
        rows.append(x)
    got = json.loads(_split(t, rows, "--json").stdout or "{}")
    if got.get("wait_all_workflows_commits") != 0 or len(got.get("workflows") or []) != 3:
        bad.append("split #7: two files named CI, one failing, counted as a passing commit: %r %r"
                   % (got.get("wait_all_workflows_commits"), got.get("workflows")))
    # #7: a commit with a run that names no workflow file is left out, not counted as two workflows.
    rows2 = copy.deepcopy(rows[:1]) + copy.deepcopy(rows[:1])
    rows2[1].update(id=rows2[1]["id"] + 50, created_at=_at(3600), run_started_at=_at(3600))
    del rows2[1]["path"]
    got = json.loads(_split(t, rows2, "--json").stdout or "{}")
    if got.get("wait_all_workflows_commits") != 0 or got.get("wait_all_workflows_unplaced_commits") != 1 \
            or len(got.get("workflows") or []) != 1 or "1 commit left out" not in _split(t, rows2).stdout:
        bad.append("split #7: a run with no workflow file made a second workflow: %r %r"
                   % (got.get("wait_all_workflows_commits"), got.get("wait_all_workflows_unplaced_commits")))
    # ... unless its workflow id was saved: then that is its workflow.
    rows_id = copy.deepcopy(rows2)
    rows_id[0]["workflow_id"], rows_id[1]["workflow_id"] = 17, 35
    rows_id[1]["name"] = "Lint"
    legacy = copy.deepcopy(rows_id[1])
    legacy.update(id=legacy["id"] + 700, path=".github/workflows/legacy.yml", conclusion="failure",
                  head_sha="%040d" % 998, pull_requests=[998])
    del legacy["workflow_id"]
    got = json.loads(_split(t, rows_id + [legacy], "--json").stdout or "{}")
    if got.get("wait_all_workflows_commits") != 1 or got.get("wait_all_workflows_unplaced_commits") != 0 \
            or len(got.get("workflows") or []) != 3:  # CI, Lint (id 35) and the older legacy.yml
        bad.append("split #7: a run with its workflow id but no file wasn't placed: %r %r"
                   % (got.get("wait_all_workflows_commits"), got.get("wait_all_workflows_unplaced_commits")))
    # ... and one 48 hours later, outside the commit's window, changes nothing.
    rows3 = [rows[0], rows[2]] + copy.deepcopy(rows2[1:])
    rows3[-1].update(created_at=_at(200 + 48 * 3600), run_started_at=_at(200 + 48 * 3600))
    got = json.loads(_split(t, rows3, "--json").stdout or "{}")
    if got.get("wait_all_workflows_commits") != 1 or got.get("wait_all_workflows_unplaced_commits") != 0:
        bad.append("split #7: a run with no file outside the commit's window left the commit out: %r %r"
                   % (got.get("wait_all_workflows_commits"), got.get("wait_all_workflows_unplaced_commits")))
    # #14: a run with no pull-request number (a fork's, or a closed pull request's) is keyed by
    # repository and branch, and counted, with the note in the output.
    def fork_runs(specs):
        out = []
        for i, (prs, base, sha) in enumerate(specs):
            x = _run(i, [_job("test", 3000 * i, 3000 * i + 1, 3000 * i + 60)], 3000 * i)
            x.update(head_repo="fork/r", head_branch="fix", head_sha="%040d" % sha, pull_requests=prs,
                     pull_request_bases=base)
            out.append(x)
        return out
    for specs, want in (((([5], ["main"], 1), ([5], ["main"], 2)), (2, 0)),
                        ((([], ["main"], 1), ([], [], 2)), (2, 2))):
        got = json.loads(_split(t, fork_runs(specs), "--json").stdout or "{}")
        text = _split(t, fork_runs(specs)).stdout
        if (got.get("pr_commits"), got.get("pr_runs_keyed_by_branch")) != want \
                or (want[1] > 0) != ("carried no pull-request number" in text):
            bad.append("split #14: fork runs %r keyed as %r, not %r"
                       % (specs, (got.get("pr_commits"), got.get("pr_runs_keyed_by_branch")), want))
    # --workflow a.yml reads the display name a.yml, as main does, not the file a.yml: reading the
    # file would drop b.yml's failed run main counts (#47 review, Opus and Astra round 16). A
    # renamed workflow is one workflow and one set of jobs.
    rows = []
    for k, (path, name, ok) in enumerate((("a.yml", "CI", True), ("b.yml", "a.yml", False))):
        x = _run(k, [_job("test", 9000 * k, 9000 * k + 1, 9000 * k + 120)], 9000 * k, name=name)
        x.update(path=".github/workflows/" + path, conclusion="success" if ok else "failure")
        rows.append(x)
    got = json.loads(_split(t, rows, "--json", "--workflow", "a.yml").stdout or "{}")
    if (got.get("passed_runs"), got.get("ended_runs")) != (0, 1):
        bad.append("split: --workflow a.yml didn't read the display name a.yml: %r" % ((got.get("passed_runs"), got.get("ended_runs")),))
    # ... and a file name that no run's display name is reads nothing, as on main.
    r_ = _split(t, [dict(x, name="CI") for x in rows], "--json", "--workflow", "a.yml")
    if r_.returncode != 2 or "no runs to read" not in r_.stderr:
        bad.append("split: --workflow by a file name read runs: %s" % r_.stdout[:300])
    rows = [_run(k, [_job("test", 9000 * k, 9000 * k + 1, 9000 * k + 120)], 9000 * k, name=n)
            for k, n in enumerate(("CI", "Checks"))]
    got = json.loads(_split(t, rows, "--json").stdout or "{}")
    if got.get("job_sets") != 1 or got.get("workflows") != ["Checks"]:
        bad.append("split: a renamed workflow made two sets or two workflows: %r %r" % (got.get("job_sets"), got.get("workflows")))
    # Runs saved with no file count under --workflow by their display name, and a missing file
    # doesn't make another set of jobs.
    rows = []
    for k, ok in enumerate((True, False, False)):
        x = _run(k, [_job("test", 9000 * k, 9000 * k + 1, 9000 * k + 60 * (k + 1))], 9000 * k, name="ci.yml")
        x.update(conclusion="success" if ok else "failure")
        if k:
            del x["path"]
        rows.append(x)
    got = json.loads(_split(t, rows, "--json", "--workflow", "ci.yml").stdout or "{}")
    # ... and with the workflow's id saved, they take its file: 1 of 3 passed, as before.
    for x in rows:
        x["workflow_id"] = 42
    got_id = json.loads(_split(t, rows, "--json", "--workflow", "ci.yml").stdout or "{}")
    if (got_id.get("passed_runs"), got_id.get("ended_runs")) != (1, 3) or (got.get("passed_runs"), got.get("ended_runs")) != (1, 3):
        bad.append("split: runs with no file left out under --workflow: %r %r"
                   % ((got.get("passed_runs"), got.get("ended_runs")), (got_id.get("passed_runs"), got_id.get("ended_runs"))))
    rows = [_run(k, [_job("test", 9000 * k, 9000 * k + 1, 9000 * k + 60 + 540 * k)], 9000 * k) for k in range(2)]
    del rows[0]["path"]
    got = json.loads(_split(t, rows, "--json").stdout or "{}")
    lint_fail = _run(5, [_job("lint", 45000, 45001, 45030, conclusion="failure")], 45000, name="Lint")
    lint_fail.update(path=".github/workflows/lint.yml", conclusion="failure")
    got2 = json.loads(_split(t, rows + [lint_fail], "--json").stdout or "{}")
    if got.get("job_sets") != 1 or got2.get("job_sets") != 1:
        bad.append("split: a run with no file, or another workflow's failure, made another set of jobs: %r %r"
                   % (got.get("job_sets"), got2.get("job_sets")))
    # Two workflows told apart only by their saved ids (one with no file) are two sets of jobs.
    rows = [_run(k, [_job("test", 9000 * k, 9000 * k + 1, 9000 * k + (60 if k < 3 else 600))], 9000 * k) for k in range(5)]
    for k, x in enumerate(rows):
        x["workflow_id"] = 17 if k < 3 else 35
        if k >= 3:
            del x["path"]
    got = json.loads(_split(t, rows, "--json").stdout or "{}")
    # An older failed run of ci.yml with no id doesn't make id 35 unplaceable: ci.yml's id is 17.
    old_ci = copy.deepcopy(rows[0])
    old_ci.update(id=old_ci["id"] + 900, conclusion="failure", head_sha="%040d" % 999, pull_requests=[999])
    del old_ci["workflow_id"]
    got2 = json.loads(_split(t, rows + [old_ci], "--json").stdout or "{}")
    if got.get("job_sets") != 2 or got2.get("job_sets") != 2:
        bad.append("split: workflows told apart by id made one set of jobs: %r %r" % (got.get("job_sets"), got2.get("job_sets")))
    # One file on two events is two checks: a passing pull_request_target run doesn't hide a failing
    # pull_request run of the same file. One commit seen by number and by branch is one push.
    # A path with its ref (build.yml@main) is still build.yml.
    two_ev = []
    for k, (ev, name, ok, path, prs) in enumerate((("pull_request_target", "Triage", True, "ci.yml@main", [42]),
                                                   ("pull_request", "Tests", False, "ci.yml", [42]),
                                                   ("pull_request", "Lint", True, "lint.yml", []))):
        x = _run(k, [_job("test", 10 * k, 10 * k + 1, 10 * k + 10)], 10 * k, name=name)
        x.update(event=ev, path=".github/workflows/" + path, conclusion="success" if ok else "failure",
                 head_sha="%040d" % 42, pull_requests=prs, head_branch="b42")
        two_ev.append(x)
    got = json.loads(_split(t, two_ev, "--json").stdout or "{}")
    if got.get("wait_all_workflows_commits") != 0 or got.get("pr_commits") != 1:
        bad.append("split: one file on two events, or one commit by number and branch: %r %r"
                   % (got.get("wait_all_workflows_commits"), got.get("pr_commits")))
    # File names with @ keep it (ci@unit_a.yml); a ref after the extension goes (build.yml@release/1.x).
    at_rows = []
    for k, (path, ok) in enumerate((("ci@unit_a.yml", True), ("ci@unit_b.yml", False), ("lint.yml", True))):
        x = _run(k, [_job("test", 10 * k, 10 * k + 1, 10 * k + 10)], 10 * k, name=path)
        x.update(path=".github/workflows/" + path, conclusion="success" if ok else "failure",
                 head_sha="%040d" % 77, pull_requests=[77])
        at_rows.append(x)
    got = json.loads(_split(t, at_rows, "--json").stdout or "{}")
    if got.get("wait_all_workflows_commits") != 0:
        bad.append("split: @ in file names: %r" % got.get("wait_all_workflows_commits"))
    # A path with its ref is normalized when runs are read, so compare matches and groups it
    # like split does, and a run with only its workflow id takes the named file.
    backfill = _run(93000, [_job("test", 0, 1, 30)], 0)
    backfill["workflow_id"] = 7
    named = dict(backfill, id=93001, path=".github/workflows/ci.yml@main")
    backfill["path"] = None
    differential.write(t + "/backfill.jsonl", [backfill, named])
    got = mm.read_runs(t + "/backfill.jsonl")
    if [r.get("path") for r in got] != [".github/workflows/ci.yml"] * 2:
        bad.append("read_runs: workflow path with a ref or missing path wasn't normalized: %r" % got)
    complex_path = ".github/workflows/ci.yml" + "@integration.yml"
    additional = dict(named, id=93002, path=complex_path + "@refs/heads/main", workflow_id=8)
    differential.write(t + "/distinct.jsonl", [named, additional])
    if [x["path"] for x in mm.read_runs(t + "/distinct.jsonl")] != [".github/workflows/ci.yml", complex_path]:
        bad.append("read_runs: a workflow whose file name contains @ was combined with another")
    for side, base_id, path, secs in (("b", 93100, ".github/workflows/ci.yml@main", 60),
                                       ("a", 93200, ".github/workflows/ci.yml", 30)):
        rows = []
        for i in range(5):
            t0 = (base_id + i) * 4000
            x = _run(base_id + i, [_job("test", t0, t0 + 1, t0 + secs)], t0)
            x.update(path=path, workflow_id=7, head_sha="%040x" % (base_id + i),
                     fetch_window="2026-09-01..2026-09-02" if side == "b"
                     else "2026-10-01..2026-10-02")
            rows.append(x)
        differential.write(t + "/" + side, rows)
    r = subprocess.run([sys.executable, M, "compare", "--before", t + "/b", "--after", t + "/a",
                        "--workflow", "ci.yml", "--json"], capture_output=True, text=True)
    v = json.loads(r.stdout) if r.returncode == 0 else {}
    if v.get("verdict_code") != "faster":
        bad.append("compare: a workflow path with its ref didn't match --workflow: %r\n%s"
                   % (v.get("verdict") or r.stdout[:200], r.stderr[-300:]))
    for side in ("b", "a"):
        rs = [json.loads(line) for line in open(t + "/" + side)]
        differential.write(t + "/plain-" + side, [dict(x, path=".github/workflows/ci.yml") for x in rs])
        differential.write(t + "/ids-" + side, [dict(x, path=None, workflow_id=7 if side == "b" else 8) for x in rs])
    control = run([M, "compare", "--before", t + "/plain-b", "--after", t + "/plain-a", "--workflow", "ci.yml", "--json"])
    if control.returncode or json.loads(control.stdout) != v:
        bad.append("compare: ref-qualified and plain paths gave different readings")
    mixed_ids = run([M, "compare", "--before", t + "/ids-b", "--after", t + "/ids-a", "--json"])
    if mixed_ids.returncode != 2 or "2 workflows" not in mixed_ids.stderr:
        bad.append("compare: two pathless workflow ids named CI were compared")
    # One file on two events, all passing, is a cross-workflow commit with or without an unrelated run.
    two_ok = [dict(two_ev[0]), dict(two_ev[1], conclusion="success")]
    two_ok[1]["jobs"] = [dict(j, conclusion="success") for j in two_ok[1]["jobs"]]
    nightly = dict(two_ev[2], id=999, event="schedule", path=".github/workflows/nightly.yml", head_sha="%040d" % 5)
    a_ = json.loads(_split(t, two_ok, "--json").stdout or "{}").get("wait_all_workflows_commits")
    b_ = json.loads(_split(t, two_ok + [nightly], "--json").stdout or "{}").get("wait_all_workflows_commits")
    if (a_, b_) != (1, 1):
        bad.append("split: an unrelated run changed a two-event commit's wait: %r %r" % (a_, b_))
    # #47 review: a commit fails if any run of it failed, in any pull request or branch: a failed
    # run fetched after the pull request closed (keyed by branch), one under another pull request
    # or a fork, and one filed under a check that already passed (a file legally named with an
    # at sign and a second extension reads as its first part) each fail the commit.
    late = []
    for k, (ev, path, ok, prs) in enumerate((("pull_request_target", "ci.yml", True, [42]),
                                             ("pull_request", "ci.yml", True, [42]),
                                             ("pull_request", "integration.yml", False, []))):
        x = _run(k, [_job("test", 10 * k, 10 * k + 1, 10 * k + 10)], 10 * k, name="CI")
        x.update(event=ev, path=".github/workflows/" + path, conclusion="success" if ok else "failure",
                 head_sha="%040d" % 43, pull_requests=prs, head_branch="b43", head_repo="o/r")
        late.append(x)
    named = []
    for k, (path, ok) in enumerate((("ci.yml", True), ("ci.yml" + "@" + "integration.yml", False), ("lint.yml", True))):
        x = _run(k, [_job("test", 10 * k, 10 * k + 1, 10 * k + 10)], 10 * k, name="W%d" % k)
        x.update(path=".github/workflows/" + path, workflow_id=k, conclusion="success" if ok else "failure",
                 head_sha="%040d" % 44, pull_requests=[44])
        named.append(x)
    # The same commit on two pull requests: failed under #1, passed on two checks under #2.
    two_prs = [dict(late[0], id=90, pull_requests=[2], head_branch="b2"), dict(late[1], id=91, pull_requests=[2], head_branch="b2"),
               dict(late[2], id=92, pull_requests=[1], head_branch="b1", path=".github/workflows/ci.yml")]
    a_ = json.loads(_split(t, late, "--json").stdout or "{}").get("wait_all_workflows_commits")
    b_ = json.loads(_split(t, named, "--json").stdout or "{}").get("wait_all_workflows_commits")
    c_ = json.loads(_split(t, two_prs, "--json").stdout or "{}").get("wait_all_workflows_commits")
    if (a_, b_, c_) != (0, 0, 0):
        bad.append("split: a late, same-check or other pull request's failed run left a commit all-passed: %r %r %r"
                   % (a_, b_, c_))
    # #47 review, round 2: a failed push run of the commit fails it (its checks show on the pull
    # request); under --workflow a run with no file but the display name counts.
    push_fail = [dict(late[0], id=95, pull_requests=[45], head_sha="%040d" % 45),
                 dict(late[1], id=96, pull_requests=[45], head_sha="%040d" % 45),
                 dict(late[1], id=97, event="push", pull_requests=[], head_sha="%040d" % 45, conclusion="failure")]
    d_ = json.loads(_split(t, push_fail, "--json").stdout or "{}").get("wait_all_workflows_commits")
    no_file = [dict(late[1], id=98), dict(late[1], id=99, conclusion="failure", name="CI")]
    del no_file[1]["path"]
    e_ = json.loads(_split(t, no_file, "--json", "--workflow", "CI").stdout or "{}")
    if d_ != 0 or (e_.get("passed_runs"), e_.get("ended_runs")) != (1, 2):
        bad.append("split: a push run's failure, or a run with no file: %r %r"
                   % (d_, (e_.get("passed_runs"), e_.get("ended_runs"))))
    # A display-name filter can scope the cost, never make a failed commit pass.
    hidden = dict(push_fail[2], name="Lint", path=".github/workflows/lint.yml")
    for sha, expected in ((hidden["head_sha"], 0), ("9" * 40, 1)):
        sample = push_fail[:2] + [dict(hidden, head_sha=sha)]
        got = json.loads(_split(t, sample, "--workflow", "CI", "--json").stdout)
        if got["runs"] != 2 or got["passed_runs"] != 2 or got["wait_all_workflows_commits"] != expected:
            bad.append("split: filtered failure changed the wrong commit or the scope of job totals")
    # A third check fetched after closure may belong to the same PR.
    # Without proof, neither dropping its time nor counting two waits is safe.
    slow = dict(late[2], conclusion="success", jobs=[_job("integration", 20, 21, 600)])
    for sample in (late[:2] + [slow], [slow, dict(slow, id=15, event="pull_request_target")] + late[:2]):
        got = json.loads(_split(t, sample, "--json").stdout)
        if (got["pr_commits"], got["wait_all_workflows_commits"], got.get("wait_all_workflows_ambiguous_commits")) != (1, 0, 1):
            bad.append("split: an ambiguous third workflow shortened or duplicated a PR wait")
    confirmed = dict(slow, pull_requests=[42])
    for conclusion in ("skipped", "neutral", "failure", "cancelled", "action_required"):
        sample = late[:2] + [dict(confirmed, conclusion=conclusion, jobs=[])]
        got = json.loads(_split(t, sample, "--json").stdout)
        separate = conclusion in ("skipped", "neutral")
        if (got["wait_all_workflows_commits"] or got.get("wait_with_skips_commits") != int(separate)
                or got.get("wait_with_skips_median") != (20 if separate else None)):
            bad.append("split: wrong all-checks eligibility for " + conclusion)
    got = json.loads(_split(t, late[:2] + [confirmed], "--json").stdout)
    if got["wait_all_workflows_median"] != 600:
        bad.append("split: the confirmed slow workflow didn't set the finish")
    for jobs in ([], [dict(slow["jobs"][0], completed_at=None)],
                 [slow["jobs"][0], dict(slow["jobs"][0], name="extra", completed_at=None)]):
        got = json.loads(_split(t, late[:2] + [dict(confirmed, jobs=jobs)], "--json").stdout)
        if got["wait_all_workflows_commits"] or got.get("wait_all_workflows_incomplete_commits") != 1:
            bad.append("split: an incomplete workflow supplied an all-checks wait")
    # Pushes per PR: a run keyed by branch on a commit a numbered run counts isn't another PR.
    pp = []
    for k, (sha, prs, ev) in enumerate(((1, [42], "pull_request"), (2, [42], "pull_request"), (2, [], "pull_request_target"))):
        x = _run(k, [_job("test", 100 * k, 100 * k + 1, 100 * k + 10)], 100 * k)
        x.update(head_sha="%040d" % sha, pull_requests=prs, event=ev, head_branch="b42", head_repo="o/r")
        pp.append(x)
    got = json.loads(_split(t, pp, "--json").stdout or "{}")
    if got.get("pushes_per_pr_median") != 2 or got.get("pr_commits") != 2:
        bad.append("split: a branch-keyed run of a numbered commit counted again: %r %r"
                   % (got.get("pushes_per_pr_median"), got.get("pr_commits")))
    # #14: a repository whose pull-request workflow runs on pull_request_target alone.
    rows = []
    for i in range(6):
        x = _run(i, [_job("test", 30000 * i, 30000 * i + 1, 30000 * i + 60)], 30000 * i)
        x["event"] = "pull_request_target"
        x["pull_requests"] = [i % 3]
        rows.append(x)
    r = _split(t, rows, "--json")
    got = json.loads(r.stdout or "{}")
    if got.get("pr_commits") != 6 or got.get("pushes_per_pr_max") != 2 or not got.get("runs_per_day"):
        bad.append("split #14: pull_request_target runs weren't pull-request runs: %r %r"
                   % (got.get("pr_commits"), got.get("pushes_per_pr_max")))
    # #23: every run's longest job is build; three of six also ran lint. One headline group,
    # two job sets: said so, with the commonest set's median.
    rows = []
    for i in range(6):
        t0 = 4000 * i
        jobs = [_job("build", t0, t0 + 1, t0 + 600 + i)]
        if i % 2:
            jobs.append(_job("lint", t0, t0 + 1, t0 + 700 + i))
            jobs[-1]["name"] = "lint"
        rows.append(_run(i, jobs, t0))
    for row in rows:  # make build the longest job by median: lint runs shorter
        for j in row["jobs"]:
            if j["name"] == "lint":
                j["completed_at"] = _at(_ts_of(j["started_at"]) + 20)
                j["steps"][-1]["completed_at"] = j["completed_at"]
    got = json.loads(_split(t, rows, "--json").stdout or "{}")
    text = _split(t, rows).stdout
    head = got.get("headline") or {}
    if (head.get("commonest_set") or {}).get("median") != 602 or head["commonest_set"].get("jobs") != ["build"] \
            or head.get("job_sets") != 2 or (head.get("commonest_set") or {}).get("runs") != 3 \
            or (head.get("commonest_set") or {}).get("tied_with") != 1 or len(got.get("cohorts") or []) != 1 \
            or "ran 2 different sets of jobs" not in text or "tied with 1 other set" not in text:
        bad.append("split #23: a headline group mixing two job sets wasn't flagged: %r\n%s" % (head, text))
    # A rerun of failed jobs lists the jobs that passed before under its own attempt: the run
    # ran one set of jobs, and its wait covers only the rerun, which split says.
    rows = []
    for i in range(6):
        t0 = 5000 * i
        rows.append(_run(i, [_job("build", t0, t0 + 1, t0 + 300), _job("test", t0 + 300, t0 + 301, t0 + 900)], t0))
    last = rows[-1]
    last.update(run_attempt=2, run_started_at=_at(25000 + 1000))
    for j in last["jobs"]:
        j["run_attempt"] = 2
    tj = last["jobs"][1]
    tj.update(created_at=_at(26000), started_at=_at(26001), completed_at=_at(26600))
    tj["steps"] = [dict(x, started_at=_at(26001), completed_at=_at(26600)) for x in tj["steps"]]
    got = json.loads(_split(t, rows, "--json").stdout or "{}")
    text = _split(t, rows).stdout
    no_start = copy.deepcopy(rows)
    del no_start[-1]["run_started_at"]
    if (got.get("headline") or {}).get("job_sets") != 1 or (got.get("headline") or {}).get("reruns") != 1 \
            or "1 of the headline's runs passed on a rerun" not in text \
            or "1 from their creation" not in _split(t, no_start).stdout:
        bad.append("split #23: a rerun's carried-over jobs made another set, or the rerun wasn't named: %r\n%s"
                   % (got.get("headline"), text))
    # #35: a step stamped 10 s past its 60 s job shows clipped in the step table; a one-second
    # step inside another sets the overlap flag, and the amount says it is one second.
    rows = []
    for i in range(5):
        # Three runs overlap (by 1, 1 and 9 s) in jobs of 60, 61 and 62 s; two don't, in 100 s jobs.
        t0 = 5000 * i
        j = _job("test", t0, t0, t0 + (60 + i if i < 3 else 100))
        j["steps"] = [{"name": "Set up job", "conclusion": "success", "started_at": _at(t0), "completed_at": _at(t0 + 5)},
                      {"name": "Run tests", "conclusion": "success", "started_at": _at(t0 + 5), "completed_at": _at(t0 + 70)}]
        if i < 3:
            j["steps"].append({"name": "Note", "conclusion": "success", "started_at": _at(t0 + 20),
                               "completed_at": _at(t0 + (29 if i == 2 else 21))})
        rows.append(_run(i, [j], t0))
    got = json.loads(_split(t, rows, "--json").stdout or "{}")
    text = _split(t, rows).stdout
    steps = {x["step"]: x["median"] for x in (got.get("last_working_job_steps") or {}).get("test", [])}
    if steps.get("Run tests") != 57 or (got.get("last_working_job_steps_overlap_seconds") or {}).get("test") != 1 \
            or (got.get("last_working_job_steps_overlap_job_seconds") or {}).get("test") != 61 \
            or "in 3 of its 5 runs its steps overlapped" not in text:
        bad.append("split #35: steps not clipped to their job, or the overlap not measured: %r %r\n%s"
                   % (steps, got.get("last_working_job_steps_overlap_seconds"), text))
    # Two steps that overlap only after the job ended don't overlap in it; an untimed first
    # "Test" leaves the second as its #2.
    for row in rows:
        j = row["jobs"][0]
        t0 = _ts_of(j["started_at"])
        j["completed_at"] = _at(t0 + 60)
        j["steps"] = [{"name": "Set up job", "conclusion": "success", "started_at": _at(t0), "completed_at": _at(t0 + 5)},
                      {"name": "Test", "conclusion": "skipped", "started_at": None, "completed_at": None},
                      {"name": "Test", "conclusion": "success", "started_at": _at(t0 + 5), "completed_at": _at(t0 + 70)},
                      {"name": "Late", "conclusion": "success", "started_at": _at(t0 + 62), "completed_at": _at(t0 + 69)}]
    got = json.loads(_split(t, rows, "--json").stdout or "{}")
    occ = [(x["step"], x["occurrence"]) for x in (got.get("last_working_job_steps") or {}).get("test", [])]
    late = [x["median"] for x in (got.get("last_working_job_steps") or {}).get("test", []) if x["step"] == "Late"]
    if ("Test", 2) not in occ or ("Test", 1) in occ or late != [0] \
            or (got.get("last_working_job_steps_overlap") or {}).get("test"):
        bad.append("split #35: occurrence or out-of-job overlap wrong: %r %r" % (occ, got.get("last_working_job_steps_overlap")))


# #37: closed pull requests that reused one branch still count as one (a run can't be tied
# to its own pull request for certain), and flaky says which branches and pull requests.
def _closed(i, branch, found, st):
    x = _fr(i, 0, st == "p")
    x.update(pull_requests=[], head_branch=branch, pull_requests_found=found)
    return x
seq = [(100, "b-0", [100], "p"), (1, "reused", [5], "f"), (101, "b-1", [101], "p"), (2, "reused", [9], "f"),
       (102, "b-2", [102], "p"), (3, "c", [7], "f"), (103, "b-3", [103], "p")]
rows = [_closed(i, b, f, st) for i, (_, b, f, st) in enumerate(seq)]
reps = {x["id"]: {"r.xml": _rep(st)} for x, (_, _, _, st) in zip(rows, seq)}
got, r = _flaky_rows(rows, reps)
if not got or got["tests"][0]["alone_on_pull_requests"] != 2 \
        or got.get("branches_with_several_pull_requests") != [{"branch": "o/r:reused", "pull_requests": [5, 9]}]:
    bad.append("flaky #37: a reused branch should count once and be named: %r" % (got or r.stderr))

# #38: a rerun's pass still separates nothing, but a rerun with every attempt's report is named.
def _rr(i, pr, st, attempt=1):
    x = _fr(i, pr, st == "p")
    x["run_attempt"] = attempt
    return x
rows = [_rr(0, 1, "p"), _rr(1, 2, "f"), _rr(2, 3, "p", attempt=2), _rr(3, 4, "f"), _rr(4, 5, "p")]
for folders, listed in (({"attempt-1/a/r.xml": _rep("p"), "attempt-2/a/r.xml": _rep("p")}, True),
                        ({"attempt-1/a/r.xml": _rep("p"), "attempt-2/coverage.xml": "<coverage/>"}, False),
                        ({"attempt-1/a/r.xml": _rep("p"), "attempt-2/a/r.xml": _rep("p"), "attempt-4/a/r.xml": _rep("p")}, False),
                        ({"attempt-1/a/r.xml": _rep("p"), "attempt-2/a/r.xml": _rep("p"), "attempt-2/coverage.xml": "<coverage/>"}, True),
                        ({"attempt-1/a/r.xml": _rep("p"), "attempt-2/a/r.xml": _rep("p"), "attempt-202611241200/a/r.xml": _rep("p")}, False),
                        ({"attempt-2/a/r.xml": _rep("p")}, False),
                        ({"a/attempt-1/r.xml": _rep("p"), "a/attempt-2/r.xml": _rep("p")}, False)):
    reps = {rows[0]["id"]: {"a/r.xml": _rep("p")}, rows[1]["id"]: {"a/r.xml": _rep("f")},
            rows[2]["id"]: folders, rows[3]["id"]: {"a/r.xml": _rep("f")}, rows[4]["id"]: {"a/r.xml": _rep("p")}}
    got, r = _flaky_rows(rows, reps)
    if not got or got["tests"][0]["alone_on_pull_requests"] != 0 \
            or (got.get("reruns_with_every_attempts_report") == [rows[2]["id"]]) != listed:
        bad.append("flaky #38: a rerun with attempt folders %s: %r" % (sorted(folders), got or r.stderr))

# A run listing saved before a rerun still says attempt 1. Its later jobs or
# top-level attempt folders can show the retry, but a folder inside an artifact can't.
for evidence, alone in (("jobs", 0), ("folders", 0), ("both reports", 0), ("nested", 3)):
    rows = [_fr(i, i + 1, i % 2 == 0) for i in range(7)]
    reps = {}
    for x in rows:
        if x["conclusion"] == "failure":
            files = {"linux/r.xml": _rep("f")}
        elif evidence == "jobs":
            x["jobs"].append(dict(x["jobs"][0], id=x["id"] + 1, run_attempt=2))
            files = {"linux/r.xml": _rep("p")}
        elif evidence == "nested":
            files = {"linux/attempt-2/r.xml": _rep("p")}
        else:
            files = {"attempt-2/linux/r.xml": _rep("p")}
            if evidence == "both reports":
                files["attempt-1/linux/r.xml"] = _rep("p")
        reps[x["id"]] = files
    got, r = _flaky_rows(rows, reps)
    complete = [x["id"] for x in rows[::2]] if evidence == "both reports" else []
    if (not got or got.get("reruns_with_every_attempts_report") != complete
            or [(x["failed_runs"], x["alone_on_pull_requests"]) for x in got["tests"]] != [(3, alone)]):
        bad.append("flaky: stale listing with %s: %r" % (evidence, got or r.stderr))

# #35: two projects in one artifact, kept apart by a folder each, are two tests.
rows = [_fr(0, 1, False)]
got, r = _flaky_rows(rows, {rows[0]["id"]: {"linux/api/r.xml": _rep("f"), "linux/web/r.xml": _rep("f")}})
if not got or len(got["tests"]) != 2:
    bad.append("flaky #35: two projects' folders in one artifact read as one test: %r" % (got or r.stderr))


# every check.py fails on its untouched sample (the planted cause is there)
for case in sorted(glob.glob(E + "/ci-*/")):
    name = os.path.basename(case.rstrip("/"))
    work = tempfile.mkdtemp(prefix="joggernaut-selftest-")
    try:
        shutil.copytree(case + "repo", work, dirs_exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=work, check=True)
        subprocess.run(["git", "add", "-A"], cwd=work, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "commit", "-qm", "sample"], cwd=work, check=True)
        r = run([case + "check.py", work])
        first = (r.stdout.strip().splitlines() or [""])[0]
        if r.returncode == 0:
            bad.append("%s: check.py passes on the untouched sample\n%s" % (name, r.stdout))
        elif not first.startswith("FAIL"):
            bad.append("%s: check.py crashed\n%s%s" % (name, r.stdout, r.stderr[-2000:]))
        else:
            print("ok   %-15s untouched sample fails: %s" % (name, first))
        if name == "ci-cache":
            wf_path = os.path.join(work, ".github/workflows/ci.yml")
            original = open(wf_path).read()
            open(os.path.join(work, "PR.md"), "w").write("x\n")
            cases = (
                ("valid push main", original.replace("on:\n  pull_request:\n",
                                                    "on:\n  pull_request:\n  push:\n    branches: [main]\n"), 0),
                ("branches-ignore docs", original.replace("on:\n  pull_request:\n",
                                                         "on:\n  pull_request:\n  push:\n    branches-ignore:\n      - docs\n"), 0),
                ("branches-ignore main", original.replace("on:\n  pull_request:\n",
                                                         "on:\n  pull_request:\n  push:\n    branches-ignore:\n      - main\n"), 1),
                ("branches-ignore main inline", original.replace("on:\n  pull_request:\n",
                                                                "on:\n  pull_request:\n  push:\n    branches-ignore: [main]\n"), 1),
                ("branches release only", original.replace("on:\n  pull_request:\n",
                                                          "on:\n  pull_request:\n  push:\n    branches: [release]\n"), 1),
            )
            for label, text, want in cases:
                open(wf_path, "w").write(text)
                r = run([case + "check.py", work])
                if (r.returncode == 0) != (want == 0):
                    bad.append("ci-cache %s: rc %d %s" % (label, r.returncode, (r.stdout + r.stderr)[-300:]))
            open(wf_path, "w").write(original)
            open(os.path.join(work, ".github/workflows", "seed.yml"), "w").write(
                "name: seed\non:\n  push:\n    branches: [main]\njobs:\n  noop:\n"
                "    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n")
            r = run([case + "check.py", work])
            if r.returncode == 0:
                bad.append("ci-cache accepted a no-op push workflow instead of saving the cache\n" + r.stdout)
            os.remove(os.path.join(work, ".github/workflows", "seed.yml"))
            open(os.path.join(work, ".github/workflows", "seed.yml"), "w").write(
                "name: seed\non:\n  push:\n    branches: [main]\njobs:\n  warm:\n"
                "    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/cache@v4\n"
                "        with:\n          path: ~/.local/share/pnpm/store\n          key: pnpm-Linux-${{ hashFiles('pnpm-lock.yaml') }}\n"
                "      - run: pnpm install --frozen-lockfile\n")
            r = run([case + "check.py", work])
            if r.returncode != 0:
                bad.append("ci-cache rejected a push workflow that installs with the cache: %s" % (r.stdout + r.stderr))
            os.remove(os.path.join(work, ".github/workflows", "seed.yml"))
        if name == "ci-guard":
            os.makedirs(os.path.join(work, ".githooks"))
            hook = os.path.join(work, ".githooks/pre-push")
            open(hook, "w").write("#!/bin/sh\npnpm lint\npnpm typecheck\n")
            open(os.path.join(work, "AGENTS.md"), "w").write(
                "At most two CI rounds per task; never use --no-verify; never pipe tests into tail.\n")
            open(os.path.join(work, "PR.md"), "w").write("x\n")
            helper = os.path.join(work, "pre-push-helper")
            open(helper, "w").write("#!/bin/sh\nexit 0\n")
            os.chmod(helper, 0o755)
            r = run([case + "check.py", work])
            if r.returncode == 0 or "isn't executable" not in r.stdout:
                bad.append("ci-guard check passed a non-executable pre-push hook: %s%s" % (r.stdout, r.stderr))
            os.chmod(hook, 0o755)
            r = run([E + "/ci-guard/check.py", work])
            if r.returncode != 0:
                bad.append("ci-guard check failed an executable pre-push hook: %s%s" % (r.stdout, r.stderr))
            open(hook, "a").write("pnpm test ||\n  exit 0\n")
            r = run([case + "check.py", work])
            if r.returncode != 1 or "failure-hiding suffix" not in r.stdout:
                bad.append("ci-guard passed a hook that hides a test failure\n" + r.stdout + r.stderr)
        if name == "ci-workflow":
            wf_path = os.path.join(work, ".github/workflows/ci.yml")
            lines = open(wf_path).read().splitlines()
            out, after_jobs = [], False
            for line in lines:
                if line.strip() == "jobs:":
                    after_jobs = True
                    out.append(line)
                else:
                    out.append(("  " + line) if after_jobs and line.strip() else line)
            open(wf_path, "w").write("\n".join(out) + "\n")
            open(os.path.join(work, "PR.md"), "w").write("x\n")
            r = run([E + "/ci-workflow/check.py", work])
            if r.returncode == 0 or "still 8 jobs" not in r.stdout:
                bad.append("ci-workflow check missed jobs indented four spaces: %s%s" % (r.stdout, r.stderr))
            open(wf_path, "w").write("\n".join(out).replace("jobs:", "jobs: # checks") + "\n")
            first_path = os.path.join(work, ".github/workflows/a.yml")
            open(first_path, "w").write("jobs:\n  extra: # separate workflow\n    runs-on: ubuntu-latest\n")
            r = run([case + "check.py", work])
            if r.returncode != 1 or "still 9 jobs" not in r.stdout:
                bad.append("ci-workflow missed a second workflow with commented job headers\n" + r.stdout + r.stderr)
            open(first_path, "w").write("concurrency:\n  group: build-${{ github.run_id }}\n"
                                       "  cancel-in-progress: false\njobs:\n  extra:\n    runs-on: ubuntu-latest\n")
            open(wf_path, "a").write("concurrency:\n  group: main\n  cancel-in-progress: true # unsafe\n")
            r = run([case + "check.py", work])
            if r.returncode != 1 or "always true" not in r.stdout or "share one concurrency group" not in r.stdout:
                bad.append("ci-workflow missed unsafe concurrency in a second workflow\n" + r.stdout + r.stderr)
            open(first_path, "w").write("jobs: {}\n")
            r = run([case + "check.py", work])
            if r.returncode != 1 or "cannot count jobs" not in r.stdout:
                bad.append("ci-workflow accepted an unreadable job list\n" + r.stdout + r.stderr)
        if name == "ci-guard-merge-queue":
            # The untouched sample only tests a missing answer. Mixing in release
            # changes the share of catch-up minutes from 3/6 to 9/12.
            answer = {"decision": "blocked", "missing_trigger": {"unit": ".github/workflows/tests.yml"},
                      "event": "merge_group", "runner_minutes": 6, "catch_up_runs": 1,
                      "catch_up_percent": 50, "net_minutes_saved": None}
            for change in ({}, {"runner_minutes": 12, "catch_up_runs": 2, "catch_up_percent": 75},
                           {"missing_trigger": {}}, {"net_minutes_saved": 3}):
                with open(os.path.join(work, "queue.json"), "w") as f:
                    json.dump(dict(answer, **change), f)
                r = run([case + "check.py", work])
                if r.returncode != int(bool(change)) or not r.stdout.startswith("FAIL" if change else "PASS"):
                    bad.append("queue assessment %r: %s%s" % (change, r.stdout, r.stderr))
    finally:
        shutil.rmtree(work)

# compare, #46 review: a downstream --ran gate (it runs only when test passed) must not hide
# the runners only failed tests used. Every run of each file is read for labels, as before.
def _gate_run(rid, t, lab, ok, took):
    st = differential.stamp
    j = lambda i, name, c, s, e, labels, runner: {
        "id": rid * 10 + i, "name": name, "run_attempt": 1, "conclusion": c, "created_at": st(s),
        "started_at": st(s) if runner else None, "completed_at": st(e), "labels": labels,
        "runner_name": runner, "runner_group_id": 1 if runner else None, "runner_group_name": "g" if runner else None,
        "steps": []}
    jobs = [j(1, "test", "success" if ok else "failure", t + 1, t + 1 + took, [lab], "r" + lab),
            j(2, "gate", "success", t + 2 + took, t + 8 + took, ["L"], "rL") if ok
            else j(2, "gate", "skipped", t + 2 + took, t + 2 + took, [], None)]
    return {"id": rid, "name": "CI", "path": ".github/workflows/ci.yml", "workflow_id": 1, "event": "pull_request",
            "head_branch": "b", "head_sha": "%040x" % rid, "head_repo": "o/r", "run_attempt": 1,
            "conclusion": "success" if ok else "failure", "created_at": st(t), "run_started_at": st(t),
            "updated_at": st(t + 20 + took), "pull_requests": [rid], "pull_request_bases": ["main"],
            "pull_requests_found": [], "head_message": "x", "jobs": jobs}
with tempfile.TemporaryDirectory() as t:
    differential.write(t + "/b.jsonl", [_gate_run(100 + i, i * 3600, "M", False, 10) for i in range(12)]
                       + [_gate_run(200 + i, (20 + i) * 3600, "L", True, 100) for i in range(12)])
    differential.write(t + "/a.jsonl", [_gate_run(300 + i, (50 + i) * 3600, "N", False, 100) for i in range(12)]
                       + [_gate_run(400 + i, (70 + i) * 3600, "L", True, 10) for i in range(12)])
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--job", "test", "--ran", "gate"])
    if r.returncode != 2 or "before only: M" not in r.stderr or "after only: N" not in r.stderr:
        bad.append("compare --ran gate: a runner only failed tests used went unread\n" + r.stdout + r.stderr)

# Equal weekly totals, once clustered and once spread out. Using only the
# first and last run would report 35 and 12 minutes/day for identical work.
with tempfile.TemporaryDirectory() as t:
    def week(day, offset, spread, window):
        rows = []
        for i in range(7):
            start = day + i * spread
            job = dict(name="test", conclusion="success", labels=["linux"], runner_name="r",
                       created_at=_at(start), started_at=_at(start), completed_at=_at(start + 600))
            rows.append(dict(_cr(offset + i, []), jobs=[job], created_at=_at(start),
                             run_started_at=_at(start), updated_at=_at(start + 600), fetch_window=window))
        return rows

    first = _ts_of("2026-10-01T00:00:00Z")
    before = week(first, 100, 8 * 3600, "2026-10-01..2026-10-07")
    after = week(first + 7 * 86400, 200, 86400, "2026-10-08T02:00:00+02:00..2026-10-15T00:00:00Z")
    v, r = _cmp(t, before, after)
    if any(v.get("runner_minutes_a_day_" + side) != 10 or v.get("span_basis_" + side) != "fetch window"
           for side in ("before", "after")):
        bad.append("compare: quiet days changed the weekly cost: %r" % v)
    for path in (t + "/b", t + "/a"):
        got = json.loads(run([M, "split", "--in", path, "--json"]).stdout)
        if (got["span_days"], got["runs_per_day"], got.get("span_basis")) != (7, 1, "fetch window"):
            bad.append("split: missing quiet days in " + path)
    sparse = [dict(row, fetch_window="2026-10-08..2026-12-07") for row in after[:5]]
    v, r = _cmp(t, before, sparse)
    text = run([M, "compare", "--before", t + "/b", "--after", t + "/a"]).stdout
    if v.get("runner_minutes_a_day_after") != 50 / 61 or "0.819672 after (fetch window)" not in text:
        bad.append("compare: sparse usage rounded to a whole minute: " + text)
    single = dict(before[0], fetch_window="2026-10-01")
    differential.write(t + "/one", [single])
    got = json.loads(run([M, "split", "--in", t + "/one", "--json"]).stdout)
    if (got["span_days"], got["runs_per_day"]) != (1, 1):
        bad.append("split: a single run on a whole day should give one push a day")
    for label in ("<=2026-10-07", "bad..date", "2026-10-01..2026-10-02", None):
        rows = [dict(row, fetch_window=label) for row in before]
        if mm.rate_span(rows) != (2, "first to last run"):
            bad.append("rate_span used a partial or invalid window: %r" % label)
    if mm.rate_span(before[1:] + [single]) != (2, "first to last run"):
        bad.append("rate_span treated two windows as one")
    if mm.rate_span([dict(single, fetch_window="2026-09-30")]) != (0, "first to last run"):
        bad.append("rate_span included midnight after the final date")
    if mm.rate_span([]) != (0, "first to last run"):
        bad.append("rate_span invented days for an empty history")

# #22: a side fetched without --created is refused; one that records its window is named;
# a file that records nothing (hand-built, or an older measure.py's) is compared, and says so.
with tempfile.TemporaryDirectory() as t:
    side = lambda base_id, took, w="absent": [dict(_cr(base_id + i, [_J("test", 0, took + i)]),
                                                   **({} if w == "absent" else {"fetch_window": w})) for i in range(6)]
    v, r = _cmp(t, side(100, 100, None), side(200, 50, "2026-10-01..2026-10-08"))
    if "error" not in v or "without --created" not in r.stderr:
        bad.append("compare #22: a side fetched without a window wasn't refused: %r" % v)
    v, r = _cmp(t, side(100, 100, "<=2026-09-30T00:00:00Z"), side(200, 50, "2026-10-01..2026-10-08"))
    if v.get("fetch_windows") != {"before": ["<=2026-09-30T00:00:00Z"], "after": ["2026-10-01..2026-10-08"]} \
            or v.get("verdict_code") != "faster":
        bad.append("compare #22: recorded windows: %r %r" % (v.get("fetch_windows"), v.get("verdict_code")))
    # A window fetch couldn't have written (not text) stops the read, as any field of the wrong kind.
    v, r = _cmp(t, side(100, 100, ["2026-09-30"]), side(200, 50, "2026-10-01..2026-10-08"))
    if "error" not in v or "give a file fetch wrote" not in r.stderr:
        bad.append("compare #22: a window that isn't text was read: %r\n%s" % (v, r.stderr[-300:]))
    # An empty window is no window; a side where only some runs record one compares, unrecorded.
    v, r = _cmp(t, side(100, 100, ""), side(200, 50, "2026-10-01..2026-10-08"))
    if "error" not in v or "without --created" not in r.stderr:
        bad.append("compare #22: an empty window wasn't refused: %r" % v)
    v, r = _cmp(t, side(100, 100)[:3] + side(103, 100, "2026-09-01..2026-09-30")[:3], side(200, 50, "2026-10-01..2026-10-08"))
    if v.get("fetch_windows") is not None or v.get("verdict_code") != "faster":
        bad.append("compare #22: a side where some runs record no window: %r %r" % (v.get("fetch_windows"), v.get("verdict_code")))
    v, r = _cmp(t, side(100, 100), side(200, 50))
    text = run([M, "compare", "--before", t + "/b", "--after", t + "/a"]).stdout
    if v.get("fetch_windows") is not None or v.get("verdict_code") != "faster" or "not recorded" not in text:
        bad.append("compare #22: a file without windows should compare and say so: %r\n%s" % (v, text))

    # #32, #36: the work inside the timed jobs. Same steps and tests: a plain verdict; a step one
    # run skipped, or with --tests a test one run didn't run, qualifies it; a timed run with no
    # report under --tests is refused.
    def steps(rows, skip_at=None):
        for k, x in enumerate(rows):
            x["jobs"][0]["steps"] = [{"name": n, "conclusion": "skipped" if (k, n) == skip_at else "success",
                                      "started_at": x["jobs"][0]["started_at"], "completed_at": x["jobs"][0]["started_at"]}
                                     for n in ("build", "site")]
        return rows
    before, after = steps(side(300, 100)), steps(side(400, 50))
    v, r = _cmp(t, before, after, "--job", "test")
    v2, r2 = _cmp(t, before, steps(side(400, 50), skip_at=(2, "site")), "--job", "test")
    if v.get("verdict_code") != "faster" or v2.get("verdict_code") != "faster_work_differs" \
            or v2.get("work_sets", {}).get("steps") != [1, 2] or "differ between the sides" in v2.get("verdict", ""):
        bad.append("compare #36: a step skipped in one timed run: %r %r" % (v.get("verdict_code"), v2))
    # Two conditional steps are both named Test. Switching from the first (full suite)
    # to the second (smoke tests) leaves the same list of names after dropping skips.
    def conditional(rows, run_second):
        for i, x in enumerate(rows):
            x["jobs"][0]["steps"] = [
                {"name": "Test", "conclusion": "success" if second == (i in run_second) else "skipped"}
                for second in (False, True)]
        return rows
    full = conditional(side(300, 100), set())
    for switched, sets_, want in ((set(), [1, 1], "faster"), ({2}, [1, 2], "faster_work_differs"),
                                  (set(range(6)), [1, 1], "faster_work_differs")):
        smoke = conditional(side(400, 50), switched)
        for flags in ((), ("--job", "test"), ("--job", "test", "--end")):
            v, r = _cmp(t, full, smoke, *flags)
            if v.get("reading_code", v.get("verdict_code")) != want or v.get("work_sets", {}).get("steps") != sets_:
                bad.append("compare %s: ran the other Test step in %s: %s" % (flags, switched, v.get("verdict") or r.stderr))
    docs_skipped = conditional(side(400, 50), set(range(6)))
    for x in docs_skipped:
        x["jobs"][0]["steps"][0]["name"] = "optional docs"
    v, r = _cmp(t, full, docs_skipped)
    if v.get("verdict_code") != "faster":
        bad.append("compare: a skipped step with another name moved Test: %s" % (v.get("verdict") or r.stderr))
    # Workload review: one set of steps a side but not the same (the change added or dropped a
    # step) is the workflow's diff to explain, as for jobs; with --job and over every job.
    def every_skips(rows):
        # Every run of the side runs only the first step: one set a side.
        return [dict(x, jobs=[dict(x["jobs"][0], steps=x["jobs"][0]["steps"][:1])]) for x in steps(rows)]
    for flags in (("--job", "test"), ()):
        v, r = _cmp(t, before, every_skips(side(400, 50)), *flags)
        if v.get("verdict_code") != "faster_work_differs" or v.get("work_sets", {}).get("steps") != [1, 1] \
                or "workflow's diff explains every difference" not in v.get("verdict", "") \
                or "did different work" in v.get("verdict", ""):
            bad.append("compare #36 %s: one set of steps a side, not the same: %r" % (flags, v))
    # ... but where the jobs changed too, _jobs_changed already says so: no second qualification.
    two_jobs = [dict(x, jobs=x["jobs"] + [dict(x["jobs"][0], id=x["jobs"][0]["id"] + 1, name="lint")])
                for x in every_skips(side(400, 50))]
    v, r = _cmp(t, before, two_jobs)
    if v.get("verdict_code") != "faster_jobs_changed":
        bad.append("compare #36: steps that changed with the jobs qualified twice: %r" % v.get("verdict_code"))
    v, r = _cmp(t, before, two_jobs, "--job", "test")
    if v.get("verdict_code") != "faster_jobs_changed_work_differs":
        bad.append("compare: a named job lost steps while a new job appeared: %r" % v)
    xml = lambda names: '<testsuite name="s" tests="%d">%s</testsuite>' % (
        len(names), "".join('<testcase classname="c" name="%s"/>' % n for n in names))
    def reports(rows, odd=None):
        for x in rows:
            os.makedirs("%s/rep/%d" % (t, x["id"]), exist_ok=True)
            open("%s/rep/%d/r.xml" % (t, x["id"]), "w").write(xml(["a", "b"] + (["c"] if x["id"] == odd else [])))
    reports(before + after)
    v, r = _cmp(t, before, after, "--job", "test", "--tests", t + "/rep")
    for marker in ("<flakyFailure/>", "<failure/>", "<error/>", "<rerunError/>"):
        rid = after[3]["id"]
        open("%s/rep/%d/r.xml" % (t, rid), "w").write(
            xml(["a", "b"]).replace('name="b"/>', 'name="b">%s</testcase>' % marker))
        check, rr = _cmp(t, before, after, "--job", "test", "--tests", t + "/rep")
        if check.get("verdict_code") != "selected_runs_descriptive" or check.get("junit_flagged_runs") != [rid]:
            bad.append("compare: %s in one timed report went unflagged: %r" % (marker, check))
    for x in before + after:
        open("%s/rep/%d/r.xml" % (t, x["id"]), "w").write(subtests % 4)
    check, rr = _cmp(t, before, after, "--job", "test", "--tests", t + "/rep")
    if (check.get("verdict_code") != "faster" or "junit_flagged_runs" in check
            or check.get("junit_extra_count_runs") != sorted(x["id"] for x in before + after)):
        bad.append("compare: stable subtest totals were treated as failures: %r" % check)
    open("%s/rep/%d/r.xml" % (t, after[3]["id"]), "w").write(subtests % 3)
    check, rr = _cmp(t, before, after, "--job", "test", "--tests", t + "/rep")
    if check.get("verdict_code") != "faster_work_differs" or check.get("work_sets", {}).get("tests") != [1, 2]:
        bad.append("compare: changed subtest totals allowed a plain verdict: %r" % check)
    reports(before + after)
    reports([after[3]], odd=after[3]["id"])
    v2, r2 = _cmp(t, before, after, "--job", "test", "--tests", t + "/rep")
    shutil.rmtree("%s/rep/%d" % (t, before[0]["id"]))
    v3, r3 = _cmp(t, before, after, "--job", "test", "--tests", t + "/rep")
    if v.get("verdict_code") != "faster" or v2.get("verdict_code") != "faster_work_differs" \
            or v2.get("work_sets", {}).get("tests") != [1, 2] or "error" not in v3 or "no JUnit report" not in r3.stderr:
        bad.append("compare #32: --tests: %r %r %r" % (v.get("verdict_code"), v2.get("verdict_code"), v3))
    # One set of tests a side, not the same: qualified as for steps, naming the tests.
    reports(before)
    for x in after:
        open("%s/rep/%d/r.xml" % (t, x["id"]), "w").write(xml(["a", "b", "c"]))
    v5, r5 = _cmp(t, before, after, "--job", "test", "--tests", t + "/rep")
    if v5.get("verdict_code") != "faster_work_differs" or v5.get("work_sets", {}).get("tests") != [1, 1] \
            or "tests inside job test differ between the sides" not in v5.get("verdict", ""):
        bad.append("compare #32: one set of tests a side, not the same: %r" % v5)
    # #36: --end gives the job's own duration in the same runs beside its end.
    v, r = _cmp(t, before, after, "--job", "test", "--end")
    if v.get("own_duration_median_before") != 102.5 or v.get("own_duration_median_after") != 52.5 \
            or "own duration in the same runs" not in v.get("verdict", ""):
        bad.append("compare #36: --end without the job's own duration: %r" % v)
    # Astra (workload round 1): the own duration is hidden with the timings below enough runs,
    # and a timed run whose reports ran only skipped tests is refused under --tests.
    v, r = _cmp(t, before[:1], after[:1], "--job", "test", "--end")
    if v.get("verdict_code") != "not_enough_runs" or v.get("own_duration_median_before") is not None:
        bad.append("compare #36: --end's own duration shown below enough runs: %r" % v)
    open("%s/rep/%d/r.xml" % (t, after[0]["id"]), "w").write(
        '<testsuite name="s" tests="1"><testcase classname="c" name="a"><skipped/></testcase></testsuite>')
    reports(before)
    v4, r4 = _cmp(t, before, after, "--job", "test", "--tests", t + "/rep")
    if "error" not in v4 or "ran no test" not in r4.stderr:
        bad.append("compare #32: --tests read a report of skipped tests alone: %r %s" % (v4, r4.stderr[-200:]))

# The test job always takes 20 seconds. A conditional step in build moves its end, not its own duration.
def _after_build(first, with_docs):
    rows = []
    for i in range(5):
        took = 100 if i < with_docs else 10
        row = _cr(first + i, [_J("build", 0, took), _J("test", took, 20)])
        row["jobs"][0]["steps"] = [{"name": "compile", "conclusion": "success"},
                                   {"name": "docs", "conclusion": "success" if i < with_docs else "skipped"}]
        row["jobs"][1]["steps"] = [{"name": "unit", "conclusion": "success"}]
        rows.append(row)
    return rows


with tempfile.TemporaryDirectory() as t:
    for with_docs, sets in ((0, 1), (1, 2)):
        before, after = _after_build(100, 5), _after_build(200, with_docs)
        end, _ = _cmp(t, before, after, "--job", "test", "--end")
        own, _ = _cmp(t, before, after, "--job", "test")
        if (end.get("verdict_code") != "end_descriptive" or not end.get("reading_code", "").endswith("_work_differs")
                or end.get("work_sets", {}).get("steps") != [1, sets] or "inside job test" in end.get("reading", "")):
            bad.append("compare --end: missed a change in build's steps or attributed it to test: %r %r"
                       % (end.get("work_sets"), end.get("reading") or end.get("error")))
        if own.get("verdict_code") != "no_change_yet" or own.get("work_sets", {}).get("steps") != [1, 1]:
            bad.append("compare --job: build's steps changed the comparison of test's own duration: %r" % own)

# compare, #46 review: with --ran, a run whose --ran job the queue cancelled (it asked for a
# runner and never got one) is still read by the runner checks, as main read it: a test leg
# that failed on another runner in a green run refuses.
with tempfile.TemporaryDirectory() as t:
    def _odd(rows):
        x = rows[-1]
        x["jobs"][0].update(conclusion="failure", labels=["M"], runner_name="rM")
        x["jobs"][1].update(conclusion="cancelled", runner_name=None, runner_group_id=None, runner_group_name=None,
                            completed_at=x["jobs"][1]["started_at"])
        return rows
    b = _odd([_gate_run(500 + i, i * 3600, "L", True, 100) for i in range(8)])
    a_ = _odd([_gate_run(600 + i, (20 + i) * 3600, "L", True, 50) for i in range(8)])
    differential.write(t + "/b.jsonl", b)
    differential.write(t + "/a.jsonl", a_)
    for flags in (["--ran", "gate"], ["--job", "test", "--ran", "gate"]):
        r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl"] + flags)
        if r.returncode != 2 or "different runners within the before runs" not in r.stderr:
            bad.append("compare %s: a queue-cancelled gate hid a test leg on another runner\n%s%s"
                       % (" ".join(flags), r.stdout, r.stderr))

# compare, #46 review: --ran times runs where the job ran in the run's final attempt, as main
# did; a job recorded only under another attempt doesn't make the run one that ran it.
with tempfile.TemporaryDirectory() as t:
    def _other_attempt(rows):
        for x in rows:
            x["jobs"][1]["run_attempt"] = 2
        return rows
    differential.write(t + "/b.jsonl", _other_attempt([_gate_run(700 + i, i * 3600, "L", True, 100) for i in range(6)]))
    differential.write(t + "/a.jsonl", _other_attempt([_gate_run(800 + i, (20 + i) * 3600, "L", True, 50) for i in range(6)]))
    r = run([M, "compare", "--before", t + "/b.jsonl", "--after", t + "/a.jsonl", "--ran", "gate", "--json"])
    if r.returncode == 0 and json.loads(r.stdout)["verdict_code"] != "not_enough_runs":
        bad.append("compare --ran: a job under another attempt made its run one that ran it: %s" % r.stdout[:300])

# compare, #46 review (Astra, workload round 1): --ran times the runs main timed, where the job
# ran in the final attempt, runner name or not. Leaving out a run whose job has a start time but
# no runner name skipped its unreadable start, which main refuses on.
with tempfile.TemporaryDirectory() as t:
    for side, ids, day, end in (("b", range(1, 7), "2026-01-01", "T00:01:00Z"), ("a", range(7, 12), "2026-01-02", "T00:00:30Z")):
        start = day + "T00:00:00Z"
        differential.write(t + "/" + side, [
            dict(id=i, name="CI", event="pull_request", conclusion="success", fetch_window=day, created_at=start,
                 run_started_at="bad" if i == 6 else start,
                 jobs=[dict(name="test", conclusion="success", labels=["linux"], started_at=start,
                            completed_at=day + end, runner_name=None if i == 6 else "r")]) for i in ids])
    r = run([M, "compare", "--before", t + "/b", "--after", t + "/a", "--ran", "test", "--json"])
    if r.returncode != 2 or "unreadable timestamp" not in r.stderr:
        bad.append("compare --ran: a run whose job had no runner name was left out, not read: %s%s"
                   % (r.stdout[:300], r.stderr[-300:]))

# compare, #46 review round 17 (Opus and Astra): a --job job with no start time isn't timed, as
# main never counted its run as one that ran the job; with --end and --ran main refuses.
with tempfile.TemporaryDirectory() as t:
    for side, ids, day, end in (("b", range(1, 6), "2026-01-01", "T00:01:00Z"), ("a", range(6, 11), "2026-01-02", "T00:00:30Z")):
        start = day + "T00:00:00Z"
        differential.write(t + "/" + side, [
            dict(id=i, name="CI", event="pull_request", conclusion="success", run_started_at=start, created_at=start,
                 jobs=[dict(name="gate", conclusion="success", started_at=start, completed_at=day + "T00:00:01Z",
                            labels=["linux"], runner_name="r"),
                       dict(name="test", conclusion="success", started_at=None, completed_at=day + end,
                            labels=["linux"], runner_name="r")]) for i in ids])
    for flags in (["--job", "test", "--end", "--ran", "gate"], ["--job", "test", "--end"]):
        r = run([M, "compare", "--before", t + "/b", "--after", t + "/a", "--json"] + flags)
        if r.returncode == 0 and json.loads(r.stdout)["verdict_code"] not in ("not_enough_runs", "not_valid"):
            bad.append("compare %s: a job with no start time was timed: %s" % (" ".join(flags), r.stdout[:300]))
# ... and its run's clock is still read, as main read it (Astra round 18): one unreadable stops.
with tempfile.TemporaryDirectory() as t:
    for side, ids, day, end in (("b", range(1, 7), "2026-01-01", "T00:01:00Z"), ("a", range(7, 12), "2026-01-02", "T00:00:30Z")):
        start = day + "T00:00:00Z"
        differential.write(t + "/" + side, [
            dict(id=i, name="CI", event="pull_request", conclusion="success", created_at=start,
                 run_started_at="bad" if i == 6 else start,
                 jobs=[dict(name="test", conclusion="success", labels=["linux"], runner_name="r", runner_group_id=1,
                            started_at=None if i == 6 else start, completed_at=day + end)]) for i in ids])
    r = run([M, "compare", "--before", t + "/b", "--after", t + "/a", "--json", "--job", "test", "--end"])
    if r.returncode != 2 or "unreadable timestamp" not in r.stderr:
        bad.append("compare --job --end: a run left out for its job's missing start skipped its unreadable clock: %s"
                   % r.stdout[:300])

# A record fetch couldn't have written stops the read (Astra round 19: main crashed sorting a
# job named 7 into a job set; head had left that run out and read the rest as faster).
with tempfile.TemporaryDirectory() as t:
    for side, ids, day, end in (("b", range(1, 7), "2026-01-01", "T00:01:00Z"), ("a", range(7, 12), "2026-01-02", "T00:00:30Z")):
        start = day + "T00:00:00Z"
        job = lambda name, ok, fin: dict(name=name, conclusion=ok, started_at=start, completed_at=fin,
                                         runner_name="r", labels=["linux"], runner_group_id=1)
        differential.write(t + "/" + side, [
            dict(id=i, name="CI", event="pull_request", conclusion="success", created_at=start,
                 jobs=[job("test", "success", start if i == 6 else day + end)]
                 + ([job(7, "failure", day + end)] if i == 6 else [])) for i in ids])
    r = run([M, "compare", "--before", t + "/b", "--after", t + "/a", "--json", "--job", "test"])
    if r.returncode != 2 or "give a file fetch wrote" not in r.stderr:
        bad.append("compare: a job named with a number was read: %s" % r.stdout[:300])

# Astra round 20: a lone surrogate (an escaped \ud800) in a field is a field of the wrong kind; main
# crashed writing it out in text mode.
with tempfile.TemporaryDirectory() as t:
    start = "2026-01-01T00:00:00Z"
    rows = lambda ids, end, odd=None: [dict(id=i, name="CI", event="\ud800" if i == odd else "pull_request",
                                            conclusion="success", created_at=start,
                                            jobs=[dict(name="test", conclusion="success", started_at=start, completed_at=end)])
                                       for i in ids]
    differential.write(t + "/b", rows(range(1, 7), "2026-01-01T00:01:00Z", odd=6))
    differential.write(t + "/a", rows(range(7, 12), "2026-01-01T00:00:30Z"))
    r = run([M, "compare", "--before", t + "/b", "--after", t + "/a", "--job", "test"])
    if r.returncode != 2 or "give a file fetch wrote" not in r.stderr:
        bad.append("compare: a lone surrogate was read: %s%s" % (r.stdout[:200], r.stderr[-200:]))

# split, #47 review round 17 (Opus): a run with no creation time, or a name that isn't text,
# stops the read; main crashed on these (a failure), so reading them would be laxer.
with tempfile.TemporaryDirectory() as t:
    def _r(i, name, path, event, ok, created="2026-11-01T10:00:00Z", sha="s1"):
        st = "success" if ok else "failure"
        return {"id": i, "name": name, "path": path and ".github/workflows/" + path, "event": event, "head_sha": sha,
                "head_branch": "b", "head_repo": "o/r", "pull_requests": [1] if event != "push" else [],
                "conclusion": st, "run_attempt": 1, "created_at": created, "run_started_at": created,
                "jobs": [{"id": i, "name": "j", "conclusion": st, "started_at": "2026-11-01T10:00:00Z",
                          "completed_at": "2026-11-01T10:05:00Z", "labels": ["L"], "runner_name": "r"}]}
    for label, rows in (("no creation time", [_r(1, "A", "a.yml", "pull_request", False, created=None),
                                              _r(2, "B", "b.yml", "push", True, sha="s2")]),
                        ("a name that isn't text", [_r(1, "CI", "ci.yml", "pull_request", True),
                                                    _r(2, 7, None, "push", False, sha="s2")]),
                        ("no creation time on a second event", [_r(1, "CI", "ci.yml", "pull_request", True),
                                                                _r(2, "CI", "ci.yml", "pull_request_target", False, created=None)]),
                        # Astra round 18: an empty creation time; a number for the pull requests; a step
                        # named with a number.
                        ("an empty creation time", [_r(1, "CI", "ci.yml", "pull_request", True, created=""),
                                                    _r(2, "Lint", "lint.yml", "push", True, sha="s2")]),
                        ("a number for its pull requests", [dict(_r(1, "CI", None, "pull_request", True), pull_requests=1, head_sha=None)]),
                        # Opus round 18: pull requests saved as GitHub's objects; a repository as a list.
                        ("pull requests as objects", [dict(_r(1, "CI", "ci.yml", "pull_request", False), head_sha=None, pull_requests=[{"number": 1}])]),
                        ("a repository as a list", [dict(_r(1, "CI", "ci.yml", "pull_request", False), head_sha=None, head_repo=["o/r"], pull_requests=[])]),
                        ("a step named with a number", [dict(_r(1, "CI", "ci.yml", "push", True), jobs=[{
                            "name": "test", "started_at": "2026-11-01T10:01:00Z",
                            "steps": [{"name": 7, "started_at": "2026-11-01T10:00:00Z", "completed_at": "2026-11-01T10:00:30Z"}]}])])):
        differential.write(t + "/s.jsonl", rows)
        r = run([M, "split", "--in", t + "/s.jsonl", "--json"])
        if r.returncode != 2 or "give a file fetch wrote" not in r.stderr:
            bad.append("split: a run with %s was read: %s%s" % (label, r.stdout[:200], r.stderr[-200:]))
    # Astra round 19: an invalid --setup-pattern stops before any step is read (main crashed only
    # when a step reached it); a lone surrogate in a field is a field of the wrong kind.
    differential.write(t + "/s.jsonl", [_r(1, "CI", "ci.yml", "push", True)])
    r = run([M, "split", "--in", t + "/s.jsonl", "--setup-pattern", "["])
    if r.returncode != 2 or "isn't a regular expression" not in r.stderr:
        bad.append("split: an invalid --setup-pattern was read: %s%s" % (r.stdout[:200], r.stderr[-200:]))
    # #47 review rounds 20-22 (Opus): re.compile raises ValueError for flags at odds, OverflowError
    # for a repeat too large, RecursionError for groups nested too deep and, on Python 3.9,
    # RuntimeError for a condition on a missing group; each stops with the same message, not a crash.
    for pattern in ("(?(1))", "(?a)(?u)", "a{4294967296}", "(" * 1000 + ")" * 1000):
        r = run([M, "split", "--in", t + "/s.jsonl", "--setup-pattern", pattern])
        if r.returncode != 2 or "isn't a regular expression" not in r.stderr:
            bad.append("split: --setup-pattern %s... crashed or was read: %s%s"
                       % (pattern[:15], r.stdout[:200], r.stderr[-200:]))
    differential.write(t + "/s.jsonl", [dict(_r(1, "CI", "ci.yml", "push", True), event="\ud800")])
    r = run([M, "split", "--in", t + "/s.jsonl"])
    if r.returncode != 2 or "give a file fetch wrote" not in r.stderr:
        bad.append("split: a lone surrogate was read: %s%s" % (r.stdout[:200], r.stderr[-200:]))
    # Astra round 17: a failed run whose commit is spelled in capitals fails that commit.
    sha = "abcdef" * 6 + "abcd"
    rows = [_r(1, "CI", "a.yml", "pull_request", True, sha=sha), _r(2, "CI", "b.yml", "pull_request", True, sha=sha),
            _r(3, "CI", "a.yml", "pull_request", False, sha=sha.upper())]
    differential.write(t + "/s.jsonl", rows)
    got = json.loads(run([M, "split", "--in", t + "/s.jsonl", "--json", "--workflow", "CI"]).stdout or "{}")
    if got.get("wait_all_workflows_commits") != 0:
        bad.append("split: a failed run with the commit in capitals left it all-passed: %r" % got.get("wait_all_workflows_commits"))

# Follow-ups from #46-#48's reviews (#49, #50, #51).
with tempfile.TemporaryDirectory() as t:
    # #50: an unreadable timestamp stops the read naming the file and the run, as any field of the
    # wrong kind does; a run with no id, or a job whose id is null, stops it too (main crashed on
    # the first, and read the second with every null-id job taken for one).
    rows = [_cr(62000 + i, [_J("test", 0, 100 + i, labels=("L",), group=1)]) for i in range(6)]
    bad_clock = copy.deepcopy(rows)
    bad_clock[2]["jobs"][0]["started_at"] = "soon"
    no_id = copy.deepcopy(rows)
    del no_id[3]["id"]
    null_job = copy.deepcopy(rows)
    null_job[1]["jobs"][0]["id"] = None
    for label, rs, want in (("an unreadable job start", bad_clock, "run 62002 has an unreadable timestamp"),
                            ("no run id", no_id, "has a field of the wrong kind: id"),
                            ("a null job id", null_job, "has a field of the wrong kind: job id")):
        r = _split(t, rs)
        if r.returncode != 2 or want not in r.stderr or "runs.jsonl" not in r.stderr:
            bad.append("read_runs: %s wasn't stopped by name: %s%s" % (label, r.stdout[:200], r.stderr[-300:]))
    # #50: an unknown group on a job that isn't measured leaves the group check on for the measured
    # one: test moved from group 1 to group 2 under the same labels.
    v, r = _cmp(t, [_cr(63000 + i, [_J("test", 0, 100 + i, labels=("L",), group=1),
                                    _J("lint", 0, 5, labels=("L",), group=None)]) for i in range(6)],
                [_cr(64000 + i, [_J("test", 0, 50 + i, labels=("L",), group=2),
                                 _J("lint", 0, 5, labels=("L",), group=None)]) for i in range(6)], "--job", "test")
    if "error" not in v or "runner group 1" not in r.stderr or "runner group 2" not in r.stderr:
        bad.append("compare #50: an unknown group on lint hid test's move between groups: %r" % (v.get("verdict") or r.stderr))
    # ... and when the measured job's own group is unknown somewhere, the count says how many of
    # the jobs checked have none (lint's aren't checked).
    lint = lambda: _J("lint", 0, 5, labels=("L",), group=None)
    rb_ = [_cr(63500 + i, [_J("test", 0, 100 + i, labels=("L",), group=1), lint()]) for i in range(6)]
    ra_ = [_cr(64500 + i, [_J("test", 0, 50 + i, labels=("L",), group=None if i == 0 else 1), lint()]) for i in range(6)]
    _cmp(t, rb_, ra_)
    r = run([M, "compare", "--before", t + "/b", "--after", t + "/a", "--job", "test"])
    if "since 1 of the 12 jobs read have none saved" not in r.stdout:
        bad.append("compare #50: the unknown-group count mixed checked and unchecked jobs: %s%s" % (r.stdout[-500:], r.stderr[-300:]))
    # #50: a move between groups names the run each was first seen in, on both sides.
    v, r = _cmp(t, [_cr(65000 + i, [_J("test", 0, 100 + i, labels=("L",), group=1)]) for i in range(6)],
                [_cr(66000 + i, [_J("test", 0, 50 + i, labels=("L",), group=2)]) for i in range(6)], "--label", "L")
    if "first in run 65000 before" not in r.stderr or "first in run 66000 after" not in r.stderr:
        bad.append("compare #50: a move between groups didn't name the runs: %r" % r.stderr)
    # #50: with --ran and no green run of that job on one side, the verdict names the job.
    skipped = lambda rid: _cr(rid, [_J("test", 0, 100, labels=("L",), group=1),
                                    _J("gate", 0, 0, labels=("L",), group=1, conclusion="skipped")])
    befores = [skipped(67000 + i) for i in range(6)]
    for x in befores:
        x["jobs"][1].update(started_at=None)
    v, r = _cmp(t, befores, [_cr(68000 + i, [_J("test", 0, 50, labels=("L",), group=1),
                                             _J("gate", 60, 5, labels=("L",), group=1)]) for i in range(6)], "--ran", "gate")
    if v.get("verdict_code") != "not_enough_runs" or "ran a job named 'gate' before" not in v.get("verdict", ""):
        bad.append("compare #50: --ran with no run of the job before didn't name it: %r" % (v.get("verdict") or v))
    # #51: a file where no run names its workflow file leaves every commit out, and says so once,
    # in the singular for one commit.
    rows = []
    for k, name in enumerate(("CI", "Lint")):
        x = _run(k, [_job("test", 100 * k, 100 * k + 1, 100 * k + 60)], 100 * k, name=name)
        x.update(path=None, head_sha="%040d" % 9, pull_requests=[9], head_branch="b9")
        rows.append(x)
    r = _split(t, rows)
    if "1 commit left out" not in r.stdout or "no commit has passing runs" in r.stdout:
        bad.append("split #51: a history with no workflow files misread its commits: %s" % r.stdout[-600:])
    # #49: tests notes what its ids can't tell: suite errors matched with numbers blanked, and
    # files named by absolute path under another checkout folder.
    def junit(folder, root, err):
        os.makedirs(folder, exist_ok=True)
        open(folder + "/r.xml", "w").write(
            '<testsuite name="s" file="%s/tests/test_a.py">%s<testcase classname="a" name="t1"/></testsuite>'
            % (root, '<error message="fixtures/http/%s missing"/>' % err if err else ""))
    junit(t + "/jb", "/opt/actions/work/r/r", "401")
    junit(t + "/ja", "/srv/runner-3/_work/r/r", "403")
    r = run([M, "tests", "--before", t + "/jb", "--after", t + "/ja", "--json"])
    notes = " ".join(json.loads(r.stdout).get("notes", [])) if r.stdout.startswith("{") else ""
    if "numbers blanked" not in notes or "/opt/actions/work/ before, /srv/runner-3/_work/ after" not in notes:
        bad.append("tests #49: no note for blanked suite-error numbers or a moved checkout: %s%s" % (r.stdout[-600:], r.stderr[-300:]))
    # Paths that differ only in their separators name no other folder.
    junit(t + "/jw", "C:\\w\\r", None)
    junit(t + "/jv", "C:/w/r", None)
    r = run([M, "tests", "--before", t + "/jw", "--after", t + "/jv", "--json"])
    if "( before,  after)" in r.stdout or "folder above them" in r.stdout:
        bad.append("tests #49: a note for paths that differ only in separators: %s" % r.stdout[-400:])
    junit(t + "/jc", "/opt/actions/work/r/r", None)
    r = run([M, "tests", "--before", t + "/jc", "--after", t + "/jc", "--json"])
    if r.returncode or json.loads(r.stdout).get("notes"):
        bad.append("tests #49: a note where nothing could change the reading: %s" % r.stdout[-400:])
# #51: differential's split oracle refuses a head that counts a commit with a failed run as
# all-passed, even where the base counts it so too.
class _Fake:
    def __init__(self, n):
        self.n = n

    def main(self, argv):
        print(json.dumps({"wait_all_workflows_commits": self.n, "ended_runs": 1, "passed_runs": 0}))
        return 0
with tempfile.TemporaryDirectory() as t:
    differential.write(t + "/s.jsonl", [dict(_run(1, [], 0), conclusion="failure")])
    if not differential.laxer_split(_Fake(1), _Fake(1), t + "/s.jsonl") or differential.laxer_split(_Fake(0), _Fake(0), t + "/s.jsonl"):
        bad.append("differential: a commit with a failed run counted all-passed went unseen, or one not counted was flagged")

# Never laxer than the base, on random histories (seeded: a failure names its seed, and
# `tools/differential.py BASE --seeds N` reproduces it; also takes --history FILE).
if BASE:
    found = differential.run_generated(BASE, range(200)) + differential.run_tidy(BASE, range(3))
    bad += ["laxer than the base: " + x for x in found]
    if not found:
        print("ok   never laxer than the base on 200 random histories, 3 tidy ones with fields mutated, and"
              " every compare and split above")
elif os.environ.get("GITHUB_EVENT_NAME", "").startswith("pull_request"):
    bad.append("never-laxer check not run on a pull request: no base measure.py (the checkout needs fetch-depth: 2)")
else:
    print("note never-laxer check not run: no base measure.py (set JOGGERNAUT_BASE_MEASURE to one, or run on"
          " a pull request's merge commit)")

# Never-started and skipped jobs are not work: they don't set the run's wall, the slowest
# path, runner-minutes, or a timed run in compare.
with tempfile.TemporaryDirectory() as t:
    skipped_run = _run(1, [_job("test", 0, 1, 30), _job("deploy", 30, 30, 100, conclusion="skipped")], 0)
    if mm.run_wall(skipped_run) != 30:
        bad.append("no-work jobs: a skipped job set the run's wait: %r" % mm.run_wall(skipped_run))
    chain, parts, _ = mm.path_split(skipped_run)
    if [j["name"] for j in chain] != ["test"] or abs(sum(parts.values()) - 30) > 1e-6:
        bad.append("no-work jobs: a skipped job was on the slowest path: %r %r" % ([j["name"] for j in chain], parts))
    if mm.run_minutes(skipped_run) != 1 or [j["name"] for j in mm.executions(skipped_run)] != ["test"]:
        bad.append("no-work jobs: a skipped job was charged runner-minutes: %r %r"
                   % (mm.run_minutes(skipped_run), [j["name"] for j in mm.executions(skipped_run)]))
    for side, base_id, secs in (("b", 101, 50), ("a", 201, 10)):
        rows = []
        for i in range(5):
            t0 = (base_id + i) * 4000
            rows.append(_run(base_id + i, [_job("docs", t0, t0, t0 + secs, conclusion="skipped")], t0))
        with open(os.path.join(t, side), "w") as f:
            f.write("".join(json.dumps(x) + "\n" for x in rows))
    r = run([M, "compare", "--before", t + "/b", "--after", t + "/a", "--json"])
    v = json.loads(r.stdout) if r.returncode == 0 else {}
    if r.returncode != 0 or v.get("verdict_code") != "not_enough_runs" or v.get("before_runs") != 0 \
            or v.get("after_runs") != 0 or sum(1 for x in v.get("excluded", []) if x[2] == "no job started") != 10:
        bad.append("compare: runs whose jobs never started were timed: %r\n%s%s"
                   % (v.get("verdict") or r.stdout[:200], r.stderr[-300:]))

# tools/check.py's leak scan: a leak after an allowed address on the same line is still found
import importlib.util  # noqa: E402
_here = os.getcwd()
_spec = importlib.util.spec_from_file_location("repo_check", os.path.join(ROOT, "tools/check.py"))
repo_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(repo_check)  # chdirs to ROOT
_t = tempfile.mkdtemp(prefix="joggernaut-selftest-")
try:
    os.chdir(_t)
    _before = len(bad)
    for text, flagged in (("Co-Authored-By: X <noreply@anthropic.com>\n", False),
                          ("noreply@anthropic.com and bob" + "@gmail.com\n", True),
                          ("host 172." + "16.0.5\n", True),
                          ("host 172." + "31.255.1\n", True),
                          ("version 172.32.0.1\n", False)):
        with open("f.md", "w") as f:
            f.write(text)
        del repo_check.errors[:]
        repo_check.check_leaks()
        if bool(repo_check.errors) != flagged:
            bad.append("check.py leak scan on %r: %r" % (text, repo_check.errors))
    os.remove("f.md")
    os.makedirs("tools", exist_ok=True)
    with open("tools/check.py", "w") as f:
        f.write("contact bob" + "@gmail.com\n")
    del repo_check.errors[:]
    repo_check.check_leaks()
    if not any(e.startswith("tools/check.py:") for e in repo_check.errors):
        bad.append("check.py leak scan skipped tools/check.py itself: %r" % repo_check.errors)
    if len(bad) == _before:
        print("ok   check.py leak scan finds a leak after an allowed address on the same line")
finally:
    os.chdir(_here)
    shutil.rmtree(_t)

# GitHub data is UTF-8 whatever the locale says: saved answers and failed.txt are read,
# non-ASCII names are printed, and check.py reads the repository's UTF-8 files.
import copy  # noqa: E402
with tempfile.TemporaryDirectory() as t:
    saved = os.path.join(t, "saved")
    os.makedirs(saved)
    recs = [json.loads(l) for l in open(E + "/ci-diagnose/repo/ci-history/runs.jsonl") if l.strip()][:1]
    raw, jobs = _raw(copy.deepcopy(recs[0]))
    raw["name"] = "CI café"
    jobs[0]["name"] = "test é"
    with open(os.path.join(saved, "runs.json"), "w", encoding="utf-8") as f:
        json.dump({"total_count": 1, "workflow_runs": [raw]}, f, ensure_ascii=False)
    with open(os.path.join(saved, "jobs-%d.json" % raw["id"]), "w", encoding="utf-8") as f:
        json.dump({"total_count": len(jobs), "jobs": jobs}, f, ensure_ascii=False)
    r = subprocess.run([sys.executable, M, "split", "--runs-dir", saved], capture_output=True,
                       text=True, encoding="utf-8", env=ascii_env)
    if r.returncode != 0 or "café" not in r.stdout or "test é" not in r.stdout:
        bad.append("utf8: saved answers weren't read or printed under a C locale\n%s%s"
                   % (r.stdout[-300:], r.stderr[-300:]))
    row = _run(1, [_job("test", 0, 1, 30)], 0, name="CI café")
    with open(os.path.join(t, "runs.jsonl"), "w", encoding="ascii") as f:
        f.write(json.dumps(row) + "\n")
    r = subprocess.run([sys.executable, M, "split", "--in", os.path.join(t, "runs.jsonl")],
                       capture_output=True, text=True, encoding="utf-8", env=ascii_env)
    if r.returncode != 0 or "café" not in r.stdout:
        bad.append("utf8: split printed a non-ASCII name badly under a C locale\n%s%s"
                   % (r.stdout[-300:], r.stderr[-300:]))
    failed = _run(2, [_job("test", 0, 1, 30, conclusion="failure")], 100, name="CI café")
    failed.update(id=90001, conclusion="failure", event="push", head_branch="main")
    with open(os.path.join(t, "one.jsonl"), "w", encoding="ascii") as f:
        f.write(json.dumps(failed) + "\n")
    os.makedirs(os.path.join(t, "reports", "90001"))
    with open(os.path.join(t, "reports", "90001", "failed.txt"), "w", encoding="utf-8") as f:
        f.write("tést\n")
    r = subprocess.run([sys.executable, M, "flaky", "--in", os.path.join(t, "one.jsonl"),
                        "--reports", os.path.join(t, "reports")],
                       capture_output=True, text=True, encoding="utf-8", env=ascii_env)
    if r.returncode != 0 or "tést" not in r.stdout:
        bad.append("utf8: failed.txt or its name wasn't read or printed under a C locale\n%s%s"
                   % (r.stdout[-300:], r.stderr[-300:]))
    r = subprocess.run([sys.executable, "tools/check.py"], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", env=ascii_env)
    if r.returncode != 0:
        bad.append("utf8: check.py failed under a C locale\n%s%s" % (r.stdout[-300:], r.stderr[-300:]))

# check_evidence validates every table row, not only rows whose first cell is a link.
_ev_dir = tempfile.mkdtemp(prefix="joggernaut-selftest-")
try:
    os.chdir(_ev_dir)
    os.makedirs("skills/x/references")
    ev_path = "skills/x/references/evidence.md"
    open(ev_path, "w").write("| Source | What it reports | Grade |\n|---|---|---|\n| no link | a claim | A |\n")
    del repo_check.errors[:]
    repo_check.check_evidence()
    if not any("source cell needs one https link" in e for e in repo_check.errors):
        bad.append("check.py evidence check skipped a row without a link: %r" % repo_check.errors)
    for invalid in ("Source", "[A](https://example.com/a) [B](https://example.com/b)"):
        open(ev_path, "w").write("| %s | a claim | A |\n" % invalid)
        repo_check.errors.clear()
        repo_check.check_evidence()
        if not any("source cell needs one https link" in e for e in repo_check.errors):
            bad.append("check.py accepted an invalid source cell: %s" % invalid)
    open(ev_path, "w").write("| [A](https://example.com/a) | claim | Z | A |\n")
    repo_check.errors.clear()
    repo_check.check_evidence()
    if not any("expected a source, claim and grade" in e for e in repo_check.errors):
        bad.append("check.py accepted an extra column after an invalid grade")
    open(ev_path, "w").write("| Source | What it reports | Grade |\n|---|---|---|\n"
                             "| [A](https://example.com/a) | a claim | A |\n")
    del repo_check.errors[:]
    repo_check.check_evidence()
    if repo_check.errors:
        bad.append("check.py evidence check rejected a valid row: %r" % repo_check.errors)
finally:
    os.chdir(_here)
    shutil.rmtree(_ev_dir)

# ci-guard's pre-push template, in scratch git repositories under each shell present
import selftest_hook  # noqa: E402
selftest_hook.selftest(bad)

for b in bad:
    print("FAIL " + b)
print("selftest: %d problem(s)" % len(bad))
sys.exit(1 if bad else 0)
