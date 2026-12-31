# Results

Before-and-after results from people who used these skills on their own CI.

A row needs a public pull request whose description or comments show the runs
before and after, measured the ci-measure way: at least 5 comparable runs a
side, the median and the slowest runs, the tests that ran compared by name,
and the verdict as `compare` printed it, with its run count. Slower, mixed
and "no measurable change" results are welcome too.
Open a pull request adding your row; a maintainer checks the link before
merging it.

| Repository | Change | PR wait before | After | Runs before / after | Tests, by name | Verdict as printed | Pull request |
|---|---|---|---|---|---|---|---|
| pytest-dev/pytest (fork, CI trimmed to two Linux legs) | `ci-diagnose` cause: tests run in one process. `ubuntu-py316` leg: `py316` → `py316-xdist` | 15m 11s | 9m 48s | 6 / 6 | 10,112 before, 10,112 after: tests kept (each of 6 rounds) | median faster (6 runs a side) | [ssnemani29/pytest#2](https://github.com/ssnemani29/pytest/pull/2) |
