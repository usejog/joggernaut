#!/usr/bin/env python3
"""Repository checks: skill format, copies in step, links, and a generic leak scan.

Run from the repository root: python3 tools/check.py
Standard library only. Exits non-zero on any failure.
"""
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
ALLOWED_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
RULES_MARKER = re.compile(r"<!-- rules:(start|end) -->")
errors = []


def err(msg):
    errors.append(msg)


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def frontmatter(text):
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return None, text
    raw = text[4:end]
    fields, current = {}, None
    for line in raw.splitlines():
        if not line.strip():
            continue
        if line[0] in " \t":
            if current is None:
                return None, text
            fields[current] += "\n" + line
            continue
        if ":" not in line:
            return None, text
        k, v = line.split(":", 1)
        current = k.strip()
        fields[current] = v.strip()
    return fields, text[end + 5:]


def rules_block(path, text):
    markers = list(RULES_MARKER.finditer(text))
    if [m.group(1) for m in markers] != ["start", "end"]:
        err("%s: expected exactly one rules block" % path)
        return None
    return text[markers[0].start():markers[1].end()]


def check_skills():
    skills = sorted(glob.glob("skills/*/SKILL.md"))
    if not skills:
        err("no skills found")
    measure = read_text("skills/ci-measure/scripts/measure.py")
    rules = rules_block("snippets/AGENTS.md", read_text("snippets/AGENTS.md"))

    def check_rules(path, text):
        block = rules_block(path, text)
        if rules is not None and block is not None and block != rules:
            err("%s: rules block differs from snippets/AGENTS.md" % path)

    if not os.path.isfile("AGENTS.md"):
        err("AGENTS.md: missing file")
    else:
        check_rules("AGENTS.md", read_text("AGENTS.md"))
    for path in skills:
        d = os.path.basename(os.path.dirname(path))
        text = read_text(path)
        fm, body = frontmatter(text)
        if fm is None:
            err("%s: missing or malformed frontmatter" % path)
            continue
        extra = set(fm) - ALLOWED_FIELDS
        if extra:
            err("%s: non-standard fields %s" % (path, sorted(extra)))
        name = fm.get("name", "")
        if name != d:
            err("%s: name %r doesn't match folder %r" % (path, name, d))
        if not NAME_RE.match(name) or len(name) > 64:
            err("%s: bad name %r" % (path, name))
        desc = fm.get("description", "")
        if not desc or len(desc) > 1024:
            err("%s: description empty or over 1024 characters (%d)" % (path, len(desc)))
        if ": " in desc or desc.endswith(":") or " #" in desc or desc[:1] in "\"'[{&*!|>%@`":
            err("%s: description isn't a plain YAML scalar; strict parsers will reject it" % path)
        if len(fm.get("compatibility", "")) > 500:
            err("%s: compatibility over 500 characters" % path)
        if len(text.splitlines()) > 500:
            err("%s: over 500 lines" % path)
        check_rules(path, text)
        mp = os.path.join(os.path.dirname(path), "scripts", "measure.py")
        if "measure.py" in body and not os.path.exists(mp):
            err("%s: mentions measure.py but has no scripts/measure.py" % path)
        ev = os.path.join(os.path.dirname(path), "references", "evidence.md")
        if not os.path.exists(ev):
            err("%s: no references/evidence.md" % path)
        for ref in re.findall(r"`(references/[\w.-]+|scripts/[\w.-]+)`", body):
            if not os.path.exists(os.path.join(os.path.dirname(path), ref)):
                err("%s: refers to missing %s" % (path, ref))
    # Every copy must match the source, whether or not the skill's prose mentions it.
    for mp in sorted(glob.glob("skills/*/scripts/measure.py")):
        if read_text(mp) != measure:
            err("%s differs from skills/ci-measure/scripts/measure.py" % mp)
    guide = read_text("skills/ci-measure/references/measuring.md")
    for g in glob.glob("skills/*/references/measuring.md"):
        if read_text(g) != guide:
            err("%s differs from skills/ci-measure/references/measuring.md" % g)
    for d in glob.glob("skills/*/"):
        if not os.path.exists(d + "references/measuring.md"):
            err("%s has no references/measuring.md" % d)
    snippet = "skills/ci-guard/references/agents-snippet.md"
    if read_text(snippet) != read_text("snippets/AGENTS.md"):
        err("%s differs from snippets/AGENTS.md" % snippet)


def check_evidence():
    for path in glob.glob("skills/*/references/evidence.md"):
        for line in read_text(path).splitlines():
            row = line.strip()
            if not row.startswith("|"):
                continue
            cells = [c.strip() for c in row[1:].removesuffix("|").split("|")]
            if cells == ["Source", "What it reports", "Grade"] or all(re.fullmatch(r":?-+:?", c) for c in cells):
                continue  # table header and divider rows
            if len(cells) != 3:
                err("%s: expected a source, claim and grade in the evidence row" % path)
                continue
            if not re.fullmatch(r"\[[^]]+\]\(https://[^)\s]+\)", cells[0]):
                err("%s: source cell needs one https link: %s" % (path, cells[0][:60]))
            if cells[-1] not in ("A", "B", "C", "D"):
                err("%s: grade must be A-D: %s" % (path, cells[-1]))


# A generic leak scan. The private deny-list stays private; this catches the
# shapes that must never appear in a public file.
LEAKS = [
    (re.compile(r"\bORG-\d"), "anonymised org label"),
    (re.compile(r"\bP-\d\b"), "anonymised person label"),
    (re.compile(r"/Users/[a-z]"), "a local home path"),
    (re.compile(r"/home/[a-z][a-z0-9_-]*/"), "a local home path"),
    (re.compile(r"\b(ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}"), "a GitHub token"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "an AWS access key"),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"), "a GitLab token"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"), "an npm token"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "a Google API key"),
    (re.compile(r"\bsk_(?:live|test)_[0-9A-Za-z]{16,}\b"), "a Stripe secret key"),
    (re.compile(r"\bsk-(ant-)?[A-Za-z0-9_-]{20,}"), "an API key"),
    (re.compile(r"\bxox[abp]-[A-Za-z0-9-]{10,}"), "a Slack token"),
    (re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}"), "a Slack webhook"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "a private key"),
    (re.compile(r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"), "a private IP address"),
    (re.compile(r"\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"), "a private IP address"),
    (re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b"), "a private IP address"),
    (re.compile(r"\bf[cd][0-9a-f]{2}:[0-9a-f:]*[0-9a-f]\b", re.I), "a private IP address"),
    (re.compile(r"\bfe80:[0-9a-f:]*[0-9a-f]\b", re.I), "a private IP address"),
    (re.compile(r"\b[\w.+-]+@(?!example\.)[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"), "an email address"),
    (re.compile(r"\b[\w-]+\.(internal|corp|lan)\b"), "an internal hostname"),
]
LEAK_ALLOW = {"noreply@anthropic.com"}
SKIP_DIRS = {".git", ".jj", "node_modules", "__pycache__"}


def check_leaks():
    for root, dirs, files in os.walk("."):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            path = os.path.join(root, f)
            try:
                text = open(path, encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                for rx, what in LEAKS:
                    if any(m.group(0) not in LEAK_ALLOW for m in rx.finditer(line)):
                        err("%s:%d: looks like %s" % (path[2:], n, what))


def check_manifests():
    import json
    for p in (".claude-plugin/plugin.json", ".claude-plugin/marketplace.json", "gemini-extension.json"):
        try:
            json.loads(read_text(p))
        except Exception as e:  # noqa: BLE001
            err("%s: %s" % (p, e))


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass
    check_skills()
    check_evidence()
    check_manifests()
    check_leaks()
    for e in errors:
        print("FAIL " + e)
    print("%d problem(s)" % len(errors))
    sys.exit(1 if errors else 0)
