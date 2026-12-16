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

def start_process(name, script_name):
    """Starts a process and stores the handle."""
    cmd = [PYTHON_EXECUTABLE, script_name]
    print(f"Starting {name}...")
    
    # Open log file
    log_path = os.path.join("logs", f"{name}.log")
    # We open in append mode so we don't lose history on restart
    log_file = open(log_path, "a")
    
    # Start the process
    # start_new_session=True ensures the child process is in a new session
    # and does not receive signals from the controlling terminal (like Ctrl+C).
    # The orchestrator will manage sending signals to it.
    # We redirect stdout and stderr to the log file to keep the orchestrator output clean.
    p = subprocess.Popen(cmd, stdout=log_file, stderr=subprocess.STDOUT, start_new_session=True)
    processes[name] = (p, log_file)
    return p

def main():
    # Ensure we are in the correct directory
    # This script is in backend/, and assumes other scripts are in the same dir
    os.chdir(BASE_DIR)
    check_dependencies()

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
                    p, log_file = p_info
                    
                    # Check if process has exited
                    if p.poll() is not None:
                        print(f"SERVICE {name.upper()} DIED. RESTARTING...")
                        # Close old log file handle
                        try:
                            log_file.close()
                        except:
                            pass
                        # Restart the process
                        start_process(name, script)
                
    except KeyboardInterrupt:
        print("\nStopping orchestrator...")
        # Terminate all processes on exit
        for name, p_info in processes.items():
            p, log_file = p_info
            if p.poll() is None:
                print(f"Terminating {name}...")
                # Send SIGINT to allow graceful shutdown
                p.send_signal(signal.SIGINT)
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    print(f"Force killing {name}...")
                    p.kill()
            
            # Close log file
            try:
                log_file.close()
            except:
                pass
        print("All services stopped.")

if __name__ == "__main__":
    main()
