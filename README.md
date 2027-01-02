# Maily

Agent-friendly access to local macOS Mail through its AppleScript dictionary.
Python + Click, `osascript`, a five-minute JSON metadata cache, and optional
fzf/bat selection follow memo's approach. Maily never reads Mail's databases
and needs no IMAP/SMTP credentials.

Implemented features include account and nested mailbox discovery, bounded
message listing and search, text-body reading, attachment listing and saving
to disk, moving and deleting messages, setting read and flagged status, and
sending plain-text mail with file attachments. Both the CLI and Python API
use the same Mail.app integration. See [DESIGN.md](DESIGN.md) for the architecture
and memo reference.

## Install

Requires macOS, Mail.app with accounts configured, and Python 3.12+ (3.13 works).

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/maily --help
source .venv/bin/activate
# Optional interactive picker dependencies:
brew install fzf bat
```

Run these commands from the Maily project directory. Activating the virtual
environment makes `maily` available for the examples below; without activation,
use `.venv/bin/maily`.

The package installs a `maily` console command. `bin/maily` also works from a
checkout when its Python interpreter has Click installed. First access may
prompt for Automation permission. Grant the launching terminal or app access
to Mail under System Settings → Privacy & Security → Automation.

## CLI

Global options (`--json`, `--no-cache`, `--timeout SECONDS`) go before the command.
Use `--json` for agents. Successful results are JSON dictionaries or arrays;
runtime failures return an `error` dictionary and exit 1. Click argument/usage
errors use stderr and exit 2. An empty search returns `[]`. The default
AppleEvent timeout is 180 seconds per operation. `--timeout` sets both Mail’s
AppleEvent deadline and the subprocess deadline (with five seconds for cleanup).
Writes are never retried automatically.

| Command | Purpose |
| --- | --- |
| `accounts` | List account IDs, names, email addresses, and enabled status |
| `mailboxes` | Recursively list mailbox paths, unread counts, and stable IDs (bracketed pseudo-folders like `[Gmail]`/`[Imap]` hidden by default; `--include-system` to include) |
| `messages` | List or search one mailbox with filters and pagination |
| `read` | Fetch one message's text body, To/CC recipients, and attachment metadata |
| `attachments` | List a message's attachments, or save them into a directory with `--out` |
| `mark-read` | Set read or unread status |
| `flag` | Set or clear flagged status |
| `move` | Move to a mailbox in the same or another account |
| `delete` | Delete one message like Mail's Delete key; success does not guarantee removal — verify |
| `hard-delete` | Attempt to permanently delete one message (IMAP only); `permanent: true` only when its removal is confirmed |
| `send` | Send a plain-text message immediately; `--attach FILE` adds an attachment (repeatable) |
| `calendars` | List Calendar.app calendars (name, writable) |
| `create-event` | Create a Calendar.app event, verified by read-back; `--attendee` stages a METHOD:REQUEST .ics invitation |
| `invite` | Stage a METHOD:REQUEST .ics invitation for an existing event (by uid) |
| `delete-event` | Delete one event by uid, verified by re-read |
| `pick` | Select a message with fzf and read it |
| `clear-cache` | Remove cached metadata |
| `trash-by-sender` | Preview a fixed JSON trash plan without writing |
| `apply-trash-plan` | Execute a reviewed plan with verified targeting |

Use `maily COMMAND --help` for each command's options. Listings accept
`--fields` to keep only selected fields (e.g. `--fields id,subject,sender`),
which keeps agent context small; `mailboxes` accepts `id,account,path,unread`
and `messages` accepts `id,message_id,subject,sender,received,read,flagged,account,mailbox`.
Note: drop `message_id` from a `messages` listing if you will not pass the row
to `--reference-file` (verified targeting needs it).

```sh
maily --json accounts
maily --json mailboxes
maily --json mailboxes --fields id,unread
maily --json mailboxes --account ACCOUNT_ID
# Mailboxes can also be addressed by their stable ID, with no account flag:
maily --json messages -m mbox:ACCOUNT_ID:INBOX --limit 20 --offset 0
maily --json messages -a ACCOUNT_ID -m INBOX --limit 20 --offset 0
# Complete audit, beyond 1000 matches; limit is the page size:
maily --json --no-cache messages -a ACCOUNT_ID -m INBOX --sender galaxus --all --loose
maily --json messages -a ACCOUNT_ID -m INBOX --subject invoice --sender example.com \
  --after 2026-12-01 --before 2027-01-01 --unread
maily --json read -a ACCOUNT_ID -m INBOX 123
maily --json attachments -a ACCOUNT_ID -m INBOX 123
maily --json attachments -a ACCOUNT_ID -m INBOX 123 --out ~/Downloads/invoice
maily --json mark-read -a ACCOUNT_ID -m INBOX 123 --unread
maily --json flag -a ACCOUNT_ID -m INBOX 123 --unflagged
maily --json move -a ACCOUNT_ID -m INBOX 123 --destination Archive
# Add --destination-account OTHER_ACCOUNT_ID for a move to another account.
maily --json delete -a ACCOUNT_ID -m INBOX 123
# Attempt permanent deletion (verified; IMAP accounts only):
maily --json hard-delete -a ACCOUNT_ID -m Trash 123 --attempts 5
maily pick -a ACCOUNT_ID -m INBOX --limit 100
maily clear-cache
```

Copy account IDs and mailbox paths (or stable mailbox IDs) from the listing
results. Account IDs are Mail's IDs, not account display names. Use `--account ''`
for On My Mac. Mailbox paths encode individual components as URL segments:
`Work/Clients` means nested mailboxes; `Work%2FClients` means one mailbox named
`Work/Clients`.

Mailbox IDs look like `mbox:ACCOUNT_ID:PATH` (e.g. `mbox:ACCOUNT_ID:Sent%20Messages`)
and are returned by `mailboxes` for every mailbox. Any command that takes `-m`
accepts either a path (with `-a` required) or an ID (account embedded; `-a`
optional and validated on mismatch). `move --destination` accepts either form
too. Prefer these IDs in scripts; they remain valid while the account and
mailbox path are unchanged. See the [mailbox design](DESIGN.md#mailbox-identity-and-traversal).
Message IDs are Mail's positive integer `id`, scoped to account and mailbox;
`message_id` in results is the separate RFC Message-ID. Refresh after moving a
message because its Mail ID may change. `received` uses local time without a
timezone suffix. Date filters use local midnight; `after` is inclusive and
`before` exclusive. Filters are combined with AND. In strict mode (default), subject uses
word-boundary phrase matching (e.g. `CHF 25` matches `Your CHF 25 is ready`
but not `CHF 250`; typographic dashes such as `Winter–Guide` match `Winter-Guide`); sender matching is structured: a query containing `@` or `.`
matches the sender's address part (e.g. `example.com`, `me@example.com`) as a
case-insensitive substring; any other query matches the display-name part,
requiring the query to be a prefix of one of the name's words, of the address, or of a domain label (e.g. `alice`
matches `Alice <alice@example.com>` but not `Alicia <a@example.com>`). A bare
address without angle brackets also matches against the whole sender string.
For audits covering every sender substring, use `--loose` (for example,
`--sender secret --loose` matches `newsletter@aisecret.us`). `--loose` restores the original loose substring matching for
both filters.

Send is explicit and immediate; there is no interactive confirmation:

```sh
maily --json send --to recipient@example.com --subject 'Hello' --body 'Message text'
maily --json send --to recipient@example.com --cc copy@example.com \
  --sender me@example.com --subject 'Report' --body-file report.txt
# --body-file - reads stdin. Repeat --to/--cc/--bcc for multiple recipients.
```

`{"accepted": true}` means Mail accepted the send request, not that delivery
succeeded. An error/timeout can occur after a write took effect. Inspect Mail
before retrying sends or moves; Maily never automatically retries writes.
Mail's account settings, signatures, and automatic CC/BCC rules still apply.

Delete runs Mail's own delete command on one message and cannot be undone by
Maily. Outside Trash, Mail normally moves the message to the account's Trash
mailbox (or removes it immediately, per the account's mailbox-behavior
settings). A message already in Trash should be removed permanently, but on
IMAP accounts a scripted delete has been observed to report success without
removing it (verified 2026-12-27): the result only means Mail accepted the
command, so always verify the message is gone before treating a delete as
complete. Like send, an error or timeout can occur after the delete took
effect; inspect Mail before retrying.

`hard-delete` attempts a PERMANENT deletion (no Trash, no recovery) on an IMAP
account. Mail's scripting dictionary has no expunge command, so it sets the
message's deleted flag and forces an account synchronize, which expunges
flagged messages. The flag setter is fragile — it intermittently raises "-609
Connection is invalid" while committing the mark only about 1 attempt in 8
(verified 2026-12-27) — so the command retries the mark (`--attempts`, default
3, maximum 10) and then verifies removal in a separate call. It returns
`{"permanent": true}` only when the message is confirmed gone; otherwise the
result reports `marked`, `attempts`, and `remaining`, and the message is left
where it was. If verification itself fails, `remaining` is `null` with a note —
re-check the mailbox before retrying. On My Mac messages cannot be expunged
through AppleScript and are rejected. Use it mainly for messages already in
Trash; like every write here, an error or timeout can occur after the deletion
took effect. Because the mark is fragile, the reliable selective alternative is
bulk flagging plus a manual purge in Mail.app — see the flag-based hard delete
section below.

`pick` uses fzf with a bat (or cat) metadata preview, then reads the selected
message. Without a TTY it lists metadata and does not wait for input. Bodies
are fetched only by `read` or after selection.

## Python API

```python
from maily import Mail, MailError

mail = Mail(cache=False, timeout=180)
accounts = mail.accounts()
for account in accounts:
    boxes = mail.mailboxes(account['id'])
    print(account['id'], account['name'], boxes)

# Choose an account ID and encoded mailbox path (or a mailbox ID) from the output above.
account_id = 'ACCOUNT_ID'
mailbox = 'INBOX'
# Or: mailbox_id = 'mbox:ACCOUNT_ID:INBOX'  (account embedded, no account needed)
try:
    rows = mail.messages(account_id, mailbox, limit=10,
                         subject='invoice', after='2026-12-01')
    if rows:
        message = mail.read(account_id, mailbox, rows[0])
        print(message['body'])
        for att in message['attachments']:
            print(att['name'], att['file_size'], att['downloaded'])
        # mail.save_attachments(account_id, mailbox, rows[0], '~/Downloads/invoice')
        # mail.attachments(account_id, mailbox, rows[0])  # metadata only
except MailError as exc:
    print(f'Mail access failed: {exc}')

# Explicit writes:
# mail.mark_read(account, mailbox, message_id, read=True)
# mail.flag(account, mailbox, message_id, flagged=True)
# mail.move(account, mailbox, message_id, 'Archive', destination_account=other_id)
# mail.move(account, mailbox, message_id, 'mbox:OTHER_ACCOUNT:Archive')  # ID destination
# mail.delete(account, mailbox, message_id)  # Mail's delete: Trash or permanent, per message location
# mail.hard_delete(account, mailbox, message_id, attempts=3)  # Verified permanent deletion; IMAP only
# mail.send(to=['recipient@example.com'], subject='Hello', body='Message text')
```

All methods return JSON-compatible dictionaries/lists and raise `MailError`
for transport failures or `ValueError` for invalid inputs. `mailboxes(None)`
lists all accounts plus local mailboxes; `mailboxes('')` lists local mailboxes.
Bracketed pseudo-folder mailboxes (first path segment starts with `[`, e.g.
`[Gmail]/All Mail`, `[Imap]/Drafts`) are hidden by default; pass
`include_system=True` / `--include-system` to include them.
`messages` supports `limit`, `offset`, `subject`, `sender`, `after`, `before`,
and `unread`. `mail.all_messages(account, mailbox, page_size=100, **filters)`
fetches all matches beyond the single-page cap and raises on any failed page
rather than returning a partial successful result. Strict mode is the default;
`--loose` restores loose substring matching for subject and sender. Construct `Mail(cache_dir=..., ttl=300)` to customize caching.

## Result fields

| Operation | Result |
| --- | --- |
| `accounts` | Array of `{id, name, emails, enabled}` |
| `mailboxes` | Array of `{id, account, path, unread}` |
| `messages` | Array of `{id, message_id, subject, sender, received, read, flagged, account, mailbox}` |
| `read` | One message dictionary, adding `body`, `to`, `cc`, and `attachments` |
| `attachments` | Array of `{name, file_size, downloaded, id}`; with `--out`: `{directory, saved}` where each saved entry is `{name, path, size, id}` |
| `mark-read` | `{id, read}` |
| `flag` | `{id, flagged}` |
| `move` | `{moved, destination_account, destination}` |
| `delete` | `{deleted}` |
| `hard-delete` | `{permanent, marked, attempts, remaining}`; `permanent` true only when removal is confirmed |
| `send` | `{accepted}` |
| `clear-cache` | `{cleared}` (CLI only) |

`pick` returns the selected message in the same shape as `read`; without a TTY
it returns a `messages` array. Interactive cancellation produces no output.
Boolean fields use JSON `true`/`false`, and recipient fields are arrays of
email-address strings.

## Limits and caching

- Metadata is cached in `~/.cache/maily` for 300 seconds. Files are created
  with mode 0600, directories with 0700. Subjects, sender addresses, and IDs
  are sensitive metadata. Bodies and recipient lists from `read` are not cached.
- Writes invalidate the metadata cache even on errors. External changes may
  remain stale until expiry; use `--no-cache` / `Mail(cache=False)` to refresh.
- Lists default to 50 messages, with a maximum page size of 1000. Use
  `messages --all` for a complete audit; `--limit` then sets the page size.
  All-page reads can take multiple operation timeouts. Ordering is
  Mail's native order, not a guaranteed chronological sort. Pages may shift as
  incoming mail changes. Searches in large mailboxes can be slow.
- Mailbox enumeration includes nested mailboxes. Smart/unified mailbox
  behavior depends on what Mail exposes to AppleScript; select concrete
  account mailboxes for predictable results.
- Text bodies only; rich HTML rendering is unsupported. Outgoing attachments
  work with `send --attach FILE` (repeatable). Received attachments are listed by `read`/`attachments`
  and saved with `attachments --out`; content availability depends on Mail's
  local cache and network access. Attachment MIME types are not exposed
  (Mail's AppleScript `MIME type` property is broken). See
  [DESIGN.md](DESIGN.md) for architecture and implementation details.

## Verification

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Tests exercise cache isolation/expiry, write invalidation, recipient validation,
CLI JSON/error output, and escaping. On macOS they compile every generated
AppleScript operation without executing writes. Live write operations require
an explicitly selected test message/recipient; automated tests send no email.

See [MEMORY.md](MEMORY.md#status) for verification status and known follow-up work.

## Agent skill

The Hermes Agent skill for Maily lives at [skills/maily/SKILL.md](skills/maily/SKILL.md) — copy or
link it into a Hermes skills directory to give an agent the `maily` playbook.

## Verified message targeting and sender cleanup

Prefer a message reference for delayed actions or loops. Python `read`,
`mark_read`, `flag`, `move`, and `delete` accept a listing message dictionary
in place of the integer ID. CLI equivalents accept `--reference-file message.json`
in place of the positional integer, with the usual account/mailbox options.
`Mail.message_reference(row)` extracts the six required identity fields:
account, mailbox, RFC `message_id`, sender, subject and received timestamp.
The integer ID is ignored when a reference is supplied. Integer-only calls
remain supported for compatibility and do not provide identity verification.

References must be refreshed after moves. Missing or ambiguous matches stop the
action. See [DESIGN.md](DESIGN.md#message-identity-and-verified-targeting) for
resolution rules and concurrency limitations.

For example, save one message object from a JSON listing as `message.json`, then:

```sh
maily --json read -a ACCOUNT_ID -m INBOX --reference-file message.json
maily --json move -a ACCOUNT_ID -m INBOX --reference-file message.json --destination Archive
maily --json delete -a ACCOUNT_ID -m INBOX --reference-file message.json
```

To trash by sender, first select the account's actual Trash mailbox using
`mailboxes --include-system`, then create and review a fixed plan:

```sh
maily --json trash-by-sender -a ACCOUNT_ID -m INBOX \
  --sender newsletter@example.com --destination Trash > plan.json
# Inspect plan.json before applying it; it contains sensitive message metadata.
maily --json apply-trash-plan plan.json
```

Preview is read-only, always emits JSON and bypasses the cache. `--loose` is
available for substring sender matching. Destination must be explicitly selected;
this command moves messages to that mailbox and never permanently deletes them.
The plan targets only the previewed references. Protect plan files as sensitive
mail metadata. See [trash-plan design](DESIGN.md#fixed-trash-plans) for validation
and execution details.

Python equivalents are `mail.preview_trash_by_sender(account, mailbox,
sender=..., destination=...)` and `mail.apply_trash_plan(plan)`.
Results report `completed`, `missing`, `ambiguous`, `uncertain` or `not_attempted`.
The first failure stops the plan; CLI exits 1 while retaining per-message results.
`completed` means Mail accepted the move, not confirmed server synchronization.
No writes are retried. After an uncertain result, inspect source and destination
with fresh listings before creating a new plan; do not blindly reapply the old one.

## Bulk moves to any folder

Use a fixed preview followed by batched execution for large selections. Get the
actual destination ID from `mailboxes` (`--include-system` also shows bracketed
folders). Trash is an explicit destination like any other folder; moving there
does not permanently delete mail.

```bash
maily preview-move -m mbox:ACCOUNT_ID:INBOX --sender example.com \
  --destination mbox:ACCOUNT_ID:Archive > move-plan.json
# Inspect the messages and destination in move-plan.json before applying.
maily --json apply-move-plan move-plan.json --batch-size 50 > move-result.json
```

Replace the destination with the actual Trash mailbox ID to move to Trash.
Cross-account and On My Mac destinations are supported. `preview-move` accepts
the same subject, sender, date, unread and strict/loose filters as `messages`;
without filters it selects the whole source mailbox. It always reads fresh
metadata and fetches all matching pages. `--limit` sets page size, not total
selection size; `--offset` skips initial matches. Concurrent mailbox changes
can affect pagination, so inspect the preview. Plan files contain mail metadata.

Python: `plan = mail.preview_move(account, mailbox, destination=destination,
sender="example.com")`, then `result = mail.apply_move_plan(plan, batch_size=50)`.
A plan's `messages` can also contain explicitly selected listing dictionaries
or verified references, including references from multiple source folders.
Version-1 trash plans can be passed to `apply-move-plan` too.

Execution validates the entire plan before writing and verifies each message's
identity immediately before its move. Batches use one AppleScript invocation
for up to 50 messages by default (configurable 1–100). Each result has a
`reference` and `status`: `completed`, `missing`, `ambiguous`, `uncertain`, or
`not_attempted`. The first failure stops further writes; the CLI emits results
and exits 1. Cache metadata is invalidated after every attempted batch.

If a timeout or invalid response loses a batch's outcomes, **every reference in
that batch is uncertain**, even if some moves completed or were never attempted.
Later batches are not attempted. Never reapply the original plan blindly:
inspect fresh source and destination listings and create a new selection.
There are no automatic retries or rollback. `completed` means Mail accepted
the move, not confirmed server synchronization. The timeout applies per batch;
reduce batch size for slow accounts. Live move performance has not been benchmarked.

## Flag-based hard delete (reliable; manual purge in Mail.app)

`hard-delete` is fragile: Mail's `deleted status` setter succeeds about 1
attempt in 8. The reliable permanent-delete path is to flag messages in bulk
and purge them manually in Mail.app. The `flagged status` setter is reliable
(verified 9/9 references in an IMAP Trash plus 3/3 flag/unflag cycles,
2026-12-28), never triggers expunge, and is fully reversible — a pure marker.

```bash
# 1. Freeze the selection (same filters as `messages`; uncached, all pages):
maily preview-flag -a ACCOUNT_ID -m Trash --sender spammer.example > flag-plan.json
# 2. Flag every frozen reference in bounded verified batches:
maily --json apply-flag-plan flag-plan.json --batch-size 50 > flag-result.json
# 3. Audit what is marked (the flag survives being in Trash):
maily --json messages -a ACCOUNT_ID -m Trash --flagged --fields id,subject,flagged
# 4. Undo a mistaken flagging in bulk:
maily --json apply-flag-plan flag-plan.json --unflagged
```

Then purge in Mail.app: open the Trash mailbox, type `flag` in the search
field and choose "Message is flagged" (German Mail UI: "Meldung ist markiert"),
select all (Cmd+A) and delete — Mail permanently deletes messages that live in
Trash after confirmation. Flagged messages also appear in Mail's built-in
Flagged/Markiert smart mailbox; purge from Trash unless every flagged message
really lives in Trash.

Python: `plan = mail.preview_flag(account, mailbox, sender="example.com")`,
then `result = mail.apply_flag_plan(plan, batch_size=50, flagged=True)`.
Execution shares the bulk-move rails: the whole plan is validated and
deduplicated before writing, each frozen reference is verified immediately
before its write, batches use one AppleScript invocation (default 50, range
1-100), the first failure stops further writes, the CLI exits 1, and nothing
is retried. Unlike moves, flag changes are idempotent, so reapplying the plan
after an uncertain stop is safe. `preview-flag` accepts the same subject,
sender, date, unread, flagged and strict/loose filters as `messages`; without
filters it selects the whole mailbox.

## Calendar events and invitations

Maily also creates Calendar.app events and stages attendee invitations
through Calendar's AppleScript dictionary (verified 2027-01-01 against
macOS 27.3.1 / Calendar 27.0):

```sh
maily --json calendars
maily --json create-event --calendar ivo.sele@gmail.com \
  --summary 'Project sync' --start '2027-01-02 15:00' --end '2027-01-02 16:00'
# With attendees, a METHOD:REQUEST .ics invitation is staged:
maily --json create-event --calendar ivo.sele@gmail.com \
  --summary 'Project sync' --start '2027-01-02 15:00' --end '2027-01-02 16:00' \
  --attendee colleague@example.com --attendee another@example.com
# Invitation for an existing event (uid from create-event output):
maily --json invite --calendar ivo.sele@gmail.com --event UID --attendee colleague@example.com
maily --json delete-event --calendar ivo.sele@gmail.com --event UID
```

- `--calendar` takes a calendar name (from `calendars`; Calendar exposes no
  identifier property, so identifiers are not listed — identifiers from
  other tools such as apple-calendar-cli are still accepted). Times are
  local (`YYYY-MM-DD[ T]HH:MM[:SS]`).
- `verified: true` means the event was read back from Calendar and
  re-resolved by uid (summary and start/end matched). `delete-event`
  reports `verified` after a scoped re-read; it cannot be undone.
- Attendee invitations are staged `.ics` files (default
  `~/Library/Application Support/maily/invites`, override with `--out-dir`):
  Calendar's AppleScript `attendee` element is read-only on current macOS,
  so invitations are never auto-sent. To deliver one, attach the staged
  `.ics` to a mail to the attendees with `maily send --attach` (verified
  2027-01-02: the `.ics` arrives as a real MIME part, byte-identical);
  recipients can accept it into their own calendar. The
  organizer is `--organizer`, or the calendar name when it is an email
  address; otherwise the command fails before creating anything.
- The returned `uid` resolves in Maily's calendar commands and in
  EventKit-based tools (it also appears under a different UUID in some
  EventKit listings for synced calendars; both forms resolve in Calendar's
  dictionary).
- Calendar.app can stop responding to AppleEvents (-1712) after bursts of
  activity; the error message says to quit and reopen Calendar.app. As with
  Mail writes, a timed-out calendar write may have completed — verify before
  retrying; Maily never retries calendar writes automatically.
- Python: `from maily import Calendar` — `calendars()`, `create_event(...)`,
  `get_event(calendar, uid)`, `delete_event(calendar, uid)`,
  `stage_invitation(event, attendees, organizer, out_dir=None, sequence=0)`.

For listing and searching events on large calendars, EventKit-based tools
such as the apple-calendar-cli skill are the better read path; Maily's
calendar commands cover creation, verified deletion, and invitation staging.
