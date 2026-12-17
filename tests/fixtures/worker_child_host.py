"""Exercise worker lifetime without the retired application supervisor."""
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import threading

from konden.assistant.host.spawn import (
    enter_worker_process_group,
    exit_worker_tree_with_parent,
    reclaim_worker_tree,
    start_worker,
)


def worker(root, admitted):
    enter_worker_process_group()
    parent = multiprocessing.parent_process()
    threading.Thread(target=exit_worker_tree_with_parent, args=(parent,), daemon=True).start()
    admitted.wait()
    try:
        subprocess.run([sys.executable, "-m", "tests.fixtures.worker_child_host", str(root), "child"], check=True)
    finally:
        # Killing the direct child unblocks run() before the parent watcher
        # has necessarily reaped the detached grandchild.
        reclaim_worker_tree()


def host(root):
    context = multiprocessing.get_context("spawn")
    admitted = context.Event()
    process = context.Process(target=worker, args=(root, admitted))
    start_worker(process)
    if os.name == "nt":
        from konden.execution.local.windows_job import WindowsJob

        job = WindowsJob.create()
        job.assign(process.pid)
    (root / "worker-pid").write_text(str(process.pid))
    admitted.set()
    process.join()


if __name__ == "__main__":
    root = Path(sys.argv[1])
    if len(sys.argv) == 2:
        host(root)
    else:
        (root / "worker-child-pid").write_text(str(os.getpid()))
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                   start_new_session=sys.platform == "linux")
        (root / "worker-detached-child-pid").write_text(str(process.pid))
        (root / "ready").touch()
        process.wait()
