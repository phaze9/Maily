# Maily

Agent-friendly access to local macOS Mail through its AppleScript dictionary.
Python + Click, `osascript`, a five-minute JSON metadata cache, and optional
fzf/bat selection follow memo's approach. Maily never reads Mail's databases
and needs no IMAP/SMTP credentials.

Implemented features include account and nested mailbox discovery, bounded
message listing and search, text-body reading, moving messages, setting read
and flagged status, and sending plain-text mail. Both the CLI and Python API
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
AppleEvent timeout is 60 seconds per operation. `--timeout` sets both Mail’s
AppleEvent deadline and the subprocess deadline (with five seconds for cleanup).
For a busy Mail app, use e.g. `--timeout 180`; writes are never retried automatically.

| Command | Purpose |
| --- | --- |
| `accounts` | List account IDs, names, email addresses, and enabled status |
| `mailboxes` | Recursively list mailbox paths, unread counts, and stable IDs (bracketed pseudo-folders like `[Gmail]`/`[Imap]` hidden by default; `--include-system` to include) |
| `messages` | List or search one mailbox with filters and pagination |
| `read` | Fetch one message's text body and To/CC recipients |
| `mark-read` | Set read or unread status |
| `flag` | Set or clear flagged status |
| `move` | Move to a mailbox in the same or another account |
| `send` | Send a plain-text message immediately |
| `pick` | Select a message with fzf and read it |
| `clear-cache` | Remove cached metadata |

Use `maily COMMAND --help` for each command's options.

```sh
maily --json accounts
maily --json mailboxes
maily --json mailboxes --account ACCOUNT_ID
# Mailboxes can also be addressed by their stable ID, with no account flag:
maily --json messages -m mbox:ACCOUNT_ID:INBOX --limit 20 --offset 0
maily --json messages -a ACCOUNT_ID -m INBOX --limit 20 --offset 0
# Complete audit, beyond 1000 matches; limit is the page size:
maily --json --no-cache --timeout 180 messages -a ACCOUNT_ID -m INBOX --sender galaxus --all --loose
maily --json messages -a ACCOUNT_ID -m INBOX --subject invoice --sender example.com \
  --after 2026-12-01 --before 2027-01-01 --unread
maily --json read -a ACCOUNT_ID -m INBOX 123
maily --json mark-read -a ACCOUNT_ID -m INBOX 123 --unread
maily --json flag -a ACCOUNT_ID -m INBOX 123 --unflagged
maily --json move -a ACCOUNT_ID -m INBOX 123 --destination Archive
# Add --destination-account OTHER_ACCOUNT_ID for a move to another account.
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
too. Mail.app does not expose mailbox IDs, so Maily mints its own deterministic
ID from the account ID and encoded path; it is stable for the lifetime of the
mailbox and is what you should paste into scripts.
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

`pick` uses fzf with a bat (or cat) metadata preview, then reads the selected
message. Without a TTY it lists metadata and does not wait for input. Bodies
are fetched only by `read` or after selection.

## Python API

```python
from maily import Mail, MailError

mail = Mail(cache=False, timeout=60)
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
        message = mail.read(account_id, mailbox, rows[0]['id'])
        print(message['body'])
except MailError as exc:
    print(f'Mail access failed: {exc}')

# Explicit writes:
# mail.mark_read(account, mailbox, message_id, read=True)
# mail.flag(account, mailbox, message_id, flagged=True)
# mail.move(account, mailbox, message_id, 'Archive', destination_account=other_id)
# mail.move(account, mailbox, message_id, 'mbox:OTHER_ACCOUNT:Archive')  # ID destination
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
| `read` | One message dictionary, adding `body`, `to`, and `cc` |
| `mark-read` | `{id, read}` |
| `flag` | `{id, flagged}` |
| `move` | `{moved, destination_account, destination}` |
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
- Strict searches reuse cached 100-row candidate pages across page sizes and
  offsets. Reuse does not extend the original expiry. Unavailable cache storage
  falls back to fetching metadata from Mail.
- Writes invalidate the metadata cache even on errors. External changes may
  remain stale until expiry; use `--no-cache` / `Mail(cache=False)` to refresh.
- Lists default to 50 messages, with a maximum page size of 1000. Use
  `messages --all` for a complete audit; `--limit` then sets the page size.
  All-page reads can take multiple operation timeouts. Ordering is
  Mail's native order, not a guaranteed chronological sort. Pages may shift as
  incoming mail changes. Search runs in Mail using `whose` filters; Mail may
  still scan a large mailbox before returning the bounded page.
- Mailbox enumeration includes nested mailboxes. Smart/unified mailbox
  behavior depends on what Mail exposes to AppleScript; select concrete
  account mailboxes for predictable results.
- Text bodies only; attachment upload/download and rich HTML rendering are
  outside this initial implementation. Content availability depends on Mail's
  local cache and network access. This is a local synchronous Python/CLI API,
  with no HTTP listener.

## Verification

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Tests exercise cache isolation/expiry, write invalidation, recipient validation,
CLI JSON/error output, and escaping. On macOS they compile every generated
AppleScript operation without executing writes. Live write operations require
an explicitly selected test message/recipient; automated tests send no email.

Initial verification on 2026-12-02 passed all seven tests and live read-only
checks for accounts, recursive mailbox enumeration, a bounded message listing,
subject/date search, and text-body reading. Send, move, flag, and read-status
changes were checked by compiling their generated scripts; they have not been
verified by executing live writes.

## Agent skill

The Hermes Agent skill for Maily lives at [skills/maily/SKILL.md](skills/maily/SKILL.md) — copy or
link it into a Hermes skills directory to give an agent the `maily` playbook.
