---
name: maily
description: "Local macOS Mail access via the maily CLI."
version: 0.1.0
author: phaze9
license: MIT
platforms: [macos]
metadata:
  hermes:
    tags: [Email, Mail, CLI, macOS]
    homepage: https://github.com/phaze9/Maily
---

# Maily — Local Apple Mail CLI

Maily gives agents access to local macOS Mail through its AppleScript dictionary.
It never reads Mail's databases and needs no IMAP/SMTP credentials. Python + Click,
with a machine-readable `--json` mode.

Repo: `~/Projects/Productivity/Maily` (installed console command: `maily`;
checkout shim: `bin/maily`). Use the venv binary directly if needed:
`~/Projects/Productivity/Maily/.venv/bin/maily`.

## When to Use

Use when the user asks to search, read, list, move, delete, permanently
delete (hard-delete), flag, mark-read, or send mail through the local macOS
Mail app, or to create Calendar.app events and invite attendees. For
server-side IMAP/SMTP access use the himalaya skill instead.

## Prerequisites

- macOS with Mail.app configured
- Python 3.12+ (repo venv at `.venv`)
- Automation permission granted for the launching terminal/app
  (System Settings → Privacy & Security → Automation)
- Optional: fzf + bat for the interactive `pick` command

## Core rules

- Always use `--json` for agent use; successful results are JSON dicts/arrays,
  runtime failures return an `error` dict and exit 1. Click usage errors exit 2.
- Global options (`--json`, `--no-cache`, `--timeout SECONDS`) go BEFORE the command.
- Account IDs are Mail's IDs (from `accounts`), not display names. Use
  `--account ''` for On My Mac. Mailbox paths are encoded segments:
  `Work/Clients` = nested mailboxes; `Work%2FClients` = one mailbox named `Work/Clients`.
- Account IDs can rotate between Mail sessions (observed 2026-12-26: all three
  IDs invalidated mid-session). Re-run `maily accounts` before any write; never
  reuse IDs from old notes or logs.
- Virtual mailboxes (e.g. Gmail's `Spam`) cannot be referenced by name from
  other tools (-1728). Maily's resolveBox falls back to iteration with a
  unique case-sensitive name match (patched 2026-12-26, src/maily/bridge.py),
  so `messages`/`move`/`preview-move` work against them. When several mailboxes
  differ only by case (Gmail `Spam` vs GMX `spam`), the fallback requires an
  exact unique match and errors on ambiguity.
- Mailbox IDs (`mbox:ACCOUNT_ID:PATH`, e.g. `mbox:ACCOUNT_ID:Sent%20Messages`) are
  returned by `mailboxes` and accepted by every `-m`/`--destination` option instead
  of a path — the account is embedded, `-a` is then optional and validated. Mail.app
  has no mailbox id, so Maily mints these deterministically from account + path.
  Prefer IDs in scripts; paths still work with `-a`.
- `mailboxes` hides bracketed pseudo-folder mailboxes (`[Gmail]`, `[Imap]`, ...) by
  default; pass `--include-system` / `include_system=True` to include them.
- Message IDs are Mail's positive integer ids, scoped to account+mailbox;
  `message_id` in results is the RFC Message-ID. Re-list after moving a message.
- Empty search returns `[]`. Filters combine with AND. Strict subjects use phrase
  boundaries and normalize typographic dashes; strict senders match address/domain
  queries or name-word/address/domain-label prefixes. Use `--loose` for arbitrary substrings
  such as `--sender secret --loose` (also finds newsletter@aisecret.us).
  `--flagged` narrows listings to flagged messages.
- For complete audits use `messages --all`; `--limit` sets page size (max 1000),
  not a total cap. Use `--no-cache` to verify moves or externally changed mail.
- For busy Mail use `--timeout 180` before the command. This also controls the
  AppleEvent timeout. Use Maily for these operations; direct osascript is unnecessary.
  The agent harness guard additionally BLOCKS osascript AppleScript that touches
  message data even read-only (`count messages of mailbox ...` is flagged dangerous
  in single-query mode; only trivial `get name of every account/mailbox` passes).
  Never burn attempts on osascript for message-level reads or deletes — maily is
  the only guard-safe path.
- Busy Mail also makes read-only listings fail with the generic timeout object
  (`{"error":"Mail timed out; a write may have completed..."}`, exit 1). For pure
  reads that wording is boilerplate — safe to retry with a longer `--timeout`.
- Bodies are fetched only by `read` (or after interactive selection) — never dump
  bodies into logs unless the user asked.
- Metadata is cached 5 min in `~/.cache/maily` (0600 files); use `--no-cache` to refresh.
- Listings accept `--fields id,subject,sender,...` to keep only selected fields;
  use it to keep agent context small (`mailboxes` allows id,account,path,unread;
  `messages` allows id,message_id,subject,sender,received,read,flagged,account,mailbox).
  Drop `message_id` only when the row will not feed `--reference-file`.
- Writes invalidate the cache but may fail AFTER a write took effect — inspect Mail
  before retrying sends, moves or deletes. Maily never auto-retries writes.
- Text bodies only; rich HTML rendering is not supported. Outgoing attachments
  work with `send --attach FILE` (repeatable); each path must be an existing
  file. Received attachments are listed by `read`/`attachments`
  and saved with `attachments --out`.

## Common operations

```bash
maily --json accounts
maily --json mailboxes
maily --json mailboxes --fields id,unread
maily --json messages -m mbox:ACCOUNT_ID:INBOX --limit 20 --fields id,subject,sender,received,read
maily --json messages -a ACCOUNT_ID -m INBOX --limit 20
maily --json --no-cache --timeout 180 messages -a ACCOUNT_ID -m INBOX --sender galaxus --loose --all
maily --json messages -a ACCOUNT_ID -m INBOX --subject invoice --sender example.com \
  --after 2026-12-01 --before 2027-01-01 --unread
maily --json read -a ACCOUNT_ID -m INBOX 123
maily --json attachments -a ACCOUNT_ID -m INBOX 123
maily --json mark-read -a ACCOUNT_ID -m INBOX 123 --unread
maily --json flag -a ACCOUNT_ID -m INBOX 123 --unflagged
maily --json move -a ACCOUNT_ID -m INBOX 123 --destination Archive
maily --json delete -a ACCOUNT_ID -m INBOX 123
maily clear-cache
```

## Attachments (list and save received files)

`read` includes attachment metadata (`name`, `file_size`, `downloaded`, `id`).
The `attachments` command lists it or saves files to a directory:

```bash
maily --json attachments -a ACCOUNT_ID -m INBOX 123
maily --json attachments -a ACCOUNT_ID -m INBOX 123 --out ~/Downloads/invoice
maily --json attachments -a ACCOUNT_ID -m INBOX 123 --out DIR --name 'report.pdf'
```

`--out` creates the directory if missing and may be combined with repeatable
`--name` (exact names) to save a subset; `--name` requires `--out`. Filenames
are reduced to single components (no path traversal) and deduplicated
(`name`, `name-2.ext`); Mail overwrites an existing file at a target path.
Attachments that are not downloaded may fail to save — the error names every
failure plus the files already written. MIME types are not exposed (Mail's
AppleScript property is broken). Python: `mail.attachments(...)` and
`mail.save_attachments(..., directory, names=[...])`.

## Sending (explicit, immediate — no confirmation)

```bash
maily --json send --to recipient@example.com --subject 'Hello' --body 'Message text'
maily --json send --to recipient@example.com --cc copy@example.com \
  --sender me@example.com --subject 'Report' --body-file report.txt
maily --json send --to recipient@example.com --subject 'Invoice' --body 'See attached' \
  --attach invoice.pdf --attach notes.txt
# --body-file - reads stdin. Repeat --to/--cc/--bcc for multiple recipients.
# --attach FILE adds an attachment; repeatable. Each path must be an existing
# file (validated before anything is written); the attachment keeps the file's name.
```

`{"accepted": true}` means Mail accepted the send request, not delivery.
Never send without the user asking; repeat --to for multiple recipients.

## Interactive picking

`maily pick -a ACCOUNT_ID -m INBOX --limit 100` uses fzf + bat preview.
Without a TTY it lists metadata and does not wait for input — fine for agents.

## Python API

```python
from maily import Mail, MailError

mail = Mail(cache=False, timeout=180)
accounts = mail.accounts()
boxes = mail.mailboxes(accounts[0]['id'])
rows = mail.messages(None, boxes[0]['id'], limit=10,
                     subject='invoice', after='2026-12-01')
if rows:
    msg = mail.read(rows[0]['account'], rows[0]['mailbox'], rows[0]['id'])
```

## Bulk moves (any folder, including Trash)

Use a fixed plan for large selections. Discover the actual destination mailbox
ID first; use `mailboxes --include-system` for bracketed folders.

```bash
maily preview-move -m mbox:ACCOUNT_ID:INBOX --sender example.com \
  --destination mbox:ACCOUNT_ID:Archive > move-plan.json
maily --json apply-move-plan move-plan.json --batch-size 50 > move-result.json
```

Inspect the preview's references and destination against the user's requested
scope before applying. Without filters, preview selects the entire mailbox.
Preview reads uncached metadata and all pages; `--limit` controls page size.
Use the account's actual Trash mailbox ID to trash; no permanent deletion occurs.
Cross-account destinations are supported. Selection references use RFC Message-ID,
subject, sender and received time together; raw integer IDs are unsafe for bulk work.

Execution verifies every reference immediately before moving, uses bounded
batches (default 50, range 1–100), and stops on the first failure. Preserve the
JSON outcome report: `completed` means accepted by Mail; `missing`, `ambiguous`,
`uncertain`, and `not_attempted` require inspection. A lost response makes the
whole in-flight batch uncertain. Never retry the original plan blindly or fall
back to raw osascript: inspect fresh source/destination listings, then build a
new plan for confirmed remaining messages. Reduce batch size for slow mailboxes.

## Delete (single message; verify removal)

`maily delete` runs Mail's own delete command on one verified message
(integer ID or `--reference-file`, same rails as `move`):

```bash
maily --json delete -a ACCOUNT_ID -m INBOX 123
maily --json delete -a ACCOUNT_ID -m INBOX --reference-file message.json
```

Outside Trash, Mail normally moves the message to the account's Trash mailbox
(or removes it immediately, per the account's mailbox-behavior settings).
Maily cannot undo the outcome and never infers the Trash role. The result only
means Mail accepted the command — verified 2026-12-27 on an IMAP account: a
delete against a message already in Trash returned `{"deleted": true}` twice
while the message remained in the listing for minutes. Never treat a delete
result as removal; re-list the mailbox to confirm. Do not rely on `delete` to
purge Trash — use Mail's own Empty Trash for that. Verify the target reference
first; treat a timeout as "may have completed" and inspect Mail before
retrying. There is no batched delete plan yet.

## Hard delete (permanent; verified, best-effort, IMAP only)

`maily hard-delete` attempts PERMANENT deletion (no Trash, no recovery) of one
verified message (integer ID or `--reference-file`, same rails as `move`):

```bash
maily --json hard-delete -a ACCOUNT_ID -m Trash 123
maily --json hard-delete -a ACCOUNT_ID -m Trash --reference-file message.json --attempts 5
```

Mail's AppleScript dictionary has NO expunge/purge/erase command (confirmed
against `Mail.sdef`), so this sets the message's `deleted status` (IMAP
`\Deleted`) flag and forces an account synchronize, which expunges flagged
messages. That setter is fragile: it intermittently raises "-609 Connection is
invalid" while committing the mark only ~1 attempt in 8 (verified 2026-12-27),
and a 0/20 run is normal. `hard-delete` therefore retries the mark
(`--attempts`, default 3, max 10) and then VERIFIES removal in a separate call,
returning `{"permanent": true}` only when the message is confirmed gone. A
`{permanent: false, ...}` result is the common case, not an error — the message
is left in place, never silently lost. Use it mainly for messages already in
Trash. On My Mac messages cannot be expunged via AppleScript and are rejected.
Do NOT use raw osascript for this; maily is the guard-safe path. For emptying a
whole Trash, Mail's own Empty Trash (or the account's "remove after delete"
settings) is the reliable route, not this command. For a reliable selective
alternative, see Flag-based hard delete below.

## Flag-based hard delete (reliable; manual purge in Mail.app)

`hard-delete` is fragile (~1/8 success). The reliable permanent-delete path is
flag-and-purge: the `flagged status` setter is reliable (verified 9/9 refs in
an IMAP Trash plus 3/3 flag/unflag cycles, 2026-12-28), never triggers
expunge, and is fully reversible — a pure marker the user purges manually.

```bash
# 1. Freeze the selection (same filters as `messages`; uncached, all pages):
maily preview-flag -a ACCOUNT_ID -m Trash --sender spammer.example > flag-plan.json
# 2. Flag every frozen reference in bounded verified batches:
maily --json apply-flag-plan flag-plan.json --batch-size 50
# 3. Audit what is marked (the flag survives being in Trash):
maily --json messages -a ACCOUNT_ID -m Trash --flagged --fields id,subject,flagged
# 4. Undo a mistaken flagging in bulk:
maily --json apply-flag-plan flag-plan.json --unflagged
```

Then the user purges in Mail.app: open Trash, type `flag` in the search field
and pick "Message is flagged" (German UI: "Meldung ist markiert"), Cmd+A,
Delete — Mail permanently deletes Trash messages after confirmation. Same plan
rails as bulk moves: frozen RFC Message-ID references verified immediately
before each write, bounded batches (default 50, range 1–100), stop on first
failure, never retry. Flag changes are idempotent, so reapplying the plan
after an uncertain stop is safe. Caveat: flagged messages also appear in
Mail's built-in Flagged/Markiert smart mailbox; purge from Trash unless every
flagged message really lives in Trash.

## Calendar events and invitations

```bash
maily --json calendars
maily --json create-event --calendar ivo.sele@gmail.com \
  --summary 'Project sync' --start '2027-01-02 15:00' --end '2027-01-02 16:00'
maily --json create-event --calendar ivo.sele@gmail.com \
  --summary 'Project sync' --start '2027-01-02 15:00' --end '2027-01-02 16:00' \
  --attendee colleague@example.com          # also stages a METHOD:REQUEST .ics
maily --json invite --calendar ivo.sele@gmail.com --event UID \
  --attendee colleague@example.com          # invitation for an existing event
maily --json delete-event --calendar ivo.sele@gmail.com --event UID
```

- `--calendar` takes a calendar name from `calendars` (Calendar exposes no
  identifier property; identifiers from apple-calendar-cli are still
  accepted). Times are local `YYYY-MM-DD[ T]HH:MM[:SS]`.
- `verified: true` = read-back plus scoped re-resolution by uid matched
  (summary, start, end). Deletes cannot be undone and are verified by
  scoped re-read.
- Attendee invitations are staged `.ics` files, never auto-sent: Calendar's
  AppleScript `attendee` element is read-only on current macOS (documented
  `make new attendee` silently no-ops). To deliver a staged invitation,
  attach it with `send --attach` (verified 2027-01-02: the `.ics` arrives as
  a real MIME part, byte-identical); recipients can accept it into their own
  calendar. Default directory
  `~/Library/Application Support/maily/invites` (`--out-dir` overrides).
  Organizer comes from `--organizer` or an email-shaped calendar name;
  otherwise the command fails before creating anything.
- The returned `uid` works in Maily's calendar commands and resolves in
  EventKit tools too (synced calendars may also list the event under a
  different EventKit UUID; both forms resolve in Calendar's dictionary).
- Calendar.app can wedge on AppleEvents (-1712 on every store query while
  `get version` stays instant), even mid-session after healthy use. Quit and
  reopen Calendar.app; the error hint says so. A timed-out calendar write may
  have completed — verify before retrying; Maily never retries automatically.
- For listing/searching events on large calendars, prefer the
  apple-calendar-cli skill (EventKit); Maily covers creation, verified
  deletion, and invitation staging.

## Notes

- `received` uses local time without timezone; `after` is inclusive, `before` exclusive (local midnight).
- Lists default to 50 messages, max page 1000; ordering is Mail's native order.
- himalaya remains an option for server-side IMAP/SMTP; Maily is the local Mail.app path.
