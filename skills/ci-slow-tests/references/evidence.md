# Evidence for ci-slow-tests

We checked the first table on 23 and 27 Nov 2026. Each later section
gives its own date. The numbers come from the teams that measured them.

Grades: **A** measured, first person, named repository or company; **B**
measured, first person, unnamed; **C** vendor or company figures without a
measured CI result; **D** opinion, a prompt or a restatement.

| Source | What it reports | Grade |
|---|---|---|
| [Rodrigo Roim, OpenAI Developers blog (Core Experimentation team), 14 Oct 2026](https://developers.openai.com/blog/maintaining-software-with-the-gpt-6-family) | Adding a missing mock cut a 63-test suite from 592.6 s to 29.8 s, with all 63 tests retained. | A |
| [Owen Gretzinger (@owengretzinger), Boardy, 30 Oct 2026](https://x.com/owengretzinger/status/2116291924219060319) | Vitest gave every test file a fresh worker that imported the whole app; with `isolate: false`, each shard went from 100 seconds to 35, with a hook that resets state after every file. | A |
| [Linear engineering blog, 21 Sep 2026](https://linear.app/now/ci-bottleneck-reworked) | Turning off Vitest isolation, opt-in for eligible files with teardown, took the slowest shard from roughly 300–379 s to about 195 s. | A |
| [Sean Ireton (@sireton_builds), Sidelab, 4 Nov 2026](https://x.com/sireton_builds/status/2117864723404451924) | After speeding up a slow test, the agent broke the code on purpose to make sure the faster test still catches the bug. | A |
| [StoatFlow (Hartmut Armbruster), 26 Aug 2026, postscript of 10 Oct](https://stoatflow.io/blog/ci-runner-platform-case-study) | GitHub Actions on a third-party runner, the `integration-test` job on the same 8 vCPU: six forks 23m53s, since Gradle "deals test classes to forks round-robin when the task starts"; twelve forks 16m40s–18m16s; groups that "follow functional areas", the three largest "split by measured duration", 10m43s. The page doesn't give run counts; the twelve-fork figure is a range. | A |
| [Home Assistant developers' blog, 9 May 2024](https://contributors.home-assistant.io/blog/2024/05/09/improving-ci-test-execution) | "Each pytest job needed to discover all tests"; a separate job now discovers and splits them into 10 groups: "Not doing full-discovery in each test runner saves us 3 hours on each full run!" (runner time; the page doesn't give its method). | A |
| [Evil Martians (Igor Platonov, Travis Turner), on its client Whop's suite, 3 Sep 2025](https://evilmartians.com/chronicles/the-whop-chop-how-we-cut-a-rails-test-suite-and-ci-time-in-half) | Evil Martians measured the work it was paid to do on Whop's CI ("our client Whop"; DECISIONS.md, "A consultancy's measurement of its client's CI, cited as such"). In `config/environments/test.rb`: `verbose_query_logs` and query log tags off, `log_level = :fatal`; a custom Sentry logger (`app/services/sentry_log.rb`) "was still active, even though the main gem was disabled for the test environment", so the team faked Sentry. "CI Run (16 parallel processes)": "Before: ~4 minutes", "After: ~2 minutes", the changes together; "Disabling the verbose query logs did the heavy lifting, with the Sentry optimization providing an additional gain." The test count isn't given. | A |

## Setups checked on 12 Dec 2026

| Source | What it reports | Grade |
|---|---|---|
| [TripEagle, 18 Nov 2026](https://bksoftwaredevelopment.com/blog/fast-database-tests-migrate-a-template-once) | Replacing 93 migrations per database test with a migrated template and a copy per test took the three CI jobs from 11–15 minutes each to 6 or 7. The sum of test times across shards went from 2,076 s to 962 s. | A |
| [ClickHouse/nerve #826, 8 Dec 2026](https://github.com/ClickHouse/nerve/pull/826) | Hosted pytest times were 1,058 s on main, 677 s with a database template and a change to test hashing together, then 229 s with four workers. Eight took 225 s with a failure. The four-worker run kept the same counts. | A |
| [Boardy, 30 Oct 2026](https://x.com/owengretzinger/status/2116291924219060319) | Moving migration checks and other apps' tests out of the first shard into a separate job saved two minutes. | A |

[PostgreSQL's CREATE DATABASE reference](https://www.postgresql.org/docs/current/sql-createdatabase.html)
describes template copies, connection limits during copying, transaction
restrictions and the database settings and privileges that stay behind.

## How the platform behaves, from its own docs

Not results: what the vendor documents, re-read on 23 Nov 2026 (the
pytest-split, Playwright and Rails entries read on 27 Nov 2026). A claim
marked "GitHub docs" or "Go's docs" in `SKILL.md` rests on one of these.

- [GitHub Docs: GitHub-hosted runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners): each job gets a fresh environment: a new virtual machine, or for single-CPU `ubuntu-slim` a new container on a shared VM (15-minute job limit); `ubuntu-latest` has 4 CPUs on public repositories and 2 on private ones.
- [GitHub Docs: Actions runner pricing](https://docs.github.com/en/billing/reference/actions-runner-pricing): GitHub rounds the minutes and partial minutes each job uses up to the nearest whole minute.
- [Vitest: `isolate`](https://vitest.dev/config/isolate): defaults to `true`, running each test file in an isolated environment.
- [pytest-split README](https://github.com/jerry-git/pytest-split): `--store-durations` writes `.test_durations` to keep in the repository; a test with no recorded duration gets the average; `duration_based_chunks`, the default, "is **incompatible** with test-order-randomization plugins", which can put some tests in several groups and others in none.
- [Playwright: sharding](https://playwright.dev/docs/test-sharding): `--shard=x/y`; "Playwright Test defaults to file-level granularity, meaning entire test files are assigned to shards".
- [Rails guides: configuring, `config.log_level`](https://guides.rubyonrails.org/configuring.html#config-log-level): "This option defaults to `:debug` for all environments except production, where it defaults to `:info`."
- [Ruby: Logger](https://docs.ruby-lang.org/en/3.4/Logger.html): called with a block, "the block is not evaluated unless the log level permits the entry actually to be written", while in "the string form" "the string is always evaluated, regardless of the log level".
