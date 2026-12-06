# Contributor outreach playbook

How CONTINUUM gets contributors, accumulatively. The system has three
loops: supply (fresh scoped issues), discovery (where beginners look),
and conversion (first PR experience). Run all three weekly; each loop
feeds the next.

## Supply loop: fresh good first issues every week

1. Monday: the `contributor-funnel` workflow runs the full suite with
   coverage and generates drafts with
   `scripts/gen_good_first_issues.py` (dry run, artifact attached).
2. Maintainer reviews the artifact, deletes weak candidates, then files
   the rest with `--create`. The generator dedupes against open issue
   titles, so re-runs never duplicate.
3. Every filed issue carries `good first issue`, `help wanted`,
   `hacktoberfest`, `hacktoberfest-accepted`, and `tests`, names the
   exact file and function, and names the test command to run. That
   format is why these issues convert: no design decisions needed.

Target: keep at least 30 open good-first issues at all times, across at
least 10 modules, refreshed as items are claimed or merged.

## Discovery loop: be where beginners look

- GitHub search: topics `good-first-issue` and `hacktoberfest` are set;
  the `good first issue` label feed does the rest.
- Aggregators: confirm the repo appears on goodfirstissue.dev (auto
  from the label), claim it on CodeTriage (subscribers get issue
  emails), and keep the Up-For-Grabs listing current.
- Hacktoberfest (October): groom the labelled pool by September, pin a
  "start here" issue with the best 15, expect the largest first-PR wave
  of the year. The `hacktoberfest-accepted` label is applied to every
  `good first issue` and `help wanted` issue.

## Launch post per batch (copy, adapt, send)

Send once per filed batch, same week the issues land:

> CONTINUUM (verifiable semantic recovery for long-running AI agents)
> just opened N beginner-friendly test-coverage issues. Each names the
> exact file and functions, has a copy-paste test command, and a merged
> example PR to copy. First contribution? Start here:
> https://github.com/Under-Research-Labs/CONTINUUM/issues?q=label%3A%22good+first+issue%22+is%3Aopen

Channels, in order: project Discussions (announcement), X/LinkedIn,
dev.to (one short article per batch, screenshot of the generated
crash-recovery visual from `demo-run/`), LangGraph and MCP community
Discords (#showcase), r/opensource. One post per batch, not per issue.

## Conversion loop: first PR experience

- Claim protocol: comment `I would like to work on this`, open a draft
  PR early. Claims with no update for 7 days are released by a
  maintainer comment, freeing the issue.
- Review SLA: first maintainer feedback within 48 hours. Small
  tests-only PRs get merged fast; speed here is the marketing.
- Recognition: contributors are credited in AUTHORS.md, the README
  contributors wall (contrib.rocks), and release notes.
- Escalation path: good first issue (tests) -> help wanted (features)
  -> module label owner. Publicly credit repeat contributors by name
  in the weekly funnel snapshot.

## Weekly checklist (maintainer, ~30 minutes)

- [ ] Monday: review funnel workflow artifact, file fresh batch
- [ ] Post the batch launch text to two channels
- [ ] Triage claims: release expired claims, answer stuck comments
- [ ] First-feedback SLA check on open first-time PRs
- [ ] Record funnel numbers (below) in the workflow summary

## Metrics that matter

Track weekly in the funnel workflow summary: open good-first count,
claims, first-time PRs opened, first-time PRs merged, repeat
contributors, median time to first review. Goal: grows every week; at
least 20 new contributors per month at steady state, compounding as
repeat contributors become reviewers.

## Seasonal channels

- Hacktoberfest (October): prep in September (see above).
- GSoC / Outreachy: apply in their windows with two or three scoped
  project ideas drawn from the `research` and `help wanted` labels.
- University OSS clubs and hackathons: offer the good-first-issue
  tracker as a ready-made contribution sprint list.
