import importlib.util
from pathlib import Path
import unittest


SPEC = importlib.util.spec_from_file_location(
    "mineastr_bridge_timing_report",
    Path(__file__).resolve().parents[1] / "tools" / "bridge_timing_report.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class TimingReportTests(unittest.TestCase):
    def test_percentiles_do_not_mix_success_and_timeout(self):
        lines = [
            f"DEBUG MineAstr timing stage=query_total kind=agent_task id=a1 outcome=ok elapsed_ms={index}"
            for index in range(1, 21)
        ]
        lines += [
            "DEBUG MineAstr timing stage=query_total kind=agent_task id=b2 outcome=timeout elapsed_ms=900",
            "other log line",
        ]
        self.assertEqual(
            list(MODULE.report(lines)),
            [("query_total", "agent_task", "ok", 20, 10, 19),
             ("query_total", "agent_task", "timeout", 1, 900, 900)],
        )
