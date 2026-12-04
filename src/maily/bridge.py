"""AppleScript transport with lossless JSON output and no shell interpolation."""
import math
import json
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
on resolveBox(accountID, boxPath)
    tell application "Mail"
        if accountID is "" then
            set parentBox to application "Mail"
        else
            set parentBox to account id accountID
        end if
        repeat with component in boxPath
            set parentBox to mailbox (contents of component) of parentBox
        end repeat
        return parentBox
    end tell
end resolveBox
on walkBoxes(parentBox, accountID, parentPath)
    set rows to {}
    tell application "Mail"
        repeat with b in mailboxes of parentBox
            set boxPath to parentPath & {name of b}
            set end of rows to {accountID, boxPath, unread count of b}
            set rows to rows & my walkBoxes(b, accountID, boxPath)
        end repeat
    end tell
    return rows
end walkBoxes
on messageRow(m)
    tell application "Mail"
        set d to date received of m
        set stamp to {year of d as integer, month of d as integer, day of d, hours of d, minutes of d, seconds of d}
        return {id of m, message id of m, subject of m, sender of m, stamp, read status of m, flagged status of m}
    end tell
end messageRow
'''


def timed_script(script, timeout):
    # Top-level handlers must remain outside the executable timeout block.
    main, separator, handlers = script.partition("\non ")
    return (PRELUDE + f"\nwith timeout of {math.ceil(timeout)} seconds\n" + main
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
