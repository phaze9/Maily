"""Click command surface; --json is suitable for agent subprocess calls."""
import functools
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import click

from .api import Mail, MailError
from .calendar import Calendar, parse_local_dt
from .cache import Cache


def resolve_organizer(calendar_ref, organizer):
    """Explicit organizer wins; otherwise an email-shaped calendar name is used."""
    if organizer:
        return organizer
    if "@" in calendar_ref and " " not in calendar_ref:
        return calendar_ref
    raise ValueError("--organizer is required: the calendar reference is not an email address")


INVITE_NOTE = ("Attach the .ics to an email to the attendees (`maily send --attach` delivers it); "
               "recipients can accept it into their own calendar. Delivery is staged because "
               "create-event never sends mail on your behalf.")


def guarded(fn):
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (MailError, ValueError, OSError) as exc:
            ctx = click.get_current_context()
            if ctx.obj and ctx.obj.get("json"):
                click.echo(json.dumps({"error": str(exc)}, separators=(",", ":")))
                ctx.exit(1)
            raise click.ClickException(str(exc)) from exc
    return wrapped


def output(ctx, value):
    if ctx.obj["json"]:
        click.echo(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    elif isinstance(value, list):
        for row in value:
            click.echo("  ".join(f"{k}={str(v).replace(chr(10), ' ')}" for k, v in row.items()))
    elif "body" in value:
        click.echo(f"Subject: {value['subject']}\nFrom: {value['sender']}\nTo: {', '.join(value['to'])}\n\n{value['body']}")
        atts = value.get("attachments") or []
        if atts:
            click.echo("\nAttachments: " + ", ".join(
                f"{a['name']} ({a['file_size']} bytes)" for a in atts))
    else:
        click.echo(json.dumps(value, ensure_ascii=False, indent=2))


def project_rows(rows, fields, allowed):
    """Project each row to the requested fields (comma-separated, or None for all)."""
    if not fields:
        return rows
    wanted = [f.strip() for f in fields.split(",") if f.strip()]
    unknown = [f for f in wanted if f not in allowed]
    if unknown:
        raise ValueError(f"Unknown field(s): {', '.join(unknown)}. Allowed: {', '.join(sorted(allowed))}")
    if not wanted:
        raise ValueError("--fields must name at least one field")
    return [{k: row[k] for k in wanted if k in row} for row in rows]


def fields_option():
    return click.option("--fields", default=None,
                        help="Comma-separated output fields to keep (e.g. id,subject,sender). Default: all fields.")


@click.group()
@click.option("--json", "as_json", is_flag=True, help="Emit JSON results (and runtime errors).")
@click.option("--no-cache", is_flag=True, help="Bypass metadata cache.")
@click.option("--timeout", default=180, type=click.IntRange(1), show_default=True)
@click.version_option("0.1.0")
@click.pass_context
def cli(ctx, as_json, no_cache, timeout):
    """Local Mac Mail access via AppleScript. Global options precede commands."""
    ctx.obj = {"mail": Mail(cache=not no_cache, timeout=timeout),
               "calendar": Calendar(timeout=timeout), "json": as_json}


@cli.command()
@click.pass_context
@guarded
def accounts(ctx):
    """List account IDs, names, and addresses."""
    output(ctx, ctx.obj["mail"].accounts())


@cli.command()
@click.option("--account", default=None, help="Account ID; empty string selects On My Mac.")
@click.option("--include-system", is_flag=True, help="Include bracketed pseudo-folder mailboxes ([Gmail], [Imap], ...) hidden by default.")
@fields_option()
@click.pass_context
@guarded
def mailboxes(ctx, account, include_system, fields):
    """Recursively list mailboxes, IDs, and unread counts."""
    rows = ctx.obj["mail"].mailboxes(account, include_system=include_system)
    output(ctx, project_rows(rows, fields, {"id", "account", "path", "unread"}))


def location(fn):
    fn = click.option("--mailbox", "-m", required=True, help="Encoded path from mailboxes output, or a mailbox ID from mailboxes output.")(fn)
    return click.option("--account", "-a", default=None, help="Account ID; required when using a path (empty string for On My Mac). Ignored and validated when using a mailbox ID.")(fn)


def require_account(account, mailbox):
    from .api import is_mailbox_id
    if not is_mailbox_id(mailbox) and account is None:
        raise click.UsageError("--account/-a is required when using an encoded mailbox path; pass a mailbox ID from the mailboxes output to target by ID")


def listing(fn):
    for name, opts in (
        ("limit", {"default": 50, "type": click.IntRange(1, 1000)}),
        ("offset", {"default": 0, "type": click.IntRange(0)}),
        ("subject", {"help": "Structured subject match: the query must appear as a phrase with word boundaries (case-insensitive)."}),
        ("sender", {"help": "Structured sender match: queries with '@' or '.' match the address part (case-insensitive substring); other queries match a display-name word, address, or domain-label prefix (case-insensitive)."}),
        ("after", {"help": "Inclusive YYYY-MM-DD, local time."}),
        ("before", {"help": "Exclusive YYYY-MM-DD, local time."}),
        ("unread", {"is_flag": True}),
        ("flagged", {"is_flag": True, "help": "Only messages with the flag set."}),
    ):
        fn = click.option("--" + name, **opts)(fn)
    fn = click.option(
        "--strict/--loose", default=True,
        help="Strict structured matching (default); --loose restores loose substring matching.",
    )(fn)
    return location(fn)


@cli.command()
@listing
@fields_option()
@click.option("--all", "fetch_all", is_flag=True, help="Fetch every page; --limit sets the page size.")
@click.pass_context
@guarded
def messages(ctx, fetch_all, fields, **kwargs):
    """List or search one mailbox, with bounded output in Mail's native order."""
    require_account(kwargs.get("account"), kwargs["mailbox"])
    if fetch_all:
        kwargs["page_size"] = kwargs.pop("limit")
        rows = ctx.obj["mail"].all_messages(**kwargs)
    else:
        rows = ctx.obj["mail"].messages(**kwargs)
    output(ctx, project_rows(rows, fields, {"id", "message_id", "subject", "sender", "received", "read", "flagged", "account", "mailbox"}))


@cli.command()
@location
@click.argument("message_id", required=False, type=click.IntRange(1))
@click.option("--reference-file", type=click.File("r", encoding="utf-8"), help="JSON message object/reference; verifies identity before acting.")
@click.pass_context
@guarded
def read(ctx, **kwargs):
    """Read a message's text body and recipients."""
    reference_file = kwargs.pop("reference_file")
    if (kwargs["message_id"] is None) == (reference_file is None):
        raise ValueError("Specify exactly one integer ID or --reference-file")
    if reference_file is not None:
        kwargs["message_id"] = json.load(reference_file)
        if not isinstance(kwargs["message_id"], dict):
            raise ValueError("Reference file must contain a message object")
    require_account(kwargs.get("account"), kwargs["mailbox"])
    output(ctx, ctx.obj["mail"].read(**kwargs))


@cli.command()
@location
@click.argument("message_id", required=False, type=click.IntRange(1))
@click.option("--reference-file", type=click.File("r", encoding="utf-8"), help="JSON message object/reference; verifies identity before acting.")
@click.option("--out", "directory", default=None, help="Save attachments into this directory (created if missing). Omit to list attachment metadata only.")
@click.option("--name", "names", multiple=True, help="Only this exact attachment name; repeatable. Requires --out.")
@click.pass_context
@guarded
def attachments(ctx, **kwargs):
    """List a message's attachments, or save them to a directory."""
    directory = kwargs.pop("directory")
    names = kwargs.pop("names")
    reference_file = kwargs.pop("reference_file")
    if (kwargs["message_id"] is None) == (reference_file is None):
        raise ValueError("Specify exactly one integer ID or --reference-file")
    if reference_file is not None:
        kwargs["message_id"] = json.load(reference_file)
        if not isinstance(kwargs["message_id"], dict):
            raise ValueError("Reference file must contain a message object")
    require_account(kwargs.get("account"), kwargs["mailbox"])
    if names and directory is None:
        raise ValueError("--name requires --out")
    if directory is None:
        output(ctx, ctx.obj["mail"].attachments(**kwargs))
    else:
        output(ctx, ctx.obj["mail"].save_attachments(
            kwargs["account"], kwargs["mailbox"], kwargs["message_id"], directory,
            names=list(names) or None))


@cli.command("mark-read")
@location
@click.argument("message_id", required=False, type=click.IntRange(1))
@click.option("--reference-file", type=click.File("r", encoding="utf-8"), help="JSON message object/reference; verifies identity before acting.")
@click.option("--read/--unread", default=True)
@click.pass_context
@guarded
def mark_read(ctx, **kwargs):
    """Set a message's read status."""
    reference_file = kwargs.pop("reference_file")
    if (kwargs["message_id"] is None) == (reference_file is None):
        raise ValueError("Specify exactly one integer ID or --reference-file")
    if reference_file is not None:
        kwargs["message_id"] = json.load(reference_file)
        if not isinstance(kwargs["message_id"], dict):
            raise ValueError("Reference file must contain a message object")
    require_account(kwargs.get("account"), kwargs["mailbox"])
    output(ctx, ctx.obj["mail"].mark_read(**kwargs))


@cli.command()
@location
@click.argument("message_id", required=False, type=click.IntRange(1))
@click.option("--reference-file", type=click.File("r", encoding="utf-8"), help="JSON message object/reference; verifies identity before acting.")
@click.option("--flagged/--unflagged", default=True)
@click.pass_context
@guarded
def flag(ctx, **kwargs):
    """Set a message's flagged status."""
    reference_file = kwargs.pop("reference_file")
    if (kwargs["message_id"] is None) == (reference_file is None):
        raise ValueError("Specify exactly one integer ID or --reference-file")
    if reference_file is not None:
        kwargs["message_id"] = json.load(reference_file)
        if not isinstance(kwargs["message_id"], dict):
            raise ValueError("Reference file must contain a message object")
    require_account(kwargs.get("account"), kwargs["mailbox"])
    output(ctx, ctx.obj["mail"].flag(**kwargs))


@cli.command()
@location
@click.argument("message_id", required=False, type=click.IntRange(1))
@click.option("--reference-file", type=click.File("r", encoding="utf-8"), help="JSON message object/reference; verifies identity before acting.")
@click.option("--destination", required=True, help="Encoded path or mailbox ID from mailboxes output.")
@click.option("--destination-account", default=None)
@click.pass_context
@guarded
def move(ctx, **kwargs):
    """Move a message. Refresh the destination to get its current ID."""
    reference_file = kwargs.pop("reference_file")
    if (kwargs["message_id"] is None) == (reference_file is None):
        raise ValueError("Specify exactly one integer ID or --reference-file")
    if reference_file is not None:
        kwargs["message_id"] = json.load(reference_file)
        if not isinstance(kwargs["message_id"], dict):
            raise ValueError("Reference file must contain a message object")
    require_account(kwargs.get("account"), kwargs["mailbox"])
    output(ctx, ctx.obj["mail"].move(**kwargs))


@cli.command()
@location
@click.argument("message_id", required=False, type=click.IntRange(1))
@click.option("--reference-file", type=click.File("r", encoding="utf-8"), help="JSON message object/reference; verifies identity before acting.")
@click.pass_context
@guarded
def delete(ctx, **kwargs):
    """Delete one message like Mail's Delete key; Maily cannot undo this. The result only means Mail accepted the delete — verify the message is gone, especially for messages already in an IMAP Trash."""
    reference_file = kwargs.pop("reference_file")
    if (kwargs["message_id"] is None) == (reference_file is None):
        raise ValueError("Specify exactly one integer ID or --reference-file")
    if reference_file is not None:
        kwargs["message_id"] = json.load(reference_file)
        if not isinstance(kwargs["message_id"], dict):
            raise ValueError("Reference file must contain a message object")
    require_account(kwargs.get("account"), kwargs["mailbox"])
    output(ctx, ctx.obj["mail"].delete(**kwargs))


@cli.command("hard-delete")
@location
@click.argument("message_id", required=False, type=click.IntRange(1))
@click.option("--reference-file", type=click.File("r", encoding="utf-8"), help="JSON message object/reference; verifies identity before acting.")
@click.option("--attempts", type=click.IntRange(1, 10), default=3, help="How many times to set the deleted flag before giving up (each attempt is verified).")
@click.pass_context
@guarded
def hard_delete(ctx, **kwargs):
    """Attempt to PERMANENTLY delete one message (no Trash, no recovery). Verified: reports permanent=true only when the message is confirmed gone. Fragile — Mail's AppleScript has no true expunge; IMAP accounts only."""
    reference_file = kwargs.pop("reference_file")
    if (kwargs["message_id"] is None) == (reference_file is None):
        raise ValueError("Specify exactly one integer ID or --reference-file")
    if reference_file is not None:
        kwargs["message_id"] = json.load(reference_file)
        if not isinstance(kwargs["message_id"], dict):
            raise ValueError("Reference file must contain a message object")
    require_account(kwargs.get("account"), kwargs["mailbox"])
    output(ctx, ctx.obj["mail"].hard_delete(**kwargs))


@cli.command("preview-move")
@listing
@click.option("--destination", required=True, help="Any destination path or mailbox ID, including Trash.")
@click.option("--destination-account", default=None)
@click.pass_context
@guarded
def preview_move(ctx, **kwargs):
    """Preview all matching messages as a fixed JSON move plan; never writes."""
    require_account(kwargs.get("account"), kwargs["mailbox"])
    kwargs["page_size"] = kwargs.pop("limit")
    click.echo(json.dumps(ctx.obj["mail"].preview_move(**kwargs), ensure_ascii=False, separators=(",", ":")))


@cli.command("apply-move-plan")
@click.argument("plan_file", type=click.File("r", encoding="utf-8"))
@click.option("--batch-size", default=50, type=click.IntRange(1, 100), show_default=True)
@click.pass_context
@guarded
def apply_move_plan(ctx, plan_file, batch_size):
    """Move only frozen plan references, in bounded batches."""
    result = ctx.obj["mail"].apply_move_plan(json.load(plan_file), batch_size=batch_size)
    output(ctx, result)
    if result["stopped"]:
        ctx.exit(1)


@cli.command("preview-flag")
@listing
@click.pass_context
@guarded
def preview_flag(ctx, **kwargs):
    """Preview all matching messages as a fixed JSON flag plan; never writes."""
    require_account(kwargs.get("account"), kwargs["mailbox"])
    kwargs["page_size"] = kwargs.pop("limit")
    click.echo(json.dumps(ctx.obj["mail"].preview_flag(**kwargs), ensure_ascii=False, separators=(",", ":")))


@cli.command("apply-flag-plan")
@click.argument("plan_file", type=click.File("r", encoding="utf-8"))
@click.option("--batch-size", default=50, type=click.IntRange(1, 100), show_default=True)
@click.option("--flagged/--unflagged", default=True, help="Set or clear the flag (default: set).")
@click.pass_context
@guarded
def apply_flag_plan(ctx, plan_file, batch_size, flagged):
    """Flag or unflag only frozen plan references, in bounded batches."""
    result = ctx.obj["mail"].apply_flag_plan(json.load(plan_file), batch_size=batch_size, flagged=flagged)
    output(ctx, result)
    if result["stopped"]:
        ctx.exit(1)


@cli.command("trash-by-sender")
@location
@click.option("--sender", required=True)
@click.option("--destination", required=True, help="Explicit Trash mailbox path or ID.")
@click.option("--destination-account", default=None)
@click.option("--strict/--loose", default=True)
@click.pass_context
@guarded
def trash_by_sender(ctx, **kwargs):
    """Preview a fixed trash plan as JSON; this command never writes to Mail."""
    require_account(kwargs.get("account"), kwargs["mailbox"])
    # Always JSON so redirected output is a reusable plan.
    click.echo(json.dumps(ctx.obj["mail"].preview_trash_by_sender(**kwargs), ensure_ascii=False, separators=(",", ":")))


@cli.command("apply-trash-plan")
@click.argument("plan_file", type=click.File("r", encoding="utf-8"))
@click.pass_context
@guarded
def apply_trash_plan(ctx, plan_file):
    """Execute only the references in a reviewed JSON trash plan."""
    result = ctx.obj["mail"].apply_trash_plan(json.load(plan_file))
    output(ctx, result)
    if result["stopped"]:
        ctx.exit(1)


@cli.command()
@click.option("--to", multiple=True, required=True)
@click.option("--cc", multiple=True)
@click.option("--bcc", multiple=True)
@click.option("--sender")
@click.option("--subject", required=True)
@click.option("--body", help="Plain text body; mutually exclusive with --body-file.")
@click.option("--body-file", type=click.File("r", encoding="utf-8"), help="UTF-8 file, or - for stdin.")
@click.option("--attach", "attachments", multiple=True,
              help="File to attach; repeatable. Paths are validated before anything is written; "
                   "the attachment keeps the file's name.")
@click.pass_context
@guarded
def send(ctx, body, body_file, **kwargs):
    """Send an email immediately through Mail.app."""
    if (body is None) == (body_file is None):
        raise ValueError("Specify exactly one of --body and --body-file")
    output(ctx, ctx.obj["mail"].send(body=body if body is not None else body_file.read(), **kwargs))


@cli.command()
@click.pass_context
@guarded
def calendars(ctx):
    """List Calendar.app calendars (name, writable)."""
    output(ctx, ctx.obj["calendar"].calendars())


@cli.command("create-event")
@click.option("--calendar", required=True, help="Calendar name (from calendars output).")
@click.option("--summary", required=True)
@click.option("--start", required=True, help="Local start time, YYYY-MM-DD[ T]HH:MM[:SS].")
@click.option("--end", required=True, help="Local end time, same format; must be after --start.")
@click.option("--description")
@click.option("--location")
@click.option("--organizer", help="Invitation organizer email; defaults to the calendar name when it is an email address.")
@click.option("--attendee", multiple=True, help="Attendee email; repeatable. With --attendee, a METHOD:REQUEST .ics invitation is staged (see invitation output).")
@click.option("--out-dir", help="Directory for staged .ics invitations (default: ~/Library/Application Support/maily/invites).")
@click.pass_context
@guarded
def create_event(ctx, calendar, summary, start, end, description, location, organizer, attendee, out_dir):
    """Create a Calendar.app event, verified by read-back; stage .ics invitations when --attendee is given."""
    cal = ctx.obj["calendar"]
    start_dt = parse_local_dt(start)
    end_dt = parse_local_dt(end)
    org = resolve_organizer(calendar, organizer) if attendee else None
    result = cal.create_event(calendar, summary, start_dt, end_dt,
                              description=description, location=location)
    if attendee:
        path = cal.stage_invitation(result, attendee, org, out_dir=out_dir)
        result["invitation"] = {"ics_path": str(path), "organizer": org,
                                "attendees": list(attendee), "note": INVITE_NOTE}
    output(ctx, result)


@cli.command("invite")
@click.option("--calendar", required=True, help="Calendar name (from calendars output).")
@click.option("--event", required=True, help="Event uid from create-event output.")
@click.option("--organizer", help="Invitation organizer email; defaults to the calendar name when it is an email address.")
@click.option("--attendee", multiple=True, required=True, help="Attendee email; repeatable.")
@click.option("--out-dir", help="Directory for staged .ics invitations (default: ~/Library/Application Support/maily/invites).")
@click.pass_context
@guarded
def invite(ctx, calendar, event, organizer, attendee, out_dir):
    """Stage a METHOD:REQUEST .ics invitation for an existing event (by uid); never writes to Calendar."""
    cal = ctx.obj["calendar"]
    ev = cal.get_event(calendar, event)
    org = resolve_organizer(calendar, organizer)
    path = cal.stage_invitation(ev, attendee, org, out_dir=out_dir, sequence=ev["sequence"])
    output(ctx, {"uid": ev["uid"], "summary": ev["summary"], "start": ev["start"], "end": ev["end"],
                 "invitation": {"ics_path": str(path), "organizer": org,
                                "attendees": list(attendee), "sequence": ev["sequence"],
                                "note": INVITE_NOTE}})


@cli.command("delete-event")
@click.option("--calendar", required=True, help="Calendar name (from calendars output).")
@click.option("--event", required=True, help="Event uid from create-event output.")
@click.pass_context
@guarded
def delete_event(ctx, calendar, event):
    """Delete one event by uid. Maily cannot undo this; the result only means Calendar accepted the delete."""
    output(ctx, ctx.obj["calendar"].delete_event(calendar, event))


@cli.command("clear-cache")
@click.pass_context
@guarded
def clear_cache(ctx):
    """Remove cached metadata."""
    Cache().clear()
    output(ctx, {"cleared": True})


@cli.command()
@listing
@click.pass_context
@guarded
def pick(ctx, **kwargs):
    """Fuzzy-pick a message; bat previews metadata. Non-TTY: plain listing."""
    require_account(kwargs.get("account"), kwargs["mailbox"])
    rows = ctx.obj["mail"].messages(**kwargs)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        output(ctx, rows)
        return
    if not shutil.which("fzf"):
        raise ValueError("Install fzf for interactive picking (brew install fzf bat)")
    if not rows:
        output(ctx, [])
        return
    with tempfile.TemporaryDirectory(prefix="maily-") as directory:
        lines = []
        for i, row in enumerate(rows):
            Path(directory, f"{i}.txt").write_text(json.dumps(row, ensure_ascii=False, indent=2))
            title = f"{row['sender']}  {row['subject']}".replace("\n", " ").replace("\r", " ").replace("\t", " ").replace("\x1b", "")
            lines.append(f"{i}\t{title}")
        viewer = "bat --color=always --style=plain" if shutil.which("bat") else "cat"
        result = subprocess.run(["fzf", "--delimiter=\t", "--with-nth=2..", "--preview",
                                 f'{viewer} {shlex.quote(directory)}/{{1}}.txt'],
                                input="\n".join(lines), text=True, stdout=subprocess.PIPE)
        if result.returncode in (1, 130):
            return
        if result.returncode:
            raise ValueError("fzf failed")
        row = rows[int(result.stdout.split("\t", 1)[0])]
        output(ctx, ctx.obj["mail"].read(kwargs["account"], kwargs["mailbox"], row))


if __name__ == "__main__":
    cli()
