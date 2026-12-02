"""Public synchronous API. Results are JSON-compatible dictionaries."""
from datetime import date, datetime
from urllib.parse import quote, unquote

from .bridge import AppleScript, MailError, literal as q
from .cache import Cache


def mailbox_path(parts):
    return "/".join(quote(part, safe="") for part in parts)


def path_parts(path):
    parts = [unquote(part) for part in path.split("/")]
    if not path or any(not part for part in parts):
        raise ValueError("A nonempty mailbox path is required")
    return parts


class Mail:
    def __init__(self, *, cache=True, cache_dir=None, ttl=300, timeout=60, transport=None):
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

    def mailboxes(self, account=None):
        """List recursively; account='' selects On My Mac, None selects all."""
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
        return [{"account": a, "path": mailbox_path(p), "unread": u} for a, p, u in rows]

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
                 sender=None, after=None, before=None, unread=False):
        """Page in Mail's native order; date boundaries use local midnight, before exclusive."""
        if not isinstance(limit, int) or not 1 <= limit <= 1000 or not isinstance(offset, int) or offset < 0:
            raise ValueError("limit must be 1..1000 and offset nonnegative")
        filters = []
        for prop, value in (("subject", subject), ("sender", sender)):
            if value is not None:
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
        key = ["messages", account, mailbox, limit, offset, subject, sender, str(after), str(before), unread]
        return [self._message(r, account, mailbox) for r in self._query(key, script)]

    def read(self, account, mailbox, message_id):
        script = self._target(account, mailbox, message_id) + '''tell application "Mail"
set rowData to my messageRow(m)
set bodyText to content of m
set tos to address of every to recipient of m
set ccs to address of every cc recipient of m
end tell
return my jsonOutput({rowData, bodyText, tos, ccs})
'''
        row, body, to, cc = self.transport.run(script)
        return dict(self._message(row, account, mailbox), body=body, to=to, cc=cc)

    def _target(self, account, mailbox, message_id):
        if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id <= 0:
            raise ValueError("message_id must be a positive Mail integer ID")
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
        target_account = account if destination_account is None else destination_account
        script = self._target(account, mailbox, message_id)
        script += f'set dest to my resolveBox({q(target_account)}, {q(path_parts(destination))})\n'
        script += 'tell application "Mail" to move m to dest\nreturn my jsonOutput({true})'
        self._write(script)
        return {"moved": True, "destination_account": target_account, "destination": destination}

    def send(self, *, to, subject, body, sender=None, cc=(), bcc=()):
        """Explicitly send via Mail. True means Mail accepted, not delivered."""
        if isinstance(to, str) or isinstance(cc, str) or isinstance(bcc, str):
            raise ValueError("Recipients must be lists of addresses")
        to, cc, bcc = list(to), list(cc), list(bcc)
        if not to or any(not isinstance(a, str) or not a.strip() or '\n' in a or '\r' in a for a in to + cc + bcc):
            raise ValueError("At least one To address and nonempty single-line recipients are required")
        script = f'''tell application "Mail"
set outgoing to make new outgoing message with properties {{subject:{q(subject)}, content:{q(body)}, visible:false}}
'''
        if sender:
            script += f'set sender of outgoing to {q(sender)}\n'
        for kind, addresses in (("to", to), ("cc", cc), ("bcc", bcc)):
            for address in addresses:
                script += f'tell outgoing to make new {kind} recipient at end of {kind} recipients with properties {{address:{q(address)}}}\n'
        script += 'set accepted to send outgoing\nend tell\nreturn my jsonOutput({accepted})'
        accepted = self._write(script)[0]
        if not accepted:
            raise MailError("Mail did not accept the send request; inspect the outgoing message before retrying")
        return {"accepted": True}
