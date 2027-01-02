"""RFC 5545 iCalendar generation (pure Python, no dependencies).

Only what Maily needs for calendar invitations: METHOD:REQUEST VCALENDAR
documents with proper CRLF line endings, octet-safe folding, and TEXT
escaping. Used to stage invite files for events created through Calendar.app.
"""
from datetime import datetime, timezone


def esc_text(value):
    """Escape a value for iCalendar TEXT (RFC 5545 3.8.5.6 order matters)."""
    if value is None:
        return ""
    return (str(value)
            .replace("\\", "\\\\")
            .replace(";", "\\;")
            .replace(",", "\\,")
            .replace("\r\n", "\\n")
            .replace("\n", "\\n")
            .replace("\r", "\\n"))


def _fold(line):
    """Fold one logical line to <=75 octets per physical line (CRLF + space)."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return raw
    chunks = []
    start = 0
    limit = 75
    first = True
    while start < len(raw):
        end = min(start + limit, len(raw))
        # Never split a UTF-8 sequence: back off to a character boundary.
        while end < len(raw) and (raw[end] & 0xC0) == 0x80:
            end -= 1
        piece = raw[start:end]
        if first:
            chunks.append(piece)
            first = False
        else:
            chunks.append(b" " + piece)
        start = end
        limit = 74  # continuation line: one leading space + payload
    return b"\r\n".join(chunks)


def format_dt(dt):
    """Format an aware datetime as an UTC iCalendar date-time value."""
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive input is local wall time on this machine
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y%m%dT%H%M%SZ")


def _mailto(address):
    address = address.strip()
    if not address or "@" not in address or any(c.isspace() for c in address):
        raise ValueError(f"Invalid email address: {address!r}")
    return f"mailto:{address}"


def build_request_ics(*, uid, organizer, attendees, dtstart, dtend, summary,
                      description=None, location=None, sequence=0,
                      dtstamp=None, organizer_cn=None, method="REQUEST"):
    """Build a METHOD:REQUEST VCALENDAR document (str with CRLF endings).

    ``dtstart``/``dtend`` are datetimes (naive = local, aware = as-is);
    ``uid`` must match the organizer-side event so replies correlate.
    """
    if not attendees:
        raise ValueError("At least one attendee is required")
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
        raise ValueError("sequence must be a non-negative integer")
    organizer_line = f"ORGANIZER;CN={esc_text(organizer_cn)}:{_mailto(organizer)}" if organizer_cn \
        else f"ORGANIZER:{_mailto(organizer)}"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Maily//EN",
        f"METHOD:{method}",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{format_dt(dtstamp or datetime.now(timezone.utc))}",
        f"DTSTART:{format_dt(dtstart)}",
        f"DTEND:{format_dt(dtend)}",
        f"SUMMARY:{esc_text(summary)}",
    ]
    if description:
        lines.append(f"DESCRIPTION:{esc_text(description)}")
    if location:
        lines.append(f"LOCATION:{esc_text(location)}")
    lines.append(f"SEQUENCE:{sequence}")
    lines.append("STATUS:CONFIRMED")
    lines.append(organizer_line)
    for attendee in attendees:
        lines.append(
            f"ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:{_mailto(attendee)}")
    lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    folded = [_fold(line) for line in lines]
    return b"\r\n".join(folded).decode("utf-8") + "\r\n"