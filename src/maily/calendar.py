"""Calendar.app access via AppleScript: event creation, lookup, deletion,
and METHOD:REQUEST invitation staging.

Calendar AppleScript caveats measured on macOS 27.x (Calendar 27.0):
- The attendee element is read-only in practice: `make new attendee ...`
  silently no-ops (documented form) or errors (undocumented form). Real
  invitations therefore go through staged METHOD:REQUEST .ics files
  (see ics.py) instead of Calendar's attendee API.
- Event lookup by `event id` only works scoped to a calendar
  (`tell calendar "X"` / `tell c`); unscoped lookups under
  `tell application "Calendar"` fail with -1728 on synced (CalDAV)
  calendars. Both the AppleScript uid returned by make and the EventKit
  event UUID resolve when scoped.
- Calendars expose no `identifier`/`calendar identifier` property term
  (-2753); only name and writable can be read. `calendar id <ref>`
  still accepts identifiers as a reference form.
- Calendar.app can wedge on AppleEvents (every store query times out with
  -1712 while `get version` stays instant). Quitting and reopening
  Calendar.app clears it; the -1712 hint below says so.
- `whose`-filtered event queries against CalDAV calendars can hang;
  events are addressed by uid instead.
"""
import json
import math
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from .bridge import MailError, literal, timed_script
from .ics import build_request_ics


class CalendarError(MailError):
    pass


CAL_PRELUDE = '''use framework "Foundation"
use scripting additions
on jsonOutput(theValue)
    set jsonData to current application's NSJSONSerialization's dataWithJSONObject:theValue options:0 |error|:(missing value)
    if jsonData is missing value then error "Could not encode Calendar response"
    return (current application's NSString's alloc()'s initWithData:jsonData encoding:(current application's NSUTF8StringEncoding)) as text
end jsonOutput
on nsEquals(a, b)
    -- Case-sensitive string comparison; AppleScript's `is` is case-insensitive.
    tell current application
        return ((current application's NSString's alloc()'s initWithString:(a as text))'s isEqualToString:(b as text)) as boolean
    end tell
end nsEquals
on mkDate(y, m, d, hh, mi, ss)
    -- Locale-independent date construction. Pin day to 1 before changing
    -- the month so short months cannot overflow.
    set dt to current date
    set day of dt to 1
    set year of dt to y
    set month of dt to m
    set day of dt to d
    set hours of dt to hh
    set minutes of dt to mi
    set seconds of dt to ss
    return dt
end mkDate
on stampOf(d)
    return {year of d as integer, month of d as integer, day of d as integer, hours of d as integer, minutes of d as integer, seconds of d as integer}
end stampOf
on resolveCal(v)
    -- Direct identifier reference first (fast), then by name.
    tell application "Calendar"
        try
            return calendar id v
        on error
            return calendar v
        end try
    end tell
end resolveCal
'''


def timed_calendar_script(script, timeout):
    return timed_script(script, timeout, prelude=CAL_PRELUDE)


class CalendarScript:
    """Transport mirroring bridge.AppleScript, with Calendar-specific hints."""

    def __init__(self, timeout=60):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        self.timeout = timeout

    def run(self, script):
        if sys.platform != "darwin":
            raise CalendarError("Maily requires macOS and Calendar.app")
        try:
            result = subprocess.run(["osascript", "-"], input=timed_calendar_script(script, self.timeout),
                                    capture_output=True, text=True, timeout=self.timeout + 5)
        except subprocess.TimeoutExpired as exc:
            raise CalendarError("Calendar timed out; a write may have completed. Inspect Calendar before retrying.") from exc
        if result.returncode:
            detail = result.stderr.strip()
            if "-1712" in detail:
                detail += (" Calendar.app stopped responding to AppleEvents (a known wedge: "
                           "`get version` works while store queries hang). Quit and reopen "
                           "Calendar.app (or `killall Calendar`) and retry. A write may have "
                           "completed, so verify before retrying.")
            if "-1743" in detail:
                detail += (" Grant Automation access to Calendar for the launching terminal/app "
                           "in System Settings > Privacy & Security > Automation.")
            raise CalendarError(detail or "osascript failed")
        try:
            return json.loads(result.stdout)
        except ValueError as exc:
            raise CalendarError("Invalid JSON response from Calendar") from exc


def stamp_to_iso(stamp):
    """Convert a {y, m, d, hh, mi, ss} AppleScript stamp to an ISO string."""
    return datetime(*stamp).strftime("%Y-%m-%dT%H:%M:%S")


def parse_local_dt(value):
    """Parse 'YYYY-MM-DD[ T]HH:MM[:SS]' as local wall time."""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise ValueError(f"Invalid datetime {value!r}; use YYYY-MM-DD[ T]HH:MM[:SS]")


def default_invite_dir():
    return Path.home() / "Library" / "Application Support" / "maily" / "invites"


class Calendar:
    def __init__(self, *, timeout=180, transport=None):
        self.transport = transport or CalendarScript(timeout)

    def calendars(self):
        # Calendars expose no identifier property term (measured: -2753);
        # name and writable only.
        script = '''
tell application "Calendar"
    set rows to {}
    repeat with c in (every calendar)
        set end of rows to {name of c, writable of c}
    end repeat
end tell
return jsonOutput(rows)
'''
        return [dict(name=r[0], writable=r[1])
                for r in self.transport.run(script)]

    def create_event(self, calendar, summary, start, end, description=None, location=None):
        """Create an event and verify it by reading it back. Returns uid + stamps."""
        if end <= start:
            raise ValueError("end must be after start")
        props = "{summary: %s, start date: startDate, end date: endDate" % literal(summary)
        if description is not None:
            props += ", description: " + literal(description)
        if location is not None:
            props += ", location: " + literal(location)
        props += "}"
        script = f'''
set c to my resolveCal({literal(calendar)})
set startDate to my mkDate({start.year}, {start.month}, {start.day}, {start.hour}, {start.minute}, {start.second})
set endDate to my mkDate({end.year}, {end.month}, {end.day}, {end.hour}, {end.minute}, {end.second})
tell application "Calendar"
    set newEvent to make new event at end of c with properties {props}
    set newUid to uid of newEvent
    set madeSummary to summary of newEvent
    set madeStart to my stampOf(start date of newEvent)
    set madeEnd to my stampOf(end date of newEvent)
end tell
set verified to false
tell application "Calendar"
    tell c
        try
            set ev to event id newUid
            if (my nsEquals(summary of ev, madeSummary)) then
                if ((my stampOf(start date of ev)) is madeStart) then
                    if ((my stampOf(end date of ev)) is madeEnd) then set verified to true
                end if
            end if
        on error
        end try
    end tell
end tell
return jsonOutput({{newUid, madeSummary, madeStart, madeEnd, verified}})
'''
        row = self.transport.run(script)
        uid, summary_out, start_stamp, end_stamp, verified = row
        return {"uid": uid, "summary": summary_out,
                "start": stamp_to_iso(start_stamp), "end": stamp_to_iso(end_stamp),
                "verified": bool(verified)}

    def get_event(self, calendar, uid):
        script = f'''
set c to my resolveCal({literal(calendar)})
tell application "Calendar"
    tell c
        set ev to event id {literal(uid)}
        set uidOut to uid of ev
        set summaryText to summary of ev
        set startStamp to my stampOf(start date of ev)
        set endStamp to my stampOf(end date of ev)
        set seq to sequence of ev
        set statusText to status of ev
        set descText to missing value
        set locText to missing value
        try
            set descText to description of ev
        end try
        try
            set locText to location of ev
        end try
    end tell
end tell
return jsonOutput({{uidOut, summaryText, startStamp, endStamp, descText, locText, seq, statusText}})
'''
        (uid_out, summary, start_stamp, end_stamp, desc, loc, seq, status) = self.transport.run(script)
        return {"uid": uid_out, "summary": summary,
                "start": stamp_to_iso(start_stamp), "end": stamp_to_iso(end_stamp),
                "description": desc, "location": loc,
                "sequence": seq, "status": status}

    def delete_event(self, calendar, uid):
        script = f'''
set c to my resolveCal({literal(calendar)})
tell application "Calendar"
    tell c
        delete event id {literal(uid)}
    end tell
end tell
set stillThere to true
tell application "Calendar"
    tell c
        try
            set ev to event id {literal(uid)}
            if ev is missing value then set stillThere to false
        on error
            set stillThere to false
        end try
    end tell
end tell
return jsonOutput({{stillThere}})
'''
        (still_there,) = self.transport.run(script)
        return {"deleted": not still_there, "verified": not still_there}

    def stage_invitation(self, event, attendees, organizer, organizer_cn=None,
                         out_dir=None, sequence=0):
        """Write a METHOD:REQUEST .ics for an event; returns the staged path."""
        if not attendees:
            raise ValueError("At least one attendee is required")
        ics = build_request_ics(
            uid=event["uid"], organizer=organizer, attendees=list(attendees),
            dtstart=parse_local_dt(event["start"]), dtend=parse_local_dt(event["end"]),
            summary=event["summary"], description=event.get("description"),
            location=event.get("location"), sequence=sequence,
            organizer_cn=organizer_cn)
        directory = Path(out_dir) if out_dir else default_invite_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{event['uid']}.ics"
        path.write_bytes(ics.encode("utf-8"))
        return path