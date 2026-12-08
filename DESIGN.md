# Maily — DESIGN.md

Status: initial Maily CLI and Python API implemented (2026-12-02); mailbox path
completeness and timeout defaults revisited on 2026-12-08. This file documents
how `memo` implements Apple Notes/Reminders access, as the reference pattern for a Mail
CLI in this project. `memo` remains Notes/Reminders only. See README.md for Maily usage.

## Reference: memo implementation (verified 2026-12-02, v0.7.0)

Source: Homebrew formula `antoniorodr/memo` (0.7.0 installed),
Cellar at `/opt/homebrew/Cellar/memo/0.7.0/` (~2.4 MB, deps: click, fzf, bat,
html2text, chardet, mistune, python@3.13).

### Layout (0.7.0 — restructured from 0.6.0)

- Entry: `bin/memo` — thin Python shim, imports `memo.memo.cli`, calls `cli()`.
- `memo/memo.py` — click group with TWO subcommands instead of one command per
  operation:
  - `memo notes` — the full Notes surface (flags: `--folder/-f`, `--add/-a`,
    `--edit/-e`, `--delete/-d`, `--move/-m`, `--flist/-fl`, `--search/-s`,
    `--remove/-r`, `--export/-ex`, `--no-cache/-nc`, `--view/-v`).
  - `memo rem` — Reminders (flags: `--complete/-c`, `--add/-a`, `--delete/-d`,
    `--edit/-e`).
- `memo/config.py` — constants: `FOLDER_SEPARATOR = "|||"`, cache dir
  `~/.cache/memo`, `notes_cache.json`, default TTL 300 s.
- `memo/services/notes_services/` — package replacing the old flat
  `memo_helpers/` modules:
  - `cache/notes_cache_services.py` — JSON cache of the note map
    (`save_cache` / `load_cache(ttl)` / `clear_cache`); bypassed with `--no-cache`.
  - `operations/notes_operations.py` — Notes CRUD: `get_note()`, `pick_note()`
    (fzf fuzzy pick), `add_note()`, `edit_note()`, `delete_note()`,
    `move_note()`, `delete_note_folder()`, `id_search_memo()`, `export_memo()`,
    `fuzzy_notes()`.
  - `operations/reminders_operations.py` — Reminders: `get_reminder()`,
    `pick_reminder()`, `add_reminder()`, `complete_reminder()`,
    `delete_reminder()`, `edit_reminder()` (title or due date).
  - `processing/notes_processing.py` — validation (`selection_notes_validation`
    — only one of edit/delete/move/remove/export/view/search at a time),
    `applescript_escape()`, image extraction (`extract_images` — replaces inline
    images with `[MEMO_IMG_N]` placeholders), `md_converter()`,
    `notes_folders()`.
- Markdown→HTML via mistune (`mistune.markdown`); HTML→Markdown via
  html2text + chardet.

### Architecture

The CLI never reads Notes.app's database. Every operation is a string-built
AppleScript run via `subprocess.run(["osascript", "-e", script], capture_output=True, text=True)`.

Key behaviors (0.7.0):

- Notes are enumerated by `get_note()` — iterates `folders`, dedupes by note
  id, returns `{index: (id, title)}` + title list (folder-localized "Recently
  Deleted" names still skipped).
- `get_reminder()` iterates Reminders, skips completed, returns
  `{index: (id, title, due_datetime)}`; list output highlights items due
  within 1–3 days (red/yellow).
- Interactive picking: temp-dir markdown conversion + `fzf --style=full` with
  a `bat` preview (`pick_note` / `fuzzy_notes`).
- Export: HTML export of all notes or a single folder (`--export`, prompts for
  Desktop/notes path or a custom path).
- Editing preserves images by inserting `[MEMO_IMG_N]` placeholders into the
  text shown in `$EDITOR`; placeholders kept in the edited text preserve the
  corresponding image (appended to the end of the note — AppleScript
  limitation); removing a placeholder deletes the image.
- `memo rem` also supports `--edit` (title or due date) — new since 0.6.0.
- `memo notes --remove` deletes a folder (warns that contained notes will be
  deleted too).
- Validation errors are raised as click usage errors.

### Permissions and runtime

- First use triggers the Automation grant (System Settings → Privacy &
  Security → Automation) for the launching terminal/app; without it, osascript
  fails.
- fzf/bat needed for interactive search; the tool degrades to plain listing
  when run without a TTY.
- memo: macOS only; Python 3.13+. Maily supports Python 3.12+.

## Maily implementation

Same pattern for Apple Mail, using the Mail AppleScript dictionary instead of
Notes/Reminders:

- CLI: Python + click (mirror memo), entry `bin/maily` and installed `maily`.
- Public Python API: `maily.Mail`; machine-readable CLI output via `--json`.
- AppleScript Foundation JSON serialization preserves arbitrary message text.
- Account-scoped encoded mailbox paths and integer message IDs avoid fuzzy
  targeting. Because Mail.app exposes no mailbox id (verified: `id of mailbox`
  errors), Maily mints stable `mbox:<account>:<encoded-path>` IDs from the
  account ID and encoded path; commands accept either the ID or a path.
- AppleScript per operation: list mailboxes, list messages in a mailbox,
  search (by subject/sender/date), read body, move/flag/mark-read, send.
- Private atomic JSON metadata cache (300-second TTL), bypass with `--no-cache`;
  writes invalidate metadata. Bodies are not cached.
- fzf/bat metadata preview and selection; non-TTY calls return a plain list.
- Honest limitations (same as memo): Automation permission, no attachments
  handling initially, body parsing is text-first, large mailboxes need
  paging/limits.
- himalaya remains an option for server-side (IMAP/SMTP) mail, but it is not a
  local Mail.app integration and does not replace this path.

### Mailbox path completeness (verified 2026-12-08)

`mailboxes` always emits the full path from the account root down to the
folder, as URL-encoded components joined by `/` (`Work/Clients`; a single
component containing `/` is encoded as `Work%2FClients`).

- `bridge.py` walks the hierarchy with a recursive `walkBoxes(parentBox,
  accountID, parentPath)` handler. It never treats the account root itself as
  a recursion entry — that caused infinite recursion (root → root → ...) and
  stack overflow on the "On My Mac" account. Every recursion step resolves
  fresh mailbox objects by name (`mailbox (name of b) of parentBox`);
  references from a flattened listing fail silently inside recursion.
- `mailboxes of <account>` returns a flattened list mixing direct children and
  nested mailboxes. `directChildren` keeps only resolvable direct children
  (deduplicated by name) plus virtual top-level mailboxes that are not
  reachable from any direct child (e.g. Starred, Spam, Sent Mail, Trash),
  excluding anything inside a direct child's subtree. Virtual mailboxes are
  emitted once at the top level.
- The "On My Mac" pseudo-account (account ID `""`) works the same way: its
  mailboxes are resolved against `application "Mail"` directly.
- Every `-m`/`--destination` option accepts either a full encoded path or a
  `mbox:<account>:<encoded-path>` ID; `resolveBox` unquotes each component and
  walks from the account root (or `application "Mail"` for `""`) to the
  target.

Default operation timeout: 180 seconds (the full mailboxes walk takes ~60 s).

## References

- `~/Projects/Agent/HERMES-SETUP.md` §"Calendar / Mail tooling" — memo
  internals + Mail integration options.
- `~/Projects/Agent/MEMORY.md` — pointer to the above.
- Upstream docs: https://antoniorodr.github.io/memo
