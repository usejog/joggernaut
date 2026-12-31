# Measuring, in short

The same in every skill's folder, so a skill installed alone can measure.
`MEASURE` below means `python3 <this skill's folder>/scripts/measure.py`: the
copy beside this file, not a script in the repository being measured. Run it
from the repository root. `fetch` writes under `.joggernaut/` and adds
the folder to `.git/info/exclude`. Keep any manual downloads private
and outside commits.

Local reports need Python 3.9+. For authorized live reads, also check
the GitHub CLI login with `gh auth status`. If it fails, ask the person
to sign in before making those calls.

## Contents

- [When the agent may not run the script's GitHub calls](#when-the-agent-may-not-run-the-scripts-github-calls)
- [Baseline, before any change](#baseline-before-any-change)
- [While the pull request is open](#while-the-pull-request-is-open)
- [After merge](#after-merge)
- [How compare decides, and why 5](#how-compare-decides-and-why-5)
- [Break-it probe](#break-it-probe)

## When the agent may not run the script's GitHub calls

Some teams guard what their agents run. `fetch` and `cachelog` run `gh`, and
`fetch` runs `git` to check that its output isn't tracked. Everything else
only reads files. If the person's policy permits direct GET calls,
save GitHub's answers and point `split` or `flaky` at that folder.
With a folder the script starts no process. Respect restrictions on
the script itself. For offline work, use only supplied files.

```sh
(
set -eC  # stop on error and refuse to overwrite files
umask 077
tracked=$(git ls-files .joggernaut)
test -z "$tracked"
test ! -L .joggernaut
mkdir -p .joggernaut
mkdir .joggernaut/saved  # must be new
gh api --method GET --paginate --slurp repos/OWNER/NAME/actions/workflows/ci.yml/runs \
  -f event=pull_request -f status=completed -f per_page=100 \
  -f created='START..YYYY-MM-DDTHH:MM:SSZ' > .joggernaut/saved/runs.json   # a few days; every page in one file
# then, for each run id in it (filter=all keeps the attempts before a rerun):
gh api --method GET --paginate --slurp repos/OWNER/NAME/actions/runs/RUN_ID/jobs \
  -f filter=all -f per_page=100 > .joggernaut/saved/jobs-RUN_ID.json
MEASURE split --runs-dir .joggernaut/saved
)
```

If a step fails, stop. Use a fresh directory for the next download.

Keep the `jobs-RUN_ID.json` name for empty job lists. The file name is
the only way to tell which run an empty page belongs to. Overlapping
pages count a run or job once; if copies disagree, save the pages again.
When joining JSONL files from `fetch`, keep one row per run: `split`,
`flaky` and `compare` refuse a repeated run id. A run with
no jobs saved, fewer jobs than its pages' count, or only its latest
attempt's jobs is left out and named; more than one in 20 stops it. A run
that waited for a maintainer's approval (a fork's pull request) starts as
attempt 2, and its first attempt made no jobs, so it reads the same as a
rerun saved without `filter=all`: save that attempt's own answer beside the
rest (`gh api --method GET repos/OWNER/NAME/actions/runs/RUN_ID/attempts/1 >
.joggernaut/saved/attempt-RUN_ID-1.json`), and the run is read. This is
for describing runs. `compare` refuses a folder: a saved listing can't show
the query that filled it (a listing of successes alone is complete by its
own count, with every failure missing), so a verdict reads only files
`fetch` wrote.

## Baseline, before any change

If `git ls-files .joggernaut` lists anything, the folder is tracked: stop
and ask before writing there. Pick the `--created` time before you look, a
few hours ago, so every run up to it has finished. Reuse a saved baseline only
if the commands it records fetched this way; otherwise record it again.

```sh
MEASURE fetch --repo OWNER/NAME --workflow ci.yml --event pull_request --limit 150 \
  --created '<=YYYY-MM-DDTHH:MM:SSZ' \
  --out .joggernaut/before.jsonl &&   # several workflows: before-<name>.jsonl each
MEASURE split --in .joggernaut/before.jsonl
```

`split` heads its output with the PR wait of one group of runs. Runs that
ran different jobs (a path filter, an `if:`, a suite skipped on docs-only
pushes) wait different times, so it groups the successful runs by the
longest job each one ran, lists the groups (the six with the most of the
wait; `--json` has all) with each one's run count, median, slowest runs and
share of the total wait, and heads with the group of 5 runs or more that
holds the most of the wait (`--cohort JOB` picks another). The median over
all of them comes last, labelled as a blend; it is no group's wait. The
slowest path is the chain of jobs that decided when each run ended, read
from the jobs' times; it runs through the jobs of called (reusable)
workflows, which GitHub lists in the caller's run as `CALLER / JOB`.

If GitHub answers a read with a server error (HTTP 5xx), drops the
connection or cuts the answer off, `fetch` tries twice more, waiting a few
seconds between tries. A run whose jobs still can't be read is left out
and named (`left out: run N (failure), jobs read failed 3 times: HTTP
502`), never written without its jobs. If more than one run in 20 (or more
than one, in a short fetch) can't be read, `fetch` stops: fetch again
later. A window read whole (`START..END`, the after side below) stops at
the first such run and isn't written, since the run left out could be a
failure the comparison must count: fetch it again.
A rate limit stops `fetch` at once, with the time it resets.
Even on a successful read, the distinct job ids must account for every
page's `total_count`. If the count is missing or doesn't match, or two
copies of a job disagree, `fetch` stops without replacing the old file.
With `--created`, the run listing must agree across pages too: the same
count, and the same record wherever a run id repeats. Only distinct runs
count towards the window or the baseline's limit.

Write `.joggernaut/baseline.md`: workflow, job and runner label measured, run
count, median and the slowest runs as `split` printed them (and the group
they describe, when it prints groups), any runs `fetch` left out, the tests that ran
(from the JUnit report CI saves, or the runner's count if there is none), and
these commands.

## While the pull request is open

Put the baseline and the branch's own runs in the description, marked
**provisional**. Before asking for review, compare the tests that ran on the
branch with the baseline (`MEASURE tests`, below): a lost test fails the
change now, not after merge.

## After merge

Fetch the baseline again by replaying the exact `fetch` command it
recorded (the same range, limit, workflow and event): the same runs, each
now read by this `fetch`, which refuses any still going. Then the window
after the merge:

```sh
# Replace the first command with the baseline's exact fetch.
MEASURE fetch --repo OWNER/NAME --workflow ci.yml --event pull_request --limit 150 \
  --created '<=YYYY-MM-DDTHH:MM:SSZ' --out .joggernaut/before.jsonl &&
MEASURE fetch --repo OWNER/NAME --workflow ci.yml --event pull_request \
  --created 'MERGE-TIME..WINDOW-END' --out .joggernaut/after.jsonl   # times as YYYY-MM-DDTHH:MM:SSZ
```

If either `fetch` refuses, stop: anything after it would read an older file.
Then keep the runs that tested the fix's branch, judged from each run's own
record the same way on both sides:

- The branch: `compare --base BRANCH` (the branch the fix merged into)
  keeps only pull request runs whose recorded target is that branch alone
  (`fetch` records it, looking through every page of the head branch's pull
  requests once the pull request has closed) and pushes to it. A branch
  used for several bases doesn't identify one. Everything else is left out on
  both sides whether it passed or failed, fork runs included (closed fork
  pull requests can't be found), so a gap in the record can't shift the
  failure rate.
- A pull request run tests its merge commit with the base as it was when
  the run started: the `HEAD is now at … Merge HEAD into BASE` line
  `actions/checkout` prints names that base.
- Leave out workflows that check out the pull request's head instead of
  the merge commit.
- On the after side, also require the fix in that base or commit
  (`git merge-base --is-ancestor FIX_SHA BASE`), with no revert of it there.
  Use the actual landed SHA. A negative ancestry result across a shallow
  boundary or an error leaves the answer unknown. Check the fix and
  any reverts with adequate history before counting that run.
- On the after side, a run that passed but prints no such line is unknown:
  leave it out. A failed or cancelled run that stopped before that line
  (before checkout, or in it) stays: it is never timed, and its failure or
  cancellation counts.

Write the kept runs, one line each as `fetch` wrote them, to
`before-fix.jsonl` and `after-fix.jsonl`, and compare those, with the
same `--event` as the fetches (`pull_request` unless you gave another):

```sh
MEASURE compare --before .joggernaut/before-fix.jsonl --after .joggernaut/after-fix.jsonl \
  --event pull_request --base main --label RUNNER-LABEL &&
MEASURE tests --before JUNIT-BEFORE --after JUNIT-AFTER   # each downloaded into a new, empty folder
```

Add `--job NAME` to `compare` when jobs run on different runners.
Choose the window before looking (a day or two after the merge, say), and
fetch it only once it has ended and every run created in it has finished;
`fetch` refuses it otherwise, and refuses a window with more runs than
`--limit`. Fast runs finish first, so stopping at the fifth run to
finish keeps the fastest of the window and can pass for a speedup with no
change at all. `fetch` records its window on each run (`fetch_window`), and
`compare` refuses a side fetched without `--created`; a file that records
none (an older `measure.py`'s, or one built by hand) is compared, with a
line saying how its sides were read isn't known.

**Daily rates.** A common `START..END` window includes quiet time at
both ends. A date includes its whole UTC day, and a timestamp names an
instant. A single date covers one day. For example, 70 runner-minutes
during two busy days of a seven-day window average 10 per day.
`split --json` gives the exact span in `span_seconds` and labels it in
`span_basis`. The daily runner-minute averages in `compare --json` use
`span_basis_before` and `span_basis_after`. Where a window is one-sided,
mixed, missing or inconsistent, both commands fall back to the first
and last observed run starts. Below one day neither gives a rate.

A window label alone can't prove a supplied file is complete. Check
the fetch and any filters. These rates describe the selected runs.
For cost comparisons use complete windows, include failed and cancelled
work, and check whether push volume changed.

If a workflow changed its display name, select it by file name
(`--workflow ci.yml`). `compare` refuses a selection that leaves out runs
of the same file or workflow id on the chosen event and base: the missing
runs might be the failures.

Runs that ran different jobs did different work. `compare` reads a run's
work, as far as the jobs list shows it, as the set of jobs it ran (names
with counts, so matrix legs count):

- one set on both sides: whole runs compare as before;
- one set on each side, different between them: the verdict ends in
  `_jobs_changed` (`faster_jobs_changed`, say) and is never a plain one. It
  holds only if the workflow's diff explains every difference (jobs
  folded, split or renamed) and every removed job's work still runs (the
  tests compared by name, below); otherwise the mix of pull requests
  changed, not the CI;
- several sets within a side (a path filter, an `if:`): `compare` refuses a
  whole-run verdict, since the median would move with the mix, and lists
  the before side's sets. Time one job's own duration with `--job`: that
  is the verdict, as long as that job's eligibility is the same on both
  sides (its `if:` and path filters unchanged, and about the same share of
  runs running it; `compare` prints the counts and qualifies a change
  beyond chance) and the same kind of pushes reach the measured runner
  (routing unchanged: `compare` counts the runs that ran it off the
  runner and qualifies a change beyond chance); otherwise report it as
  unverified. `--ran JOB` times whole runs that ran that job (it must
  leave one set a side), a descriptive reading only (`ran_descriptive`,
  the reading in `reading`): which runs ran a job can change with the
  change itself (a path filter moved from slow pushes to fast ones keeps
  every count), so it is never a verdict. Either way the named job picks a
  workload, the runs where it ran: failures and cancellations are checked among those runs as well as
  over the whole workflow, so a job whose slow runs start failing or being
  cancelled can't leave only its fast ones to time.

A pair of reports covers only those two runs. Where test selection
can vary, pass `compare --tests DIR`, a folder holding one
folder per run id with that run's JUnit XML (as `flaky --reports` reads
them). Verify the run, attempt and leg for every artifact. Check the
test task executed. A cache can replay both a log and its XML. Repeated
suite timestamps and identical timings warrant a check of the task log.
If freshness is unknown, report test preservation as unverified.

Every timed run needs its report. `junit_flagged_runs` identifies runs
with failures, errors or retries, even if the workflow passed. Resolve
these before claiming a win. Some reporters count subtests without
listing them individually. `junit_extra_count_runs` identifies reports
whose totals exceed their case count even after allowing one extra
outcome per errored case for teardown. Stable extra counts cannot tell
which subtests ran. Check the source or a more detailed report.

Differences in test names, copy counts or extra counts qualify the
timing with `_work_differs`. The same check runs on steps, always: when
the timed jobs didn't all run the same steps (an `if:` on a step, such as a
site build on some paths; the run file records each step's conclusion), the
verdict ends in `_work_differs`, and `work_sets` gives the count of sets a
side. Steps with the same name are numbered in job order, skips included:
running the first `Test` step isn't running the second. Where a side holds
more than one set, a median moves with the mix:
compare runs that did the same work, or report the timings as unverified;
don't build files that drop rows (the failure rate must read every run).
Where each side holds one set but not the same one, the work changed
between the sides (the change added, dropped or renamed a step, or the pull
requests in each window differ): as with `_jobs_changed`, the verdict holds
only if the workflow's diff explains every difference. A test's name
includes its report's path inside the run's folder, as in `tests`.
Only a separate shard marker loses its number (`linux-shard-2`, not
`workgroup-2`). Save each run's reports under the same names (not
named by run id or commit), and a step named with a per-run expression
makes each run its own set. A step a cache hit skips is the cache's
effect: time hits and misses apart, each with both options
(`--cache-state STATE.json --cache hit`, then `--cache-state STATE.json --cache miss`).
Use a JSON object with one entry per classified run, such as
`{"123":"hit","124":"miss"}`. Omit unknowns. `cache_counts` gives hits,
misses and unknowns among otherwise eligible successful runs. Any
unknown makes this timing descriptive. Compare all runs too. Even with
complete evidence, a quicker hit can hide a drop in the hit rate.

`compare` also counts each side's runs cancelled with no
failure (a newer push, a concurrency group): they are in neither the
timings nor the failure rate. When the share cancelled rose beyond chance
(the failure check's one-sided exact test), over the workflow or among a
named job's runs, a faster (also with more failures) or mixed verdict ends in
`_more_cancelled`: if the change makes slow
runs get cancelled, the runs left are the fast ones. Equal shares can still
hide which runs finished (issue #33): read the cancelled runs before calling
it faster. `--job NAME --end` times that
job from the run's start to its end, on the run's clock (its queue and the
jobs before it count), not the job's own duration, so the same job-set rule
applies to it over every job the runs ran (a job queued beside it can hold
its runner), and every job's runner must match on both sides. `--end` checks
the steps of all those jobs; `--job` alone checks only the named job's steps.
The end reading is descriptive only (`end_descriptive`; `--json` gives it as
`reading`): a job's end moves with which runs reached it, their queue
order and their runners, more than any check can pin down. The reading
gives the job's own duration in the same runs (`own_duration_median_before`
and `_after`): an end that moved while the job's own time didn't moved with
what ran before it (queue order, the jobs before it). Report it beside the
job's own duration (`--job` alone) and the whole run's wait, which give
the verdict.

Where the pushes ran matters as much as what they ran. `compare` keys a
runner by its labels and its runner group (two self-hosted groups can share
every label; `fetch` saves each job's group). Groups are compared only when
every job checked that got a runner has a known one (with `--job` and no
`--end`, only that job is checked): with any unknown (a file from an older
version, a group GitHub didn't report) the runners compare by labels alone,
and `compare` says so. Without `--label`, the runners of
every run in each file must match, any outcome, as they always had to, and
so must those of the selected runs (the workflow, event and base, and with
`--ran` the runs where that job asked for a runner), groups included: a
narrower selection never hides a runner the file shows. Each job must have run on one runner, the same on both sides, read
over every green run of the selection, reruns included, not only the timed
ones (a canary that fails on one pool keeps those runs from being timed, so
which pushes went there decides which are timed, and leaving reruns' pools
out would let what gets rerun choose them); a job cancelled before it got a
runner says nothing about runners and is left out. So a green rerun on a
spare pool refuses a comparison: the refusal names the first run seen on
each runner (and whether it was a rerun); if a spare pool was only a retry's,
measure a period without it. With `--label`, it
also counts, of the runs that ran the job (or any job) in any attempt, those
whose first attempt didn't run it on that runner (it ran elsewhere, or only
on a retry); a change beyond chance either way ends a faster or mixed
verdict in `_routing_changed`, and any such run means the verdict holds only
if the same pushes reach the runner on both sides, which counts can't show.
For `--job`, the job and run must both pass on the first attempt.
A different job allowed to fail in a green run still counts in the
failure check. If it failed before the measured job started, it could
have been an input (`_after_failed_job`). A failure under the same
job name, including a matrix leg, excludes the run.

For a failed, cancelled or rerun workflow, check the first attempt
that actually ran the job. A failed prerequisite may have skipped it
on attempt one. If the job passed on its first execution and otherwise
qualified, `omitted_passing_jobs` counts it once. A retry might use
a cache the first attempt saved, so a run-level cache label cannot
rule out that omission. Never include a retry in the timing sample.

With omitted passes the comparison becomes `selected_runs_descriptive`. The original reading
describes the successful runs alone. A different set of failures can
change that reading even if both failure rates are identical. The
minimum sample and invalidity checks still apply. `--ran` and `--end`
keep their own descriptive labels.

`compare` needs at least 5 successful comparable runs a side. Those are the
runs it times; `--label`, `--job` and `--cache` choose them. The failure rate
it reports reads every finished run of the workflow and event in each file,
whatever those filters say, so a filter can't hide or dilute a failure; a job
named with `--job` or `--ran` is checked among its own runs as well (both
named: each one's runs and the runs where both ran, the worst counting). When fewer
runs reached the named job after than chance explains, a faster or mixed
verdict ends in `_fewer_reached`; when more did (a filter or a matrix that
widened), in `_more_reached`; when only the runs that missed it with a
failure or cancellation in the run rose, and no direct count did, in
`_missed_with_failure` (seen together, not a claimed cause). Either way the runs timed may not be like the
runs before, so say why. Runs can miss a job in several ways (a failure or
cancellation before it, a condition, a matrix leg left out, a skipped
caller), and no one count sees them all without other traffic diluting it,
so several are checked, and a change in any counts: among the runs that list
the job (or a caller of it, or it by name), among the runs where the other
named job ran (both ways, with `--ran` and `--job`), and among all runs
(the runs that missed it; those that missed it and had a failure or
cancellation in the run; and those that list it, missed it and had a job
fail or be cancelled). `--json` lists each
(`reach_checks`); the text prints each. If
more runs fail after than chance explains (a one-sided test at 5%), the
result is not valid. If more fail after but within chance, the verdict says
"median faster …, but more runs failed after": at a few runs a side the test
can't rule out a real rise, so name each failure's cause before calling it
faster. Report its verdict as printed, with the run count it names, for
example "median faster (5 runs a side)". `tests` fails if any test stopped
running, was newly skipped or newly fails.

**If the window has fewer than 5 a side**, `compare` says "not enough runs
yet" and shows no timings. Say so, choose a longer window (and a longer
baseline, if that side is short), write the exact commands for it into the
pull request so anyone can finish the measurement, and stop.
Never trigger runs to fill the count without asking: runs cost money.

**If the verdict is "no measurable change yet"**, the change may be real but
smaller than the run-to-run noise at this count. Say so. `compare` prints a
rough count of runs a side at which a change the size of its estimate would
stand clear of zero (the interval narrows about with the square root of the
run count); use it to choose the next count before looking again, and treat
it as a guide, since the estimate moves as runs are added. The 95% holds for one
comparison at a count chosen before looking. Each further look adds to the
chance of a false verdict: with both counts chosen before the first look (5,
then 20 a side, say), two looks stay under about 10%. A second count chosen
after seeing the first result makes that comparison exploratory: report it as
exploratory, beside every comparison you made, the first included. Never run
`compare` again and again until it says "faster".

## How compare decides, and why 5

The verdict comes from the Hodges-Lehmann estimate of how far the times moved
(the median of every after-minus-before difference) and its exact 95%
Mann-Whitney confidence interval (Bauer, 1972): two of those differences,
picked by the exact distribution of the rank-sum count under "no change".

- **median faster**: the whole interval is below zero and the median of
  these runs fell.
- **median slower**: the whole interval is above zero and the median of
  these runs rose.
- **mixed**: the interval excludes zero, but the median moved the other way
  or not at all, as when a change makes most runs faster and the middle one
  slower. Report both numbers; don't call it faster.
- **no measurable change yet**: the interval includes zero.

We chose it over a bootstrap and over a permutation test on the medians:

- A bootstrap interval is a large-sample approximation: nothing guarantees
  its 95% with 5 runs a side.
- The exact interval holds its 95% at any count. If nothing changed, it
  wrongly rules out zero at most 5% of the time, however the times are
  spread. When it does rule zero out, the runs changed, but not always by a
  shift: a change that only widens or narrows the spread can tip it too.
  Read as how far the median moved, it assumes the change moves times
  without reshaping them. That is why the observed medians must agree before
  the verdict says "median", and why you report the medians as measured.
  Ties, common with whole-second times, only make it more cautious.
- A permutation test on the medians gives a yes or no, not a size, and its
  interval would need a search over shifts. The rank interval gives both.

The floor follows from the method. With 3 runs a side no 95% interval can
rule out "no change": every after run beating every before run happens by
chance 1 time in 20, and a 95% interval allows 1 in 40 on each side. With 4 a
side it can, but only if all 16 pairs agree. At 5 a side, 2 of the 25 pairs
may disagree, so 5 is the fewest that leaves room for ordinary noise.
`--min-runs` refuses less than 5 and takes more.

At any count, the 95% assumes each run is an independent draw, so that with
no change, which runs came before and which after is down to chance. Runs that
share one busy hour, or one slow runner pool, move together, and five of them
are worth less than five spread out. Let the after window run over more than a
day when you can, and say so when it didn't.

Few runs still cost something:

- The slowest 5% of under 20 runs is just the slowest run, so below 20 runs
  on the smaller side that side shows its "slowest run". The side with more
  runs shows its "typical slowest of 5" (for 5 runs on the other side): the
  median of the slowest of 5 drawn from its runs, so the two compare like
  with like. Both are provisional below 100 runs a side, and which side's is
  lower is weak evidence on its own: with 9 runs against 5, the 5-run side
  shows the lower one 9 times in 14 with no change at all, when no times
  are tied.
- The failure-rate test has little power with few runs: with 5 runs before,
  none failed, and 5 passed after, it takes 7 failed after to count as beyond
  chance. `compare` prints how many failed runs, beside the ones that
  passed, would count. Name the cause of every failure after the change
  whatever the test says.

## Break-it probe

For any change to tests or test setup: on a local throwaway branch (never
pushed, so it starts no CI run), re-plant a bug the suite caught before
(revert a fix, flip a condition), run the affected tests, and confirm they
fail for that reason. Report it, then delete the branch.
