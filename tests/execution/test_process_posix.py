import signal
import sys
from unittest.mock import call, patch

import pytest


@pytest.mark.skipif(sys.platform != "linux", reason="Linux subreaper")
def test_drain_waits_for_a_descendant_to_be_reparented_after_an_empty_snapshot():
    from konden.execution.process_posix import drain_child_processes

    snapshots = [[11], [], [12], [], [], []]
    times = [0, 0.01, 0.02, 0.03, 0.04, 0.09, 0.15]
    with (
        patch("konden.execution.process_posix.child_pids", side_effect=snapshots),
        patch("konden.execution.process_posix._stat_fields", return_value=["S"]),
        patch("konden.execution.process_posix.os.kill") as kill,
        patch("konden.execution.process_posix.os.waitpid"),
        patch("konden.execution.process_posix.time.monotonic", side_effect=times),
        patch("konden.execution.process_posix.time.sleep"),
    ):
        drain_child_processes()

    assert kill.call_args_list == [
        call(11, signal.SIGKILL),
        call(12, signal.SIGKILL),
    ]
