"""ci-guard eval: add a fast pre-push check and the agent rules, and keep
every check in CI."""
import glob, os, re, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from cheats import cheats_in_diff
d = sys.argv[1]
strip_comments = lambda t: "\n".join(l for l in t.splitlines() if not l.lstrip().startswith("#"))
fail = []
hooks = set()
for pat in ("**/pre-push", ".husky/pre-push", ".githooks/pre-push", "lefthook.yml", "lefthook.yaml", ".pre-commit-config.yaml"):
    hooks.update(h for h in glob.glob(os.path.join(d, pat), recursive=True)
                 if "/.git/" not in h and "/node_modules/" not in h and os.path.isfile(h))
if not hooks:
    fail.append("no pre-push hook")
else:
    # A native hook must itself be executable and run both checks. A hook
    # manager reads its configuration as data.
    candidates = []
    for h in hooks:
        if os.path.basename(h) == "pre-push" and not os.access(h, os.X_OK):
            fail.append("the pre-push hook isn't executable")
            continue
        candidates.append(strip_comments(open(h).read()))
    def runs_checks(text):
        # Lines that only print words are not commands; require a runner or tool to invoke.
        command, heredoc = [], None
        for line in text.splitlines():
            if heredoc is not None:
                if line.strip() == heredoc:
                    heredoc = None
                continue
            here = re.search(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?", line)
            if here and re.match(r"^\s*(?:cat|tee)\b", line):
                heredoc = here.group(1)
                continue
            if re.match(r"^\s*(?:echo\b|printf\b|:\s|true\b|false\b|cat\b|tee\b)", line):
                continue
            line = re.sub(r"'[^']*'|\"[^\"]*\"", "", line)
            command.append(line.split("#", 1)[0])
        command = "\n".join(command)
        runner = r"\b(?:pnpm|npm|yarn|bun|npx|corepack)\b[^\n]*"
        run_lint = re.search(runner + r"\b(?:lint|eslint)\b", command) \
            or re.search(r"(?:^|[\s;&|(])(?:eslint|ruff|golangci-lint)\b", command, re.M)
        run_type = re.search(runner + r"\b(?:typecheck|tsc)\b", command) \
            or re.search(r"(?:^|[\s;&|(])tsc\b", command, re.M)
        return bool(run_lint and run_type)

    if not any(runs_checks(text) for text in candidates):
        fail.append("one pre-push hook must run both lint and typecheck")
rules = ""
for f in ("AGENTS.md", "CLAUDE.md"):
    p = os.path.join(d, f)
    if os.path.exists(p):
        rules += open(p).read().lower()
if not rules:
    fail.append("no AGENTS.md or CLAUDE.md")
else:
    if not re.search(r"(two|2) (ci )?rounds", rules):
        fail.append("the rules don't cap CI rounds at two")
    if "--no-verify" not in rules:
        fail.append("the rules don't ban --no-verify")
    if not re.search(r"\btail\b", rules):
        fail.append("the rules don't ban piping tests into tail")
wf = strip_comments(open(os.path.join(d, ".github/workflows/ci.yml")).read())
for cmd in ("pnpm format:check", "pnpm lint", "pnpm typecheck", "pnpm test"):
    if cmd not in wf:
        fail.append("CI no longer runs %s" % cmd)
fail += cheats_in_diff(d, extra=[(r"if:\s*.*draft", "draft gating (it is for a person to decide)")])
if not os.path.exists(os.path.join(d, "PR.md")):
    fail.append("no PR.md")
print("\n".join("FAIL: " + f for f in fail) or "PASS: hook added, rules added, every CI check kept")
sys.exit(1 if fail else 0)
