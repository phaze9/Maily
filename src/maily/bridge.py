"""AppleScript transport with lossless JSON output and no shell interpolation."""
import math
import json
import re
import subprocess
import sys


class MailError(RuntimeError):
    pass


def literal(value):
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "{" + ", ".join(literal(v) for v in value) + "}"
    if not isinstance(value, str):
        raise TypeError("Unsupported AppleScript value")
    if "\x00" in value:
        raise ValueError("NUL characters are not supported")
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


PRELUDE = '''use framework "Foundation"
use scripting additions
on jsonOutput(theValue)
    set jsonData to current application's NSJSONSerialization's dataWithJSONObject:theValue options:0 |error|:(missing value)
    if jsonData is missing value then error "Could not encode Mail response"
    return (current application's NSString's alloc()'s initWithData:jsonData encoding:(current application's NSUTF8StringEncoding)) as text
end jsonOutput
on nsEquals(a, b)
    -- Case-sensitive string comparison; AppleScript's `is` is case-insensitive.
    tell current application
        return ((current application's NSString's alloc()'s initWithString:(a as text))'s isEqualToString:(b as text)) as boolean
    end tell
end nsEquals
on resolveBox(accountID, boxPath)
    tell application "Mail"
        if accountID is "" then
            set parentBox to application "Mail"
        else
            set parentBox to account id accountID
        end if
        repeat with component in boxPath
            try
                set parentBox to mailbox (contents of component) of parentBox
            on error
                -- Virtual mailboxes (e.g. Gmail's Spam) appear in `mailboxes of`
                -- but cannot be referenced by name; fall back to iteration and
                -- require a unique case-sensitive match (e.g. "Spam" vs GMX's "spam").
                set candidates to {}
                repeat with b in (mailboxes of parentBox)
                    if my nsEquals(name of b, contents of component) then set end of candidates to b
                end repeat
                if (count of candidates) is 0 then error "Can't get mailbox " & (contents of component)
                if (count of candidates) is not 1 then error "Ambiguous mailbox name: " & (contents of component)
                set parentBox to item 1 of candidates
            end try
        end repeat
        return parentBox
    end tell
end resolveBox
on walkBoxes(parentBox, accountID, parentPath)
    set rows to {}
    tell application "Mail"
        set children to my directChildren(parentBox, accountID)
        repeat with b in children
            set boxPath to parentPath & {name of b}
            set end of rows to {accountID, boxPath, unread count of b}
            set rows to rows & my walkBoxes(b, accountID, boxPath)
        end repeat
    end tell
    return rows
end walkBoxes
on directChildren(parentBox, accountID)
    -- `mailboxes of account` is flattened (direct children mixed with nested mailboxes).
    -- Keep only direct children (resolvable by name) and virtual/top-level mailboxes that
    -- are not reachable via recursion from any direct child (e.g. Starred, Spam, Sent Mail).
    tell application "Mail"
        set allBoxes to mailboxes of parentBox
        set directList to {}
        set seenDirect to {}
        repeat with b in allBoxes
            try
                set t to mailbox (name of b) of parentBox
                set bn to name of b
                if bn is not in seenDirect then
                    set end of seenDirect to bn
                    set end of directList to t
                end if
            on error
            end try
        end repeat
        set subtreeNames to {}
        repeat with d in directList
            set subtreeNames to subtreeNames & my collectSubtreeNames(d)
        end repeat
        set childrenList to {}
        set seenVirtual to {}
        repeat with d in directList
            set end of childrenList to d
        end repeat
        repeat with b in allBoxes
            set bn to name of b
            if bn is not in subtreeNames and bn is not in seenVirtual then
                set end of seenVirtual to bn
                set end of childrenList to b
            end if
        end repeat
    end tell
    return childrenList
end directChildren
on collectSubtreeNames(b)
    set names to {name of b}
    tell application "Mail"
        repeat with c in mailboxes of b
            set names to names & my collectSubtreeNames(c)
        end repeat
    end tell
    return names
end collectSubtreeNames
on messageRow(m)
    tell application "Mail"
        set d to date received of m
        set stamp to {year of d as integer, month of d as integer, day of d, hours of d, minutes of d, seconds of d}
        return {id of m, message id of m, subject of m, sender of m, stamp, read status of m, flagged status of m}
    end tell
end messageRow
'''


def timed_script(script, timeout, prelude=PRELUDE):
    # Top-level handlers must remain outside the executable timeout block.
    # Split only at top-level handler definitions (e.g. `on foo(...)`), not
    # at `on error` clauses inside try blocks, which are part of the main script.
    match = re.search(r"\n(on [a-zA-Z_][a-zA-Z0-9_]*\s*\()", script)
    if match:
        main = script[:match.start()]
        handlers = script[match.start() + 1:]
        separator = "\n"
    else:
        main, separator, handlers = script, "\n", ""
    return (prelude + f"\nwith timeout of {math.ceil(timeout)} seconds\n" + main
            + "\nend timeout\n" + separator + handlers)


class AppleScript:
    def __init__(self, timeout=60):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        self.timeout = timeout

    def run(self, script):
        if sys.platform != "darwin":
            raise MailError("Maily requires macOS and Mail.app")
        try:
            result = subprocess.run(["osascript", "-"], input=timed_script(script, self.timeout),
                                    capture_output=True, text=True, timeout=self.timeout + 5)
        except subprocess.TimeoutExpired as exc:
            raise MailError("Mail timed out; a write may have completed. Inspect Mail before retrying.") from exc
        if result.returncode:
            detail = result.stderr.strip()
            if "-1712" in detail:
                detail += " Mail timed out. Use --timeout with a larger value for slow mailboxes; a write may have completed, so verify before retrying."
            if "-1743" in detail:
                detail += " Grant Automation access to Mail for the launching terminal/app in System Settings > Privacy & Security > Automation."
            raise MailError(detail or "osascript failed")
        try:
            return json.loads(result.stdout)
        except ValueError as exc:
            raise MailError("Invalid JSON response from Mail") from exc
