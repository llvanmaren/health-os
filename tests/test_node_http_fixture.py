"""CI must supply genuine synthetic application HTTP to the unchanged Node gate."""
import ctypes
import json
import os
import signal
import time
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_quality_workflow_supplies_http_fixture():
    workflow = (ROOT / '.github/workflows/quality.yml').read_text()
    assert 'python tests/quality/node_http_fixture.py -- bash -e -c' in workflow
    assert 'node "$check"' in workflow
    assert 'personal_food_http_check.mjs' not in workflow  # no special exclusion


def test_node_fixture_real_mutations_and_teardown(tmp_path):
    result = subprocess.run(
        [sys.executable, 'tests/quality/node_http_fixture.py',
         '--evidence-dir', str(tmp_path), '--', 'node',
         'tests/assets/personal_food_http_check.mjs'],
        cwd=ROOT, env=os.environ.copy(), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads((tmp_path / 'fixture.json').read_text())
    assert receipt['initial_counts'] == {k: 0 for k in receipt['final_counts']}
    assert receipt['final_counts'] == {
        'personal_food_revisions': 2, 'personal_food_save_operations': 2,
        'nutrition_entries': 1}
    assert receipt['diary_protein_g'] == [20.0]
    assert receipt['provider_calls'] == ['/fdc/v1/food/123']
    assert receipt['server_thread_alive'] is False
    assert receipt['listener_closed'] is True
    assert receipt['child_exit'] == 0
    assert receipt['owned_group_closed'] is True
    assert receipt['owned_group_remaining'] == []
    saves = [r for r in receipt['http'] if r['path'].endswith('/personal-version')]
    assert len(saves) == 3  # accepted Save, exact retry, later Save
    assert saves[0]['request_body'] == saves[1]['request_body']
    assert saves[0]['response']['accepted'] == saves[1]['response']['accepted']
    assert saves[0]['counts'] == saves[1]['counts'] == {
        'personal_food_revisions': 1, 'personal_food_save_operations': 1,
        'nutrition_entries': 0}
    assert receipt['database_removed'] is True
    assert receipt['child_reaped'] is True


def test_node_fixture_failure_still_tears_down(tmp_path):
    result = subprocess.run(
        [sys.executable, 'tests/quality/node_http_fixture.py',
         '--evidence-dir', str(tmp_path), '--', sys.executable, '-c',
         'raise SystemExit(7)'], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 7, result.stdout + result.stderr
    receipt = json.loads((tmp_path / 'fixture.json').read_text())
    assert receipt['server_thread_alive'] is False
    assert receipt['listener_closed'] is True
    assert receipt['child_exit'] == 7
    assert receipt['owned_group_closed'] is True
    assert receipt['owned_group_remaining'] == []
    assert receipt['provider_calls'] == []
    assert receipt['final_counts'] == receipt['initial_counts']
    assert receipt['child_reaped'] is True
    assert receipt['database_removed'] is True
    assert not Path(receipt['database']).exists()
    assert not Path(f"/proc/{receipt['child_pid']}").exists()


def test_fixture_spawn_failure_receipt_includes_database_removal(tmp_path):
    result = subprocess.run(
        [sys.executable, 'tests/quality/node_http_fixture.py', '--evidence-dir',
         str(tmp_path), '--', '/synthetic-owned-command-does-not-exist'],
        cwd=ROOT, capture_output=True, text=True, timeout=40)
    assert result.returncode != 0
    assert 'FileNotFoundError' in result.stderr
    receipt = json.loads((tmp_path / 'fixture.json').read_text())
    assert receipt['server_thread_alive'] is False
    assert receipt['listener_closed'] is True
    assert receipt['provider_calls'] == []
    assert receipt['final_counts'] == receipt['initial_counts']
    assert receipt['database_removed'] is True
    assert not Path(receipt['database']).exists()


@pytest.mark.parametrize('exit_code', [0, 7])
def test_exited_leader_resistant_owned_descendant(tmp_path, exit_code):
    # Adopt/reap any leaked grandchild on RED, rather than leave it to PID 1.
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0
    assert libc.prctl(36, 1, 0, 0, 0) == 0
    pidfile = tmp_path / 'descendant.json'
    descendant = None
    unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)'],
                                 start_new_session=True)
    # Ready pipe proves TERM resistance is installed before the leader exits.
    program = '''
import json, os, signal, sys, time
from pathlib import Path
read, write = os.pipe()
pid = os.fork()
if pid == 0:
    os.close(read)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open(os.devnull, 'wb') as null:
        for fd in (0, 1, 2):
            os.dup2(null.fileno(), fd)
    Path(sys.argv[1]).write_text(json.dumps({'pid': os.getpid(), 'pgid': os.getpgrp(),
                                            'sid': os.getsid(0)}))
    os.write(write, b'R')
    os.close(write)
    while True:
        time.sleep(1)
os.close(write)
assert os.read(read, 1) == b'R'
os.close(read)
raise SystemExit(int(sys.argv[2]))
'''
    try:
        result = subprocess.run(
            [sys.executable, 'tests/quality/node_http_fixture.py',
             '--evidence-dir', str(tmp_path), '--', sys.executable, '-c', program,
             str(pidfile), str(exit_code)], cwd=ROOT, capture_output=True,
            text=True, timeout=40)
        identity = json.loads(pidfile.read_text())
        descendant = identity['pid']
        receipt = json.loads((tmp_path / 'fixture.json').read_text())
        observed = {'descendant': identity, 'leader_absent': not Path(
            f"/proc/{receipt['child_pid']}").exists(),
            'descendant_absent': not Path(f'/proc/{descendant}').exists(),
            'unrelated_alive': unrelated.poll() is None, 'wrapper_exit': result.returncode}
        (tmp_path / 'independent-observation.json').write_text(json.dumps(observed, indent=2))
        assert identity['pgid'] == identity['sid'] == receipt['child_pid']
        assert result.returncode == exit_code, result.stdout + result.stderr
        assert observed['leader_absent'] and observed['unrelated_alive']
        assert observed['descendant_absent'], 'TERM-resistant owned descendant survived leader exit'
        assert receipt['child_reaped'] and receipt['database_removed']
        assert receipt['owned_group_closed']
        assert receipt['group_kill_sent']
        assert receipt['server_thread_alive'] is False and receipt['listener_closed']
    finally:
        # Exact known child only: no global sweep or unrelated-process signal.
        if descendant is None and pidfile.exists():
            descendant = json.loads(pidfile.read_text())['pid']
        if descendant is not None:
            try:
                waited, _ = os.waitpid(descendant, os.WNOHANG)
            except ChildProcessError:
                waited = descendant  # wrapper already reaped it on GREEN
            if waited == 0:
                # An adopted, unreaped child pins this PID even if it exits now.
                os.kill(descendant, signal.SIGKILL)
            deadline = time.monotonic() + 5
            while Path(f'/proc/{descendant}').exists() and time.monotonic() < deadline:
                try:
                    os.waitpid(descendant, os.WNOHANG)
                except ChildProcessError:
                    pass
                time.sleep(0.02)
            assert not Path(f'/proc/{descendant}').exists(), 'regression cleanup leaked child'
        unrelated.terminate()
        unrelated.wait(timeout=5)
        assert libc.prctl(36, previous.value, 0, 0, 0) == 0
        (tmp_path / 'cleanup.json').write_text(json.dumps({
            'descendant_absent': descendant is not None and not Path(f'/proc/{descendant}').exists(),
            'unrelated_reaped': unrelated.poll() is not None}))
