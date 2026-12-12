"""Slice A core tests. Directions asserted here were measured first
(seed 42): hog trickle latency 165 -> 15 ticks under canal_fair, while
latency-burden Jain falls (0.98 -> 0.48) because trickle latency drops
far below the hog's -- see canallock.core module docstring.
"""
import unittest

from canallock import (
    POLICIES,
    SCENARIOS,
    Boat,
    LockConfig,
    metrics,
    run_scenario,
    simulate,
)

RESULT_KEYS = {
    "policy", "completed", "dropped", "latency_mean", "latency_p95",
    "latency_max", "downstream_peak", "downstream_mean", "peak_to_mean",
    "downstream_variance", "jain_fairness", "water_per_boat", "cycles",
    "departures_per_tick",
}


class TestConfigAndBoat(unittest.TestCase):
    def test_defaults_cycle_and_rate(self):
        cfg = LockConfig()
        # gate+fill+gate+capacity(metered exit)+empty = 1+3+1+8+3
        self.assertEqual(cfg.cycle_ticks, 16)
        self.assertEqual(cfg.mean_rate, 0.5)

    def test_config_validation(self):
        for kwargs in ({"chamber_capacity": 0}, {"fill_ticks": 0},
                       {"empty_ticks": -1}, {"gate_ticks": 0},
                       {"water_per_cycle": 0}, {"chambers": 0},
                       {"max_wait": 0}, {"max_wait": -5}):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                LockConfig(**kwargs)

    def test_boat_validation(self):
        with self.assertRaises(ValueError):
            Boat(0, 0, size=0)
        with self.assertRaises(ValueError):
            Boat(0, -1)
        boat = Boat(0, 0)
        self.assertEqual((boat.tenant, boat.size), ("default", 1))

    def test_unknown_policy_and_scenario(self):
        with self.assertRaises(ValueError):
            simulate("nope", [])
        with self.assertRaises(ValueError):
            run_scenario("nope")


class TestConservationAndShape(unittest.TestCase):
    def test_all_scenarios_all_policies(self):
        for name, gen in SCENARIOS.items():
            arrivals = gen(42)
            results = run_scenario(name, seed=42)
            self.assertEqual(set(results), set(POLICIES))
            for policy, result in results.items():
                with self.subTest(scenario=name, policy=policy):
                    self.assertTrue(RESULT_KEYS <= set(result))
                    self.assertEqual(result["policy"], policy)
                    self.assertEqual(
                        result["completed"] + result["dropped"],
                        len(arrivals))
                    self.assertEqual(
                        sum(result["departures_per_tick"]),
                        result["completed"])
                    self.assertEqual(result["downstream_peak"],
                                     max(result["departures_per_tick"],
                                         default=0))

    def test_scenario_names(self):
        self.assertEqual(
            set(SCENARIOS),
            {"steady", "burst", "periodic_bursts", "hog", "mixed_sizes"})

    def test_empty_input(self):
        for policy in POLICIES:
            result = simulate(policy, [])
            self.assertEqual(result["completed"], 0)
            self.assertEqual(result["dropped"], 0)
            self.assertEqual(result["departures_per_tick"], [])
            self.assertEqual(result["latency_mean"], 0.0)
            self.assertIsNone(result["water_per_boat"])

    def test_determinism(self):
        for name in SCENARIOS:
            self.assertEqual(run_scenario(name, seed=7),
                             run_scenario(name, seed=7))
            self.assertEqual(SCENARIOS[name](7), SCENARIOS[name](7))


class TestCanalModel(unittest.TestCase):
    def test_single_boat_latency_and_water(self):
        # load gate 1 + fill 3 + downstream gate 1, departs tick 5.
        result = simulate("canal_fifo", [Boat(0, 0)])
        self.assertEqual(result["latency_mean"], 5.0)
        self.assertEqual(result["cycles"], 1)
        self.assertEqual(result["water_per_boat"], 100.0)

    def test_metered_exit_peak_one(self):
        # A full chamber releases one boat per tick, not a burst of 8.
        result = simulate("canal_fifo", SCENARIOS["burst"](42))
        self.assertEqual(result["downstream_peak"], 1)
        self.assertEqual(result["cycles"], 10)          # 80 / 8
        self.assertEqual(result["water_per_boat"], 12.5)  # 10*100/80

    def test_capacity_never_exceeded(self):
        cfg = LockConfig()
        for name in SCENARIOS:
            result = simulate("canal_fair", SCENARIOS[name](42), cfg)
            slots = sum(b.size for b in SCENARIOS[name](42))
            # Every completed slot rode in some cycle of capacity 8,
            # and metered exit caps departures at 1/chamber/tick.
            self.assertLessEqual(slots,
                                 result["cycles"] * cfg.chamber_capacity
                                 + result["dropped"] * cfg.chamber_capacity)
            self.assertLessEqual(result["downstream_peak"], cfg.chambers)

    def test_water_accounting(self):
        cfg = LockConfig(water_per_cycle=70)
        result = simulate("canal_fifo", SCENARIOS["steady"](42), cfg)
        self.assertAlmostEqual(
            result["water_per_boat"] * result["completed"],
            result["cycles"] * 70)

    def test_baselines_have_no_water_or_cycles(self):
        for policy in ("token_bucket", "leaky_bucket"):
            result = simulate(policy, SCENARIOS["burst"](42))
            self.assertIsNone(result["water_per_boat"])
            self.assertEqual(result["cycles"], 0)

    def test_multiple_chambers_raise_peak_and_cut_latency(self):
        arrivals = SCENARIOS["burst"](42)
        one = simulate("canal_fifo", arrivals, LockConfig(chambers=1))
        two = simulate("canal_fifo", arrivals, LockConfig(chambers=2))
        self.assertEqual(two["downstream_peak"], 2)
        self.assertLess(two["latency_mean"], one["latency_mean"])
        self.assertEqual(two["cycles"], one["cycles"])

    def test_oversize_boat_dropped_everywhere(self):
        arrivals = [Boat(0, 0, size=9), Boat(1, 0)]
        for policy in POLICIES:
            result = simulate(policy, arrivals)
            self.assertEqual((result["completed"], result["dropped"]),
                             (1, 1), policy)

    def test_max_wait_drops(self):
        arrivals = SCENARIOS["burst"](42)
        for policy in POLICIES:
            result = simulate(policy, arrivals, LockConfig(max_wait=20))
            self.assertEqual(result["completed"] + result["dropped"], 80)
            self.assertGreater(result["dropped"], 0, policy)
            self.assertLessEqual(result["latency_max"], 20, policy)

    def test_fifo_skips_boat_that_does_not_fit(self):
        # Capacity 8: sizes 6, 4, 2 at t=0. FIFO loads 6+2 (skipping 4),
        # so 2 boats depart in cycle 1 and the size-4 boat in cycle 2.
        arrivals = [Boat(0, 0, size=6), Boat(1, 0, size=4),
                    Boat(2, 0, size=2)]
        result = simulate("canal_fifo", arrivals)
        self.assertEqual(result["cycles"], 2)
        self.assertEqual(result["completed"], 3)
        # First cycle exits start tick 5: size-6 clears tick 10,
        # size-2 clears tick 12; second cycle starts tick 16.
        self.assertEqual(result["departures_per_tick"][10], 1)
        self.assertEqual(result["departures_per_tick"][12], 1)


class TestBaselinesSameMeanRate(unittest.TestCase):
    def test_long_run_rate_matches_lock(self):
        # 800-boat burst: empirical downstream rate over the window
        # approaches the shared mean rate 0.5 slots/tick for every
        # policy (token bucket finishes slightly early on its initial
        # burst of 8, hence the tolerance).
        arrivals = [Boat(i, 0) for i in range(800)]
        for policy in POLICIES:
            result = simulate(policy, arrivals)
            self.assertEqual(result["completed"], 800, policy)
            self.assertAlmostEqual(result["downstream_mean"], 0.5,
                                   delta=0.02, msg=policy)

    def test_token_bucket_bursts_leaky_and_canal_do_not(self):
        arrivals = SCENARIOS["burst"](42)
        self.assertEqual(
            simulate("token_bucket", arrivals)["downstream_peak"], 8)
        self.assertEqual(
            simulate("leaky_bucket", arrivals)["downstream_peak"], 1)
        self.assertEqual(
            simulate("canal_fifo", arrivals)["downstream_peak"], 1)

    def test_token_bucket_lower_latency_than_canal_on_burst(self):
        # Honest loss: smoothing costs latency vs the token bucket.
        arrivals = SCENARIOS["burst"](42)
        self.assertLess(simulate("token_bucket", arrivals)["latency_mean"],
                        simulate("canal_fifo", arrivals)["latency_mean"])


class TestFairness(unittest.TestCase):
    def test_fair_cuts_trickle_latency_on_hog(self):
        # Measured (seed 42): alpha 165.4 -> 15.0, beta 166.4 -> 16.0.
        arrivals = SCENARIOS["hog"](42)
        fifo = simulate("canal_fifo", arrivals)["tenant_latency_mean"]
        fair = simulate("canal_fair", arrivals)["tenant_latency_mean"]
        for tenant in ("alpha", "beta"):
            self.assertLess(fair[tenant], fifo[tenant] / 5, tenant)
        # The hog pays for it: its mean latency rises.
        self.assertGreater(fair["hog"], fifo["hog"])

    def test_jain_latency_burden_direction_is_measured_not_assumed(self):
        # Equal-latency Jain *falls* under canal_fair on hog because
        # trickle latency drops far below the hog's. Asserted as
        # measured so nobody "fixes" the metric by accident.
        arrivals = SCENARIOS["hog"](42)
        self.assertLess(simulate("canal_fair", arrivals)["jain_fairness"],
                        simulate("canal_fifo", arrivals)["jain_fairness"])


class TestMetricsFunction(unittest.TestCase):
    def test_metrics_directly(self):
        result = metrics([1.0, 2.0, 3.0], [0, 2, 1],
                         {"a": [1.0, 3.0], "b": [2.0]})
        self.assertEqual(result["latency_mean"], 2.0)
        self.assertEqual(result["latency_max"], 3.0)
        self.assertEqual(result["downstream_peak"], 2)
        self.assertAlmostEqual(result["downstream_mean"], 1.0)
        self.assertAlmostEqual(result["peak_to_mean"], 2.0)
        # Jain over 1+mean latency: a=3, b=3 -> perfectly equal.
        self.assertAlmostEqual(result["jain_fairness"], 1.0)

    def test_metrics_empty(self):
        result = metrics([], [])
        self.assertEqual(result["latency_p95"], 0.0)
        self.assertEqual(result["jain_fairness"], 1.0)


if __name__ == "__main__":
    unittest.main()
