"""Canal Lock Protocol -- core simulation (Slice A).

Rate limiting modelled as canal locks.  This is a *simulation only*:
boats are requests, chamber slots are burst capacity, a lock cycle is a
batching window, and the water budget is a per-cycle cost.  Nothing here
limits real traffic.

Departure model (the downstream smoothness story, stated explicitly)
---------------------------------------------------------------------
One chamber cycle starting at tick ``t`` (loading begins) is:

1. Upstream gates open / loading: ``gate_ticks``.  The lock-keeper loads
   boats from the waiting queue (policy decides which; see below).
2. Fill (level change): ``fill_ticks``.  Nobody departs.
3. Downstream gates open: ``gate_ticks``.
4. Metered exit: boats leave **single file, one chamber slot per tick**.
   A boat of ``size`` s occupies the exit channel for s ticks and is
   recorded as departing on the tick it fully clears.  A full chamber
   therefore releases its boats spread over ``chamber_capacity`` ticks
   (peak 1 boat/tick for size-1 boats, per chamber), *not* as one
   downstream burst.  This metering -- not the batching itself -- is
   what smooths downstream flow; batching alone would release the whole
   chamber in one tick, exactly like a token bucket spending its burst.
5. Empty / reset to upstream level: ``empty_ticks``, then the chamber
   can load again.

A full chamber's cycle is therefore

    cycle_ticks = gate + fill + gate + chamber_capacity + empty
                = 1 + 3 + 1 + 8 + 3 = 16 ticks   (defaults)

and its maximum mean downstream rate is

    mean_rate = chamber_capacity / cycle_ticks = 8 / 16 = 0.5 slots/tick.

Partial loads exit faster (fewer slots to meter out), so their cycle is
shorter, but they still pay the fixed gate+fill+gate+empty overhead and
the full ``water_per_cycle`` -- partial cycles waste water per boat.
The lock-keeper is greedy: a free chamber starts loading as soon as at
least one boat is waiting; there is no deliberate fill-wait timer.

Baselines (same mean rate, by construction)
-------------------------------------------
``token_bucket``: refill ``mean_rate`` tokens/tick, burst capacity
``chamber_capacity`` tokens, starts full, FIFO queue, a boat costs
``size`` tokens.  It may release a whole burst in one tick.
``leaky_bucket``: constant drain ``mean_rate`` slots/tick, FIFO queue
unbounded, a boat of ``size`` s takes ``s / mean_rate`` ticks to drain.
Both baselines thus have exactly the lock's maximum mean downstream
rate; only the release profile (and latency) differs.  Baselines are
continuous-time; the canal is tick-quantised (a boat arriving at tick
2.37 can first load at tick 3).  Latency is always departure - arrival.

Policies
--------
``canal_fifo``  Fill the chamber in arrival order, *skipping* a boat
                that does not fit the remaining slots (a later, smaller
                boat may still board).  Skipping packs the chamber but
                can repeatedly pass over large boats under load.
``canal_fair``  Round-robin across tenants: tenants are ordered by
                their earliest waiting boat; each round takes each
                tenant's earliest waiting boat that fits, until no
                waiting boat fits.  Exit order is selection order.
``token_bucket`` / ``leaky_bucket``  baselines above.

Drops
-----
A boat with ``size > chamber_capacity`` can never fit a chamber (nor a
token bucket whose burst is the capacity), so it is dropped explicitly
under every policy, for comparability.  If ``max_wait`` is set, a boat
whose projected departure would exceed ``arrival + max_wait`` is
dropped instead of served (checked at loading for the canal, at the
head of the queue for the baselines).  Otherwise queues are unbounded
and every boat eventually completes: completed + dropped == arrivals.

Metrics
-------
``downstream_*`` / ``peak_to_mean`` are computed over
``departures_per_tick``: boat counts per tick from tick 0 through the
last departure tick inclusive (leading zero ticks included, so the mean
is over the whole observation window).  ``jain_fairness`` is Jain's
index over per-tenant ``1 + mean latency`` (the +1 tick baseline stops
near-zero latencies from dominating the index; equal latency burden
-> 1.0; single tenant or no completions -> 1.0).
``tenant_latency_mean`` carries the per-tenant means themselves.
Note the honest limitation:
under unequal demand, equal latency is not the goal -- a fair
lock-keeper deliberately gives trickle tenants *lower* latency than a
flooding tenant, which can lower this index even while trickle latency
improves.  Read it alongside per-tenant latency, not alone.
``water_per_boat`` is total water spent / completed boats for canal
policies, ``None`` for baselines or when nothing completed.
``cycles`` counts chamber cycles (0 for baselines).

Deterministic: no randomness inside ``simulate`` (``seed`` is accepted
for interface symmetry with scenarios and does not affect the result);
scenario generators are deterministic per seed.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

__all__ = [
    "Boat",
    "LockConfig",
    "POLICIES",
    "SCENARIOS",
    "metrics",
    "run_scenario",
    "simulate",
]

POLICIES = ("canal_fifo", "canal_fair", "token_bucket", "leaky_bucket")


@dataclass(frozen=True)
class Boat:
    """One request. ``size`` = chamber slots occupied (>= 1)."""

    id: object
    arrival: float
    tenant: str = "default"
    size: int = 1

    def __post_init__(self):
        if not isinstance(self.size, int) or isinstance(self.size, bool) \
                or self.size < 1:
            raise ValueError("Boat.size must be an int >= 1")
        if not math.isfinite(self.arrival) or self.arrival < 0:
            raise ValueError("Boat.arrival must be finite and >= 0")


@dataclass(frozen=True)
class LockConfig:
    chamber_capacity: int = 8
    fill_ticks: int = 3
    empty_ticks: int = 3
    gate_ticks: int = 1
    water_per_cycle: float = 100
    chambers: int = 1
    max_wait: float | None = None

    def __post_init__(self):
        for name in ("chamber_capacity", "fill_ticks", "empty_ticks",
                     "gate_ticks", "chambers"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) \
                    or value <= 0:
                raise ValueError(f"LockConfig.{name} must be a positive int")
        if not math.isfinite(self.water_per_cycle) \
                or self.water_per_cycle <= 0:
            raise ValueError("LockConfig.water_per_cycle must be positive")
        if self.max_wait is not None and (
                not math.isfinite(self.max_wait) or self.max_wait <= 0):
            raise ValueError("LockConfig.max_wait must be positive or None")

    @property
    def cycle_ticks(self) -> int:
        """Ticks for one *full* chamber cycle, metered exit included."""
        return (self.gate_ticks + self.fill_ticks + self.gate_ticks
                + self.chamber_capacity + self.empty_ticks)

    @property
    def mean_rate(self) -> float:
        """Maximum mean downstream rate, slots per tick.

        chamber_capacity / cycle_ticks -- the rate both baselines use.
        """
        return self.chamber_capacity / self.cycle_ticks


# ---------------------------------------------------------------- metrics

def _jain(values):
    """Jain's fairness index; 1.0 for <=1 value or all-zero values."""
    if len(values) <= 1:
        return 1.0
    total = sum(values)
    squares = sum(v * v for v in values)
    if squares == 0:
        return 1.0
    return (total * total) / (len(values) * squares)


def metrics(latencies, departures_per_tick, tenant_latencies=None):
    """Latency / downstream / fairness summary.

    ``latencies``: per-completed-boat latencies.
    ``departures_per_tick``: boat counts per tick (index = tick).
    ``tenant_latencies``: optional {tenant: [latencies]} for Jain.
    """
    latencies = list(latencies)
    per_tick = list(departures_per_tick)
    if latencies:
        ordered = sorted(latencies)
        # Nearest-rank p95.
        rank = max(1, math.ceil(0.95 * len(ordered)))
        latency_mean = sum(ordered) / len(ordered)
        latency_p95 = ordered[rank - 1]
        latency_max = ordered[-1]
    else:
        latency_mean = latency_p95 = latency_max = 0.0
    if per_tick:
        peak = max(per_tick)
        mean = sum(per_tick) / len(per_tick)
        variance = sum((c - mean) ** 2 for c in per_tick) / len(per_tick)
    else:
        peak, mean, variance = 0, 0.0, 0.0
    if tenant_latencies:
        tenant_means = [1.0 + sum(v) / len(v)
                        for v in tenant_latencies.values() if v]
    else:
        tenant_means = []
    return {
        "latency_mean": float(latency_mean),
        "latency_p95": float(latency_p95),
        "latency_max": float(latency_max),
        "downstream_peak": int(peak),
        "downstream_mean": float(mean),
        "peak_to_mean": float(peak / mean) if mean > 0 else 0.0,
        "downstream_variance": float(variance),
        "jain_fairness": float(_jain(tenant_means)),
    }


def _summarise(policy, arrivals, records, dropped, config, cycles):
    """records: list of (departure_tick, boat). Build the result dict."""
    latencies = [dep - boat.arrival for dep, boat in records]
    tenant_latencies = {}
    for (dep, boat), latency in zip(records, latencies):
        tenant_latencies.setdefault(boat.tenant, []).append(latency)
    if records:
        last = max(math.floor(dep) for dep, _ in records)
        per_tick = [0] * (last + 1)
        for dep, _ in records:
            per_tick[math.floor(dep)] += 1
    else:
        per_tick = []
    result = {
        "policy": policy,
        "completed": len(records),
        "dropped": dropped,
        "cycles": cycles,
        "water_per_boat": None,
        "departures_per_tick": per_tick,
        "tenant_latency_mean": {
            tenant: sum(v) / len(v)
            for tenant, v in sorted(tenant_latencies.items())},
    }
    result.update(metrics(latencies, per_tick, tenant_latencies))
    if policy.startswith("canal") and records:
        result["water_per_boat"] = (
            cycles * config.water_per_cycle / len(records))
    # Conservation is an invariant, not a hope.
    assert result["completed"] + result["dropped"] == len(arrivals)
    return result


# ------------------------------------------------------------------ canal

def _select_fifo(queue, capacity):
    """Arrival order, skipping boats that do not fit remaining slots."""
    load, remaining = [], capacity
    for boat in queue:
        if boat.size <= remaining:
            load.append(boat)
            remaining -= boat.size
    return load


def _select_fair(queue, capacity):
    """Round-robin across tenants (order = earliest waiting boat)."""
    tenants = []
    for boat in queue:
        if boat.tenant not in tenants:
            tenants.append(boat.tenant)
    load, chosen, remaining = [], set(), capacity
    progressed = True
    while progressed:
        progressed = False
        for tenant in tenants:
            for boat in queue:
                if id(boat) in chosen or boat.tenant != tenant:
                    continue
                if boat.size <= remaining:
                    load.append(boat)
                    chosen.add(id(boat))
                    remaining -= boat.size
                    progressed = True
                break  # only this tenant's earliest unchosen boat/round
    return load


def _simulate_canal(policy, arrivals, config):
    # Stable arrival order; original index breaks ties deterministically.
    pending = [boat for _, boat in sorted(
        enumerate(arrivals), key=lambda p: (p[1].arrival, p[0]))]
    select = _select_fifo if policy == "canal_fifo" else _select_fair
    queue = []                       # arrived, waiting to load
    chamber_free = [0] * config.chambers
    records, dropped, cycles = [], 0, 0
    idx, time = 0, 0

    while idx < len(pending) or queue:
        # Admit boats available by this tick (arrivals quantise up).
        while idx < len(pending) \
                and math.ceil(pending[idx].arrival) <= time:
            boat = pending[idx]
            idx += 1
            if boat.size > config.chamber_capacity:
                dropped += 1         # can never fit: explicit drop
            else:
                queue.append(boat)

        assigned = False
        for chamber in range(config.chambers):
            if chamber_free[chamber] > time or not queue:
                continue
            load = select(queue, config.chamber_capacity)
            assert sum(b.size for b in load) <= config.chamber_capacity
            if not load:
                continue
            exit_start = time + config.gate_ticks + config.fill_ticks \
                + config.gate_ticks
            kept, slots = [], 0
            for boat in load:
                departure = exit_start + slots + boat.size - 1
                if config.max_wait is not None \
                        and departure - boat.arrival > config.max_wait:
                    dropped += 1     # would depart too late: drop
                    continue
                kept.append((departure, boat))
                slots += boat.size
            load_ids = {id(b) for b in load}
            queue = [b for b in queue if id(b) not in load_ids]
            assigned = True
            if kept:
                cycles += 1
                records.extend(kept)
                chamber_free[chamber] = exit_start + slots \
                    + config.empty_ticks
            # If every selected boat was max_wait-dropped the chamber
            # stays free and no cycle/water is spent.

        if idx >= len(pending) and not queue:
            break
        if assigned and queue and any(f <= time for f in chamber_free):
            continue                 # another free chamber / reload
        # Advance to the next event: next arrival or a chamber freeing.
        # (Queue nonempty + a free chamber always assigns above, since
        # oversize boats are dropped on admission and the head fits.)
        candidates = [f for f in chamber_free if f > time]
        if idx < len(pending):
            candidates.append(math.ceil(pending[idx].arrival))
        future = [c for c in candidates if c > time]
        assert future, "canal simulation made no progress"
        time = min(future)
    return _summarise(policy, arrivals, records, dropped, config, cycles)


# --------------------------------------------------------------- baselines

def _ordered(arrivals):
    return [boat for _, boat in sorted(
        enumerate(arrivals), key=lambda p: (p[1].arrival, p[0]))]


def _simulate_token_bucket(arrivals, config):
    rate, burst = config.mean_rate, float(config.chamber_capacity)
    tokens, last, head_ready = burst, None, None
    records, dropped = [], 0
    for boat in _ordered(arrivals):
        if boat.size > config.chamber_capacity:
            dropped += 1
            continue
        start = boat.arrival if head_ready is None \
            else max(head_ready, boat.arrival)
        if last is None:
            last = start
        tokens = min(burst, tokens + rate * (start - last))
        last = start
        if tokens >= boat.size:
            departure, spent = start, boat.size
        else:
            departure = start + (boat.size - tokens) / rate
            spent = boat.size    # tokens refill to exactly size by then
        if config.max_wait is not None \
                and departure - boat.arrival > config.max_wait:
            dropped += 1         # tokens/time not consumed by a drop
            continue
        tokens = min(burst, tokens + rate * (departure - last)) - spent
        last = departure
        head_ready = departure
        records.append((departure, boat))
    return _summarise("token_bucket", arrivals, records, dropped,
                      config, cycles=0)


def _simulate_leaky_bucket(arrivals, config):
    rate = config.mean_rate
    server_free = None
    records, dropped = [], 0
    for boat in _ordered(arrivals):
        if boat.size > config.chamber_capacity:
            dropped += 1
            continue
        start = boat.arrival if server_free is None \
            else max(server_free, boat.arrival)
        departure = start + boat.size / rate
        if config.max_wait is not None \
                and departure - boat.arrival > config.max_wait:
            dropped += 1         # drain time not consumed by a drop
            continue
        server_free = departure
        records.append((departure, boat))
    return _summarise("leaky_bucket", arrivals, records, dropped,
                      config, cycles=0)


# ------------------------------------------------------------------- API

def simulate(policy, arrivals, config=None, seed=42):
    """Simulate one policy over ``arrivals`` (list[Boat]) -> metrics dict.

    ``seed`` is accepted for symmetry with scenarios; the simulation
    itself contains no randomness, so results are deterministic.
    """
    if policy not in POLICIES:
        raise ValueError(f"unknown policy {policy!r}; expected {POLICIES}")
    config = config if config is not None else LockConfig()
    arrivals = list(arrivals)
    if policy.startswith("canal"):
        return _simulate_canal(policy, arrivals, config)
    if policy == "token_bucket":
        return _simulate_token_bucket(arrivals, config)
    return _simulate_leaky_bucket(arrivals, config)


# --------------------------------------------------------------- scenarios
# Each scenario: callable(seed) -> list[Boat], deterministic per seed.
# Offered load is calibrated against the default mean rate 0.5 slots/tick.

def _steady(seed):
    """Poisson-ish arrivals, mean 0.4/tick (< 0.5 service rate)."""
    rng = random.Random(seed)
    boats, t = [], 0.0
    tenants = ("alpha", "beta", "gamma")
    for i in range(120):
        t += -math.log(1.0 - rng.random()) * 2.5   # Exp(mean 2.5)
        boats.append(Boat(i, t, tenant=tenants[i % 3]))
    return boats


def _burst(seed):
    """80 boats arrive in the same tick."""
    tenants = ("alpha", "beta", "gamma", "delta")
    return [Boat(i, 0, tenant=tenants[i % 4]) for i in range(80)]


def _periodic_bursts(seed):
    """6 bursts of 24 boats, one every 60 ticks."""
    tenants = ("alpha", "beta", "gamma")
    boats = []
    for burst in range(6):
        for j in range(24):
            i = burst * 24 + j
            boats.append(Boat(i, burst * 60, tenant=tenants[i % 3]))
    return boats


def _hog(seed):
    """One tenant floods 120 boats at t=0; two trickle 10 each."""
    boats = [Boat(i, 0, tenant="hog") for i in range(120)]
    next_id = 120
    for tenant in ("alpha", "beta"):
        for k in range(10):
            boats.append(Boat(next_id, 5 + 20 * k, tenant=tenant))
            next_id += 1
    return boats


def _mixed_sizes(seed):
    """Sizes 1-4, one boat every 5 ticks (mean slot load < 0.5/tick)."""
    rng = random.Random(seed)
    tenants = ("alpha", "beta", "gamma")
    boats = []
    for i in range(90):
        r = rng.random()
        size = 1 if r < 0.4 else 2 if r < 0.7 else 3 if r < 0.9 else 4
        boats.append(Boat(i, i * 5, tenant=tenants[i % 3], size=size))
    return boats


SCENARIOS = {
    "steady": _steady,
    "burst": _burst,
    "periodic_bursts": _periodic_bursts,
    "hog": _hog,
    "mixed_sizes": _mixed_sizes,
}


def run_scenario(name, seed=42, config=None):
    """Run every policy over one scenario -> {policy: metrics dict}."""
    if name not in SCENARIOS:
        raise ValueError(
            f"unknown scenario {name!r}; expected {sorted(SCENARIOS)}")
    arrivals = SCENARIOS[name](seed)
    return {policy: simulate(policy, arrivals, config, seed=seed)
            for policy in POLICIES}
