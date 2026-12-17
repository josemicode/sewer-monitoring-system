import subprocess
import time
import sys
import os
import signal

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Define the scripts to run
SCRIPTS = {
    "producers": "producers.py",
    "consumer": "consumer.py",
    "api": "api.py"
}

REQUIRED_MODULES = (
    "kafka",
    "influxdb_client",
    "fastapi",
    "uvicorn",
    "sqlalchemy",
    "aiokafka",
    "dotenv",
    "pydantic",
)

processes = {}

def get_python_executable():
    """Prefer the project virtualenv if it exists, otherwise use the current interpreter."""
    candidates = [
        os.path.join(BASE_DIR, "venv", "bin", "python"),
        os.path.join(BASE_DIR, "venv", "Scripts", "python.exe"),
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return sys.executable

PYTHON_EXECUTABLE = get_python_executable()

def check_dependencies():
    """Fail fast with an actionable error instead of restart-looping missing imports."""
    import_line = "import " + ", ".join(REQUIRED_MODULES)
    result = subprocess.run(
        [PYTHON_EXECUTABLE, "-c", import_line],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"Python dependencies are missing for {PYTHON_EXECUTABLE}.")
        if result.stderr.strip():
            print(result.stderr.strip().splitlines()[-1])
        print("Create and activate the virtualenv, then install requirements (see README).")
        raise SystemExit(1)

def signal_process_group(pgid, sig):
    """Signal the whole service process group so worker children are included."""
    if pgid is None:
        return
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass

def ensure_process_group_leader(p):
    """Make the service itself the process-group leader when safe to do so."""
    try:
        os.setpgid(p.pid, p.pid)
        return True
    except (PermissionError, ProcessLookupError):
        # If the child already exec'd, it may already be the group leader.
        try:
            return os.getpgid(p.pid) == p.pid
        except ProcessLookupError:
            return False

def stop_process(name, p, pgid):
    """Stop one service and its process group, escalating to SIGKILL if needed."""
    if p.poll() is not None:
        signal_process_group(pgid, signal.SIGTERM)
        return
    print(f"Terminating {name}...")
    signal_process_group(pgid, signal.SIGTERM)
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        print(f"Force killing {name}...")
        signal_process_group(pgid, signal.SIGKILL)
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

def start_process(name, script_name):
    """Starts a process and stores the handle."""
    cmd = [PYTHON_EXECUTABLE, script_name]
    print(f"Starting {name}...")
    
    # Open log file
    log_path = os.path.join("logs", f"{name}.log")
    # We open in append mode so we don't lose history on restart
    log_file = open(log_path, "a")
    
    # Start the process
    # start_new_session=True puts each service in its own process group,
    # so termination signals reach worker children too.
    # The orchestrator will manage sending signals to it.
    # We redirect stdout and stderr to the log file to keep the orchestrator output clean.
    p = subprocess.Popen(cmd, stdout=log_file, stderr=subprocess.STDOUT, start_new_session=True)
    ensure_process_group_leader(p)
    processes[name] = (p, log_file, p.pid)
    return p

def main():
    # Ensure we are in the correct directory
    # This script is in backend/, and assumes other scripts are in the same dir
    os.chdir(BASE_DIR)
    check_dependencies()

    def handle_shutdown(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, handle_shutdown)
    signal.signal(signal.SIGINT, handle_shutdown)

    # Initial start
    for name, script in SCRIPTS.items():
        start_process(name, script)

    print("Orchestrator running. Press Ctrl+C to exit.")
    print("Logs are being written to backend/logs/")

    try:
        while True:
            time.sleep(2)
            
            for name, script in SCRIPTS.items():
                p_info = processes.get(name)
                if p_info:
                    p, log_file, pgid = p_info
                    
                    # Check if process has exited
                    if p.poll() is not None:
                        print(f"SERVICE {name.upper()} DIED. RESTARTING...")
                        # Clean up any lingering workers in the old process group
                        signal_process_group(pgid, signal.SIGTERM)
                        time.sleep(0.2)
                        signal_process_group(pgid, signal.SIGKILL)
                        # Close old log file handle
                        try:
                            log_file.close()
                        except:
                            pass
                        # Restart the process
                        start_process(name, script)
                
    except KeyboardInterrupt:
        print("\nStopping orchestrator...")
        for name, p_info in processes.items():
            p, log_file, pgid = p_info
            stop_process(name, p, pgid)
            try:
                log_file.close()
            except:
                pass
        print("All services stopped.")

if __name__ == "__main__":
    main()
