# Canal Lock Protocol

Rate limiting as canal locks: chambers fill and empty, boats (requests)
batch through level changes, a water budget is spent per cycle, and a
lock-keeper schedules who enters. Bursts are smoothed downstream — at
latency cost.

**Live demo:** https://geltraxgt.github.io/canal-lock-protocol/
**Spec:** [SPEC.md](SPEC.md) · **Contract:** [CONTRACT.md](CONTRACT.md)
Crazy slate 6 · MIT · simulation only, labelled everywhere.

![Demo](docs/screenshots/demo.png)
![Locks cycling](docs/screenshots/locks.gif)

## How it works

One chamber cycle: upstream gates open and the keeper loads up to
`chamber_capacity` (8) slots → fill/level change (3 ticks, pure latency) →
downstream gates open → **metered exit, one slot per tick** (single file;
a size-s boat occupies the exit s ticks) → empty/reset (3 ticks).
A full cycle is 16 ticks, so maximum mean downstream rate is
8/16 = **0.5 slots/tick**, and every cycle spends a fixed 100 water units
regardless of load — a half-empty chamber wastes water per boat.

The honest mechanism note: **metering, not batching, is the smoothing.**
Batching alone would release the whole chamber in one tick, exactly like a
token bucket spending its burst allowance.

Policies: `canal_fifo` (arrival order, skip-fit packing), `canal_fair`
(round-robin across tenants), plus `token_bucket` and `leaky_bucket`
baselines at **exactly the same mean rate** (token refill 0.5/tick, burst
8; leaky drain 0.5 slots/tick), so only the release profile differs.

## Benchmark (real run, `bench/results.json`, seeds 42–46, means)

| scenario | policy | mean latency | p95 | downstream peak | peak/mean | Jain | water/boat |
|---|---|---:|---:|---:|---:|---:|---:|
| burst | canal_fifo | 80.5 | 152 | **1** | **1.96** | 1.000 | 12.5 |
| burst | token_bucket | **65.7** | 136 | 8 | 14.50 | 0.999 | — |
| burst | leaky_bucket | 81.0 | 152 | 1 | 2.01 | 0.999 | — |
| periodic_bursts | canal_fifo | 24.5 | 43 | **1** | **2.40** | 0.996 | 12.5 |
| periodic_bursts | token_bucket | **11.3** | 30 | 8 | 18.50 | 0.992 | — |
| periodic_bursts | leaky_bucket | 25.0 | 46 | 1 | 2.42 | 0.996 | — |
| steady | canal_fifo | 15.8 | 22.6 | 1 | 2.56 | 1.000 | 19.5 |
| steady | token_bucket | **0.4** | 1.5 | 3 | 7.28 | 1.000 | — |
| steady | leaky_bucket | **6.4** | 13.3 | 1 | 2.47 | 0.999 | — |
| hog | canal_fifo | 127.0 | 231 | 1 | 2.01 | 0.980 | 12.9 |
| hog | canal_fair | 127.0 | 265 | 1 | 2.01 | 0.488 | 12.9 |
| hog | token_bucket | **111.8** | 214 | 8 | 15.14 | 0.977 | — |
| mixed_sizes | canal_fifo | 13.5 | 19.4 | 1 | 5.11 | 0.999 | 40.4 |
| mixed_sizes | token_bucket | **0.01** | 0 | 1 | 4.96 | 1.000 | — |
| mixed_sizes | leaky_bucket | 4.8 | 10.2 | 1 | 5.02 | 0.999 | — |

### Honest reading

- **Vs token bucket, the canal trades latency for peak**: downstream peak
  1 vs 8 boats/tick and peak-to-mean ~2 vs ~15–18 under bursts, paid for
  with higher mean latency everywhere (80.5 vs 65.7 burst; 24.5 vs 11.3
  periodic).
- **Vs leaky bucket, the canal roughly ties** on smoothness and latency
  (burst 80.5 vs 81.0, peak 1 both). A leaky bucket is metering without
  the chamber; the canal's actual edge is what the chamber adds: tenant
  scheduling by the lock-keeper and a water budget pricing batching
  itself. If you don't need those, use the leaky bucket.
- **On sparse/steady traffic smoothing buys nothing**: steady latency
  15.8 vs token 0.4, and water per boat degrades to 19.5 (40.4 with mixed
  sizes) as chambers cycle part-full. The greedy keeper cycles as soon as
  a boat waits; a fill-wait timer would trade latency for water.
- **Fairness is subtle**: under `hog`, `canal_fair` cuts trickle-tenant
  latency roughly tenfold (~165 → ~15 ticks, seed 42) while the Jain
  index over `1 + mean latency` *falls* 0.980 → 0.488 — under unequal
  demand equal latency is not the goal. Read Jain alongside per-tenant
  latency (`tenant_latency_mean`), never alone. Overall mean latency is
  unchanged (127.0 both); fairness redistributes waiting, it doesn't
  remove it.

## Run it

```bash
./bin/canal demo          # burst scenario table
./bin/canal sim hog       # one scenario, all policies
./bin/canal bench         # regenerate bench/results.json (5 seeds)
python3 -m unittest discover -s tests -v
```

Exit codes: 0 ok, 2 refusal (core absent — bench never fabricates
results), 1 usage/runtime error.

## Honest limits

Simulation only: tick-quantised canal vs continuous-time baselines,
synthetic seeded arrivals, chosen-not-fitted constants, single chamber by
default, unbounded upstream queue unless `max_wait` drops, tenant identity
trusted (Sybil tenants defeat `canal_fair` — see SPEC abuse section),
size trusted. Nothing here limits real traffic. The demo is a labelled
in-browser toy mirroring the rules (its cycle arithmetic differs slightly);
benchmark numbers above are authoritative.

## Future work

Fill-wait timer (latency vs water), phase-staggered parallel chambers,
water budget per window as hard rate cap, signed tenant identity, second
implementation against SPEC.
