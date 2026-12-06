import json
import os
import time
import contextlib
import io
from unittest.mock import patch
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import logs


def line(number, decision='DENY', instance='one'):
    return json.dumps({'__CURSOR': str(number), 'MESSAGE': json.dumps({'crowsl': 'network', 'decision': decision, 'instance': instance, 'host': 'example.com', 'secret': 'do not echo'})})


class LogTests(unittest.TestCase):
    def test_no_substring_denials(self):
        self.assertIsNone(logs.parse(json.dumps({'MESSAGE': 'ERROR upstream host contains DENY'})))
        self.assertIsNone(logs.parse('not json'))
        legacy = logs.parse(json.dumps({'MESSAGE': 'DENY old.example:443'}))
        self.assertEqual(legacy['decision'], 'DENY')
        self.assertEqual(legacy['instance'], 'legacy-unknown')
        self.assertIsNone(logs.parse(json.dumps({'MESSAGE': '{}'})))

    def test_readable_and_json_timestamps_use_local_offset(self):
        journal = json.loads(line(1))
        message = json.loads(journal['MESSAGE'])
        message.update(port=443, reason='domain_not_allowed')
        journal['MESSAGE'] = json.dumps(message)
        journal['__REALTIME_TIMESTAMP'] = '1794942713924903'
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, TZ='Europe/Vienna'):
            time.tzset()
            record = logs.parse(json.dumps(journal))
            self.assertEqual(record['timestamp'], '2026-11-17T20:11:53.924903+01:00')
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                logs.emit(record)
            self.assertEqual(output.getvalue(),
                             '2026-11-17 20:11:53+01:00  DENY   one  example.com:443  domain_not_allowed\n')
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                logs.emit(record, as_json=True)
            self.assertEqual(json.loads(output.getvalue()), record)
            self.assertNotIn('secret', output.getvalue())
        time.tzset()

    def test_missing_or_invalid_timestamp_keeps_decision(self):
        for timestamp in (None, 'invalid', {}, '9' * 100):
            with self.subTest(timestamp=timestamp):
                journal = json.loads(line(1))
                journal['__REALTIME_TIMESTAMP'] = timestamp
                record = logs.parse(json.dumps(journal))
                self.assertEqual(record['decision'], 'DENY')
                self.assertNotIn('timestamp', record)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    logs.emit(record)
                self.assertTrue(output.getvalue().startswith('-  DENY'))

    def test_bounded_filtered_history_cursor_is_last_entry(self):
        records, cursor = logs.history((line(i, 'DENY' if i % 2 else 'ERROR') for i in range(100)), 3, 'one', 'DENY')
        self.assertEqual(len(records), 3)
        self.assertEqual(cursor, '99')
        self.assertNotIn('secret', records[0])
        self.assertEqual(logs.history([line(1), line(2, 'ALLOW', 'two')], 0)[1], '2')
        self.assertEqual(len(logs.history([line(1)], 0)[0]), 0)
        self.assertFalse(logs.matches(logs.parse(line(1)), 'two', 'DENY'))

    def test_follow_uses_final_cursor_after_limited_history(self):
        class Process:
            def __init__(self, lines):
                self.stdout = iter(lines)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def wait(self):
                return 0
            def poll(self):
                return 0
        processes = [Process([line(1), line(2), line(3, 'ALLOW')]), Process([line(4)])]
        output = io.StringIO()
        with patch.object(logs.subprocess, 'Popen', side_effect=processes) as popen, patch.object(sys, 'argv', ['logs.py', '--decision', 'DENY', '--limit', '1', '--follow', '--json']), contextlib.redirect_stdout(output):
            self.assertEqual(logs.main(), 0)
        self.assertIn('--after-cursor=3', popen.call_args_list[1].args[0])
        records = [json.loads(item) for item in output.getvalue().splitlines()]
        self.assertEqual(len(records), 2)
        self.assertTrue(all(item['decision'] == 'DENY' for item in records))
