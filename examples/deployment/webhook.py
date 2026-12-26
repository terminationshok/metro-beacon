#!/usr/bin/env python3
"""Receive signed GitHub pushes and expose their deployment outcomes."""
import hashlib
import hmac
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile

SECRET = Path('/etc/metro-beacon/webhook.secret').read_bytes().strip()
REPO = 'OWNER/REPOSITORY'
CHECKOUT = '/srv/metro-beacon'
PATH = '/hooks/metro-beacon'
STATE_FILE = Path.home() / '.cache' / 'metro-beacon-deployments' / 'status.json'
MAX_BODY = 10 * 1024 * 1024
SHA = re.compile(r'[0-9a-f]{40}')
condition = threading.Condition()
records = {}


def save_records(changes):
    """Update the status file atomically while holding condition."""
    global records
    updated = {**records, **changes}
    active = {commit: record for commit, record in updated.items()
              if record['state'] in ('queued', 'running')}
    completed = sorted(
        ((commit, record) for commit, record in updated.items() if commit not in active),
        key=lambda item: item[1]['updated_at'], reverse=True,
    )[:512]
    updated = {**dict(completed), **active}
    STATE_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(mode='w', encoding='utf-8', dir=STATE_FILE.parent, delete=False)
    try:
        with tmp:
            json.dump(updated, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, STATE_FILE)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    records = updated


def status(commit, state, deployed=None):
    result = {'commit': commit, 'state': state, 'updated_at': time.time()}
    if deployed is not None:
        result['deployed'] = deployed
    return result


def queue_commit(commit):
    with condition:
        if records.get(commit, {}).get('state') in ('queued', 'running'):
            return
        save_records({commit: status(commit, 'queued')})
        condition.notify()


def queued_commits():
    return [commit for commit, record in records.items() if record['state'] == 'queued']


def deploy_commits(commits):
    try:
        result = subprocess.run(['/usr/local/libexec/metro-beacon-update'], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        if isinstance(exc, subprocess.CalledProcessError) and exc.stdout:
            logging.error('%s', exc.stdout.strip())
        logging.error('Deployment failed: %s', exc)
        return {commit: status(commit, 'failure') for commit in commits}
    logging.info('%s', result.stdout.strip())
    deployed = next((line.split()[1] for line in reversed(result.stdout.splitlines())
                     if line.startswith('Deployed ') and SHA.fullmatch(line[9:])), None)
    if deployed is None:
        logging.error('Deployment completed without a verified commit')
        return {commit: status(commit, 'failure') for commit in commits}

    outcomes = {}
    for commit in commits:
        # Several incoming pushes may be included in a single latest-main update.
        # Only acknowledge a push when its requested commit is in the deployed history.
        included = subprocess.run(['git', '-C', CHECKOUT, 'merge-base', '--is-ancestor', commit, deployed],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        outcomes[commit] = status(commit, 'success', deployed) if included else status(commit, 'failure')
        if not included:
            logging.error('Requested commit %s was not included in %s', commit, deployed)
    return outcomes


def deploy_worker():
    while True:
        with condition:
            condition.wait_for(queued_commits)
            commits = queued_commits()
            try:
                save_records({commit: status(commit, 'running') for commit in commits})
            except OSError:
                logging.exception('Could not persist deployment start')
                condition.wait(5)
                continue
        outcomes = deploy_commits(commits)
        with condition:
            while True:
                try:
                    save_records(outcomes)
                    break
                except OSError:
                    logging.exception('Could not persist deployment result')
                    condition.wait(5)
        if all(record['state'] == 'success' for record in outcomes.values()):
            logging.info('Deployment completed')
        else:
            logging.error('One or more requested deployments failed')


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, message, content_type='text/plain; charset=utf-8'):
        body = (message + '\n').encode()
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != PATH:
            return self.reply(404, 'Not found')
        commit = urllib.parse.parse_qs(parsed.query).get('commit', [''])[0]
        if not SHA.fullmatch(commit):
            return self.reply(400, 'A full commit SHA is required')
        with condition:
            record = records.get(commit)
        if record is None:
            return self.reply(404, json.dumps({'commit': commit, 'state': 'unknown'}), 'application/json')
        return self.reply(200, json.dumps(record), 'application/json')

    def do_POST(self):
        if self.path != PATH:
            return self.reply(404, 'Not found')
        try:
            size = int(self.headers.get('Content-Length', ''))
        except ValueError:
            return self.reply(411, 'Content-Length required')
        if not 0 < size <= MAX_BODY:
            return self.reply(413, 'Payload too large or empty')
        self.connection.settimeout(10)
        body = self.rfile.read(size)
        expected = 'sha256=' + hmac.new(SECRET, body, hashlib.sha256).hexdigest()
        signature = self.headers.get('X-Hub-Signature-256', '')
        if not signature.isascii() or not hmac.compare_digest(signature, expected):
            return self.reply(401, 'Invalid signature')
        try:
            payload = json.loads(body)
            repo = payload['repository']['full_name']
        except (ValueError, KeyError, TypeError):
            return self.reply(400, 'Invalid payload')
        if repo != REPO:
            return self.reply(403, 'Unknown repository')
        event = self.headers.get('X-GitHub-Event', '')
        if event == 'ping':
            return self.reply(200, 'OK')
        if event != 'push' or payload.get('ref') != 'refs/heads/main' or payload.get('deleted'):
            return self.reply(200, 'Ignored')
        commit = payload.get('after')
        if not isinstance(commit, str) or not SHA.fullmatch(commit) or commit == '0' * 40:
            return self.reply(400, 'A valid push commit is required')
        try:
            queue_commit(commit)
        except OSError:
            logging.exception('Could not queue deployment')
            return self.reply(503, 'Could not queue deployment')
        return self.reply(202, 'Deployment queued')


if __name__ == '__main__':
    if len(SECRET) < 32:
        raise RuntimeError('Webhook secret is missing or too short')
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    if STATE_FILE.exists():
        records = json.loads(STATE_FILE.read_text(encoding='utf-8'))
    # Resume any deployment that was accepted before the service restarted.
    save_records({commit: status(commit, 'queued') for commit, record in records.items()
                  if record['state'] == 'running'})
    threading.Thread(target=deploy_worker, daemon=True).start()
    ThreadingHTTPServer(('127.0.0.1', 8765), Handler).serve_forever()
