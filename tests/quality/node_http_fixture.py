"""Run an unchanged Node command with isolated, genuine synthetic app HTTP.

Only USDA's urlopen acquisition seam is deterministic. The loopback bridge uses
real authenticated TestClient requests, CSRF, app handlers and SQLite mutations.
No API response bodies are manufactured. Never accept an existing database.
"""
import argparse
from contextlib import closing
import ctypes
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
TABLES = ('personal_food_revisions', 'personal_food_save_operations', 'nutrition_entries')


def owned_group_members(pgid):
    """Fresh Linux inventory; inaccessible proc entries fail closed."""
    members = []
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            fields = (entry / 'stat').read_text().rsplit(') ', 1)[1].split()
        except FileNotFoundError:
            continue  # exited during inventory
        if int(fields[2]) == pgid:
            assert int(fields[3]) == pgid, 'owned session identity changed'
            members.append((int(entry.name), fields[0], int(fields[1])))
    return members


def wait_leader(child, timeout):
    """Observe exit without reaping: retain leader PID/group identity until drain."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if status is not None:
            return status.si_status if status.si_code == os.CLD_EXITED else -status.si_status
        time.sleep(0.02)
    raise subprocess.TimeoutExpired(child.args, timeout)


def close_owned_group(child, receipt, term_timeout=2, kill_timeout=5):
    # The unreaped leader pins its numeric PID/group across inventory and signals.
    # Only this newly created session/group is signalled or reaped, never siblings.
    pgid = child.pid
    receipt['group_kill_sent'] = False
    receipt['owned_group_closed'] = False

    def drain(timeout):
        deadline = time.monotonic() + timeout
        while True:
            members = owned_group_members(pgid)
            for pid, state, parent in members:
                if pid != pgid and state == 'Z' and parent == os.getpid():
                    os.waitpid(pid, os.WNOHANG)
            members = owned_group_members(pgid)
            if all(pid == pgid and state == 'Z' for pid, state, _ in members):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    os.killpg(pgid, signal.SIGTERM)
    try:
        drained = drain(term_timeout)
    except Exception:
        # Fail closed but still send bounded escalation while identity is pinned.
        os.killpg(pgid, signal.SIGKILL)
        receipt['group_kill_sent'] = True
        raise
    if not drained:
        os.killpg(pgid, signal.SIGKILL)
        receipt['group_kill_sent'] = True
        drained = drain(kill_timeout)
    assert drained, 'owned group did not drain within TERM/KILL deadline'
    child.wait(timeout=kill_timeout)
    receipt['child_reaped'] = child.returncode is not None
    receipt['owned_group_remaining'] = owned_group_members(pgid)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        receipt['owned_group_closed'] = not receipt['owned_group_remaining']
    assert receipt['owned_group_closed'], 'owned process group survived teardown'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence-dir', type=Path)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command[:1] == ['--']:
        command = command[1:]
    if not command:
        parser.error('a child command is required after --')
    evidence = args.evidence_dir
    if evidence:
        evidence.mkdir(parents=True, exist_ok=True)
    receipt = {'command': command, 'http': [], 'provider_calls': []}
    database = None
    try:
        # Fresh owned directory, including when caller has a production-like env.
        with tempfile.TemporaryDirectory(prefix='node-http-', dir=evidence) as temporary:
            database = Path(temporary) / 'synthetic.db'
            assert not database.exists()
            os.environ.update({
                'HEALTH_OS_DB': str(database), 'HEALTH_OS_USDA_API_KEY': 'synthetic-only',
                'HEALTH_OS_ADMIN_USERNAME': 'node-fixture', 'HEALTH_OS_COOKIE_SECURE': 'false'})
            from app.auth import hash_password
            os.environ['HEALTH_OS_ADMIN_PASSWORD_HASH'] = hash_password(
                'synthetic-node-fixture-password', salt='synthetic-node-fixture-salt')
            from app import db, usda
            from app.main import app
            from fastapi.testclient import TestClient
            assert db.DB_PATH == database

            def counts():
                with closing(db.connect()) as conn:
                    return {table: conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                            for table in TABLES}

            original_provider = usda.urlopen

            def provider(request, **kwargs):
                parsed = urlparse(request.full_url)
                assert parsed.hostname == 'api.nal.usda.gov'
                assert parsed.path == '/fdc/v1/food/123', parsed.path
                receipt['provider_calls'].append(parsed.path)
                raw = {'fdcId': 123, 'dataType': 'Foundation', 'description': 'Potatoes',
                       'foodNutrients': [
                           {'nutrientNumber': '203', 'unitName': 'mg', 'value': 1200},
                           {'nutrientNumber': '269', 'unitName': 'g', 'value': 0}]}
                class ProviderReply(io.BytesIO):
                    headers = Message()

                return ProviderReply(json.dumps(raw).encode())

            usda.urlopen = provider
            child = None
            worker = None
            server = None
            previous_handlers = {}
            try:
                with TestClient(app) as client:
                    login = client.post('/api/auth/login', json={
                        'username': 'node-fixture', 'password': 'synthetic-node-fixture-password'})
                    assert login.status_code == 200, login.text
                    headers = {'X-CSRF-Token': login.json()['csrf_token'],
                               'Content-Type': 'application/json'}
                    receipt['initial_counts'] = counts()
                    assert all(value == 0 for value in receipt['initial_counts'].values())

                    class Bridge(BaseHTTPRequestHandler):
                        def do_POST(self):
                            body = self.rfile.read(int(self.headers['Content-Length']))
                            result = client.post(self.path, content=body, headers=headers)
                            receipt['http'].append({'method': 'POST', 'path': self.path,
                                                    'request_body': body.decode(),
                                                    'status': result.status_code,
                                                    'response': result.json(), 'counts': counts()})
                            self.send_response(result.status_code)
                            for key, value in result.headers.multi_items():
                                if key.lower() not in ('content-length', 'connection', 'transfer-encoding'):
                                    self.send_header(key, value)
                            self.send_header('Content-Length', str(len(result.content)))
                            self.end_headers()
                            self.wfile.write(result.content)

                        def log_message(self, format, *unused):
                            pass

                    server = ThreadingHTTPServer(('127.0.0.1', 0), Bridge)
                    worker = threading.Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    receipt['url'] = f'http://127.0.0.1:{server.server_port}'
                    receipt['database'] = str(database)

                    def stop(signum, frame):
                        raise KeyboardInterrupt(f'signal {signum}')

                    for sig in (signal.SIGTERM, signal.SIGINT):
                        previous_handlers[sig] = signal.signal(sig, stop)
                    libc = ctypes.CDLL(None, use_errno=True)
                    previous_subreaper = ctypes.c_int()
                    assert libc.prctl(37, ctypes.byref(previous_subreaper), 0, 0, 0) == 0
                    assert libc.prctl(36, 1, 0, 0, 0) == 0
                    try:
                        child = subprocess.Popen(command, cwd=ROOT, start_new_session=True,
                                                 env=os.environ | {'SYNTHETIC_URL': receipt['url']})
                        receipt['child_pid'] = child.pid
                        receipt['child_exit'] = wait_leader(child, timeout=600)
                    finally:
                        try:
                            if child:
                                close_owned_group(child, receipt)
                        finally:
                            assert libc.prctl(36, previous_subreaper.value, 0, 0, 0) == 0
                            server.shutdown()
                            server.server_close()
                            worker.join(timeout=5)
                            receipt['server_thread_alive'] = worker.is_alive()
                            with socket.socket() as probe:
                                receipt['listener_closed'] = probe.connect_ex(('127.0.0.1', server.server_port)) != 0
                            receipt['final_counts'] = counts()
                            with closing(db.connect()) as conn:
                                receipt['diary_protein_g'] = [row[0] for row in conn.execute(
                                    'SELECT protein_g FROM nutrition_entries ORDER BY id')]
                            assert not receipt['server_thread_alive'] and receipt['listener_closed']
            finally:
                usda.urlopen = original_provider
                for sig, handler in previous_handlers.items():
                    signal.signal(sig, handler)
    finally:
        receipt['database_removed'] = database is not None and not database.exists()
        if evidence:
            (evidence / 'fixture.json').write_text(json.dumps(receipt, indent=2) + '\n')
    return receipt['child_exit']


if __name__ == '__main__':
    raise SystemExit(main())
