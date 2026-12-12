#!/usr/bin/env python3
"""Benchmark harness for the Canal Lock Protocol (simulation only).

Runs every scenario x every policy x >=5 seeds through the core package
(``canallock``, Slice A) and writes ``bench/results.json``.

Honesty rules, enforced in code:
  * If the core package is absent or does not expose the CONTRACT API,
    this script refuses: exit code 2, and it writes NO results file.
    There is no fallback data, no placeholder numbers, ever.
  * Results are written atomically (temp file + rename) only after every
    run has succeeded, so a crash mid-benchmark cannot leave a partial
    or fabricated results.json behind. An existing results.json from a
    previous real run is left untouched on refusal/failure.
  * Fewer than 5 seeds is a usage error (exit 1): single-seed numbers are
    anecdotes, and this harness will not produce them.

Exit codes: 0 = benchmark ran and results written;
            2 = core unavailable/incomplete (refusal, nothing written);
            1 = usage error or a run failed (nothing written).

Usage:
    python3 bench/bench.py [--seeds 42 43 44 45 46] [--out PATH]
"""

import argparse
import json
import os
import statistics
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(REPO_ROOT, "bench", "results.json")
DEFAULT_SEEDS = [42, 43, 44, 45, 46]
MIN_SEEDS = 5

# Policies named by CONTRACT.md. Order is presentation order in output.
POLICIES = ["canal_fifo", "canal_fair", "token_bucket", "leaky_bucket"]

# Metric keys named by CONTRACT.md for simulate()'s return dict.
METRIC_KEYS = [
    "completed",
    "dropped",
    "latency_mean",
    "latency_p95",
    "latency_max",
    "downstream_peak",
    "downstream_mean",
    "peak_to_mean",
    "downstream_variance",
    "jain_fairness",
    "water_per_boat",
    "cycles",
]

CORE_ATTRS = ["Boat", "LockConfig", "simulate", "run_scenario",
              "SCENARIOS", "metrics"]


class CoreUnavailable(Exception):
    """The canallock core package is absent or does not match CONTRACT."""


def load_core():
    """Import the Slice A core, or raise CoreUnavailable.

    The repo root is put on sys.path so this works from any cwd. Any
    import failure or missing CONTRACT attribute is a refusal, not a
    reason to invent numbers.
    """
    if REPO_ROOT not in sys.path:
        sys.path.insert(0, REPO_ROOT)
    try:
        import canallock
    except Exception as exc:  # ImportError, or core raising on import
        raise CoreUnavailable(
            "core package 'canallock' is not available (%s: %s). "
            "Refusing to fabricate benchmark results."
            % (type(exc).__name__, exc))
    missing = [a for a in CORE_ATTRS if not hasattr(canallock, a)]
    if missing:
        raise CoreUnavailable(
            "core package 'canallock' is missing CONTRACT attributes: %s. "
            "Refusing to fabricate benchmark results." % ", ".join(missing))
    return canallock


def aggregate(values):
    """Mean/min/max/population-stdev over the non-None numeric values."""
    nums = [float(v) for v in values
            if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if not nums:
        return None
    return {
        "mean": statistics.fmean(nums),
        "min": min(nums),
        "max": max(nums),
        # Population stdev: these seeds are the whole sample we ran,
        # not an estimate of a larger population. Declared, not hidden.
        "stdev_population": statistics.pstdev(nums) if len(nums) > 1 else 0.0,
        "n": len(nums),
    }


def run_benchmark(core, seeds):
    """Run all scenarios x policies x seeds via the core. Returns dict.

    Uses simulate(policy, arrivals, config, seed=...) with a default
    LockConfig per CONTRACT. Raises whatever the core raises; the caller
    turns that into exit 1 with nothing written.
    """
    scenarios = sorted(core.SCENARIOS.keys())
    config = core.LockConfig()
    results = {}
    for name in scenarios:
        results[name] = {}
        for policy in POLICIES:
            per_seed = []
            for seed in seeds:
                arrivals = core.SCENARIOS[name](seed)
                metrics = core.simulate(policy, arrivals, config, seed=seed)
                row = {"seed": seed}
                for key in METRIC_KEYS:
                    row[key] = metrics.get(key)
                # departures_per_tick is a series, not a scalar: keep its
                # length for traceability, not the whole series per seed.
                series = metrics.get("departures_per_tick") or []
                row["departures_ticks"] = len(series)
                per_seed.append(row)
            results[name][policy] = {
                "per_seed": per_seed,
                "aggregate": {
                    key: aggregate([r[key] for r in per_seed])
                    for key in METRIC_KEYS
                },
            }
    return {
        "simulation": True,
        "note": ("Canal Lock Protocol benchmark. Discrete-tick simulation "
                 "only; synthetic scenarios; see SPEC.md honest limits. "
                 "Every number here was produced by running the "
                 "canallock core; this file is never hand-written."),
        "seeds": list(seeds),
        "policies": list(POLICIES),
        "scenarios": scenarios,
        "config": _config_dict(config),
        "results": results,
    }


def _config_dict(config):
    out = {}
    for attr in ("chamber_capacity", "fill_ticks", "empty_ticks",
                 "gate_ticks", "water_per_cycle", "chambers", "max_wait"):
        if hasattr(config, attr):
            out[attr] = getattr(config, attr)
    return out


def write_results(payload, out_path):
    """Write JSON atomically: temp file in same dir, then rename."""
    directory = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, ".results.json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, out_path)


def print_summary(payload, out_path):
    print("Canal Lock Protocol benchmark (simulation only)")
    print("seeds: %s" % ", ".join(str(s) for s in payload["seeds"]))
    header = ("scenario", "policy", "lat_mean", "lat_p95", "peak",
              "peak/mean", "jain", "water/boat", "dropped")
    print("%-18s %-14s %9s %9s %7s %10s %7s %11s %8s" % header)
    for name in payload["scenarios"]:
        for policy in payload["policies"]:
            agg = payload["results"][name][policy]["aggregate"]
            print("%-18s %-14s %9s %9s %7s %10s %7s %11s %8s" % (
                name, policy,
                _fmt(agg["latency_mean"]), _fmt(agg["latency_p95"]),
                _fmt(agg["downstream_peak"]), _fmt(agg["peak_to_mean"]),
                _fmt(agg["jain_fairness"]), _fmt(agg["water_per_boat"]),
                _fmt(agg["dropped"])))
    print("wrote %s" % out_path)


def _fmt(agg):
    if agg is None:
        return "-"
    return "%.3f" % agg["mean"]


class _Parser(argparse.ArgumentParser):
    """argparse exits 2 on usage errors by default; here 2 means exactly
    one thing (core unavailable / refusal), so usage errors exit 1."""

    def error(self, message):
        self.print_usage(sys.stderr)
        print("%s: error: %s" % (self.prog, message), file=sys.stderr)
        raise SystemExit(1)


def main(argv=None):
    parser = _Parser(
        prog="bench.py",
        description="Run all Canal Lock scenarios x policies x >=5 seeds "
                    "via the canallock core and write results.json. "
                    "Refuses (exit 2, no file) if the core is absent.")
    parser.add_argument("--seeds", type=int, nargs="+", default=DEFAULT_SEEDS,
                        metavar="SEED",
                        help="at least %d distinct seeds (default: %s)"
                             % (MIN_SEEDS, " ".join(map(str, DEFAULT_SEEDS))))
    parser.add_argument("--out", default=DEFAULT_OUT, metavar="PATH",
                        help="results path (default: bench/results.json)")
    args = parser.parse_args(argv)

    if len(set(args.seeds)) < MIN_SEEDS:
        print("error: need at least %d distinct seeds, got %s"
              % (MIN_SEEDS, args.seeds), file=sys.stderr)
        return 1

    try:
        core = load_core()
    except CoreUnavailable as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2

    try:
        payload = run_benchmark(core, args.seeds)
    except Exception as exc:
        print("error: benchmark run failed (%s: %s); no results written."
              % (type(exc).__name__, exc), file=sys.stderr)
        return 1

    write_results(payload, args.out)
    print_summary(payload, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
