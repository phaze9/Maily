import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from click.testing import CliRunner
from maily import Mail, MailError
from maily.api import mailbox_path, path_parts
from maily.bridge import PRELUDE, literal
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


class Tests(unittest.TestCase):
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

    def test_failed_mutation_invalidates_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            mail = Mail(cache_dir=tmp, transport=Fake())
            mail.cache.put(['key'], [1])
            with patch.object(mail.transport, 'run', side_effect=MailError('timeout')):
                with self.assertRaises(MailError):
                    mail.flag('a', 'INBOX', 1)
            self.assertIsNone(mail.cache.get(['key']))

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

    @unittest.skipUnless(sys.platform == 'darwin', 'AppleScript compiler requires macOS')
    def test_all_scripts_compile_without_executing(self):
        fake = Fake([])
        mail = Mail(cache=False, transport=fake)
        mail.accounts()
        for account in (None, '', 'a'):
            mail.mailboxes(account)
        mail.messages('a', 'INBOX')
        mail.messages('a', 'INBOX', subject='"\\\n', sender='x', after='2026-01-01', before='2027-01-01', unread=True)
        fake.response = [ROW, 'Body', [], []]
        mail.read('a', 'INBOX', 123)
        mail.mark_read('a', 'INBOX', 123, False)
        mail.flag('a', 'INBOX', 123)
        mail.move('a', 'INBOX', 123, 'Archive', destination_account='b')
        fake.response = [True]
        mail.send(to=['a@example.test'], cc=['b@example.test'], bcc=['c@example.test'], sender='me@example.test', subject='"\\\n', body='Hello\n世界')
        with tempfile.TemporaryDirectory() as tmp:
            for index, script in enumerate(fake.scripts):
                result = subprocess.run(['osacompile', '-o', f'{tmp}/{index}.scpt', '-'], input=PRELUDE + script, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, f'Script {index}: {result.stderr}')


if __name__ == '__main__':
    unittest.main()
