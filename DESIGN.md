# Maily design

Maily provides synchronous local Mail.app access through its AppleScript
dictionary, without reading Mail's database or requiring IMAP/SMTP credentials.
See [README.md](README.md) for installation and usage and [MEMORY.md](MEMORY.md)
for changes, verification status, and follow-up work.

## Components and transport

- `src/maily/api.py`: public `Mail` API, mailbox addressing, search, message
  targeting, read/status/move/delete/hard-delete/send operations, trash
  plans, and flag plans.
- `src/maily/calendar.py`: Calendar.app event creation, scoped lookup and
  deletion, and invitation staging (see Calendar section below).
- `src/maily/ics.py`: dependency-free RFC 5545 generator for METHOD:REQUEST
  invitation files (escaping, 75-octet folding, CRLF).
- `src/maily/bridge.py`: AppleScript helpers and `osascript -` subprocess
  transport; Foundation JSON serialization preserves arbitrary message text.
  Scripts are passed on stdin without shell interpolation.
- `src/maily/cache.py`: atomic JSON metadata cache.
- `src/maily/cli.py`: Click interface and optional fzf/bat selection.
- `bin/maily`: checkout shim; installed entry point is `maily.cli:cli`.
- `tests/test_maily.py`: unit tests and macOS compilation of generated scripts.
- `tests/test_calendar.py`: calendar/ICS tests, including osacompile
  compilation of every generated Calendar script.

Each operation generates one AppleScript invocation. The public API defaults
to a 180-second AppleEvent timeout; the subprocess deadline adds five seconds
for cleanup. Top-level AppleScript handlers remain outside the timeout block.
Writes invalidate cached metadata even on errors and are never automatically
retried: a transport failure can occur after a mutation has completed.

The scope is text bodies, metadata, received attachments, and sending
outgoing mail with attachments, plus Calendar event creation and invitation
staging (below). Rich HTML rendering, HTTP serving, and direct IMAP/SMTP
access are outside this implementation.
Mail's local cache, Automation permissions, account configuration, and network
state determine availability. Acceptance by Mail does not confirm delivery or
server synchronization.

## Mailbox identity and traversal

Mail.app exposes no mailbox ID, so Maily derives
`mbox:<account>:<encoded-path>` from the account and full mailbox path.
These identifiers are deterministic while both components remain unchanged.
Each path component is URL encoded independently, preserving literal slashes
inside mailbox names. `resolveBox` decodes components and walks from the
account root; an empty account identifies On My Mac.

`bridge.py` enumerates nested mailboxes using `walkBoxes` and `directChildren`.
Mail can return a flattened collection containing both direct and nested
mailboxes. `directChildren` retains resolvable direct children, deduplicates
names, and includes virtual top-level mailboxes not reachable through those
children (such as Starred, Spam, Sent Mail, and Trash).
`collectSubtreeNames` excludes entries already reachable within a subtree.

Each recursion step resolves fresh `mailbox ... of parentBox` objects by name;
references from the flattened listing can fail inside recursion. The account
root must never become a recursive entry: doing so previously caused infinite
recursion on On My Mac. Bracketed pseudo-folders are filtered from the public
listing by default, after enumeration.

## Search and caching

Mail performs a loose `whose` pre-filter. Strict subject/sender matching then
runs in Python over 100-row candidate pages; over-fetching preserves the
requested limit and offset after precise matching. Subject matching normalizes
typographic dashes and applies phrase boundaries. Sender matching distinguishes
address/domain queries from name-word, address, and domain-label prefixes.
Loose mode uses Mail's substring matching directly. User-facing filter examples
and date boundaries are documented in the [README](README.md#cli).

Only source candidate pages are cached for strict searches. Stable page
boundaries allow reuse across requested limits, offsets, and `Mail` instances.
Derived result pages are not cached, so reuse does not restart source expiry.
Metadata has a default 300-second TTL; bodies and recipient lists are uncached.
Cache files use mode 0600 and new directories 0700. Malformed envelopes are
misses; unavailable cache storage falls back to fetching from Mail.

Pagination follows Mail's native order. Concurrent arrivals or moves can shift
pages; all-page reads are not transactional snapshots. A failed page raises
rather than returning a partial successful listing. A bounded result can still
require Mail to scan a large mailbox.

## Message identity and verified targeting

Mail integer IDs are compatibility locators, scoped to account/mailbox.
Reusing a list across deletions proved fragile while fresh individual targeting
worked; this does not establish whether the cause was changed integer IDs,
shifting positions, or stale references. Invalidating the metadata cache cannot
refresh locators already held by a caller.

`Mail.message_reference(row)` extracts account, encoded mailbox path, RFC
`message_id`, sender, subject, and received timestamp. Read and write methods
accept this dictionary instead of an integer. Interactive `pick` uses the
selected message dictionary when reading. Integer-only calls remain available
without identity verification.

`_reference_target` queries Mail directly, bypassing metadata caching. It
selects candidates by RFC Message-ID, or by subject when that ID is empty,
then compares RFC ID, sender, subject, and received timestamp with case
considered. Exactly one candidate must match. Missing and ambiguous matches
raise `MAILY_MISSING:` and `MAILY_AMBIGUOUS:` before the action. Resolution and
action share one AppleScript invocation; the old integer locator is ignored.
Received timestamps use local time with whole seconds. References remain scoped
to their original mailbox and must be refreshed after a move.

These references are identity evidence rather than globally unique permanent
IDs. RFC IDs may be absent or duplicated, and indistinguishable metadata remains
ambiguous. Mail provides no transaction preventing an external change between
verification and mutation.

`delete` targets a message the same way and then runs Mail's own `delete`
command. Maily does not infer or validate the Trash role and cannot undo the
outcome. The result only means Mail accepted the command: on an IMAP account,
a delete against a message already in Trash was observed to report success
while the message remained (verified 2026-12-27), so removal must be verified
in the mailbox, not inferred from the result.

`hard_delete` attempts the permanent deletion the dictionary cannot name:
there is no expunge, purge, or erase command, only per-object `delete`. It
sets the `deleted status` flag (the IMAP deleted flag) and forces an account
synchronize, which expunges flagged messages. That setter is fragile — it
intermittently raises "-609 Connection is invalid" while committing the mark
only about 1 attempt in 8 (verified 2026-12-27) — and its errors poison the
AppleEvent connection for the rest of the script. The mark is therefore
retried inside one invocation, and removal is verified by re-counting the
message in a separate, retried invocation over a fresh connection. `permanent`
is reported only on confirmed removal; the message is otherwise left where it
was, never silently lost. Only IMAP accounts are supported; On My Mac messages
cannot be expunged through AppleScript at all. The reliable selective
alternative is bulk flagging plus a manual purge in Mail.app; see flag plans
below.

## Attachments

Received attachments are exposed through Mail's `mail attachment` class.
`read` and `attachments` report per-attachment metadata (`name`, `file_size`,
`downloaded`, `id`); `save_attachments` / `attachments --out` writes files to
a directory via AppleScript's standard `save … in (POSIX file …)` command
(verified 2027-01-01 against Mail 26 on macOS 27.3). Mail's `MIME type`
property is in the dictionary but raises -10000 at runtime, so it is not
exposed.

Saving is a two-pass operation: a metadata pass plans the target paths, then
a save pass matches attachments by their unique `id` so a list that changed
in between is reported, never silently mis-saved. Attachment names come from
remote senders and are reduced to single filename components (directory
components stripped, traversal/empty names rejected) and deduplicated within
one save (`name`, `name-2.ext`, …). Mail's save overwrites an existing file
at a target path. Saving writes local files but is not a Mail write: the
metadata cache stays valid and no retry warning applies. If any attachment
fails (for example one that is not downloaded), the call raises and names the
files already written. Attaching files to outgoing mail is not implemented.

## Fixed trash plans

`preview_trash_by_sender` performs an uncached all-page sender search and
returns a version-1 plan with a sender description, explicit destination
account/path, and frozen message references. Identical reference evidence is
collapsed to one entry. Preview never mutates Mail and retains the pagination
limitations described above.

`apply_trash_plan` validates the plan shape, reference fields, duplicate
references, and distinct source/destination before writing. For each frozen
reference it resolves fresh evidence and moves the match in one invocation.
It never reruns the sender query, keeping later arrivals outside the planned
references. The destination must be explicitly selected: Maily does not infer
or validate its special Trash role. The operation moves rather than permanently
deletes messages. Plan files contain sensitive metadata and are caller-managed.

Each result includes its reference and one status:

| Status | Meaning |
| --- | --- |
| `completed` | Mail accepted the move |
| `missing` | No candidate matched the reference |
| `ambiguous` | Multiple candidates matched the reference |
| `uncertain` | Another Mail error occurred; the move may have completed |
| `not_attempted` | An earlier failure stopped execution |

The first failure stops further writes. The CLI returns structured outcomes
and exits 1 for a stopped plan. There are no automatic retries or rollback;
reconciliation requires fresh source/destination inspection before another plan.

## General bulk move plans

`preview_move` freezes uncached all-page search results for any explicit mailbox.
`apply_move_plan` also accepts version-1 trash plans or manually selected verified
references. It validates and AppleScript-encodes every reference before writing,
rejecting duplicates and source/destination equality. It emits bounded scripts
(default 50 references, maximum 100) to amortize process startup and resolves the
destination once per invocation. Each reference is freshly verified just before
its individual move, avoiding mutable list indices and stale Mail integer IDs.
This reduces transport overhead; Mail still receives individual verified moves.

The script catches each operation's error, stops later operations in the batch,
and returns only captured status data after moving (no reads of moved objects).
A received result preserves the completed prefix. A transport failure or malformed
response makes the entire in-flight batch uncertain; later batches stop. The
executor never retries. Cache invalidation runs even after transport failure.
All results use the status vocabulary above, and a stopped CLI execution exits 1.
The older `apply_trash_plan` retains its per-message execution behavior for compatibility.

## Flag plans

`preview_flag` freezes uncached all-page search results like `preview_move`,
without a destination. `apply_flag_plan` reuses the same bounded-batch
executor semantics — whole-plan validation and deduplication, fresh
per-reference verification immediately before each write, one AppleScript
invocation per batch, stop on first failure, no retries, cache invalidation
after every attempted batch — but each verified write sets or clears the
message's `flagged status` instead of moving it. Flag changes are idempotent,
so reapplying a plan after an uncertain stop is safe. The flag is a durable
marker for a manual purge in Mail.app: unlike the `deleted status` mark used
by hard delete, setting it never triggers expunge and was observed reliable
(9/9 references in an IMAP Trash, 2026-12-28).

## Calendar events and invitations

`calendar.py` talks to Calendar.app through the same bridge transport: one
`osascript -` invocation per operation, Foundation JSON output, the shared
180-second AppleEvent timeout plus five seconds, and the same no-retry rule
for writes. `ics.py` renders METHOD:REQUEST invitations (RFC 5545 text
escaping, 75-octet line folding, CRLF) with no dependencies.

Verified 2027-01-01 on macOS 27.3.1 / Calendar 27.0 against a Google CalDAV
calendar:

- Calendar's `attendee` element is read-only in practice. The documented
  `make new attendee ... with properties {email:...}` silently no-ops
  (attendee count stays 0) and the undocumented bare form raises "Can't make
  or move that element into that container." Invitations therefore never use
  Calendar's attendee API: `create-event --attendee` and `invite` stage a
  METHOD:REQUEST `.ics` file instead (default
  `~/Library/Application Support/maily/invites`, `--out-dir` overrides).
  The organizer is `--organizer`, or the calendar name when it is an email
  address; otherwise the call fails before any write.
- Outgoing attachments are delivered through Mail's rich-text content route:
  `make new attachment with properties {file name:(POSIX file …)} at end of
  content of outgoing`. Verified 2027-01-02: a `.ics` invitation and a text
  file both arrive as real MIME parts with the original name and byte size
  (byte-identical round trip). One trap, found by A/B testing: a bare path
  literal inside `POSIX file (…)` makes Mail accept the send yet silently
  discard the message, so each path is assigned to a variable first.
  `create-event`/`invite` still stage the `.ics` instead of sending it;
  deliver it with `send --attach`.
- Event lookup by `event id` only works scoped to a calendar. Unscoped
  lookups under `tell application "Calendar"` raise -1728 on synced
  (CalDAV) calendars, while the same lookup inside
  `tell application "Calendar"` + `tell <calendar>` resolves. Both the uid
  returned by `make` and the EventKit event UUID resolve when scoped; all
  lookups, deletions, and verifications are scoped accordingly.
- Calendars expose no `identifier` or `calendar identifier` property term
  (parse error -2753); `calendars` reports name and writable only.
  `calendar id <ref>` still accepts an identifier as a reference form.
- `create-event` verification reads summary/start/end back from the created
  reference and re-resolves the event by uid in a scoped lookup;
  `delete-event` verifies with a scoped re-read after deletion. Both were
  observed returning true on the Google calendar.
- Calendar.app can wedge on AppleEvents: every store query times out with
  -1712 while `get version` stays instant. Observed twice on 2027-01-01,
  including mid-session after healthy operation; quitting and reopening
  Calendar.app clears it. The -1712 error hint says so. As with Mail writes,
  a timed-out calendar write can complete after the timeout — verify before
  retrying; Maily never retries automatically.

## Reference approach

The original reference was memo 0.7.0's Notes/Reminders integration: Python +
Click, per-operation AppleScript, metadata caching, and fzf/bat selection.
Maily adapts that approach to Mail's dictionary and identity constraints.
Memo remains a Notes/Reminders tool; himalaya is a separate option for
server-side IMAP/SMTP access.

Memo's implementation was inspected on 2026-12-02. Its modules separate CLI,
operations, processing, and cache services; note editing uses Markdown/HTML
conversion and image placeholders. Those Notes-specific features are not part
of Maily's architecture. Upstream reference:
[memo documentation](https://antoniorodr.github.io/memo).
