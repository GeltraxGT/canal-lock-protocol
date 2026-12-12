"""Slice B tests: SPEC.md, bench/bench.py, bin/canal.

These must pass both before Slice A (core) lands — where demo/bench/sim
refuse with exit 2 and write nothing — and after integration, where the
same commands succeed against the real core. Refusal paths are therefore
tested by forcing core absence (sys.modules / monkeypatched loaders),
not by assuming the core is missing.
"""

import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANAL = os.path.join(ROOT, "bin", "canal")
BENCH = os.path.join(ROOT, "bench", "bench.py")


def load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


bench = load_module("canal_bench_under_test", BENCH)
canal = load_module("canal_cli_under_test", CANAL)


def core_present():
    try:
        bench.load_core()
        return True
    except bench.CoreUnavailable:
        return False


def fake_core(fail=False):
    """Minimal CONTRACT-shaped core double for harness/CLI unit tests.
    This is a test fixture, never a source of benchmark numbers."""
    core = types.SimpleNamespace()
    core.Boat = object
    core.metrics = object
    core.run_scenario = lambda name, seed=42: {}
    core.LockConfig = lambda: types.SimpleNamespace(
        chamber_capacity=8, fill_ticks=3, empty_ticks=3, gate_ticks=1,
        water_per_cycle=100, chambers=1, max_wait=None)
    core.SCENARIOS = {
        "steady": lambda seed: ["boat-%d" % seed],
        "burst": lambda seed: ["boat-%d" % seed] * 4,
    }

    def simulate(policy, arrivals, config, seed=42):
        if fail:
            raise RuntimeError("boom")
        return {
            "policy": policy,
            "completed": len(arrivals),
            "dropped": 0,
            "latency_mean": float(seed),
            "latency_p95": float(seed) + 1,
            "latency_max": float(seed) + 2,
            "downstream_peak": 8,
            "downstream_mean": 1.0,
            "peak_to_mean": 8.0,
            "downstream_variance": 2.0,
            "jain_fairness": 0.9,
            "water_per_boat": 12.5 if policy.startswith("canal") else None,
            "cycles": 3,
            "departures_per_tick": [0, 8, 0],
        }

    core.simulate = simulate
    return core


class SpecTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "SPEC.md"), encoding="utf-8") as fh:
            cls.spec = fh.read()
        cls.lower = cls.spec.lower()

    def test_not_an_ietf_rfc_and_simulation_labelled(self):
        self.assertIn("not an ietf rfc", self.lower)
        self.assertIn("simulation", self.lower)

    def test_required_topics_covered(self):
        for topic in ("chamber cycle", "water budget", "lock-keeper",
                      "fairness", "token", "leaky",
                      "when batching helps", "flooding", "size lying",
                      "hogging", "honest limits", "release profile",
                      "jain"):
            self.assertIn(topic, self.lower, topic)

    def test_mean_rate_arithmetic_stated(self):
        self.assertIn("chamber_capacity / cycle_ticks", self.spec)


class BenchRefusalTests(unittest.TestCase):
    def test_refuses_without_core_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "results.json")
            # sys.modules[name] = None forces ImportError on import,
            # simulating a checkout without Slice A even after it lands.
            with mock.patch.dict(sys.modules, {"canallock": None}):
                with redirect_stderr(io.StringIO()):
                    code = bench.main(["--out", out])
            self.assertEqual(code, 2)
            self.assertFalse(os.path.exists(out))

    def test_refusal_preserves_existing_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "results.json")
            with open(out, "w") as fh:
                fh.write("previous real run\n")
            with mock.patch.object(
                    bench, "load_core",
                    side_effect=bench.CoreUnavailable("no core")):
                with redirect_stderr(io.StringIO()):
                    code = bench.main(["--out", out])
            self.assertEqual(code, 2)
            with open(out) as fh:
                self.assertEqual(fh.read(), "previous real run\n")

    def test_fewer_than_five_seeds_is_usage_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "results.json")
            with redirect_stderr(io.StringIO()):
                code = bench.main(["--seeds", "1", "2", "--out", out])
            self.assertEqual(code, 1)
            self.assertFalse(os.path.exists(out))

    def test_bad_flag_exits_1_not_2(self):
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                bench.main(["--bogus"])
        self.assertEqual(ctx.exception.code, 1)

    def test_run_failure_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "results.json")
            with mock.patch.object(bench, "load_core",
                                   return_value=fake_core(fail=True)):
                with redirect_stderr(io.StringIO()):
                    code = bench.main(["--out", out])
            self.assertEqual(code, 1)
            self.assertFalse(os.path.exists(out))


class BenchAggregationTests(unittest.TestCase):
    def test_all_scenarios_policies_seeds_and_aggregates(self):
        payload = bench.run_benchmark(fake_core(), [10, 20, 30, 40, 50])
        self.assertTrue(payload["simulation"])
        self.assertEqual(payload["scenarios"], ["burst", "steady"])
        self.assertEqual(payload["policies"], bench.POLICIES)
        for scenario in payload["scenarios"]:
            for policy in bench.POLICIES:
                cell = payload["results"][scenario][policy]
                self.assertEqual(len(cell["per_seed"]), 5)
                agg = cell["aggregate"]["latency_mean"]
                self.assertEqual(agg["mean"], 30.0)
                self.assertEqual(agg["min"], 10.0)
                self.assertEqual(agg["max"], 50.0)
                self.assertEqual(agg["n"], 5)
        # Baselines have no water: aggregate is null, not zero/invented.
        token = payload["results"]["steady"]["token_bucket"]["aggregate"]
        self.assertIsNone(token["water_per_boat"])
        canal_agg = payload["results"]["steady"]["canal_fifo"]["aggregate"]
        self.assertEqual(canal_agg["water_per_boat"]["mean"], 12.5)

    def test_write_results_round_trip(self):
        payload = bench.run_benchmark(fake_core(), [1, 2, 3, 4, 5])
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "sub", "results.json")
            bench.write_results(payload, out)
            with open(out) as fh:
                loaded = json.load(fh)
        self.assertEqual(loaded["seeds"], [1, 2, 3, 4, 5])


class CliUnitTests(unittest.TestCase):
    def run_main(self, args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = canal.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_help_and_usage_exit_codes(self):
        code, out, _ = self.run_main(["--help"])
        self.assertEqual(code, 0)
        for word in ("demo", "bench", "sim"):
            self.assertIn(word, out)
        self.assertEqual(self.run_main([])[0], 1)
        self.assertEqual(self.run_main(["bogus"])[0], 1)
        self.assertEqual(self.run_main(["demo", "extra"])[0], 1)
        # Usage errors are 1 even without a core: parsing comes first.
        self.assertEqual(self.run_main(["sim"])[0], 1)
        self.assertEqual(self.run_main(["sim", "steady",
                                        "--seed", "x"])[0], 1)

    def test_commands_refuse_without_core(self):
        with mock.patch.object(
                canal, "load_core",
                side_effect=canal.CoreUnavailable("no core")):
            self.assertEqual(self.run_main(["demo"])[0], 2)
            self.assertEqual(self.run_main(["sim", "steady"])[0], 2)

    def test_demo_and_sim_with_core(self):
        with mock.patch.object(canal, "load_core",
                               return_value=fake_core()):
            code, out, _ = self.run_main(["demo"])
            self.assertEqual(code, 0)
            self.assertIn("canal_fifo", out)
            self.assertIn("simulation only", out)
            code, out, _ = self.run_main(["sim", "steady", "--seed", "7"])
            self.assertEqual(code, 0)
            self.assertIn("steady", out)
            code, _, err = self.run_main(["sim", "nope"])
            self.assertEqual(code, 1)
            self.assertIn("unknown scenario", err)

    def test_shebangs_present(self):
        # Exec bit itself is not asserted: the API push replay is known
        # to drop it and the coordinator restores it at integration.
        for path in (CANAL, BENCH):
            with open(path) as fh:
                self.assertEqual(fh.readline().strip(),
                                 "#!/usr/bin/env python3", path)


class CliSubprocessTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, CANAL] + list(args),
                              capture_output=True, text=True, cwd=ROOT)

    def test_help_subprocess(self):
        proc = self.run_cli("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("canal", proc.stdout)

    def test_core_dependent_commands_match_checkout_state(self):
        if core_present():
            proc = self.run_cli("sim", "steady")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("canal_fifo", proc.stdout)
        else:
            for args in (("demo",), ("sim", "steady")):
                proc = self.run_cli(*args)
                self.assertEqual(proc.returncode, 2, (args, proc.stdout))
            with tempfile.TemporaryDirectory() as tmp:
                out = os.path.join(tmp, "results.json")
                proc = self.run_cli("bench", "--out", out)
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
