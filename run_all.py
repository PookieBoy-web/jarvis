"""
Launches all three bots as independent OS processes from a single Railway
service so they share one filesystem (and therefore data/channel_backup.json,
the coordination file Support Bot 1 and Support Bot 2 use to hand off
role/permission recovery).

Each bot keeps its own event loop and discord.py connection — this script
just supervises them: if one crashes, it is restarted after a short delay,
without taking the other two down.
"""
import subprocess
import sys
import time
import signal

BOTS = ["jarvis_main.py", "support_bot_1.py", "support_bot_2.py"]
RESTART_DELAY = 5

procs = {}
_shutting_down = False


def start(bot_file):
    print(f"[run_all] starting {bot_file}", flush=True)
    return subprocess.Popen([sys.executable, "-u", bot_file])


def handle_signal(signum, frame):
    global _shutting_down
    _shutting_down = True
    print(f"[run_all] received signal {signum}, shutting down all bots...", flush=True)
    for p in procs.values():
        p.terminate()


signal.signal(signal.SIGTERM, handle_signal)
signal.signal(signal.SIGINT, handle_signal)

for bot_file in BOTS:
    procs[bot_file] = start(bot_file)

while not _shutting_down:
    time.sleep(2)
    for bot_file, p in list(procs.items()):
        if p.poll() is not None:
            if _shutting_down:
                break
            print(f"[run_all] {bot_file} exited with code {p.returncode}, "
                  f"restarting in {RESTART_DELAY}s", flush=True)
            time.sleep(RESTART_DELAY)
            procs[bot_file] = start(bot_file)

for p in procs.values():
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
