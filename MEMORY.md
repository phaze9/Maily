# Maily project memory

Updated: 2026-12-08.

## Status

Maily 0.1.0 implements local Mail.app discovery, search, text reading,
read/flag updates, moving, sending, interactive selection, verified message
references, and preview/apply sender trash plans. The project is a Git
repository licensed AGPL-3.0-or-later; Git is the source of truth for commit
and working-tree state.

Latest implementation verification: 26 tests passed on 2026-12-08, including
macOS compilation of generated AppleScript. No live writes were executed.
Earlier live read-only checks covered discovery, search, and body reading.
Interactive fzf behavior and live write behavior remain unverified.

## Documentation

- [README.md](README.md): installation, CLI/Python usage, results, and test command.
- [DESIGN.md](DESIGN.md): components, mailbox traversal, search/cache design,
  identity verification, trash-plan execution, and limitations.
- [skills/maily/SKILL.md](skills/maily/SKILL.md): Hermes Agent playbook;
  repository presence does not establish installation in Hermes.

## Changes

| Date | Change and verification |
| --- | --- |
| 2026-12-02 | Initial API/CLI, cache, and picker. Editable installation and seven tests passed. Live read-only discovery/search/read succeeded; writes were compiled only. |
| 2026-12-04 | Strict subject/sender matching added; live checks confirmed improved precision. Candidate-page caching added without extending source TTL, with unavailable/malformed cache handling. Seventeen tests passed. Live cache performance was not benchmarked. |
| 2026-12-06 | Deterministic mailbox IDs accepted across mailbox/destination options. Twenty-two tests and live read-only ID enumeration/targeting passed. |
| 2026-12-08 | Complete nested mailbox paths, flattened-list filtering, and On My Mac recursion fix. Public timeout raised from 60 to 180 seconds. Twenty-five tests passed; a full live read-only walk completed in about 63 seconds. |
| 2026-12-08 | Verified references and fixed preview/apply trash plans added; interactive picking now uses reference targeting. Twenty-six tests passed, covering generated scripts, failure stopping, preflight rejection, uncached preview, cross-account destinations, and CLI stopped-plan exit status. No live mutations. |
| 2026-12-08 | Documentation consolidated: usage in README, architecture in DESIGN, changes/status/follow-up here. |

Historical mailbox counts varied between checks and are not invariants.
The reported stale-ID cleanup failure motivated verified targeting; its exact
underlying Mail mechanism remains unproven. See the
[identity design](DESIGN.md#message-identity-and-verified-targeting).

## Up next

These are follow-up candidates, not completed verification or authorization
to operate on live mail:

- Verify reference-based writes and trash-plan outcomes with an explicitly
  selected test message and destination, including post-move reconciliation.
- Exercise interactive fzf selection with a TTY.
- Benchmark strict-search cache reuse if live performance becomes a concern.
- Refresh the Hermes playbook for verified references and preview/apply cleanup;
  its raw-osascript fallback guidance predates this workflow.
