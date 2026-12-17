import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
PYTHON = sys.executable


def wait_until(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def child_pids(ppid):
    result = subprocess.run(
        ["pgrep", "-P", str(ppid)],
        capture_output=True,
        text=True,
    )
    return [int(line) for line in result.stdout.split() if line.strip()]


def pids_in_group(pgid):
    result = subprocess.run(
        ["pgrep", "-g", str(pgid)],
        capture_output=True,
        text=True,
    )
    return [int(line) for line in result.stdout.split() if line.strip()]


def pid_alive(pid):
    result = subprocess.run(
        ["ps", "-ww", "-o", "stat=,command=", "-p", str(pid)],
        capture_output=True,
        text=True,
    )
    output = result.stdout.strip()
    if not output:
        return False
    stat, _, command = output.partition(" ")
    return not stat.startswith("Z") and (
        "multiprocessing" in command or "producers.py" in command
    )


def start_producers():
    return subprocess.Popen(
        [PYTHON, "producers.py"],
        cwd=BACKEND_DIR,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal test")
def test_sigterm_parent_terminates_and_joins_workers():
    proc = start_producers()
    try:
        assert wait_until(lambda: len(child_pids(proc.pid)) >= 4, timeout=15)
        workers = child_pids(proc.pid)

        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0

        assert wait_until(
            lambda: all(not pid_alive(pid) for pid in workers),
            timeout=10,
        ), f"Orphaned workers remained: {[pid for pid in workers if pid_alive(pid)]}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process group test")
def test_sigkill_parent_workers_cleaned_by_orchestrator_group():
    proc = start_producers()
    pgid = proc.pid
    try:
        assert wait_until(lambda: len(child_pids(proc.pid)) >= 4, timeout=15)
        workers = child_pids(proc.pid)
        assert os.getpgid(proc.pid) == proc.pid

        # SIGKILL cannot be handled by the parent; emulate loss of the session leader.
        proc.kill()
        proc.wait(timeout=5)

        # Workers are now orphaned until the process-group cleanup runs.
        time.sleep(1)
        assert pids_in_group(pgid), "Workers did not survive parent SIGKILL"

        import orchestrator

        orchestrator.signal_process_group(pgid, signal.SIGTERM)

        assert wait_until(
            lambda: all(not pid_alive(pid) for pid in workers),
            timeout=10,
        ), f"Orphaned workers remained: {[pid for pid in workers if pid_alive(pid)]}"
    finally:
        for pid in pids_in_group(pgid) + child_pids(proc.pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
