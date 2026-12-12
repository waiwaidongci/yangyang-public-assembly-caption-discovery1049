"""Standalone probe: 10k sign-backs, two schedulers taking boards concurrently.

Prints one JSON line with the slowest take-board latency and the process peak
RSS so tests/test_attendance.py can assert the 100 ms / 64 MB budget on a
clean interpreter.
"""
import json
import resource
import sys
import tempfile
import time
from pathlib import Path
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from service.application import Application
from service.domain import workflow


def main():
    with tempfile.TemporaryDirectory() as directory:
        app = Application(Path(directory) / 'perf.sqlite3', workflow.configure,
                          workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        app.dispatch('open-attendance-session',
                     {'session': 'perf-session', 'east': 5000, 'west': 5000, 'at': 0})
        for index in range(10_000):
            app.dispatch('ingest-attendance-signback',
                         {'session': 'perf-session', 'hall': 'east' if index % 2 == 0 else 'west',
                          'slip': f'slip-{index}', 'arrived': index % 3 != 0, 'at': 50})
        latencies = []

        def scheduler(cutoff):
            for _ in range(20):
                start = time.perf_counter()
                app.dispatch('take-arrival-board', {'session': 'perf-session', 'cutoff': cutoff})
                latencies.append(time.perf_counter() - start)

        threads = [Thread(target=scheduler, args=(60,)), Thread(target=scheduler, args=(70,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        print(json.dumps({'requests': len(latencies),
                          'max_latency_ms': round(max(latencies) * 1000, 3),
                          'peak_rss_kb': peak_kb}))


if __name__ == '__main__':
    main()
