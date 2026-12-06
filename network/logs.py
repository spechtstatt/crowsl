#!/usr/bin/env python3
"""Read structured proxy decisions from the user journal without buffering history."""
import argparse
from collections import deque
from datetime import datetime, timezone
import json
import re

from policy import domain
import subprocess
import sys
import time

DECISIONS = ('ALLOW', 'DENY', 'ERROR')


def parse(line):
    try:
        journal = json.loads(line)
        message = journal.get('MESSAGE')
        if not isinstance(message, str):
            return None
        try:
            record = json.loads(message)
        except ValueError:
            legacy = re.fullmatch(r'(ALLOW|DENY) ([a-zA-Z0-9.-]+):443', message)
            if not legacy:
                return None
            record = {'crowsl': 'network', 'decision': legacy[1], 'instance': 'legacy-unknown', 'host': domain(legacy[2]), 'port': 443}
        if not isinstance(record, dict) or record.get('crowsl') != 'network' or record.get('decision') not in DECISIONS or not isinstance(record.get('instance'), str):
            return None
        # Do not reflect unknown message fields (headers, tokens, etc.).
        result = {key: record[key] for key in ('decision', 'instance', 'host', 'port', 'reason') if key in record and isinstance(record[key], (str, int))}
        if '__REALTIME_TIMESTAMP' in journal:
            try:
                seconds, micros = divmod(int(journal['__REALTIME_TIMESTAMP']), 1_000_000)
                result['timestamp'] = datetime.fromtimestamp(seconds, timezone.utc).replace(
                    microsecond=micros).astimezone().isoformat(timespec='microseconds')
            except (ValueError, TypeError, OverflowError, OSError):
                pass  # A missing/invalid journal time must not hide a network decision.
        return result
    except (ValueError, TypeError, AttributeError):
        return None


def matches(record, instance=None, decision=None):
    return record is not None and (instance is None or record['instance'] == instance) and (decision is None or record['decision'] == decision)


def history(lines, limit, instance=None, decision=None):
    records = deque(maxlen=limit)
    cursor = None
    for line in lines:
        try:
            item = json.loads(line)
            if isinstance(item.get('__CURSOR'), str):
                cursor = item['__CURSOR']
        except (ValueError, TypeError, AttributeError):
            pass
        record = parse(line)
        if matches(record, instance, decision):
            records.append(record)
    return records, cursor


def command(*args):
    return ['journalctl', '--user', '--unit=crowsl-proxy.service', '--output=json', '--no-pager', *args]


def emit(record, as_json=False):
    if as_json:
        output = json.dumps(record, sort_keys=True)
    else:
        timestamp = record.get('timestamp')
        when = datetime.fromisoformat(timestamp).isoformat(sep=' ', timespec='seconds') if timestamp else '-'
        destination = str(record.get('host', '-'))
        if 'port' in record:
            destination += ':' + str(record['port'])
        output = f"{when}  {record['decision']:<5}  {record['instance']}  {destination}"
        if record.get('reason'):
            output += '  ' + str(record['reason'])
    print(output, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--instance')
    parser.add_argument('--decision', choices=DECISIONS)
    parser.add_argument('--limit', type=int, default=50)
    parser.add_argument('--follow', action='store_true')
    parser.add_argument('--json', action='store_true', help='Emit JSON lines with ISO-8601 timestamps')
    args = parser.parse_args()
    if not 1 <= args.limit <= 10000:
        parser.error('--limit must be between 1 and 10000')
    try:
        started = time.time()
        with subprocess.Popen(command(), stdout=subprocess.PIPE, text=True) as process:
            records, cursor = history(process.stdout, args.limit, args.instance, args.decision)
            if process.wait():
                return 1
        for record in records:
            emit(record, args.json)
        if args.follow:
            # Cursor comes from the final journal entry, not just the final match.
            # This closes the history/follow race and avoids duplicate output.
            position = ['--after-cursor=' + cursor] if cursor else ['--since=@' + str(started)]
            process = subprocess.Popen(command('--follow', *position), stdout=subprocess.PIPE, text=True)
            try:
                for line in process.stdout:
                    record = parse(line)
                    if matches(record, args.instance, args.decision):
                        emit(record, args.json)
                return process.wait()
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait()
    except (OSError, KeyboardInterrupt):
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
