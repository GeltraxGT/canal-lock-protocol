# CONTRACT — Canal Lock Protocol (binding)

Rate limiting as canal locks: chambers fill/empty, boats (requests) batch
through level changes, a water budget is spent per cycle, a lock-keeper
schedules who enters. Bursts are smoothed downstream at latency cost.
Simulation only, labelled everywhere. Python stdlib only. MIT.

Owner confirmation: "I confirm you may go ahead in all ten crazy-slate-6 clones despite the execution-risk check: write and run code, PRs, merge, benchmarks, deploy Pages" (2026-12-13).

## Slice A — core (`canallock/`, tests) — clone ~/workspace/canal-lock-protocol-a
- `canallock/__init__.py` exports: `Boat`, `LockConfig`, `simulate`,
  `run_scenario`, `SCENARIOS`, `metrics`.
- `Boat(id, arrival, tenant="default", size=1)` dataclass; size = chamber
  slots occupied (>=1).
- `LockConfig(chamber_capacity=8, fill_ticks=3, empty_ticks=3, gate_ticks=1,
  water_per_cycle=100, chambers=1, max_wait=None)` — validate positives.
  One cycle: gates open (gate_ticks) -> fill -> gates open downstream ->
  boats depart downstream spread over gate_ticks..fill? Departure model is
  slice A's choice but MUST be documented in code + SPEC handoff notes in PR:
  downstream release profile per tick is the smoothness story, so define it
  explicitly (e.g. all depart in one tick = downstream burst, or metered
  exit one per tick). Choose a defensible model and state it.
- Policies for `simulate(policy, arrivals, config, seed=...)`:
  - `"canal_fifo"`: lock-keeper fills chamber FIFO (skip boats that don't fit? document).
  - `"canal_fair"`: round-robin across tenants when filling chamber.
  - `"token_bucket"`: baseline, rate = chamber_capacity/cycle_ticks per tick, burst = chamber_capacity.
  - `"leaky_bucket"`: baseline, constant drain same mean rate, queue unbounded.
  Baselines must have the SAME mean downstream rate as the lock so comparison is fair; document the arithmetic.
- `simulate(...) -> dict` with keys: `policy`, `completed`, `dropped`,
  `latency_mean`, `latency_p95`, `latency_max`, `downstream_peak`,
  `downstream_mean`, `peak_to_mean`, `downstream_variance`, `jain_fairness`
  (per-tenant mean latency or throughput — document), `water_per_boat`
  (canal only, else None), `cycles`, `departures_per_tick` (list).
- `SCENARIOS`: dict name -> callable(seed) -> list[Boat]. At least:
  `steady`, `burst` (large instantaneous burst), `periodic_bursts`,
  `hog` (one tenant floods, others trickle), `mixed_sizes`.
- `run_scenario(name, seed=42) -> dict` policy -> metrics dict above.
- Deterministic per seed. Tests: conservation (completed+dropped=len),
  capacity never exceeded, water accounting, fairness policy beats FIFO on
  hog Jain or latency for trickle tenants (assert direction only if true —
  measure first), baselines same mean rate, empty input, oversize boat
  dropped or handled explicitly (document), determinism.

## Slice B — SPEC + bench + CLI — clone ~/workspace/canal-lock-protocol-b
- `SPEC.md` RFC-style (explicitly not IETF): chamber cycle, water budget,
  lock-keeper scheduling, fairness, equivalence to token/leaky bucket mean
  rates, when batching helps/hurts, abuse (tenant flooding, size lying,
  chamber hogging), honest limits.
- `bench/bench.py`: runs all scenarios x policies x >=5 seeds via core,
  writes `bench/results.json`; refuses (exit 2, no fabricated file) if core absent.
- `bin/canal` CLI: `demo|bench|sim <scenario>` exit 0/2/1, executable bit.
- Tests for CLI exit codes / bench refusal path where feasible without core.

## Slice C — demo (`web/`, root `index.html` redirect) — clone ~/workspace/canal-lock-protocol-c
- Self-contained demo, zero external resources: canal cross-section, chamber
  filling/emptying, boats batching through, downstream flow graph comparing
  canal vs token bucket smoothness, burst button, tenant colours + labels in
  words (not colour alone), counters, honest "in-browser simulation" label,
  loading state, keyboard + reduced-motion support.
- Tests: static checks (files exist, no external URLs, label present).

## Integration (coordinator)
Real benchmark numbers in README (honest losses included), screenshots/GIF
headless Chromium unique port + ffmpeg, fresh-clone verification, CI green
3.10+3.12, Pages 200, exec-bit fix if API push drops it.
