import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner
from maily import Calendar
from maily.calendar import parse_local_dt, stamp_to_iso, timed_calendar_script
from maily.ics import build_request_ics, esc_text, format_dt
from maily.cli import cli


STAMP = [2027, 1, 2, 15, 0, 0]
STAMP_END = [2027, 1, 2, 16, 0, 0]


class SeqFake:
    """Returns scripted responses in order and records every script."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.scripts = []

    def run(self, script):
        self.scripts.append(script)
        if not self.responses:
            raise AssertionError("unexpected extra transport call")
        return self.responses.pop(0)


class IcsTests(unittest.TestCase):
    def test_escaping_order(self):
        self.assertEqual(esc_text('a\\b;c,d\ne'), 'a\\\\b\\;c\\,d\\ne')
        self.assertEqual(esc_text(None), "")

    def test_request_structure(self):
        ics = build_request_ics(
            uid='UID-1', organizer='org@example.test',
            attendees=['a@example.test', 'b@example.test'],
            dtstart=datetime(2027, 1, 2, 14, 0, tzinfo=timezone.utc),
            dtend=datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc),
            summary='Test, event; "quoted"', sequence=2,
            dtstamp=datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc))
        self.assertTrue(ics.startswith('BEGIN:VCALENDAR\r\n'))
        self.assertTrue(ics.endswith('END:VCALENDAR\r\n'))
        self.assertIn('METHOD:REQUEST\r\n', ics)
        self.assertIn('UID:UID-1\r\n', ics)
        self.assertIn('DTSTAMP:20270101T120000Z\r\n', ics)
        self.assertIn('DTSTART:20270102T140000Z\r\n', ics)
        self.assertIn('DTEND:20270102T150000Z\r\n', ics)
        self.assertIn('SEQUENCE:2\r\n', ics)
        self.assertIn('STATUS:CONFIRMED\r\n', ics)
        self.assertIn('ORGANIZER:mailto:org@example.test\r\n', ics)
        self.assertEqual(ics.count('ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;'
                                   'RSVP=TRUE:mailto:'), 2)
        self.assertIn('SUMMARY:Test\\, event\\; "quoted"\r\n', ics)

    def test_organizer_cn_and_optional_fields(self):
        ics = build_request_ics(
            uid='UID-2', organizer='org@example.test', organizer_cn='Org, Name',
            attendees=['a@example.test'],
            dtstart=datetime(2027, 1, 2, 14, 0, tzinfo=timezone.utc),
            dtend=datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc),
            summary='S', description='D1\nD2', location='L',
            dtstamp=datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc))
        self.assertIn('ORGANIZER;CN=Org\\, Name:mailto:org@example.test\r\n', ics)
        self.assertIn('DESCRIPTION:D1\\nD2\r\n', ics)
        self.assertIn('LOCATION:L\r\n', ics)

    def test_folding_keeps_octet_limit_and_round_trips(self):
        summary = 'x' * 200
        ics = build_request_ics(
            uid='UID-3', organizer='o@example.test', attendees=['a@example.test'],
            dtstart=datetime(2027, 1, 2, 14, 0, tzinfo=timezone.utc),
            dtend=datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc),
            summary=summary, dtstamp=datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc))
        for line in ics.split('\r\n'):
            self.assertLessEqual(len(line.encode('utf-8')), 75)
        self.assertIn(f'SUMMARY:{summary}', ics.replace('\r\n ', ''))

    def test_folding_respects_utf8_boundaries(self):
        summary = 'Treffen ' + 'ä' * 100
        ics = build_request_ics(
            uid='UID-4', organizer='o@example.test', attendees=['a@example.test'],
            dtstart=datetime(2027, 1, 2, 14, 0, tzinfo=timezone.utc),
            dtend=datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc),
            summary=summary, dtstamp=datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc))
        for line in ics.split('\r\n'):
            self.assertLessEqual(len(line.encode('utf-8')), 75)
            line.encode('utf-8').decode('utf-8')  # no split sequences
        self.assertIn(f'SUMMARY:{summary}', ics.replace('\r\n ', ''))

    def test_invalid_inputs(self):
        base = dict(uid='U', organizer='o@example.test',
                    dtstart=datetime(2027, 1, 2, 14, 0, tzinfo=timezone.utc),
                    dtend=datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc),
                    summary='S', dtstamp=datetime(2027, 1, 1, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            build_request_ics(attendees=[], **base)
        with self.assertRaises(ValueError):
            build_request_ics(attendees=['not-an-email'], **base)
        with self.assertRaises(ValueError):
            build_request_ics(attendees=['a@b.test'], sequence=-1, **base)
        with self.assertRaises(ValueError):
            build_request_ics(attendees=['a@b.test'], sequence=True, **base)

    def test_format_dt_converts_offsets_to_utc(self):
        cet = timezone(timedelta(hours=1))
        self.assertEqual(format_dt(datetime(2027, 1, 2, 15, 0, tzinfo=cet)),
                         '20270102T140000Z')


class ParseTests(unittest.TestCase):
    def test_parse_local_dt_formats(self):
        self.assertEqual(parse_local_dt('2027-01-02'), datetime(2027, 1, 2))
        self.assertEqual(parse_local_dt('2027-01-02 15:00'), datetime(2027, 1, 2, 15, 0))
        self.assertEqual(parse_local_dt('2027-01-02T15:00:30'), datetime(2027, 1, 2, 15, 0, 30))

    def test_parse_local_dt_rejects_garbage(self):
        for bad in ('nope', '2027-13-45', '2027-01-02 99:99', ''):
            with self.assertRaises(ValueError, msg=bad):
                parse_local_dt(bad)

    def test_stamp_to_iso(self):
        self.assertEqual(stamp_to_iso(STAMP), '2027-01-02T15:00:00')


class CalendarApiTests(unittest.TestCase):
    def test_calendars(self):
        fake = SeqFake([[['Family', True],
                         ['ivo.sele@gmail.com', True]]])
        rows = Calendar(transport=fake).calendars()
        self.assertEqual(rows[0], {'name': 'Family', 'writable': True})
        self.assertEqual(rows[1]['name'], 'ivo.sele@gmail.com')

    def test_create_event_returns_verified_row(self):
        fake = SeqFake([['UID-1', 'Meeting', STAMP, STAMP_END, True]])
        result = Calendar(transport=fake).create_event(
            'cal@example.test', 'Meeting',
            datetime(2027, 1, 2, 15, 0), datetime(2027, 1, 2, 16, 0),
            description='d', location='l')
        self.assertEqual(result, {'uid': 'UID-1', 'summary': 'Meeting',
                                  'start': '2027-01-02T15:00:00',
                                  'end': '2027-01-02T16:00:00', 'verified': True})
        script = fake.scripts[0]
        self.assertIn('mkDate(2027, 1, 2, 15, 0, 0)', script)
        self.assertIn('mkDate(2027, 1, 2, 16, 0, 0)', script)
        self.assertIn('make new event at end of c', script)
        self.assertIn('"Meeting"', script)
        self.assertIn('description:', script)
        self.assertIn('location:', script)

    def test_create_event_rejects_bad_range(self):
        cal = Calendar(transport=SeqFake([]))
        with self.assertRaises(ValueError):
            cal.create_event('c', 's', datetime(2027, 1, 2, 16), datetime(2027, 1, 2, 15))

    def test_get_event(self):
        fake = SeqFake([['UID-1', 'S', STAMP, STAMP_END, 'desc', 'loc', 3, 'CONFIRMED']])
        ev = Calendar(transport=fake).get_event('c', 'UID-1')
        self.assertEqual(ev['start'], '2027-01-02T15:00:00')
        self.assertEqual(ev['sequence'], 3)
        self.assertEqual(ev['description'], 'desc')

    def test_delete_event_reports_verified_state(self):
        self.assertEqual(Calendar(transport=SeqFake([[False]])).delete_event('c', 'U'),
                         {'deleted': True, 'verified': True})
        self.assertEqual(Calendar(transport=SeqFake([[True]])).delete_event('c', 'U'),
                         {'deleted': False, 'verified': False})

    def test_stage_invitation_writes_uid_named_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cal = Calendar(transport=SeqFake([]))
            event = {'uid': 'UID-1', 'summary': 'S', 'start': '2027-01-02T15:00:00',
                     'end': '2027-01-02T16:00:00', 'verified': True}
            path = cal.stage_invitation(event, ['a@example.test'], 'o@example.test',
                                        out_dir=tmp)
            self.assertEqual(path, Path(tmp, 'UID-1.ics'))
            content = path.read_bytes().decode('utf-8')
            self.assertIn('METHOD:REQUEST', content)
            self.assertIn('UID:UID-1', content)
            self.assertIn('DTSTART:' + format_dt(parse_local_dt(event['start'])), content)

    def test_stage_invitation_requires_attendee(self):
        cal = Calendar(transport=SeqFake([]))
        event = {'uid': 'U', 'summary': 'S', 'start': '2027-01-02T15:00:00',
                 'end': '2027-01-02T16:00:00'}
        with self.assertRaises(ValueError):
            cal.stage_invitation(event, [], 'o@example.test')

    def test_generated_scripts_compile(self):
        fake = SeqFake([[['n', True]],
                        ['UID-1', 'S', STAMP, STAMP_END, True],
                        ['UID-1', 'S', STAMP, STAMP_END, 'd', None, 0, 'CONFIRMED'],
                        [True]])
        cal = Calendar(transport=fake)
        cal.calendars()
        cal.create_event('c', 'S', datetime(2027, 1, 2, 15), datetime(2027, 1, 2, 16))
        cal.get_event('c', 'UID-1')
        cal.delete_event('c', 'UID-1')
        with tempfile.TemporaryDirectory() as tmp:
            for index, script in enumerate(fake.scripts):
                result = subprocess.run(['osacompile', '-o', f'{tmp}/{index}.scpt', '-'],
                                        input=timed_calendar_script(script, 60),
                                        text=True, capture_output=True)
                self.assertEqual(result.returncode, 0,
                                 f'Calendar script {index}: {result.stderr}')


class CliTests(unittest.TestCase):
    def test_create_event_cli_stages_ics(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = SeqFake([['UID-1', 'Meeting', STAMP, STAMP_END, True]])
            cal = Calendar(transport=fake)
            with patch('maily.cli.Calendar', return_value=cal):
                result = CliRunner().invoke(cli, [
                    '--json', 'create-event',
                    '--calendar', 'ivo.sele@gmail.com',
                    '--summary', 'Meeting',
                    '--start', '2027-01-02 15:00',
                    '--end', '2027-01-02 16:00',
                    '--attendee', 'a@example.test',
                    '--out-dir', tmp])
            self.assertEqual(result.exit_code, 0, result.output)
            payload = json.loads(result.output)
            self.assertEqual(payload['uid'], 'UID-1')
            self.assertTrue(payload['verified'])
            ics_path = Path(payload['invitation']['ics_path'])
            self.assertEqual(ics_path, Path(tmp, 'UID-1.ics'))
            content = ics_path.read_bytes().decode('utf-8').replace('\r\n ', '')
            self.assertIn('ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;'
                          'RSVP=TRUE:mailto:a@example.test', content)
            self.assertEqual(payload['invitation']['organizer'], 'ivo.sele@gmail.com')

    def test_create_event_cli_requires_organizer_for_non_email_calendar(self):
        fake = SeqFake([])
        cal = Calendar(transport=fake)
        with patch('maily.cli.Calendar', return_value=cal):
            result = CliRunner().invoke(cli, [
                '--json', 'create-event',
                '--calendar', 'Family',
                '--summary', 'M',
                '--start', '2027-01-02 15:00',
                '--end', '2027-01-02 16:00',
                '--attendee', 'a@example.test'])
        self.assertEqual(result.exit_code, 1)
        self.assertIn('organizer', result.output)
        self.assertEqual(fake.scripts, [])  # validated before any write

    def test_calendars_cli(self):
        fake = SeqFake([[['Family', True]]])
        cal = Calendar(transport=fake)
        with patch('maily.cli.Calendar', return_value=cal):
            result = CliRunner().invoke(cli, ['--json', 'calendars'])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output),
                         [{'name': 'Family', 'writable': True}])

    def test_invite_cli_uses_event_sequence(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = SeqFake([['UID-1', 'S', STAMP, STAMP_END, 'd', None, 3, 'CONFIRMED']])
            cal = Calendar(transport=fake)
            with patch('maily.cli.Calendar', return_value=cal):
                result = CliRunner().invoke(cli, [
                    '--json', 'invite',
                    '--calendar', 'c@example.test',
                    '--event', 'UID-1',
                    '--attendee', 'a@example.test',
                    '--out-dir', tmp])
            self.assertEqual(result.exit_code, 0, result.output)
            payload = json.loads(result.output)
            self.assertEqual(payload['invitation']['sequence'], 3)
            content = Path(payload['invitation']['ics_path']).read_bytes().decode('utf-8')
            self.assertIn('SEQUENCE:3', content)


if __name__ == '__main__':
    unittest.main()