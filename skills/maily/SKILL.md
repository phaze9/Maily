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

Use when the user asks to search, read, list, move, flag, mark-read, or send
mail through the local macOS Mail app. For server-side IMAP/SMTP access use
the himalaya skill instead.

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
- Mailbox IDs (`mbox:ACCOUNT_ID:PATH`, e.g. `mbox:ACCOUNT_ID:Sent%20Messages`) are
  returned by `mailboxes` and accepted by every `-m`/`--destination` option instead
  of a path — the account is embedded, `-a` is then optional and validated. Mail.app
  has no mailbox id, so Maily mints these deterministically from account + path.
  Prefer IDs in scripts; paths still work with `-a`.
- Message IDs are Mail's positive integer ids, scoped to account+mailbox;
  `message_id` in results is the RFC Message-ID. Re-list after moving a message.
- Empty search returns `[]`. Filters combine with AND. Strict subjects use phrase
  boundaries and normalize typographic dashes; strict senders match address/domain
  queries or name-word/address/domain-label prefixes. Use `--loose` for arbitrary substrings
  such as `--sender secret --loose` (also finds newsletter@aisecret.us).
- For complete audits use `messages --all`; `--limit` sets page size (max 1000),
  not a total cap. Use `--no-cache` to verify moves or externally changed mail.
- For busy Mail use `--timeout 180` before the command. This also controls the
  AppleEvent timeout. Use Maily for these operations; direct osascript is unnecessary.
- Bodies are fetched only by `read` (or after interactive selection) — never dump
  bodies into logs unless the user asked.
- Metadata is cached 5 min in `~/.cache/maily` (0600 files); use `--no-cache` to refresh.
- Writes invalidate the cache but may fail AFTER a write took effect — inspect Mail
  before retrying sends or moves. Maily never auto-retries writes.
- Text bodies only; attachments/rich HTML are not supported.

## Common operations

```bash
maily --json accounts
maily --json mailboxes
maily --json mailboxes --account ACCOUNT_ID
maily --json messages -m mbox:ACCOUNT_ID:INBOX --limit 20
maily --json messages -a ACCOUNT_ID -m INBOX --limit 20
maily --json --no-cache --timeout 180 messages -a ACCOUNT_ID -m INBOX --sender galaxus --loose --all
maily --json messages -a ACCOUNT_ID -m INBOX --subject invoice --sender example.com \
  --after 2026-12-01 --before 2027-01-01 --unread
maily --json read -a ACCOUNT_ID -m INBOX 123
maily --json mark-read -a ACCOUNT_ID -m INBOX 123 --unread
maily --json flag -a ACCOUNT_ID -m INBOX 123 --unflagged
maily --json move -a ACCOUNT_ID -m INBOX 123 --destination Archive
maily clear-cache
```

## Sending (explicit, immediate — no confirmation)

```bash
maily --json send --to recipient@example.com --subject 'Hello' --body 'Message text'
maily --json send --to recipient@example.com --cc copy@example.com \
  --sender me@example.com --subject 'Report' --body-file report.txt
# --body-file - reads stdin. Repeat --to/--cc/--bcc for multiple recipients.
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

## Raw osascript fallback (when Maily times out)

When Mail's AppleEvent times out (-1712) and Maily cannot complete, fall back
to raw `osascript` with exact message IDs (e.g. `every message of mbox whose
message id contains tid`). Known pitfalls from a real cleanup:

- After a `move`, reading `subject` of the moved message inside the same `try`
  block can throw a coercion error (`Can't make «class subj» ... into type
  Unicode text`). The `on error` handler then prints a misleading
  `MOVE FAILED` even though the move succeeded and the counter incremented.
  Capture the subject and other metadata BEFORE the move; only concatenate
  afterwards, or drop the subject from the success path entirely.
- Counters and error lines are not proof — verify with a post-move count in
  the destination mailbox (and confirm 0 remain in the source).
- Post-move Mail integer IDs are not stable; re-list or verify by message id.

## Notes

- `received` uses local time without timezone; `after` is inclusive, `before` exclusive (local midnight).
- Lists default to 50 messages, max page 1000; ordering is Mail's native order.
- himalaya remains an option for server-side IMAP/SMTP; Maily is the local Mail.app path.
