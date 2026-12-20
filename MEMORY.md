# Maily project memory

Updated: 2026-12-08.

## Status

Maily 0.1.0 implements local Mail.app discovery, search, text reading,
read/flag updates, moving, sending, interactive selection, verified message
references, preview/apply sender trash plans, and general batched move plans. The project is a Git
repository licensed AGPL-3.0-or-later; Git is the source of truth for commit
and working-tree state.

Latest implementation verification: 28 tests passed on 2026-12-08, including
macOS compilation of generated AppleScript. No live writes were executed.
Earlier live read-only checks covered discovery, search, and body reading.
Interactive fzf behavior and live write behavior remain unverified.

## Documentation

- [README.md](README.md): installation, CLI/Python usage, results, and test command.
- [DESIGN.md](DESIGN.md): components, mailbox traversal, search/cache design,
  identity verification, trash-plan execution, and limitations.
- [skills/maily/SKILL.md](skills/maily/SKILL.md): Hermes Agent playbook;
  synced to the installed Hermes skill at `~/.hermes/skills/email/maily/SKILL.md`.

## Changes

| Date | Change and verification |
| --- | --- |
| 2026-12-02 | Initial API/CLI, cache, and picker. Editable installation and seven tests passed. Live read-only discovery/search/read succeeded; writes were compiled only. |
| 2026-12-04 | Strict subject/sender matching added; live checks confirmed improved precision. Candidate-page caching added without extending source TTL, with unavailable/malformed cache handling. Seventeen tests passed. Live cache performance was not benchmarked. |
| 2026-12-06 | Deterministic mailbox IDs accepted across mailbox/destination options. Twenty-two tests and live read-only ID enumeration/targeting passed. |
| 2026-12-08 | Complete nested mailbox paths, flattened-list filtering, and On My Mac recursion fix. Public timeout raised from 60 to 180 seconds. Twenty-five tests passed; a full live read-only walk completed in about 63 seconds. |
| 2026-12-08 | Verified references and fixed preview/apply trash plans added; interactive picking now uses reference targeting. Twenty-six tests passed, covering generated scripts, failure stopping, preflight rejection, uncached preview, cross-account destinations, and CLI stopped-plan exit status. No live mutations. |
| 2026-12-08 | General bulk move preview/apply added for any destination, bounded invocations, verified references, stop-on-failure outcomes, and conservative timeout reporting. Twenty-eight tests passed, including AppleScript compilation; no live mutations. Hermes skill updated and synced. |
| 2026-12-08 | Documentation consolidated: usage in README, architecture in DESIGN, changes/status/follow-up here. |
| 2026-12-20 | Context-size optimization: compact JSON separators everywhere; `--fields` projection for `messages` and `mailboxes` (default: all fields). Thirty tests passed; live checks reduced mailboxes listing ~45KB → ~22KB and 20-message listing ~7KB → ~4KB. Skill synced. |

Bulk move workflow: `preview-move` / `Mail.preview_move` freezes a fresh all-page
selection for any explicit destination (including Trash, another account or
On My Mac). `apply-move-plan` / `Mail.apply_move_plan` verifies each reference
immediately before moving, in batches of 50 (configurable 1–100). Validation and
encoding of all references happens before writing. The first failure stops
further writes. A lost/malformed batch response marks the entire in-flight batch
uncertain and later batches not attempted. No automatic retries or rollback;
inspect fresh source/destination listings before creating a replacement plan.
Version-1 trash plans are accepted by the bulk executor; the old trash executor
retains per-message behavior. Compilation and mocked tests passed; live move
performance and server synchronization remain unverified.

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
