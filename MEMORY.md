# Maily project memory

Updated: 2026-12-08.

## Purpose and scope

Maily provides agentic access to local macOS Mail.app through a synchronous
Python API and a Click CLI. The requested reference is memo's Notes/Reminders
integration: Python, `osascript`, application AppleScript dictionaries, a JSON
metadata cache, and optional fzf/bat selection. See [DESIGN.md](DESIGN.md) for
the reference architecture and [README.md](README.md) for user documentation.

Use Mail.app automation rather than reading its database or introducing an
IMAP/SMTP integration. This initial version is text-first: no attachment
upload/download, rich HTML rendering, or HTTP service.

## Implementation map

- `pyproject.toml`: package version 0.1.0; Python >=3.12; Click >=8.1,<9.
  Console entry point: `maily.cli:cli`.
- `bin/maily`: checkout entry point, adding `src` to Python's import path.
- `src/maily/api.py`: public `Mail` API, mailbox path encoding, stable
  `mbox:<account>:<encoded-path>` mailbox IDs (Mail.app exposes none), message
  selection, filtering, read/status/move/send operations. Strict subject/sender
  filtering uses a loose `whose` pre-filter plus precise matching in Python
  over cached 100-row coarse pages (over-fetch keeps limit/offset exact).
  Stable candidate pages are reused across strict query limits and offsets;
  derived strict results are not cached, so reuse cannot extend source TTL.
  The loose path is unchanged.
- `src/maily/bridge.py`: AppleScript generation helpers and `osascript -`
  subprocess transport. Foundation JSON serialization preserves multiline and
  quoted content. No shell interpolation. Default operation timeout: 180
  seconds (the full mailboxes walk takes ~60 s; earlier 60 s default timed
  out). Path construction: recursive `walkBoxes` always resolves direct
  children via `directChildren` — never the account root inside recursion
  (that caused infinite recursion / stack overflow on the On My Mac account).
  `mailboxes of <account>` is flattened (direct + nested mailboxes), so
  `directChildren` keeps resolvable direct children (fresh `mailbox ... of
  parentBox` objects, deduped by name) plus virtual top-level mailboxes not
  reachable from any direct child (Starred, Spam, Sent Mail, Trash), excluding
  subtree members via `collectSubtreeNames`. References from a flattened
  listing fail inside recursion; fresh objects by name are required.
- `src/maily/cache.py`: atomic JSON metadata cache, default 300-second TTL,
  under `~/.cache/maily`; new directories 0700, files 0600. Malformed cache
  envelopes are treated as misses; cache write I/O errors do not fail reads.
- `src/maily/cli.py`: Click commands, JSON output, optional fzf metadata
  preview with bat or cat, and non-TTY listing fallback.
- `tests/test_maily.py`: unittest coverage and macOS AppleScript compilation.
- `skills/maily/SKILL.md`: repository-provided Hermes Agent playbook. Its
  presence does not establish installation in a Hermes skills directory.

Public import: `from maily import Mail, MailError`.
Commands: `accounts`, `mailboxes`, `messages`, `read`, `mark-read`, `flag`,
`move`, `send`, `pick`, `clear-cache`.

## API and CLI conventions

- Global options precede commands: `--json`, `--no-cache`, `--timeout`.
  JSON runtime errors use `{"error": "..."}` and exit 1; Click usage errors
  use stderr and exit 2. Empty query results are `[]`.
- Use exact account IDs from `accounts`, not account display names.
  `mailboxes(None)` lists all accounts plus local mailboxes;
  `mailboxes('')` / `--account ''` selects On My Mac.
  Bracketed pseudo-folder mailboxes (e.g. `[Gmail]`, `[Imap]`) are hidden by
  default; pass `include_system=True` / `--include-system` to include them.
- Mailbox paths encode each component as a URL segment. `Work/Clients`
  denotes nesting, while `Work%2FClients` denotes a single name containing `/`.
  Copy paths from mailbox enumeration rather than guessing.
- Mailbox IDs (`mbox:<account>:<encoded-path>`) are minted deterministically
  by Maily (Mail.app exposes no id). They are accepted by every `-m` and
  `--destination` option; with an ID, `-a` is optional and validated. Paths
  require `-a`.
- Positive integer message `id` values are scoped to account and mailbox.
  The separate `message_id` field is the RFC Message-ID. Refresh after moving
  because Mail's integer ID may change.
- `messages` defaults to limit 50, maximum 1000, with nonnegative offset.
  Filters: subject/sender (strict by default), after/before dates, unread
  status; predicates combine with AND. After is inclusive, before exclusive,
  both at local midnight. Received timestamps use local time without an offset.
  Strict mode is the default and uses structured matching: subject requires
  the query to appear as a word-boundary phrase (e.g. `budget 25` matches
  `Your budget 25 is ready` but not `budget 250`); sender queries containing `@` or `.`
  match the address part (case-insensitive substring), other queries must be a
  prefix of one of the display-name words (case-insensitive); a bare address
  without angle brackets matches the whole sender string. `--loose` (or
  `strict=False` in the API) restores the original loose substring matching
  for both filters.
- Native Mail ordering is not a promised chronological sort. Incoming mail
  can shift pages. Search may scan a large mailbox before returning a page.
- Bodies and recipient lists fetched by `read` are never cached. Cached
  metadata includes subjects, sender addresses, and IDs. Writes invalidate
  metadata even after failures; external changes can remain stale until TTL
  expiry. Use `Mail(cache=False)` or `--no-cache` for fresh reads.
- `send` acts immediately. Recipients in Python are address lists; CLI
  `--to`, `--cc`, and `--bcc` repeat. Exactly one of `--body` or
  `--body-file` is required; file `-` reads stdin.
- Send acceptance is not delivery confirmation. Writes are never retried
  automatically. A timeout/error can follow a completed mutation; inspect
  Mail before retrying, especially for sends and moves.
- Raw-osascript fallbacks (when Mail times out and Maily fails): never read a
  moved message's subject inside the same try block — the coercion error lands
  in the on-error handler and prints a misleading "MOVE FAILED" even though
  the move succeeded. Capture metadata before the move; verify with a post-move
  count in the destination. See skills/maily/SKILL.md.
- Automation permission belongs to the launching terminal/app under System
  Settings > Privacy & Security > Automation. Mail's local cache, account
  configuration, and network state affect content availability.

## Setup and verification

From the project directory:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/maily --help
.venv/bin/python -m unittest discover -s tests -v
```

Optional interactive tools: `brew install fzf bat`. Activate `.venv` to use
bare `maily`, or call `.venv/bin/maily` explicitly.

Verified during implementation on 2026-12-02:

- Editable installation succeeded with Python 3.12 and Click 8.5.1.
- All seven tests passed, covering cache behavior, write invalidation,
  input validation, JSON output, and compilation of all generated AppleScript
  operations without executing mutations.
- Live read-only automation succeeded: five accounts, 588 enumerated
  mailboxes, a one-message listing, subject/date filtering, and text-body
  reading. Counts are a historical snapshot, not a current invariant.
- Message contents were not printed in verification output.
- Send, move, flag, and read-status mutations were compiled but not executed
  against live mail. Interactive fzf behavior was not live-verified.
- fzf was available; bat was absent at the initial environment check. The
  picker has a cat fallback. Recheck optional tools when needed.

Verified on 2026-12-04:

- Strict subject/sender filtering was implemented and tested: 12 tests pass.
  Live runs confirm strict matching returns exactly the genuine phrase/name
  matches where loose matching returns extra false positives, and
  `--strict/--loose` on `messages` works for both filters; the default is strict.
- The original "CHF 25" cross-reference no longer matches the live inbox
  (no such subjects exist); current counts shifted since then. Treat the fixed
  filter, not that snapshot, as the source of truth.

The subsequent README update documented setup, command and result references,
Python usage, limitations, and verification boundaries. Its Python example
syntax, local links, and Markdown code fences were checked.

Caching improvements verified on 2026-12-04:

- Strict searches cache underlying 100-row candidate pages rather than exact
  result pages. Different limits/offsets and new `Mail` instances can reuse
  the same disk entries without repeating AppleScript scans.
- Candidate entries retain their original 300-second expiry. Strict result
  assembly does not restart that TTL. Writes still clear cached metadata,
  including after ambiguous failures; bodies and recipients remain uncached.
- Cache write I/O failures fall back to returning fetched metadata. Malformed
  JSON envelopes are treated as misses.
- All 17 tests passed, including candidate reuse, expiry without extension,
  mutation invalidation, unavailable storage, malformed envelopes, and macOS
  compilation of generated AppleScript without executing live mutations.
- `git diff --check` passed. Live performance was not benchmarked.

Mailbox ID support verified on 2026-12-06:

- Mail.app exposes NO mailbox id (`id of mailbox` errors -1728; `id of account`
  also errors), so Maily mints stable deterministic IDs itself:
  `mbox:<account_id>:<encoded-path>` (e.g. `mbox:24537199-...:Sent%20Messages`).
- `mailboxes` output now includes `id` per mailbox (`{id, account, path, unread}`).
- Every `-m`/`--destination` option accepts either a path (with `-a` required) or
  a mailbox ID (account embedded; `-a` optional and validated on mismatch).
  `move --destination` accepts both forms; an explicit `--destination-account`
  must match the ID's account. Path-based input is unchanged and works with `-a`.
- All 22 tests pass (5 new), including ID roundtrip, resolution, ID-based
  messages/read/move, and CLI usage-error vs. ID acceptance. Live read-only
  checks passed: `mailboxes` lists IDs for all accounts, and `messages` with an
  ID returns rows without `-a`. Writes were not executed live.

Mailbox path completeness and timeout verified on 2026-12-08:

- `mailboxes` now emits complete paths from the account root to the folder:
  276 rows across all 6 accounts (On My Mac included), 160 nested paths, 0
  duplicates. Nested paths verified in both the encoded output and round-trip
  through `path_parts`.
- Fixed the stack overflow on the On My Mac account: `walkBoxes` used the
  account root inside recursion (`mailboxes of application "Mail"`), recursing
  SendLater → root → SendLater forever. The `accountID is ""` special case is
  gone; recursion always goes through `directChildren`, which resolves
  `mailbox ... of application "Mail"` for On My Mac (all 3 mailboxes resolve).
- `directChildren` also filters flattened `mailboxes of <account>` (direct +
  nested) to direct children plus unreached virtual mailboxes, with fresh
  mailbox objects per child (references from the flattened listing returned 0
  rows inside recursion) and name-based dedup.
- Default timeout raised 60 s → 180 s in both `cli.py` (`--timeout`) and
  `api.py` (`Mail(timeout=...)`); the full walk takes ~63 s un-cached.
- 25 tests pass (one new: nested-path emission and round-trip). The full
  live walk was executed with no `--timeout` flag and exited 0.
- Writes were not executed live; mailbox enumeration is read-only.

The project is a Git repository with an AGPL-3.0-or-later license. The Git
history and working-tree status are the source of truth for commit state.
