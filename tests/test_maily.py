import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from click.testing import CliRunner
from maily import Mail, MailError
from maily.api import mailbox_id, path_parts, parse_mailbox_id, resolve_mailbox, mailbox_path, sender_matches, subject_matches, is_mailbox_id
from maily.bridge import AppleScript, PRELUDE, literal, timed_script
from maily.cache import Cache
from maily.cli import cli


ROW = [123, '<id@example.test>', 'subject\n"\\', 'Name <a@example.test>', [2026, 12, 2, 9, 30, 0], False, True]


class Fake:
    def __init__(self, response=None):
        self.response = response
        self.scripts = []

    def run(self, script):
        self.scripts.append(script)
        return self.response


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


class PagedFake:
    """Returns successive coarse pages, then an empty page."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.scripts = []

    def run(self, script):
        self.scripts.append(script)
        return self.pages.pop(0) if self.pages else []


def raw_row(i, sender):
    return [i, f'<id{i}@example.test>', f'subject {i}', sender, [2026, 12, 2, 9, 30, 0], False, True]


class Tests(unittest.TestCase):
    def test_bulk_move_batches_and_uncertain_transport(self):
        refs = [Mail.message_reference(Mail._message(raw_row(i, 'sender'), 'a', 'INBOX'))
                for i in range(105)]
        plan = dict(version=1, destination_account='b', destination='Trash', messages=refs)
        fake = PagedFake([[["completed", ""]] * 50, [["completed", ""]] * 50,
                          [["completed", ""]] * 5])
        mail = Mail(cache=False, transport=fake)
        result = mail.apply_move_plan(plan)
        self.assertFalse(result['stopped'])
        self.assertEqual(len(result['outcomes']), 105)
        self.assertEqual(len(fake.scripts), 3)
        self.assertEqual(fake.scripts[0].count('tell application "Mail" to move m to dest'), 50)
        self.assertLess(fake.scripts[0].index('MAILY_AMBIGUOUS'), fake.scripts[0].index('move m'))
        self.assertIn('resolveBox("b", {"Trash"})', fake.scripts[0])
        with patch.object(mail, '_write', side_effect=[[["completed", ""]] * 50, MailError('timeout')]) as write:
            result = mail.apply_move_plan(plan)
        self.assertEqual(write.call_count, 2)
        self.assertEqual([r['status'] for r in result['outcomes']],
                         ['completed'] * 50 + ['uncertain'] * 50 + ['not_attempted'] * 5)
        fake = Fake([["completed", ""], ["ambiguous", "duplicate"], ["not_attempted", ""]])
        mail = Mail(cache=False, transport=fake)
        result = mail.apply_move_plan(dict(plan, messages=refs[:5]), batch_size=3)
        self.assertEqual([r['status'] for r in result['outcomes']],
                         ['completed', 'ambiguous', 'not_attempted', 'not_attempted', 'not_attempted'])
        self.assertEqual(len(fake.scripts), 1)

    def test_bulk_move_preflight_preview_and_cli(self):
        ref = Mail.message_reference(Mail._message(ROW, 'a', 'INBOX'))
        plan = dict(version=1, destination_account='b', destination='Archive', messages=[ref])
        fake = Fake([])
        mail = Mail(cache=False, transport=fake)
        for invalid in (dict(plan, messages=[ref, {}]), dict(plan, messages=[ref, ref]),
                        dict(plan, destination_account='a', destination='INBOX'),
                        dict(plan, messages=[ref, dict(ref, subject='bad\x00')])):
            with self.assertRaises(ValueError):
                mail.apply_move_plan(invalid)
        for size in (0, 101, True, 1.5):
            with self.assertRaises(ValueError):
                mail.apply_move_plan(plan, batch_size=size)
        self.assertEqual(fake.scripts, [])
        self.assertEqual(mail.apply_move_plan(dict(plan, messages=[])), {'outcomes': [], 'stopped': False})
        with patch.object(Mail, 'all_messages', return_value=[dict(ref, id=123)]) as listing:
            preview = mail.preview_move('a', 'INBOX', destination='mbox:b:Archive', subject='invoice')
            self.assertEqual(preview, plan)
            self.assertEqual(listing.call_args.kwargs['subject'], 'invoice')
        fake.response = None
        self.assertEqual(mail.apply_move_plan(plan)['outcomes'][0]['status'], 'uncertain')
        with CliRunner().isolated_filesystem():
            Path('plan.json').write_text(json.dumps(plan))
            with patch.object(Mail, 'apply_move_plan', return_value={'outcomes': [], 'stopped': True}):
                result = CliRunner().invoke(cli, ['--json', 'apply-move-plan', 'plan.json', '--batch-size', '10'])
                self.assertEqual(result.exit_code, 1)
            with patch.object(Mail, 'preview_move', return_value=plan):
                result = CliRunner().invoke(cli, ['preview-move', '-a', 'a', '-m', 'INBOX', '--destination', 'Archive'])
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(json.loads(result.output), plan)

    def test_bulk_flag_plan_batches_and_stops(self):
        row = ["completed", ""]
        refs = [Mail.message_reference(Mail._message(raw_row(i, 'sender'), 'a', 'INBOX'))
                for i in range(3)]
        plan = dict(version=1, messages=refs)
        fake = PagedFake([[row, row], [row]])
        mail = Mail(cache=False, transport=fake)
        result = mail.apply_flag_plan(plan, batch_size=2)
        self.assertFalse(result['stopped'])
        self.assertEqual(len(result['outcomes']), 3)
        self.assertEqual(len(fake.scripts), 2)
        self.assertIn('set flagValue to true', fake.scripts[0])
        self.assertEqual(fake.scripts[0].count('set flagged status of m to flagValue'), 2)
        self.assertEqual(fake.scripts[1].count('set flagged status of m to flagValue'), 1)
        # Verification must precede the flag write in every target block.
        self.assertLess(fake.scripts[0].index('MAILY_AMBIGUOUS'),
                        fake.scripts[0].index('set flagged status'))
        fake = Fake([row])
        mail = Mail(cache=False, transport=fake)
        mail.apply_flag_plan(dict(plan, messages=refs[:1]), flagged=False)
        self.assertIn('set flagValue to false', fake.scripts[0])
        # An uncertain batch stops later batches; flag writes are idempotent,
        # so re-applying the plan is safe.
        mail = Mail(cache=False, transport=Fake())
        with patch.object(mail, '_write', side_effect=[[[ "completed", ""]], MailError('timeout')]) as write:
            result = mail.apply_flag_plan(plan, batch_size=1)
        self.assertEqual(write.call_count, 2)
        self.assertEqual([r['status'] for r in result['outcomes']],
                         ['completed', 'uncertain', 'not_attempted'])
        # Invalid plans, sizes, and flags fail before any write.
        fake = Fake([])
        mail = Mail(cache=False, transport=fake)
        for invalid in (dict(plan, messages=[refs[0], refs[0]]), dict(plan, messages=[{}]),
                        dict(plan, version=2), dict(plan, messages=[dict(refs[0], subject='bad\x00')])):
            with self.assertRaises(ValueError):
                mail.apply_flag_plan(invalid)
        for size in (0, 101, True, 1.5):
            with self.assertRaises(ValueError):
                mail.apply_flag_plan(plan, batch_size=size)
        with self.assertRaises(ValueError):
            mail.apply_flag_plan(plan, flagged='yes')
        self.assertEqual(fake.scripts, [])
        self.assertEqual(mail.apply_flag_plan(dict(plan, messages=[])), {'outcomes': [], 'stopped': False})

    def test_preview_flag_freezes_uncached_selection(self):
        ref = Mail.message_reference(Mail._message(ROW, 'a', 'INBOX'))
        with patch.object(Mail, 'all_messages', return_value=[dict(ref, id=123)]) as listing:
            mail = Mail(cache=False, transport=Fake([]))
            preview = mail.preview_flag('a', 'INBOX', subject='invoice')
            self.assertEqual(preview, dict(version=1, messages=[ref]))
            self.assertEqual(listing.call_args.kwargs['subject'], 'invoice')
        with patch.object(Mail, 'preview_flag', return_value=dict(version=1, messages=[ref])) as pf:
            result = CliRunner().invoke(cli, ['preview-flag', '-a', 'a', '-m', 'INBOX', '--sender', 'x@example.test'])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(json.loads(result.output), dict(version=1, messages=[ref]))
            self.assertEqual(pf.call_args.kwargs['sender'], 'x@example.test')
        with patch.object(Mail, 'apply_flag_plan', return_value={'outcomes': [], 'stopped': True}) as af:
            with CliRunner().isolated_filesystem():
                Path('plan.json').write_text(json.dumps(dict(version=1, messages=[ref])))
                result = CliRunner().invoke(cli, ['--json', 'apply-flag-plan', 'plan.json', '--unflagged', '--batch-size', '10'])
                self.assertEqual(result.exit_code, 1)
                self.assertEqual(af.call_args.kwargs['flagged'], False)

    def test_flagged_filter_and_cache_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Fake([ROW])
            mail = Mail(transport=fake, cache_dir=tmp)
            mail.messages('a', 'INBOX', flagged=True, limit=1)
            self.assertIn('flagged status is true', fake.scripts[0])
            mail.messages('a', 'INBOX', flagged=True, limit=1)
            self.assertEqual(len(fake.scripts), 1)  # cache hit
            mail.messages('a', 'INBOX', limit=1)
            self.assertEqual(len(fake.scripts), 2)  # different filter -> different cache key
            self.assertNotIn('flagged status is true', fake.scripts[1])
        with patch.object(Mail, 'messages', return_value=[]) as listing:
            result = CliRunner().invoke(cli, ['--json', 'messages', '-a', 'a', '-m', 'INBOX', '--flagged'])
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(listing.call_args.kwargs['flagged'], True)

    def test_verified_references_and_frozen_trash_plan(self):
        fake = Fake([True])
        mail = Mail(cache=False, transport=fake)
        ref = mail.message_reference(mail._message(ROW, 'a', 'INBOX'))
        mail.move('a', 'INBOX', ref, 'Trash')
        script = fake.scripts[-1]
        self.assertNotIn('whose id is', script)
        self.assertIn('message id is "<id@example.test>"', script)
        self.assertIn('MAILY_AMBIGUOUS:', script)
        self.assertLess(script.index('set verified'), script.index('move m'))
        with self.assertRaises(ValueError):
            mail.move('b', 'INBOX', ref, 'Trash')
        empty = dict(ref, message_id='')
        mail.move('a', 'INBOX', empty, 'Trash')
        self.assertIn('whose subject is', fake.scripts[-1])
        plan = {'version': 1, 'destination_account': 'a', 'destination': 'Trash',
                'messages': [ref, dict(ref, subject='other')]}
        for error, status in [('MAILY_MISSING: gone', 'missing'),
                              ('MAILY_AMBIGUOUS: duplicate', 'ambiguous'),
                              ('timeout', 'uncertain')]:
            with patch.object(mail, 'move', side_effect=MailError(error)) as move:
                result = mail.apply_trash_plan(plan)
                self.assertEqual([r['status'] for r in result['outcomes']], [status, 'not_attempted'])
                self.assertEqual(move.call_count, 1)
        with patch.object(mail, 'move', return_value={}) as move:
            result = mail.apply_trash_plan(plan)
            self.assertFalse(result['stopped'])
            self.assertEqual(move.call_count, 2)
        with patch.object(mail, 'move') as move:
            with self.assertRaises(ValueError):
                mail.apply_trash_plan(dict(plan, messages=[ref, {}]))
            move.assert_not_called()
        fake.response = [ROW]
        with tempfile.TemporaryDirectory() as tmp:
            cached = Mail(cache_dir=tmp, transport=fake)
            cached.cache.put(['unrelated'], [])
            plan = cached.preview_trash_by_sender('a', 'INBOX', sender='a@example.test', destination='mbox:b:Trash')
            self.assertEqual(plan['destination_account'], 'b')
            self.assertEqual(plan['messages'], [ref])
        with patch.object(Mail, 'apply_trash_plan', return_value={'outcomes': [], 'stopped': True}):
            with CliRunner().isolated_filesystem():
                Path('plan.json').write_text(json.dumps(plan))
                result = CliRunner().invoke(cli, ['--json', 'apply-trash-plan', 'plan.json'])
                self.assertEqual(result.exit_code, 1)

    def test_delete_uses_verified_targeting(self):
        fake = Fake([True])
        mail = Mail(cache=False, transport=fake)
        self.assertEqual(mail.delete('a', 'INBOX', 123), {"deleted": True})
        script = fake.scripts[-1]
        self.assertIn('whose id is 123', script)
        self.assertIn('tell application "Mail" to delete m', script)
        self.assertLess(script.index('set m to item 1 of matches'), script.index('delete m'))
        ref = mail.message_reference(mail._message(ROW, 'a', 'INBOX'))
        mail.delete('a', 'INBOX', ref)
        script = fake.scripts[-1]
        self.assertNotIn('whose id is', script)
        self.assertIn('message id is "<id@example.test>"', script)
        self.assertLess(script.index('set verified'), script.index('delete m'))
        mail.delete('a', 'INBOX', dict(ref, message_id=''))
        self.assertIn('whose subject is', fake.scripts[-1])
        for bad in ('1 or true', 0, -5, True, 1.5):
            with self.assertRaises(ValueError):
                mail.delete('a', 'INBOX', bad)
        self.assertEqual(len(fake.scripts), 3)
        with patch.object(mail, '_write', side_effect=MailError('timeout')) as write:
            with self.assertRaises(MailError):
                mail.delete('a', 'INBOX', 123)
        self.assertEqual(write.call_count, 1)
        with CliRunner().isolated_filesystem():
            Path('msg.json').write_text(json.dumps(ref))
            with patch.object(Mail, 'delete', return_value={"deleted": True}) as delete:
                result = CliRunner().invoke(cli, ['--json', 'delete', '-a', 'a', '-m', 'INBOX', '123'])
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(json.loads(result.output), {"deleted": True})
                result = CliRunner().invoke(cli, ['--json', 'delete', '-a', 'a', '-m', 'INBOX', '--reference-file', 'msg.json'])
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(delete.call_count, 2)

    def test_hard_delete_verified_and_guards(self):
        class TwoStep:
            """Routes the mark-script call vs the verification call; verify may raise."""
            def __init__(self, mark, verify):
                self.mark = mark
                self.verify = verify
                self.scripts = []
            def run(self, script):
                self.scripts.append(script)
                if 'remaining' in script:
                    if isinstance(self.verify, Exception):
                        raise self.verify
                    return self.verify
                return self.mark

        # Success: the setter committed the mark; verification confirms deletion.
        fake = TwoStep({"marked": True, "attempts": 1}, {"remaining": 0})
        mail = Mail(cache=False, transport=fake)
        self.assertEqual(mail.hard_delete('a', 'INBOX', 123),
                         {"permanent": True, "marked": True, "attempts": 1, "remaining": 0})
        mark_script, verify_script = fake.scripts
        self.assertIn('set deleted status of m to true', mark_script)
        self.assertIn('synchronize with account id "a"', mark_script)
        self.assertIn('repeat with attemptNum from 1 to 3', mark_script)
        self.assertIn('whose id is 123', verify_script)  # re-count in a separate call

        # Failure: the setter never commits; verification shows the message remains.
        fake = TwoStep({"marked": False, "attempts": 3}, {"remaining": 1})
        mail = Mail(cache=False, transport=fake)
        self.assertEqual(mail.hard_delete('a', 'INBOX', 123),
                         {"permanent": False, "marked": False, "attempts": 3, "remaining": 1})

        # Verification is retried in a fresh call; persistent errors -> honest note.
        fake = TwoStep({"marked": False, "attempts": 3},
                       MailError("Mail got an error: Connection is invalid."))
        mail = Mail(cache=False, transport=fake)
        with patch('maily.api.time.sleep'):
            result = mail.hard_delete('a', 'INBOX', 123)
        self.assertFalse(result["permanent"])
        self.assertIsNone(result["remaining"])
        self.assertIn("note", result)
        self.assertEqual(sum('remaining' in s for s in fake.scripts), 4)

        # On My Mac cannot be expunged through AppleScript.
        mail = Mail(cache=False, transport=Fake())
        with self.assertRaises(MailError):
            mail.hard_delete('', 'INBOX', 123)
        # Invalid attempts count.
        with self.assertRaises(ValueError):
            mail.hard_delete('a', 'INBOX', 123, attempts=0)
        # Unexpected transport shape must not be reported as success.
        mail = Mail(cache=False, transport=Fake([True]))
        self.assertEqual(mail.hard_delete('a', 'INBOX', 123)["permanent"], False)
        # CLI wiring passes through and renders the API result.
        with patch.object(Mail, 'hard_delete', return_value={"permanent": True, "attempts": 1}) as hd:
            result = CliRunner().invoke(cli, ['--json', 'hard-delete', '-a', 'a', '-m', 'INBOX', '123'])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(json.loads(result.output), {"permanent": True, "attempts": 1})
            self.assertEqual(hd.call_count, 1)

    def test_reported_sender_and_dash_regressions(self):
        self.assertTrue(sender_matches('AI Secret <newsletter@aisecret.us>', 'newsletter'))
        self.assertTrue(sender_matches('AI Secret <newsletter@aisecret.us>', 'aisecret'))
        self.assertTrue(sender_matches('AI Secret <aisecret@news.example>', 'aisecret'))
        self.assertFalse(sender_matches('Huber Urs <u.huber@example.com>', 'uber'))
        for dash in ('-', '–', '—', '‑', '−'):
            self.assertTrue(subject_matches(f'Unser Winter{dash}Guide ist da', 'Winter-Guide'))
        fake = Fake([])
        Mail(cache=False, transport=fake).messages('a', 'INBOX', subject='Winter-Guide')
        self.assertIn('subject contains "winter"', fake.scripts[0])
        self.assertNotIn('subject contains "Winter-Guide"', fake.scripts[0])

    def test_all_pages_exceed_old_cap_and_fail_closed(self):
        mail = Mail(cache=False, transport=Fake([]))
        with patch.object(mail, 'messages', side_effect=[[{'id': i} for i in range(1000)], [{'id': 1000}]]) as listing:
            rows = mail.all_messages('a', 'INBOX', page_size=1000, sender='example.com')
            self.assertEqual(len(rows), 1001)
            self.assertEqual(listing.call_args.kwargs['offset'], 1000)
        with patch.object(mail, 'messages', side_effect=[[ROW], MailError('timeout')]):
            with self.assertRaises(MailError):
                mail.all_messages('a', 'INBOX', page_size=1)
        with patch.object(Mail, 'all_messages', return_value=[]) as listing:
            result = CliRunner().invoke(cli, ['--json', 'messages', '-a', 'a', '-m', 'INBOX', '--all', '--limit', '100'])
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(listing.call_args.kwargs['page_size'], 100)

    def test_timeout_controls_appleevent_and_process(self):
        with patch('maily.bridge.sys.platform', 'darwin'), patch('maily.bridge.subprocess.run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, '[]', '')
            AppleScript(120).run('return my jsonOutput({})')
            self.assertIn('with timeout of 120 seconds', run.call_args.kwargs['input'])
            self.assertEqual(run.call_args.kwargs['timeout'], 125)
        for timeout in (0, -1, float('nan'), True):
            with self.assertRaises(ValueError):
                AppleScript(timeout)

    def test_subject_matches_phrase_boundaries(self):
        self.assertTrue(subject_matches('Your CHF 25 is ready', 'CHF 25'))
        self.assertTrue(subject_matches('CHF 25.00 invoice', 'CHF 25'))
        self.assertFalse(subject_matches('CHF 250 invoice', 'CHF 25'))
        self.assertFalse(subject_matches('CHF 250 invoice', 'CHF 2'))
        self.assertFalse(subject_matches('CHFlii 25', 'CHF'))
        self.assertTrue(subject_matches('CHFlii 25', 'chflii'))
        self.assertTrue(subject_matches('CHF 25', 'CHF 25'))
        self.assertTrue(subject_matches('Your CHF 25 is ready', ''))
        self.assertTrue(subject_matches('Your CHF 25 is ready', None))

    def test_subject_filter_strict_and_loose(self):
        def rows():
            return [
                raw_row(1, 'Alice <alice@example.com>'),
                raw_row(2, 'Alice <alice@example.com>'),
            ]
        rows1 = rows()
        rows1[0][2] = 'Your CHF 25 is ready'
        rows1[1][2] = 'CHF 250 invoice'
        rows2 = rows()
        rows2[0][2] = 'Your CHF 25 is ready'
        rows2[1][2] = 'CHF 250 invoice'
        with tempfile.TemporaryDirectory() as tmp:
            mail = Mail(transport=PagedFake([rows1]), cache_dir=tmp)
            strict = mail.messages('acct', 'INBOX', subject='CHF 25', limit=10)
            self.assertEqual([r['id'] for r in strict], [1])
            mail2 = Mail(transport=PagedFake([rows2]), cache_dir=tmp)
            loose = mail2.messages('acct', 'INBOX', subject='CHF 25', limit=10, strict=False)
            self.assertEqual([r['id'] for r in loose], [1, 2])

    def test_sender_matches_structured(self):
        self.assertTrue(sender_matches('Alice <alice@example.com>', 'alice'))
        self.assertTrue(sender_matches('Alice <alice@example.com>', 'ALICE'))
        self.assertTrue(sender_matches('Alice <alice@example.com>', 'example.com'))
        self.assertTrue(sender_matches('Alice <alice@example.com>', 'alice@example.com'))
        self.assertTrue(sender_matches('alice@example.com', 'example.com'))
        self.assertTrue(sender_matches('alice@example.com', 'alice'))
        self.assertFalse(sender_matches('Alice <alice@example.com>', 'bob'))
        self.assertFalse(sender_matches('Alice <alice@example.com>', 'alice@example.org'))
        self.assertFalse(sender_matches('Huber Urs <u.huber@schule-cham.educanet2.ch>', 'uber'))
        self.assertTrue(sender_matches('Huber Urs <u.huber@schule-cham.educanet2.ch>', 'huber'))
        self.assertTrue(sender_matches('Uber <noreply@uber.com>', 'uber'))
        self.assertTrue(sender_matches('Uber Eats <noreply@uber.com>', 'uber'))
        self.assertTrue(sender_matches('Alice <alice@example.com>', ''))
        self.assertTrue(sender_matches('Alice <alice@example.com>', None))

    def test_sender_filter_precise_and_paginated(self):
        page1 = [raw_row(i, 'Alice <alice@example.com>' if i % 2 == 1 else 'Bob <bob@example.com>') for i in range(1, 101)]
        page2 = [raw_row(101, 'Alice <alice@example.com>'), raw_row(102, 'Bob <bob@example.com>')]
        fake = PagedFake([page1, page2])
        with tempfile.TemporaryDirectory() as tmp:
            mail = Mail(transport=fake, cache_dir=tmp)
            result = mail.messages('acct', 'INBOX', sender='alice', limit=2, offset=50)
            self.assertEqual([r['id'] for r in result], [101])
            self.assertEqual(len(fake.scripts), 2)
            # cache: a second call reuses the cached precise page
            mail.messages('acct', 'INBOX', sender='alice', limit=2, offset=50)
            self.assertEqual(len(fake.scripts), 2)

    def test_sender_filter_address_query_matches_both(self):
        fake = PagedFake([[raw_row(1, 'Alice <alice@example.com>'), raw_row(2, 'Bob <bob@example.com>')]])
        with tempfile.TemporaryDirectory() as tmp:
            mail = Mail(transport=fake, cache_dir=tmp)
            result = mail.messages('acct', 'INBOX', sender='example.com', limit=10)
            self.assertEqual([r['id'] for r in result], [1, 2])

    def test_message_roundtrip_and_cache_keys(self):
        fake = Fake([ROW])
        with tempfile.TemporaryDirectory() as tmp:
            mail = Mail(transport=fake, cache_dir=tmp)
            result = mail.messages('acct', 'INBOX', subject='"\\\n')
            self.assertEqual(result[0]['subject'], ROW[2])
            self.assertEqual(result[0]['received'], '2026-12-02T09:30:00')
            mail.messages('acct', 'INBOX', subject='"\\\n')
            self.assertEqual(len(fake.scripts), 1)
            mail.messages('other', 'INBOX', subject='"\\\n')
            self.assertEqual(len(fake.scripts), 2)

    def test_cache_expiry_corruption_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Cache(tmp)
            cache.put(['key'], [])
            self.assertEqual(cache.get(['key']), [])
            self.assertEqual(cache._path(['key']).stat().st_mode & 0o777, 0o600)
            with patch('maily.cache.time.time', return_value=0):
                self.assertIsNone(cache.get(['key']))
            cache._path(['key']).write_text('broken')
            self.assertIsNone(cache.get(['key']))
            cache.clear()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_strict_search_reuses_source_pages_without_extending_expiry(self):
        page = [raw_row(i, 'Alice <alice@example.com>') for i in range(100)]
        fake = Fake(page)
        with tempfile.TemporaryDirectory() as tmp:
            mail = Mail(transport=fake, cache_dir=tmp, ttl=300)
            with patch('maily.cache.time.time', return_value=1000):
                self.assertEqual(len(mail.messages('a', 'INBOX', sender='alice', limit=2)), 2)
            with patch('maily.cache.time.time', return_value=1299):
                result = mail.messages('a', 'INBOX', sender='alice', limit=3, offset=2)
                self.assertEqual([r['id'] for r in result], [2, 3, 4])
                # A new instance also reuses the persistent source page.
                Mail(transport=fake, cache_dir=tmp).messages('a', 'INBOX', sender='alice')
                self.assertEqual(len(fake.scripts), 1)
            with patch('maily.cache.time.time', return_value=1300):
                mail.messages('a', 'INBOX', sender='alice', limit=3, offset=2)
                self.assertEqual(len(fake.scripts), 2)
            mail.flag('a', 'INBOX', 1)
            mail.messages('a', 'INBOX', sender='alice')
            self.assertEqual(len(fake.scripts), 4)

    def test_cache_unavailable_and_malformed_envelopes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Cache(tmp)
            for envelope in ([], None, 1, 'text', {'time': 'bad', 'value': []}):
                cache._path(['key']).write_text(json.dumps(envelope))
                self.assertIsNone(cache.get(['key']))
            blocked = Path(tmp) / 'file'
            blocked.write_text('not a directory')
            fake = Fake([ROW])
            mail = Mail(cache_dir=blocked, transport=fake)
            self.assertEqual(mail.messages('a', 'INBOX')[0]['id'], ROW[0])
            self.assertEqual(len(fake.scripts), 1)

    def test_failed_mutation_invalidates_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            mail = Mail(cache_dir=tmp, transport=Fake())
            mail.cache.put(['key'], [1])
            with patch.object(mail.transport, 'run', side_effect=MailError('timeout')):
                with self.assertRaises(MailError):
                    mail.flag('a', 'INBOX', 1)
            self.assertIsNone(mail.cache.get(['key']))

    def test_mailbox_id_roundtrip_and_resolution(self):
        mid = mailbox_id('a', 'Work/Clients')
        self.assertEqual(parse_mailbox_id(mid), ('a', 'Work/Clients'))
        self.assertEqual(mailbox_id('', 'INBOX'), 'mbox::INBOX')
        self.assertEqual(parse_mailbox_id('mbox::INBOX'), ('', 'INBOX'))
        self.assertTrue(is_mailbox_id(mid))
        self.assertFalse(is_mailbox_id('INBOX'))
        self.assertEqual(resolve_mailbox('a', 'INBOX'), ('a', 'INBOX'))
        self.assertEqual(resolve_mailbox(None, mid), ('a', 'Work/Clients'))
        with self.assertRaises(ValueError):
            resolve_mailbox(None, 'INBOX')
        with self.assertRaises(ValueError):
            resolve_mailbox('b', mid)
        with self.assertRaises(ValueError):
            parse_mailbox_id('mbox:')

    def test_mailboxes_output_includes_id(self):
        fake = Fake([['a', ['INBOX'], 3]])
        mail = Mail(cache=False, transport=fake)
        rows = mail.mailboxes('a')
        self.assertEqual(rows[0]['id'], 'mbox:a:INBOX')
        self.assertEqual(rows[0]['account'], 'a')
        self.assertEqual(rows[0]['path'], 'INBOX')
        self.assertEqual(rows[0]['unread'], 3)

    def test_mailboxes_hide_system_folders_by_default(self):
        fake = Fake([['a', ['INBOX'], 3], ['a', ['[Gmail]', 'All Mail'], 1], ['a', ['[Imap]', 'Drafts'], 2]])
        mail = Mail(cache=False, transport=fake)
        rows = mail.mailboxes('a')
        self.assertEqual([r['path'] for r in rows], ['INBOX'])
        rows = mail.mailboxes('a', include_system=True)
        self.assertEqual([r['path'] for r in rows], ['INBOX', '%5BGmail%5D/All%20Mail', '%5BImap%5D/Drafts'])

    def test_mailboxes_output_includes_full_nested_path(self):
        fake = Fake([['a', ['INBOX'], 3], ['a', ['Work', 'Clients', 'Acme'], 1], ['a', ['Work'], 2]])
        mail = Mail(cache=False, transport=fake)
        rows = mail.mailboxes('a')
        self.assertEqual([r['path'] for r in rows], ['INBOX', 'Work/Clients/Acme', 'Work'])
        self.assertEqual(rows[1]['id'], 'mbox:a:Work/Clients/Acme')
        # Round-trip: the encoded path must resolve back to the original parts.
        self.assertEqual(path_parts(rows[1]['path']), ['Work', 'Clients', 'Acme'])

    def test_cli_mailboxes_include_system_flag(self):
        runner = CliRunner()
        with patch.object(Mail, 'mailboxes', return_value=[{'id': 'mbox:a:[Gmail]/All%20Mail', 'account': 'a', 'path': '[Gmail]/All%20Mail', 'unread': 0}]) as mb:
            result = runner.invoke(cli, ['--json', 'mailboxes'])
            self.assertEqual(result.exit_code, 0)
            mb.assert_called_once_with(None, include_system=False)
            result = runner.invoke(cli, ['--json', 'mailboxes', '--include-system'])
            self.assertEqual(result.exit_code, 0)
            mb.assert_called_with(None, include_system=True)

    def test_cli_messages_fields_projection(self):
        runner = CliRunner()
        row = {'id': 1, 'message_id': '<id@example.test>', 'subject': 's', 'sender': 'x',
               'received': '2026-12-02T09:30:00', 'read': False, 'flagged': False,
               'account': 'a', 'mailbox': 'INBOX'}
        with patch.object(Mail, 'messages', return_value=[row]):
            result = runner.invoke(cli, ['--json', 'messages', '-m', 'mbox:a:INBOX',
                                         '--fields', 'id,subject,sender'])
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(json.loads(result.output), [{'id': 1, 'subject': 's', 'sender': 'x'}])
            result = runner.invoke(cli, ['--json', 'messages', '-m', 'mbox:a:INBOX',
                                         '--fields', 'bogus'])
            self.assertEqual(result.exit_code, 1)
            self.assertIn('Unknown field', json.loads(result.output)['error'])

    def test_cli_mailboxes_fields_projection(self):
        runner = CliRunner()
        with patch.object(Mail, 'mailboxes', return_value=[
                {'id': 'mbox:a:INBOX', 'account': 'a', 'path': 'INBOX', 'unread': 3}]):
            result = runner.invoke(cli, ['--json', 'mailboxes', '--fields', 'id,unread'])
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(json.loads(result.output), [{'id': 'mbox:a:INBOX', 'unread': 3}])

    def test_messages_accept_mailbox_id(self):
        fake = Fake([ROW])
        mail = Mail(cache=False, transport=fake)
        rows = mail.messages(None, 'mbox:a:INBOX')
        self.assertEqual(rows[0]['account'], 'a')
        self.assertEqual(rows[0]['mailbox'], 'INBOX')
        self.assertIn('resolveBox("a", {"INBOX"})', fake.scripts[0])

    def test_read_and_move_accept_mailbox_id(self):
        fake = Fake([ROW, 'Body', [], [], []])
        mail = Mail(cache=False, transport=fake)
        msg = mail.read(None, 'mbox:a:INBOX', 123)
        self.assertEqual(msg['account'], 'a')
        self.assertEqual(msg['mailbox'], 'INBOX')
        self.assertIn('resolveBox("a", {"INBOX"})', fake.scripts[0])
        fake2 = Fake([True])
        mail2 = Mail(cache=False, transport=fake2)
        result = mail2.move('a', 'mbox:a:INBOX', 123, 'mbox:b:Archive')
        self.assertEqual(result['destination_account'], 'b')
        self.assertIn('resolveBox("b", {"Archive"})', fake2.scripts[0])
        with self.assertRaises(ValueError):
            mail2.move('a', 'mbox:a:INBOX', 123, 'mbox:b:Archive', destination_account='a')
        result = mail2.move('a', 'mbox:a:INBOX', 123, 'mbox:b:Archive', destination_account='b')
        self.assertEqual(result['destination_account'], 'b')

    def test_cli_requires_account_for_path_but_not_id(self):
        runner = CliRunner()
        with patch.object(Mail, 'mailboxes', return_value=[{'id': 'mbox:a:INBOX', 'account': 'a', 'path': 'INBOX', 'unread': 0}]):
            result = runner.invoke(cli, ['--json', 'mailboxes'])
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(json.loads(result.output)[0]['id'], 'mbox:a:INBOX')
        with patch.object(Mail, 'messages', return_value=[]):
            result = runner.invoke(cli, ['--json', 'messages', '-m', 'INBOX'])
            self.assertEqual(result.exit_code, 2)
            result = runner.invoke(cli, ['--json', 'messages', '-m', 'mbox:a:INBOX'])
            self.assertEqual(result.exit_code, 0)

    def test_paths_and_validation(self):
        parts = ['Inbox', 'A/B', '100% "日本語"']
        self.assertEqual(path_parts(mailbox_path(parts)), parts)
        mail = Mail(cache=False, transport=Fake())
        for kwargs in ({'limit': 0}, {'limit': 1001}, {'offset': -1}, {'after': 'wrong'}):
            with self.assertRaises(ValueError):
                mail.messages('a', 'INBOX', **kwargs)
        with self.assertRaises(ValueError):
            mail.read('a', 'INBOX', '1 or true')
        with self.assertRaises(ValueError):
            mail.send(to='a@example.test', subject='s', body='b')
        self.assertEqual(literal('"\\'), '"\\"\\\\"')

    def test_send_false_and_no_implicit_retry(self):
        fake = Fake([False])
        mail = Mail(cache=False, transport=fake)
        with self.assertRaises(MailError):
            mail.send(to=['a@example.test'], subject='s', body='b')
        self.assertEqual(len(fake.scripts), 1)

    def test_send_with_attachments(self):
        with tempfile.TemporaryDirectory() as tmp:
            one = Path(tmp) / "one.txt"
            one.write_text("one")
            two = Path(tmp) / "two.bin"
            two.write_bytes(b"\x00\x01")
            fake = Fake([True])
            mail = Mail(cache=False, transport=fake)
            result = mail.send(to=['a@example.test'], subject='s', body='b',
                               attachments=[str(one), str(two)])
            self.assertEqual(result, {'accepted': True})
            script = fake.scripts[0]
            self.assertEqual(script.count('make new attachment'), 2)
            # Paths are assigned to variables; a bare literal inside POSIX file
            # is silently dropped by Mail on send (regression found 2027-01-02).
            self.assertIn(f'set mailyAttach1 to "{one.resolve()}"', script)
            self.assertIn(f'set mailyAttach2 to "{two.resolve()}"', script)
            self.assertIn('file name:(POSIX file mailyAttach1)', script)
            self.assertIn('file name:(POSIX file mailyAttach2)', script)
            self.assertNotIn('POSIX file "', script)
            # Attachment must be made before the outgoing message is sent.
            self.assertLess(script.index('make new attachment'),
                            script.index('set accepted to send outgoing'))

    def test_send_attachment_validation_fails_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing.txt")
            directory = str(Path(tmp))
            fake = Fake([True])
            mail = Mail(cache=False, transport=fake)
            for bad in (missing, directory, "", "a\nb.txt", 42):
                with self.assertRaises(ValueError):
                    mail.send(to=['a@example.test'], subject='s', body='b', attachments=[bad])
            with self.assertRaises(ValueError):
                mail.send(to=['a@example.test'], subject='s', body='b', attachments=missing)
            self.assertEqual(fake.scripts, [])

    def test_cli_send_attach_passthrough(self):
        runner = CliRunner()
        with patch.object(Mail, 'send', return_value={'accepted': True}) as send:
            result = runner.invoke(cli, ['--json', 'send', '--to', 'a@example.test', '--subject', 's',
                                         '--body', 'b', '--attach', '/tmp/one.txt', '--attach', '/tmp/two.txt'])
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(json.loads(result.output), {'accepted': True})
        self.assertEqual(send.call_args.kwargs['attachments'], ('/tmp/one.txt', '/tmp/two.txt'))

    def test_cli_json_and_send_validation(self):
        runner = CliRunner()
        with patch.object(Mail, 'accounts', return_value=[{'id': 'a'}]):
            result = runner.invoke(cli, ['--json', 'accounts'])
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(json.loads(result.output), [{'id': 'a'}])
        with patch.object(Mail, 'send') as send:
            result = runner.invoke(cli, ['--json', 'send', '--to', 'a@example.test', '--subject', 's'])
            self.assertEqual(result.exit_code, 1)
            self.assertIn('error', json.loads(result.output))
            send.assert_not_called()

    def test_read_includes_attachment_metadata(self):
        atts = [['a.png', 1143, True, '2'], ['b.pdf', 99, False, '3']]
        fake = Fake([ROW, 'Body', ['to@example.test'], [], atts])
        msg = Mail(cache=False, transport=fake).read('a', 'INBOX', 123)
        self.assertEqual(msg['attachments'], [
            {'name': 'a.png', 'file_size': 1143, 'downloaded': True, 'id': '2'},
            {'name': 'b.pdf', 'file_size': 99, 'downloaded': False, 'id': '3'}])

    def test_attachments_listing_and_save(self):
        meta = [['a.png', 1143, True, '2'], ['b.pdf', 99, False, '3']]
        # Three transport responses: explicit listing, then save's metadata + save passes.
        fake = SeqFake([list(meta), list(meta), [['2', 'saved', ''], ['3', 'saved', '']]])
        mail = Mail(cache=False, transport=fake)
        rows = mail.attachments('a', 'INBOX', 123)
        self.assertEqual(rows[0], {'name': 'a.png', 'file_size': 1143, 'downloaded': True, 'id': '2'})
        self.assertIn('mail attachments of m', fake.scripts[0])
        self.assertNotIn('MIME type', fake.scripts[0])
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'a.png').write_bytes(b'0123456789')
            Path(tmp, 'b.pdf').write_bytes(b'abc')
            result = mail.save_attachments('a', 'INBOX', 123, tmp)
            self.assertEqual(result['directory'], tmp)
            self.assertEqual([s['name'] for s in result['saved']], ['a.png', 'b.pdf'])
            self.assertEqual(result['saved'][0]['size'], 10)
            self.assertIn('save a in (POSIX file', fake.scripts[2])
            self.assertIn('"2"', fake.scripts[2])
            # --name filters; an unmatched name fails before any save script
            fake2 = SeqFake([list(meta)])
            with self.assertRaises(ValueError):
                Mail(cache=False, transport=fake2).save_attachments(
                    'a', 'INBOX', 123, tmp, names=['nope.png'])
            self.assertEqual(len(fake2.scripts), 1)
            # traversal-shaped names are reduced to one filename component
            fake3 = SeqFake([[['../../evil.png', 5, True, '1']], [['1', 'saved', '']]])
            with tempfile.TemporaryDirectory() as tmp2:
                Path(tmp2, 'evil.png').write_bytes(b'x')
                result = Mail(cache=False, transport=fake3).save_attachments(
                    'a', 'INBOX', 123, tmp2, names=['../../evil.png'])
                self.assertEqual(result['saved'][0]['path'], str(Path(tmp2, 'evil.png')))
            # duplicate names are deduplicated within one save
            fake4 = SeqFake([[['x.png', 1, True, '1'], ['x.png', 2, True, '2']],
                             [['1', 'saved', ''], ['2', 'saved', '']]])
            with tempfile.TemporaryDirectory() as tmp3:
                Path(tmp3, 'x.png').write_bytes(b'a')
                Path(tmp3, 'x-2.png').write_bytes(b'bb')
                result = Mail(cache=False, transport=fake4).save_attachments('a', 'INBOX', 123, tmp3)
                self.assertEqual([s['path'] for s in result['saved']],
                                 [str(Path(tmp3, 'x.png')), str(Path(tmp3, 'x-2.png'))])
            # a failed attachment raises and names the files already saved
            fake5 = SeqFake([list(meta), [['2', 'error', 'not downloaded'], ['3', 'saved', '']]])
            with self.assertRaises(MailError) as caught:
                Mail(cache=False, transport=fake5).save_attachments('a', 'INBOX', 123, tmp)
            self.assertIn('a.png', str(caught.exception))
            self.assertIn('not downloaded', str(caught.exception))
            self.assertIn('b.pdf', str(caught.exception))
            # validation
            for bad_dir in ('', '   '):
                with self.assertRaises(ValueError):
                    mail.save_attachments('a', 'INBOX', 123, bad_dir)
            for bad_names in ('a.png', [''], [3]):
                with self.assertRaises(ValueError):
                    mail.save_attachments('a', 'INBOX', 123, tmp, names=bad_names)

    def test_attachment_cli_listing_and_save(self):
        with patch.object(Mail, 'attachments', return_value=[]) as listing:
            result = CliRunner().invoke(cli, ['--json', 'attachments', '-a', 'a', '-m', 'INBOX', '123'])
            self.assertEqual(result.exit_code, 0, result.output)
            listing.assert_called_once_with(account='a', mailbox='INBOX', message_id=123)
        with patch.object(Mail, 'save_attachments', return_value={'directory': '/x', 'saved': []}) as saving:
            result = CliRunner().invoke(cli, ['--json', 'attachments', '-a', 'a', '-m', 'INBOX', '123',
                                              '--out', '/tmp/maily-att', '--name', 'a.png'])
            self.assertEqual(result.exit_code, 0, result.output)
            saving.assert_called_once_with('a', 'INBOX', 123, '/tmp/maily-att', names=['a.png'])
        with patch.object(Mail, 'attachments') as listing:
            result = CliRunner().invoke(cli, ['--json', 'attachments', '-a', 'a', '-m', 'INBOX', '123',
                                              '--name', 'a.png'])
            self.assertEqual(result.exit_code, 1)
            self.assertIn('error', json.loads(result.output))
            listing.assert_not_called()

    @unittest.skipUnless(sys.platform == 'darwin', 'AppleScript compiler requires macOS')
    def test_all_scripts_compile_without_executing(self):
        fake = Fake([])
        mail = Mail(cache=False, transport=fake)
        mail.accounts()
        for account in (None, '', 'a'):
            mail.mailboxes(account)
        mail.messages('a', 'INBOX')
        mail.messages('a', 'INBOX', subject='"\\\n', sender='x', after='2026-01-01', before='2027-01-01', unread=True)
        fake.response = [ROW, 'Body', [], [], []]
        mail.read('a', 'INBOX', 123)
        mail.mark_read('a', 'INBOX', 123, False)
        mail.flag('a', 'INBOX', 123)
        mail.move('a', 'INBOX', 123, 'Archive', destination_account='b')
        ref = mail.message_reference(mail._message(ROW, 'a', 'INBOX'))
        mail.move('a', 'INBOX', ref, 'Trash')
        mail.move('a', 'INBOX', dict(ref, message_id=''), 'Trash')
        fake.response = [True]
        mail.delete('a', 'INBOX', 123)
        mail.delete('a', 'INBOX', ref)
        mail.delete('a', 'INBOX', dict(ref, message_id=''))
        fake.response = [["completed", ""], ["completed", ""]]
        mail.apply_move_plan(dict(version=1, destination_account='b', destination='Trash',
                                  messages=[ref, dict(ref, message_id='', subject='other')]))
        fake.response = [["completed", ""], ["completed", ""]]
        mail.apply_flag_plan(dict(version=1,
                                  messages=[ref, dict(ref, message_id='', subject='other')]))
        fake.response = [["completed", ""]]
        mail.apply_flag_plan(dict(version=1, messages=[ref]), flagged=False, batch_size=1)
        fake.response = [True]
        mail.send(to=['a@example.test'], cc=['b@example.test'], bcc=['c@example.test'], sender='me@example.test', subject='"\\\n', body='Hello\n世界')
        fake.response = [['a.png', 10, True, '1']]
        mail.attachments('a', 'INBOX', 123)
        with tempfile.TemporaryDirectory() as attmp:
            Path(attmp, 'a.png').write_bytes(b'x')
            seq = SeqFake([[['a.png', 10, True, '1']],
                           [['1', 'saved', str(Path(attmp, 'a.png'))]]])
            Mail(cache=False, transport=seq).save_attachments('a', 'INBOX', 123, attmp)
            for index, script in enumerate(seq.scripts):
                result = subprocess.run(['osacompile', '-o', f'{attmp}/att{index}.scpt', '-'], input=timed_script(script, 60), text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, f'Attachment script {index}: {result.stderr}')
        with tempfile.TemporaryDirectory() as tmp:
            for index, script in enumerate(fake.scripts):
                result = subprocess.run(['osacompile', '-o', f'{tmp}/{index}.scpt', '-'], input=timed_script(script, 60), text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, f'Script {index}: {result.stderr}')


if __name__ == '__main__':
    unittest.main()
