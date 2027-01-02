"""Public synchronous API. Results are JSON-compatible dictionaries."""
import os
import re
import time
import unicodedata
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, unquote

from .bridge import AppleScript, MailError, literal as q
from .cache import Cache


def mailbox_path(parts):
    return "/".join(quote(part, safe="") for part in parts)


MAILBOX_ID_PREFIX = "mbox:"


def mailbox_id(account, path):
    """Stable, self-describing ID for a mailbox: account + encoded path."""
    return f"{MAILBOX_ID_PREFIX}{account}:{path}"


def parse_mailbox_id(value):
    """Return (account, path) if value is a mailbox ID, else None."""
    if not isinstance(value, str) or not value.startswith(MAILBOX_ID_PREFIX):
        return None
    parts = value.split(":", 2)
    if len(parts) != 3 or not parts[2]:
        raise ValueError("Malformed mailbox ID")
    return parts[1], parts[2]


def is_mailbox_id(value):
    return isinstance(value, str) and value.startswith(MAILBOX_ID_PREFIX)


def resolve_mailbox(account, mailbox):
    """Resolve a mailbox argument to (account, encoded path).

    Accepts either an encoded path (account required) or a mailbox ID from the
    mailboxes output (account embedded in the ID; must match account if given).
    """
    parsed = parse_mailbox_id(mailbox)
    if parsed is not None:
        id_account, path = parsed
        if account is not None and account != id_account:
            raise ValueError("Account does not match the mailbox ID's account")
        return id_account, path
    if account is None:
        raise ValueError("An account ID is required when targeting a mailbox by path")
    return account, mailbox


def path_parts(path):
    if not isinstance(path, str):
        raise ValueError("A nonempty mailbox path is required")
    parts = [unquote(part) for part in path.split("/")]
    if not path or any(not part for part in parts):
        raise ValueError("A nonempty mailbox path is required")
    return parts


def is_system_mailbox_path(path):
    """Bracketed pseudo-folders ([Gmail], [Imap], [Archive], [Spam], ...) are system mailboxes."""
    first = unquote(path.split("/", 1)[0]) if path else ""
    return first.startswith("[")


def attachment_filename(name):
    """Reduce an attachment name to one safe filename component.

    Mail attachment names come from remote senders and must never steer the
    save location: directory components are stripped and traversal/empty
    names are rejected.
    """
    if not isinstance(name, str) or "\x00" in name:
        raise ValueError("Attachment name must be a string without NUL characters")
    base = name.rsplit("/", 1)[-1]
    if not base or base in (".", ".."):
        raise ValueError(f"Attachment name is not usable as a filename: {name!r}")
    return base


# Property reads verified against Mail 26 (macOS 27.3) on 2027-01-01: name,
# file size, downloaded and id work; `MIME type` raises -10000 despite being
# in Mail.sdef, so it is deliberately absent from attachment metadata.
ATTACHMENT_ROW_SCRIPT = '''set attRows to {}
repeat with a in (mail attachments of m)
set end of attRows to {name of a, file size of a, downloaded of a, id of a}
end repeat'''


def normalized_subject(value):
    """Treat typographic dashes consistently."""
    return "".join("-" if unicodedata.category(c) == "Pd" or c == "−" else c
                   for c in value).lower()


def subject_matches(subject, query):
    """Strict subject match: the query must appear as a phrase with word
    boundaries (case-insensitive), so 'CHF 25' matches 'Your CHF 25 is ready'
    but not 'CHF 250'."""
    if query is None:
        return True
    q = normalized_subject(query.strip())
    if not q:
        return True
    return re.search(r"(?<!\w)" + re.escape(q) + r"(?!\w)", normalized_subject(subject)) is not None


def sender_matches(sender, query):
    """Structured sender match.

    A query containing '@' or '.' is treated as an address/domain and matched
    (case-insensitive substring) against the sender's address part; any other
    query matches a prefix of a display-name word, address, or domain label.
    A bare address (no angle brackets) also matches against the whole string.
    """
    if query is None:
        return True
    q = query.strip().lower()
    if not q:
        return True
    name = sender
    address = sender
    if "<" in sender and ">" in sender:
        angle = sender.index("<")
        close = sender.rindex(">")
        if close > angle:
            name = sender[:angle].strip()
            address = sender[angle + 1:close].strip()
    use_address = "@" in q or "." in q
    if use_address:
        return q in address.lower()
    words = [w for w in re.split(r"[^\w]+", name.lower()) if w]
    address = address.lower()
    domain_labels = address.rsplit("@", 1)[-1].split(".") if "@" in address else []
    return (any(w.startswith(q) for w in words) or address.startswith(q)
            or any(label.startswith(q) for label in domain_labels))


class Mail:
    def __init__(self, *, cache=True, cache_dir=None, ttl=300, timeout=180, transport=None):
        self.transport = transport or AppleScript(timeout)
        self.cache = Cache(cache_dir, ttl) if cache else None

    def _query(self, key, script):
        found = self.cache.get(key) if self.cache else None
        if found is not None:
            return found
        result = self.transport.run(script)
        if self.cache:
            self.cache.put(key, result)
        return result

    def _write(self, script):
        # Invalidate even after an ambiguous timeout or partial write.
        try:
            return self.transport.run(script)
        finally:
            if self.cache:
                self.cache.clear()

    def accounts(self):
        rows = self._query(["accounts"], '''set rows to {}
tell application "Mail"
repeat with a in accounts
set end of rows to {id of a, name of a, email addresses of a, enabled of a}
end repeat
end tell
return my jsonOutput(rows)
''')
        return [dict(zip(("id", "name", "emails", "enabled"), r)) for r in rows]

    def mailboxes(self, account=None, *, include_system=False):
        """List recursively; account='' selects On My Mac, None selects all.

        Bracketed pseudo-folder mailboxes ([Gmail], [Imap], ...) are hidden by
        default; pass include_system=True to include them.
        """
        script = 'set rows to {}\n'
        if account is None:
            script += '''tell application "Mail" to set accountIDs to id of every account
repeat with aid in accountIDs
set rows to rows & my walkBoxes(my accountParent(contents of aid), contents of aid, {})
end repeat
set rows to rows & my walkBoxes(application "Mail", "", {})
'''
        else:
            script += f'set rows to my walkBoxes(my accountParent({q(account)}), {q(account)}, {{}})\n'
        script += '''return my jsonOutput(rows)
on accountParent(aid)
if aid is "" then return application "Mail"
tell application "Mail" to return account id aid
end accountParent
'''
        rows = self._query(["mailboxes", account], script)
        result = [{"id": mailbox_id(a, mailbox_path(p)), "account": a, "path": mailbox_path(p), "unread": u} for a, p, u in rows]
        if not include_system:
            result = [row for row in result if not is_system_mailbox_path(row["path"])]
        return result

    @staticmethod
    def _box(account, mailbox):
        return f'set b to my resolveBox({q(account)}, {q(path_parts(mailbox))})\n'

    @staticmethod
    def _message(row, account, mailbox):
        result = dict(zip(("id", "message_id", "subject", "sender", "received", "read", "flagged"), row))
        result["received"] = datetime(*result["received"]).isoformat()
        result.update(account=account, mailbox=mailbox)
        return result

    def messages(self, account, mailbox, *, limit=50, offset=0, subject=None,
                 sender=None, after=None, before=None, unread=False, flagged=False, strict=True):
        """Page in Mail's native order; date boundaries use local midnight, before exclusive.

        With strict=True (default), subject and sender filters are matched as
        structured phrases (see subject_matches/sender_matches). With
        strict=False, the original loose substring matching is used.
        """
        if not isinstance(limit, int) or not 1 <= limit <= 1000 or not isinstance(offset, int) or offset < 0:
            raise ValueError("limit must be 1..1000 and offset nonnegative")
        account, mailbox = resolve_mailbox(account, mailbox)
        subject = subject.strip() if subject is not None else None
        sender = sender.strip() if sender is not None else None
        filters = []
        for prop, value in (("subject", subject), ("sender", sender)):
            # Keep a selective superset pre-filter without discarding dash variants.
            if value and strict and prop == "subject":
                pieces = normalized_subject(value).split("-")
                value = max(pieces, key=len)
            if value:
                filters.append(f'{prop} contains {q(value)}')
        setup = ""
        for name, value, op in (("afterDate", after, "≥"), ("beforeDate", before, "<")):
            if value is not None:
                d = date.fromisoformat(value) if isinstance(value, str) else value
                setup += f'''set {name} to current date
set day of {name} to 1
set year of {name} to {d.year}
set month of {name} to {d.month}
set day of {name} to {d.day}
set time of {name} to 0
'''
                filters.append(f'date received {op} {name}')
        if unread:
            filters.append("read status is false")
        if flagged:
            filters.append("flagged status is true")
        key = ["messages-v2", account, mailbox, limit, offset, subject, sender, str(after), str(before), unread, flagged, strict]
        if not strict or (subject is None and sender is None):
            script = self._box(account, mailbox) + setup + 'set rows to {}\ntell application "Mail"\n'
            if filters:
                script += 'set candidates to (messages of b whose ' + " and ".join(filters) + ')\n'
                collection = "candidates"
            else:
                collection = "messages of b"
            script += f'''set total to count of {collection}
set lastIndex to {offset + limit}
if lastIndex > total then set lastIndex to total
if {offset + 1} ≤ lastIndex then
repeat with i from {offset + 1} to lastIndex
set end of rows to my messageRow(item i of {collection})
end repeat
end if
end tell
return my jsonOutput(rows)
'''
            return [self._message(r, account, mailbox) for r in self._query(key, script)]
        # Strict structured matching: the loose substring in the whose clause is
        # a fast superset pre-filter; precise matching happens in Python over
        # coarse pages, so pagination stays exact without slow per-message
        # iteration inside AppleScript.
        rows = []
        skipped = 0
        coarse_offset = 0
        # Stable page boundaries let different limits/offsets reuse scans.
        fetch_size = 100
        while len(rows) < limit:
            page = self._coarse_page(account, mailbox, filters, setup, coarse_offset, fetch_size)
            if not page:
                break
            coarse_offset += len(page)
            for row in page:
                if subject is not None and not subject_matches(row[2], subject):
                    continue
                if sender is not None and not sender_matches(row[3], sender):
                    continue
                if skipped < offset:
                    skipped += 1
                    continue
                rows.append(row)
                if len(rows) >= limit:
                    break
            if len(page) < fetch_size:
                break
        return [self._message(r, account, mailbox) for r in rows]

    def all_messages(self, account, mailbox, *, page_size=100, offset=0, **filters):
        """Fetch every matching page. A failed page raises; never return partial success."""
        if not isinstance(page_size, int) or isinstance(page_size, bool) or not 1 <= page_size <= 1000:
            raise ValueError("page_size must be 1..1000")
        rows = []
        while True:
            page = self.messages(account, mailbox, limit=page_size, offset=offset, **filters)
            rows.extend(page)
            if len(page) < page_size:
                return rows
            offset += len(page)

    def _coarse_page(self, account, mailbox, filters, setup, coarse_offset, fetch_size):
        script = self._box(account, mailbox) + setup + 'set rows to {}\ntell application "Mail"\n'
        if filters:
            script += 'set candidates to (messages of b whose ' + " and ".join(filters) + ')\n'
        else:
            script += 'set candidates to messages of b\n'
        script += f'''set total to count of candidates
set lastIndex to {coarse_offset + fetch_size}
if lastIndex > total then set lastIndex to total
if {coarse_offset + 1} ≤ lastIndex then
repeat with i from {coarse_offset + 1} to lastIndex
set end of rows to my messageRow(item i of candidates)
end repeat
end if
end tell
return my jsonOutput(rows)
'''
        # Cache source pages only: caching derived results would restart their
        # TTL and could keep old metadata alive beyond the source expiry.
        key = ["candidates-v1", account, mailbox, filters, setup, coarse_offset, fetch_size]
        return self._query(key, script)

    @staticmethod
    def _attachment_rows(rows):
        return [dict(zip(("name", "file_size", "downloaded", "id"), row)) for row in rows]

    def read(self, account, mailbox, message_id):
        account, mailbox = resolve_mailbox(account, mailbox)
        script = self._target(account, mailbox, message_id) + '''tell application "Mail"
set rowData to my messageRow(m)
set bodyText to content of m
set tos to address of every to recipient of m
set ccs to address of every cc recipient of m
''' + ATTACHMENT_ROW_SCRIPT + '''
end tell
return my jsonOutput({rowData, bodyText, tos, ccs, attRows})
'''
        row, body, to, cc, atts = self.transport.run(script)
        return dict(self._message(row, account, mailbox), body=body, to=to, cc=cc,
                    attachments=self._attachment_rows(atts))

    def attachments(self, account, mailbox, message_id):
        """Attachment metadata for one message: name, file_size, downloaded, id.

        Uncached, like read. Saving content is a separate operation
        (save_attachments); MIME type is not exposed (Mail's property is broken).
        """
        script = (self._target(account, mailbox, message_id) + 'tell application "Mail"\n'
                  + ATTACHMENT_ROW_SCRIPT + '\nend tell\nreturn my jsonOutput(attRows)\n')
        return self._attachment_rows(self.transport.run(script))

    def save_attachments(self, account, mailbox, message_id, directory, *, names=None):
        """Save a message's attachments (or only those matching names) into directory.

        Target names are reduced to single filename components (attachment
        names come from remote senders) and deduplicated within one save
        (name, name-2.ext, ...). Mail's save overwrites an existing file at a
        target path. Attachment ids join the metadata pass to the save pass,
        so an attachment that disappears in between is reported, never
        silently skipped. Saving writes local files but is not a Mail write:
        cached metadata stays valid and no retry warning applies.

        Returns {"directory": ..., "saved": [{name, path, size, id}]}; raises
        MailError listing every failure (with the files already saved) if any
        attachment could not be saved.
        """
        if not isinstance(directory, str) or not directory.strip():
            raise ValueError("A nonempty directory is required")
        if names is not None:
            if isinstance(names, str) or not isinstance(names, (list, tuple)) or any(
                    not isinstance(n, str) or not n for n in names):
                raise ValueError("names must be a list of nonempty strings")
            names = list(names)
        rows = self.attachments(account, mailbox, message_id)
        selected = rows
        if names:
            selected = []
            for name in names:
                matches = [row for row in rows if row["name"] == name]
                if not matches:
                    raise ValueError(f"No attachment named {name!r} on this message")
                selected.extend(matches)
        directory = os.path.abspath(os.path.expanduser(directory))
        os.makedirs(directory, exist_ok=True)
        used = set()
        plan = []
        for row in selected:
            base = attachment_filename(row["name"])
            stem, ext = os.path.splitext(base)
            candidate, attempt = base, 2
            while candidate in used:
                candidate = f"{stem}-{attempt}{ext}"
                attempt += 1
            used.add(candidate)
            plan.append((row["id"], os.path.join(directory, candidate), row))
        script = self._target(account, mailbox, message_id)
        script += "set idList to {" + ", ".join(q(str(pid)) for pid, _, _ in plan) + "}\n"
        script += "set pathList to {" + ", ".join(q(path) for _, path, _ in plan) + "}\n"
        script += '''set savedRows to {}
tell application "Mail"
repeat with a in (mail attachments of m)
set aid to id of a
set hit to 0
repeat with j from 1 to (count of idList)
if aid is item j of idList then
set hit to j
exit repeat
end if
end repeat
if hit is not 0 then
set fpath to item hit of pathList
try
save a in (POSIX file fpath)
set end of savedRows to {aid, "saved", fpath}
on error e number errnum
set end of savedRows to {aid, "error", (e as text)}
end try
end if
end repeat
end tell
return my jsonOutput(savedRows)
'''
        results = self.transport.run(script)
        if not isinstance(results, list):
            results = []
        by_id = {str(row[0]): row for row in results if isinstance(row, list) and len(row) == 3}
        saved, failed = [], []
        for pid, path, row in plan:
            hit = by_id.get(str(pid))
            if hit is None:
                detail = "attachment not found on the message"
            elif hit[1] != "saved":
                detail = str(hit[2])
            elif not os.path.exists(path):
                detail = "file missing after save"
            else:
                detail = None
            if detail:
                failed.append({"name": row["name"], "error": detail})
                continue
            saved.append({"name": row["name"], "path": path,
                          "size": os.path.getsize(path), "id": str(pid)})
        if failed:
            done = ", ".join(item["path"] for item in saved)
            raise MailError("Attachment save incomplete: " + "; ".join(
                f"{item['name']}: {item['error']}" for item in failed)
                + (f"; already saved: {done}" if done else ""))
        return {"directory": directory, "saved": saved}

    @staticmethod
    def message_reference(row):
        """Identity evidence, excluding Mail's ephemeral integer locator."""
        keys = ("account", "mailbox", "message_id", "sender", "subject", "received")
        if not isinstance(row, dict) or any(not isinstance(row.get(k), str) for k in keys):
            raise ValueError("A message reference requires account, mailbox, message_id, sender, subject and received strings")
        ref = {k: row[k] for k in keys}
        path_parts(ref["mailbox"])
        stamp = datetime.fromisoformat(ref["received"])
        if stamp.tzinfo is not None or stamp.microsecond:
            raise ValueError("Reference received must be a local timestamp with whole seconds")
        return ref

    def _reference_target(self, account, mailbox, reference):
        ref = self.message_reference(reference)
        if (account, mailbox) != (ref["account"], ref["mailbox"]):
            raise ValueError("Reference location does not match target")
        stamp = datetime.fromisoformat(ref["received"])
        parts = [stamp.year, stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second]
        # Empty RFC IDs deliberately use metadata candidates, never the old integer ID.
        predicate = ('message id is ' + q(ref["message_id"])) if ref["message_id"] else ('subject is ' + q(ref["subject"]))
        return self._box(account, mailbox) + f'''tell application "Mail"
set candidates to (messages of b whose {predicate})
set verified to {{}}
considering case
repeat with candidate in candidates
set evidence to my messageRow(candidate)
if item 2 of evidence is {q(ref["message_id"])} and item 3 of evidence is {q(ref["subject"])} and item 4 of evidence is {q(ref["sender"])} and item 5 of evidence is {q(parts)} then
set end of verified to contents of candidate
end if
end repeat
end considering
if (count of verified) is 0 then error "MAILY_MISSING: reference no longer matches"
if (count of verified) is not 1 then error "MAILY_AMBIGUOUS: reference matches multiple messages"
set m to item 1 of verified
end tell
'''

    def preview_move(self, account, mailbox, *, destination, destination_account=None,
                     page_size=100, **filters):
        """Freeze an uncached selection for a move to any explicit mailbox."""
        account, mailbox = resolve_mailbox(account, mailbox)
        dest_account, dest_path = resolve_mailbox(
            (None if is_mailbox_id(destination) else account) if destination_account is None else destination_account,
            destination)
        path_parts(dest_path)
        if (account, mailbox) == (dest_account, dest_path):
            raise ValueError("Source and destination must differ")
        rows = Mail(cache=False, transport=self.transport).all_messages(
            account, mailbox, page_size=page_size, **filters)
        refs = [self.message_reference(row) for row in rows]
        unique = {tuple(ref.values()): ref for ref in refs}
        return {"version": 1, "destination_account": dest_account,
                "destination": dest_path, "messages": list(unique.values())}

    def apply_move_plan(self, plan, *, batch_size=50):
        """Move frozen references in bounded invocations; never retry a write.

        A lost batch response makes every reference in that batch uncertain,
        including ones that may not have been attempted. Later batches stop.
        """
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError("batch_size must be 1..100")
        if not isinstance(plan, dict) or type(plan.get("version")) is not int or plan["version"] != 1 or not isinstance(plan.get("messages"), list):
            raise ValueError("Invalid move plan")
        account, destination = resolve_mailbox(plan.get("destination_account"), plan.get("destination"))
        if not isinstance(account, str):
            raise ValueError("Destination account must be a string")
        dest = f'set dest to my resolveBox({q(account)}, {q(path_parts(destination))})\n'
        refs = [self.message_reference(row) for row in plan["messages"]]
        seen = set()
        # Validate and encode ALL references before the first write, including NULs.
        targets = []
        for ref in refs:
            key = tuple(ref.values())
            if key in seen:
                raise ValueError("Duplicate reference in move plan")
            seen.add(key)
            if (ref["account"], ref["mailbox"]) == (account, destination):
                raise ValueError("Source and destination must differ")
            targets.append(self._reference_target(ref["account"], ref["mailbox"], ref))
        outcomes = []
        stopped = False
        for start in range(0, len(refs), batch_size):
            batch = refs[start:start + batch_size]
            if stopped:
                outcomes.extend({"reference": ref, "status": "not_attempted"} for ref in batch)
                continue
            script = dest + 'set results to {}\nset halted to false\n'
            for target in targets[start:start + batch_size]:
                script += '''if halted then
set end of results to {"not_attempted", ""}
else
set moving to false
try
''' + target + '''set moving to true
tell application "Mail" to move m to dest
set end of results to {"completed", ""}
on error detail number errnum
set outcome to "uncertain"
if not moving then
if detail contains "MAILY_MISSING:" then set outcome to "missing"
if detail contains "MAILY_AMBIGUOUS:" then set outcome to "ambiguous"
end if
set end of results to {outcome, detail}
set halted to true
end try
end if
'''
            script += 'return my jsonOutput(results)'
            try:
                rows = self._write(script)
                allowed = {"completed", "missing", "ambiguous", "uncertain", "not_attempted"}
                if (not isinstance(rows, list) or len(rows) != len(batch)
                        or any(not isinstance(row, list) or len(row) != 2
                               or not isinstance(row[0], str) or row[0] not in allowed
                               or not isinstance(row[1], str) for row in rows)):
                    raise MailError("Invalid batch response; inspect Mail before retrying")
            except MailError as exc:
                rows = [["uncertain", str(exc)] for _ in batch]
            for ref, (status, detail) in zip(batch, rows):
                result = {"reference": ref, "status": status}
                if detail:
                    result["error"] = detail
                outcomes.append(result)
                stopped = stopped or status != "completed"
        return {"outcomes": outcomes, "stopped": stopped}

    def preview_trash_by_sender(self, account, mailbox, *, sender, destination, destination_account=None, strict=True):
        """Read-only fixed snapshot. Destination is an explicitly selected Trash mailbox."""
        if not isinstance(sender, str) or not sender.strip():
            raise ValueError("A nonempty sender is required")
        account, mailbox = resolve_mailbox(account, mailbox)
        dest_account, dest_path = resolve_mailbox(
            (None if is_mailbox_id(destination) else account) if destination_account is None else destination_account, destination)
        if (account, mailbox) == (dest_account, dest_path):
            raise ValueError("Source and Trash destination must differ")
        fresh = Mail(cache=False, transport=self.transport)
        rows = fresh.all_messages(account, mailbox, sender=sender, strict=strict)
        refs = [self.message_reference(row) for row in rows]
        # Repeated identity evidence is ambiguous; keep one operation so it cannot
        # become actionable merely because another duplicate disappeared.
        unique = {tuple(ref.values()): ref for ref in refs}
        return {"version": 1, "sender": sender, "destination_account": dest_account,
                "destination": dest_path, "messages": list(unique.values())}

    def apply_trash_plan(self, plan):
        """Resolve each frozen reference afresh; stop on the first unsafe outcome."""
        if not isinstance(plan, dict) or plan.get("version") != 1 or not isinstance(plan.get("messages"), list):
            raise ValueError("Invalid trash plan")
        dest_account, dest_path = resolve_mailbox(plan.get("destination_account"), plan.get("destination"))
        path_parts(dest_path)
        refs = [self.message_reference(row) for row in plan["messages"]]
        seen = set()
        for ref in refs:
            key = tuple(ref.values())
            if key in seen:
                raise ValueError("Duplicate reference in trash plan")
            seen.add(key)
            if (ref["account"], ref["mailbox"]) == (dest_account, dest_path):
                raise ValueError("Source and Trash destination must differ")
        outcomes = []
        stopped = False
        for ref in refs:
            result = {"reference": ref}
            if stopped:
                result["status"] = "not_attempted"
            else:
                try:
                    self.move(ref["account"], ref["mailbox"], ref, dest_path,
                              destination_account=dest_account)
                    result["status"] = "completed"
                except MailError as exc:
                    detail = str(exc)
                    result.update(status=("missing" if "MAILY_MISSING:" in detail else
                                          "ambiguous" if "MAILY_AMBIGUOUS:" in detail else "uncertain"),
                                  error=detail)
                    stopped = True
            outcomes.append(result)
        return {"outcomes": outcomes, "stopped": stopped}

    def preview_flag(self, account, mailbox, *, page_size=100, **filters):
        """Freeze an uncached selection as a flag plan (see apply_flag_plan)."""
        account, mailbox = resolve_mailbox(account, mailbox)
        rows = Mail(cache=False, transport=self.transport).all_messages(
            account, mailbox, page_size=page_size, **filters)
        refs = [self.message_reference(row) for row in rows]
        unique = {tuple(ref.values()): ref for ref in refs}
        return {"version": 1, "messages": list(unique.values())}

    def apply_flag_plan(self, plan, *, batch_size=50, flagged=True):
        """Flag or unflag frozen references in bounded invocations; never retry.

        A lost batch response makes every reference in that batch uncertain.
        Later batches stop. Flag changes are idempotent, so re-applying the
        same plan after an uncertain stop is safe.
        """
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError("batch_size must be 1..100")
        if not isinstance(flagged, bool):
            raise ValueError("flagged must be a boolean")
        if not isinstance(plan, dict) or type(plan.get("version")) is not int or plan["version"] != 1 or not isinstance(plan.get("messages"), list):
            raise ValueError("Invalid flag plan")
        refs = [self.message_reference(row) for row in plan["messages"]]
        seen = set()
        # Validate and encode ALL references before the first write, including NULs.
        targets = []
        for ref in refs:
            key = tuple(ref.values())
            if key in seen:
                raise ValueError("Duplicate reference in flag plan")
            seen.add(key)
            targets.append(self._reference_target(ref["account"], ref["mailbox"], ref))
        outcomes = []
        stopped = False
        for start in range(0, len(refs), batch_size):
            batch = refs[start:start + batch_size]
            if stopped:
                outcomes.extend({"reference": ref, "status": "not_attempted"} for ref in batch)
                continue
            script = f'set flagValue to {q(flagged)}\nset results to {{}}\nset halted to false\n'
            for target in targets[start:start + batch_size]:
                script += '''if halted then
set end of results to {"not_attempted", ""}
else
set flagging to false
try
''' + target + '''set flagging to true
tell application "Mail" to set flagged status of m to flagValue
set end of results to {"completed", ""}
on error detail number errnum
set outcome to "uncertain"
if not flagging then
if detail contains "MAILY_MISSING:" then set outcome to "missing"
if detail contains "MAILY_AMBIGUOUS:" then set outcome to "ambiguous"
end if
set end of results to {outcome, detail}
set halted to true
end try
end if
'''
            script += 'return my jsonOutput(results)'
            try:
                rows = self._write(script)
                allowed = {"completed", "missing", "ambiguous", "uncertain", "not_attempted"}
                if (not isinstance(rows, list) or len(rows) != len(batch)
                        or any(not isinstance(row, list) or len(row) != 2
                               or not isinstance(row[0], str) or row[0] not in allowed
                               or not isinstance(row[1], str) for row in rows)):
                    raise MailError("Invalid batch response; inspect Mail before retrying")
            except MailError as exc:
                rows = [["uncertain", str(exc)] for _ in batch]
            for ref, (status, detail) in zip(batch, rows):
                result = {"reference": ref, "status": status}
                if detail:
                    result["error"] = detail
                outcomes.append(result)
                stopped = stopped or status != "completed"
        return {"outcomes": outcomes, "stopped": stopped}

    def _target(self, account, mailbox, message_id):
        if isinstance(message_id, dict):
            account, mailbox = resolve_mailbox(account, mailbox)
            return self._reference_target(account, mailbox, message_id)
        if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id <= 0:
            raise ValueError("message_id must be a positive Mail integer ID")
        account, mailbox = resolve_mailbox(account, mailbox)
        return self._box(account, mailbox) + f'''tell application "Mail"
set matches to (messages of b whose id is {message_id})
if (count of matches) is not 1 then error "Message not found or ambiguous; refresh the mailbox listing"
set m to item 1 of matches
end tell
'''

    def mark_read(self, account, mailbox, message_id, read=True):
        return self._set(account, mailbox, message_id, "read status", read)

    def flag(self, account, mailbox, message_id, flagged=True):
        return self._set(account, mailbox, message_id, "flagged status", flagged)

    def _set(self, account, mailbox, message_id, prop, value):
        if not isinstance(value, bool):
            raise ValueError("Status must be boolean")
        self._write(self._target(account, mailbox, message_id) + f'tell application "Mail" to set {prop} of m to {q(value)}\nreturn my jsonOutput({{true}})')
        return {"id": message_id, prop.replace(" status", ""): value}

    def move(self, account, mailbox, message_id, destination, *, destination_account=None):
        account, mailbox = resolve_mailbox(account, mailbox)
        parsed_dest = parse_mailbox_id(destination)
        if parsed_dest is not None:
            target_account, dest_path = parsed_dest
            if destination_account is not None and destination_account != target_account:
                raise ValueError("Destination account does not match the destination mailbox ID's account")
        else:
            target_account = account if destination_account is None else destination_account
            dest_path = destination
        script = self._target(account, mailbox, message_id)
        script += f'set dest to my resolveBox({q(target_account)}, {q(path_parts(dest_path))})\n'
        script += 'tell application "Mail" to move m to dest\nreturn my jsonOutput({true})'
        self._write(script)
        return {"moved": True, "destination_account": target_account, "destination": destination}

    def delete(self, account, mailbox, message_id):
        """Delete one message through Mail's own delete command.

        Mail's delete is the UI's delete: outside Trash it normally moves the
        message to the account's Trash mailbox (or removes it immediately, per
        the account's mailbox-behavior settings). Maily cannot undo the outcome
        and does not infer or validate the Trash role. The target is verified
        exactly like `move` before the delete runs.

        The returned flag only means Mail accepted the delete command without
        error. On an IMAP account, a delete against a message already in Trash
        was observed to report success while the message remained (verified
        2026-12-27), so callers must verify removal in the mailbox before
        treating a delete as complete.
        """
        script = self._target(account, mailbox, message_id)
        script += 'tell application "Mail" to delete m\nreturn my jsonOutput({true})'
        self._write(script)
        return {"deleted": True}

    def hard_delete(self, account, mailbox, message_id, *, attempts=3):
        """Attempt to PERMANENTLY delete one message (no Trash, no recovery).

        Mail's AppleScript dictionary exposes no expunge/purge command, so
        permanent deletion can only be approximated: mark the message with the
        `deleted status` flag (the IMAP \\Deleted flag) and force an account
        synchronize, which expunges flagged messages. This is a known-fragile
        path — Mail's setter for `deleted status` raises "-609 Connection is
        invalid" while still committing the mark only intermittently (observed
        2026-12-27: 1 of 8 attempts), so the flag is set up to `attempts` times
        and the result is VERIFIED by re-counting the message in a separate
        retried call (fresh AppleScript connection; the setter's -609 errors
        poison the in-script connection, and post-synchronize state is
        transient).

        Returns {"permanent": True} only when the message is confirmed gone.
        Otherwise returns {"permanent": False, ...} describing the remaining
        state; the message is left wherever it was (never silently lost).
        Only IMAP accounts are supported: On My Mac messages cannot be
        expunged through AppleScript at all.

        This is a write: like `delete`, it invalidates cached metadata and is
        never retried automatically.
        """
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            raise ValueError("attempts must be a positive integer")
        account, mailbox = resolve_mailbox(account, mailbox)
        if not account:
            raise MailError("hard delete requires an IMAP account; On My Mac messages cannot be permanently deleted through AppleScript")
        script = self._target(account, mailbox, message_id)
        script += f'''tell application "Mail"
set marked to false
set attempts to 0
repeat with attemptNum from 1 to {attempts}
set attempts to attemptNum
try
set deleted status of m to true
end try
set curStatus to false
try
set curStatus to deleted status of m
end try
if curStatus is true then
set marked to true
try
synchronize with account id {q(account)}
end try
exit repeat
end if
end repeat
return my jsonOutput({{marked: marked, attempts: attempts}})
end tell
'''
        result = self._write(script)
        marked = bool(isinstance(result, dict) and result.get("marked"))
        attempts_used = result.get("attempts") if isinstance(result, dict) else attempts
        remaining = self._count_message(account, mailbox, message_id)
        if remaining is None:
            return {"permanent": False, "marked": marked, "attempts": attempts_used,
                    "remaining": None,
                    "note": ("removal could not be confirmed (Mail returned transient errors "
                             "during verification); the message may already be gone — re-check "
                             "the mailbox before retrying")}
        return {"permanent": remaining == 0, "marked": marked, "attempts": attempts_used,
                "remaining": remaining}

    def _count_message(self, account, mailbox, message_id, *, verify_attempts=4):
        """Count one message (integer id or frozen reference) in a fresh call.

        The setter's -609 errors poison the AppleEvent connection for the rest
        of the script, and post-synchronize state is transient, so verification
        runs in a separate call (fresh connection) with retries. For references
        without an RFC Message-ID the subject predicate can over-count; that
        only ever defers a `permanent` claim, never fakes one.
        """
        if isinstance(message_id, dict):
            ref = self.message_reference(message_id)
            predicate = ('message id is ' + q(ref["message_id"])) if ref["message_id"] else ('subject is ' + q(ref["subject"]))
        else:
            predicate = f'id is {message_id}'
        script = self._box(account, mailbox) + f'''tell application "Mail"
set matches to (messages of b whose {predicate})
return my jsonOutput({{remaining: (count of matches)}})
end tell
'''
        for _ in range(verify_attempts):
            try:
                result = self.transport.run(script)
                if isinstance(result, dict) and isinstance(result.get("remaining"), int):
                    return result["remaining"]
            except MailError:
                time.sleep(1.0)
        return None

    def send(self, *, to, subject, body, sender=None, cc=(), bcc=(), attachments=()):
        """Explicitly send via Mail. True means Mail accepted, not delivered.

        Each attachment path must be an existing file (validated before any
        write). Attachments are made into the message's rich text content via
        `make new attachment ... at end of content`; verified 2027-01-02 that
        the received copy carries a real MIME part with the file's original
        name and byte size (byte-identical round trip).
        """
        if isinstance(to, str) or isinstance(cc, str) or isinstance(bcc, str):
            raise ValueError("Recipients must be lists of addresses")
        to, cc, bcc = list(to), list(cc), list(bcc)
        if not to or any(not isinstance(a, str) or not a.strip() or '\n' in a or '\r' in a for a in to + cc + bcc):
            raise ValueError("At least one To address and nonempty single-line recipients are required")
        if isinstance(attachments, (str, bytes)):
            raise ValueError("Attachments must be a list of file paths")
        attach_paths = []
        for path in attachments:
            if not isinstance(path, str) or not path.strip() or '\n' in path or '\r' in path:
                raise ValueError("Attachment paths must be nonempty single-line strings")
            resolved = Path(path).expanduser().resolve()
            if not resolved.is_file():
                raise ValueError(f"Attachment is not an existing file: {path}")
            attach_paths.append(str(resolved))
        # A bare path literal inside POSIX file (...) is silently dropped by
        # Mail on send: the message is accepted (send returns true) but never
        # delivered -- A/B verified 2027-01-02 (same script delivers with the
        # path in a variable, vanishes with the path as an inline literal).
        # Assign each path to a variable first, then reference the variable.
        attach_vars = [f"mailyAttach{i + 1}" for i in range(len(attach_paths))]
        script = "".join(f"set {var} to {q(path)}\n" for var, path in zip(attach_vars, attach_paths))
        script += f'''tell application "Mail"
set outgoing to make new outgoing message with properties {{subject:{q(subject)}, content:{q(body)}, visible:false}}
'''
        if sender:
            script += f'set sender of outgoing to {q(sender)}\n'
        for kind, addresses in (("to", to), ("cc", cc), ("bcc", bcc)):
            for address in addresses:
                script += f'tell outgoing to make new {kind} recipient at end of {kind} recipients with properties {{address:{q(address)}}}\n'
        for var in attach_vars:
            script += f'make new attachment with properties {{file name:(POSIX file {var})}} at end of content of outgoing\n'
        script += 'set accepted to send outgoing\nend tell\nreturn my jsonOutput({accepted})'
        accepted = self._write(script)[0]
        if not accepted:
            raise MailError("Mail did not accept the send request; inspect the outgoing message before retrying")
        return {"accepted": True}
