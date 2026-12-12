# Canal Lock Protocol — Specification

```
Document:      Canal Lock Protocol, experimental simulation specification
Status:       Experimental. Simulation only.
Category:      Informational (in the loose, non-IETF sense — see below)
```

> **This is not an IETF RFC.** It borrows the *shape* of an RFC — abstract,
> terminology, normative-sounding sections, security considerations — because
> that shape is a good way to specify a protocol precisely. It has not been
> through any standards process, claims no IETF status, requests no IANA
> action, and defines no wire format. Nothing here should be deployed as a
> production rate limiter. It is a **simulation**: a discrete-tick model of
> rate limiting as a canal lock, built to make the trade-offs of batching
> admission visible and measurable.

## Abstract

A canal lock moves boats between two water levels in batches. Boats wait
upstream, a lock-keeper admits a chamber-full, the gates close, the chamber
fills (or empties) to the downstream level, the downstream gates open, and
the batch departs. Each cycle spends a fixed *water budget* regardless of
how full the chamber was.

The Canal Lock Protocol applies that shape to rate limiting. Requests are
boats. Admission is not continuous; it happens only at gate openings, in
batches bounded by chamber capacity. A burst arriving upstream is therefore
released downstream as a sequence of bounded batches rather than as one
unbounded spike — bursts are smoothed downstream, at a latency cost paid by
every boat that waits for a cycle. A lock-keeper policy decides which boats
enter each chamber, which is where fairness between tenants is won or lost.

This document specifies the model, the cycle, the water budget, the
scheduling policies, the arithmetic that makes comparison with token-bucket
and leaky-bucket baselines fair, the conditions under which batching helps
or hurts, abuse cases, and the honest limits of the whole exercise.

## 1. Introduction

Continuous rate limiters (token bucket, leaky bucket) admit requests one at
a time as budget allows. That is usually the right shape. But some
downstreams are *batch-shaped*: they pay a fixed cost per batch (connection
setup, a database transaction, a GPU kernel launch, a lock cycle's worth of
water) and a small marginal cost per item inside the batch. For those
downstreams, admitting requests in deliberate batches can be cheaper than
admitting the same mean rate as a trickle — and the price is queueing delay
while a batch assembles and cycles.

The canal lock is a clean model of that trade:

- **Bounded downstream bursts.** No cycle releases more than one
  chamber-full, so downstream peak is capped by chamber capacity no matter
  how violent the upstream burst was.
- **Quantised admission.** Boats enter only when gates open. Arrival time
  within a cycle does not buy earlier departure; everyone in a chamber
  leaves together.
- **Fixed cost per cycle.** Water is spent per cycle, not per boat, so a
  half-empty chamber wastes budget. Full chambers are efficient; waiting
  for a full chamber costs latency. That tension is the protocol.
- **A scheduler with a face.** The lock-keeper chooses who boards. FIFO is
  simple and lets a flooding tenant fill every chamber; round-robin across
  tenants is fairer and can waste slots. The policy is explicit and
  measurable, not buried in queue behaviour.

## 2. Terminology

The key words **MUST**, **MUST NOT**, **SHOULD**, and **MAY** in this
document are used in their ordinary English sense with RFC-flavoured
emphasis. Since this is not an IETF document, they create no conformance
obligations for anyone; they mark which choices an implementation of *this
simulation* must make explicitly rather than accidentally.

- **Boat** — one request. A boat has an arrival tick, a tenant, and a
  **size**: the number of chamber slots it occupies (size ≥ 1). Size models
  requests with unequal downstream cost.
- **Tenant** — the identity a boat belongs to. Fairness is measured and
  scheduled per tenant.
- **Chamber** — the lock basin. It holds at most `chamber_capacity` slots
  of boats per cycle. A configuration MAY run several chambers in parallel.
- **Cycle** — one full lock operation: load, fill, unload, reset (§3).
- **Water** — the fixed budget spent per cycle (`water_per_cycle`),
  independent of load. Water models any fixed per-batch cost.
- **Lock-keeper** — the scheduling policy that selects which waiting boats
  board each cycle (§5).
- **Upstream / downstream** — before / after the lock. Upstream is where
  bursts arrive; downstream is what the lock protects.
- **Tick** — the discrete time unit of the simulation. All durations
  (gate, fill, empty) are whole ticks; latencies are measured in ticks.

Reference configuration (defaults; every value is a parameter, none is
sacred):

| Parameter          | Default | Meaning                                   |
|--------------------|---------|-------------------------------------------|
| `chamber_capacity` | 8       | slots per chamber per cycle               |
| `fill_ticks`       | 3       | ticks to raise chamber to downstream level|
| `empty_ticks`      | 3       | ticks to return chamber to upstream level |
| `gate_ticks`       | 1       | ticks gates stay open for loading/unloading |
| `water_per_cycle`  | 100     | water units spent per cycle               |
| `chambers`         | 1       | parallel chambers                         |
| `max_wait`         | none    | optional deadline; boats waiting longer are dropped |

## 3. The chamber cycle

One chamber repeats a four-phase cycle:

1. **Load** (`gate_ticks`). Upstream gates open. The lock-keeper admits
   waiting boats up to `chamber_capacity` slots (§5). Boats that do not
   board keep waiting upstream.
2. **Fill** (`fill_ticks`). Gates closed. The chamber level changes to the
   downstream level. Nobody boards or leaves. This is pure latency, paid
   by every boat in the chamber, and it is what the water buys.
3. **Unload** (`gate_ticks`) then **metered exit**: downstream gates open
   and boats leave single file, one chamber slot per tick (a size-s boat
   occupies the exit s ticks, departing when it clears).
4. **Reset / empty** (`empty_ticks`). The empty chamber returns to the
   upstream level so the next batch can load. No boats are involved; this
   phase is the lock's refractory period and is why mean throughput is
   capacity divided by the *whole* cycle, not by the fill time alone.

With the reference configuration one cycle takes

```
cycle_ticks = gate + fill + gate + chamber_capacity + empty
            = 1 + 3 + 1 + 8 + 3 = 16 ticks   (full chamber)
```

and the maximum sustained downstream rate of one chamber is

```
mean_rate = chamber_capacity / cycle_ticks = 8 / 16 = 0.5 slots per tick
```

multiplied by the number of parallel chambers. This mean rate is the
anchor for every fair comparison in §7.

### 3.1 Downstream release profile (declared: metered)

How the batch leaves during unload decides the downstream smoothness story,
so an implementation MUST declare its profile explicitly:

- **Batch release** — the whole chamber departs within the unload gate
  phase. Downstream peak per tick can reach `chamber_capacity`. The burst
  is bounded and periodic, but it is still a burst: peak-to-mean ratio is
  roughly `cycle_ticks` at full load.
- **Metered release** — boats exit spread over several ticks (e.g. one
  slot per tick). Downstream peak falls toward the mean rate, approaching
  leaky-bucket smoothness, but if metering extends the cycle, `cycle_ticks`
  grows and the mean rate in §7 MUST be recomputed with the longer cycle.
  Smoothness bought by lengthening the cycle is not free; it is a lower
  mean rate wearing a costume.

**The reference implementation declares metered release** (one slot per
tick, metering included in `cycle_ticks` above; partial loads exit sooner
but pay full overhead and water). Either profile is defensible in general.
An undeclared profile is not, because
"canal locks smooth bursts" is true relative to an unbounded upstream
spike under both profiles, true relative to a token bucket only under
metering, and false relative to a leaky bucket under batch release. The
benchmark reports `downstream_peak`, `peak_to_mean`, and
`downstream_variance` precisely so this claim is checked, not asserted.

### 3.2 Empty and partial cycles

A cycle with no boats aboard SHOULD NOT run and MUST NOT spend water:
cycling an empty chamber is pure waste, and in a real canal it is also
rude. A *partial* cycle — chamber not full — is the interesting case. The
keeper may wait for more boats (better water efficiency, worse latency for
those already waiting) or cycle now (better latency, water spent on a
half-empty chamber). The reference model cycles when boats are waiting
rather than holding them for a fuller chamber, unless a `max_wait`
deadline forces the question; whichever rule an implementation uses, it
MUST be documented, because it moves both latency and `water_per_boat`.

### 3.3 Parallel chambers

Multiple chambers multiply mean rate and water spend linearly. If chambers
run in phase, their batches land downstream simultaneously and peaks add;
staggering chamber phases by `cycle_ticks / chambers` spreads departures
and lowers peak at no throughput cost. Phase staggering is the cheapest
smoothness available to this protocol and SHOULD be preferred over
metered release when chambers > 1. (Whether the reference implementation
staggers is an implementation choice to document; the model permits it.)

## 4. The water budget

Water is spent per cycle, fixed, regardless of load:

```
water_per_boat = water_per_cycle * cycles / completed_boats
```

Consequences:

- A full chamber of 8 spends 100/8 = **12.5 water per boat** at reference
  settings. A chamber carrying one boat spends **100 per boat**. Water
  efficiency is therefore a direct measure of batching efficiency, and it
  degrades exactly when load is low or boats are large.
- A water budget over a time window is a hard cap on cycles in that
  window, hence a hard cap on mean downstream rate, independent of queue
  length. Flooding upstream cannot spend water faster than cycles run.
- Water gives the keeper a reason to prefer full chambers and gives the
  operator a knob (`water_per_cycle`, or a budget per window) that token
  buckets do not have: a price on *batching itself*, separate from the
  price on throughput.

Baselines have no water; `water_per_boat` is reported for canal policies
only and is null otherwise. Comparing a canal policy's water against a
baseline's absence of water is a category error the benchmark refuses to
make silently.

## 5. Lock-keeper scheduling

The keeper selects boats for each loading phase from the upstream queue.
Two canal policies are defined, plus two baselines (§7):

### 5.1 `canal_fifo`

Fill the chamber in arrival order. Simple, predictable, and — under a
flooding tenant — a mechanism for that tenant to occupy every chamber
while trickle tenants wait behind a queue they did not create.

Declared sub-choice: **skip-fit** — when the next boat in line does not fit
in the chamber's remaining slots, does the keeper **skip** it and board
smaller boats behind it (better packing, possible starvation of large
boats), or **stop** at the head of the line (strict order, wasted slots,
head-of-line blocking)? There is no universally right answer; there is
only a declared one.

### 5.2 `canal_fair`

Round-robin across tenants when filling the chamber: cycle through tenants
with waiting boats, taking one boat (or one slot's worth) from each in
turn, until the chamber is full or no tenant has a boat that fits. A
flooding tenant still gets its share of every chamber, but it cannot take
the whole chamber while other tenants wait. The cost is packing
efficiency: strict rotation can leave slots unused that FIFO would have
filled, and it can board a just-arrived boat ahead of a long-waiting one
from the flooding tenant. Fairness and utilisation trade against each
other here in the open.

### 5.3 Deadlines, drops, and oversize boats

- If `max_wait` is set, a boat still upstream after that many ticks is
  **dropped** and counted as such. Drops are how the lock sheds load it
  cannot serve in time; silently queueing forever is not a policy.
- A boat whose size exceeds `chamber_capacity` can never board. It MUST be
  rejected/dropped explicitly and counted, never left to deadlock the
  queue or silently split (splitting a request is a different protocol).
- Conservation MUST hold in every run: `completed + dropped = arrivals`.
  A simulation that loses boats is wrong, however pretty its graphs.

## 6. Fairness measurement

Fairness is reported as Jain's fairness index over tenants:

```
J = (sum x_i)^2 / (n * sum x_i^2)        J in [1/n, 1], 1 = perfectly equal
```

Declared basis: `x_i = 1 + per-tenant mean latency` (equal latency burden
→ 1.0). In general an implementation MUST declare what `x_i` is — per-tenant mean latency
(lower is better, equality means equal suffering) or per-tenant throughput
(higher is better, equality means equal service) — because the two can
rank policies differently, especially when tenants offer unequal load.
Equal throughput for a tenant that sent 10 boats and one that sent 10,000
is not obviously "fair"; equal latency is not obviously fair either. The
index measures equality of the declared quantity, nothing more.

The `hog` scenario (one tenant floods, others trickle) exists to make this
concrete, and the measured result is subtle: `canal_fair` cuts trickle
latency roughly tenfold (seed 42: ~165 → ~15 ticks) while the Jain index
*falls* (0.980 → 0.488), because under unequal demand equal latency is not
the goal — fair deliberately gives trickle tenants lower latency than the
flooding tenant. Read Jain alongside per-tenant latency, never alone.

## 7. Equivalence with token and leaky buckets

Comparisons are only meaningful at equal mean downstream rate. All four
policies therefore share the mean rate derived in §3:

```
r = chambers * chamber_capacity / cycle_ticks      (slots per tick)
```

- **`token_bucket`** — tokens accrue at rate `r`, bucket capacity
  `chamber_capacity` (one chamber-full of burst). A boat departs when
  tokens ≥ its size. This baseline can release a chamber-sized burst
  instantly, like batch release, but then trickles at rate `r` rather
  than waiting for a whole cycle; it also admits a lone boat immediately
  instead of making it wait for gates.
- **`leaky_bucket`** — a queue draining at constant rate `r`. Downstream
  peak ≈ `r` per tick: the smoothest possible release at this mean rate,
  and the latency benchmark the canal will generally lose to at low load
  and approach only in peak terms. Queue is unbounded in the baseline;
  latency under sustained overload grows without limit, which is its own
  honest failure mode.
- **Canal policies** — mean rate `r` when chambers run full and back to
  back; below capacity, realised rate is whatever arrives, released in
  batches. Latency includes waiting for the next loading phase plus fill
  time, so even an empty system imposes up to a cycle of delay that
  neither baseline imposes.

Same mean, different shape: token bucket front-loads, leaky bucket
flat-lines, canal quantises into periodic batches and charges water per
batch. Any benchmark in which the canal wins on smoothness *and* latency
*and* throughput at equal mean rate has a bug or a rigged scenario, and
SHOULD be treated with suspicion — including by its authors.

## 8. Scenarios

The reference scenario set (each a deterministic function of a seed):

- **`steady`** — arrivals near the mean rate. The control case: batching
  should be roughly neutral here, and any large canal penalty is
  quantisation delay showing up where it hurts.
- **`burst`** — one large instantaneous burst. Tests peak capping: canal
  downstream peak is bounded by chamber capacity (batch release) while
  latency stretches over `burst / capacity` cycles.
- **`periodic_bursts`** — repeated bursts. Tests whether cycle period and
  burst period synchronise badly (boats repeatedly just missing gates).
- **`hog`** — one tenant floods, others trickle. Tests §6 fairness.
- **`mixed_sizes`** — boats of varying size. Tests packing, skip rules,
  and large-boat starvation.

Scenarios are synthetic and labelled as such. They are shaped to expose
mechanisms, not to imitate any real workload's arrival process.

## 9. When batching helps, when it hurts

**Helps when:**

- Downstream cost is dominated by a fixed per-batch charge (the water):
  full chambers amortise it, and `water_per_boat` falls toward
  `water_per_cycle / chamber_capacity`.
- Downstream prefers periodic, bounded batches to either spikes or a
  constant trickle (batch jobs, windowed aggregation, anything that wakes
  up, works, and sleeps).
- Upstream bursts are large relative to capacity, so capping downstream
  peak at chamber size is worth cycles of queueing.
- Multiple tenants contend and admission decisions are easier to make
  fairly at batch boundaries than per-request.

**Hurts when:**

- Latency matters at low load. A lone boat waits for gates and fill that a
  token bucket would not impose. Canal latency has a floor of roughly a
  cycle; baselines have a floor near zero.
- Load is low or spiky-small: chambers run partial, water per boat
  balloons, and the protocol pays batching costs without batching
  benefits.
- Boats are large relative to capacity: packing waste and head-of-line
  blocking dominate, and one big boat can monopolise a chamber.
- Departures synchronise into a thundering herd downstream (batch release,
  in-phase chambers). Bounded is not the same as gentle.
- Sustained overload: the queue grows, `max_wait` drops begin, and the
  lock becomes a machine for deciding who to disappoint — which may be
  the right machine, but should be chosen knowingly.

## 10. Abuse and security considerations

This is a simulation, not a security boundary; the following are modelled
abuse shapes and the mitigations the model can express, not guarantees.

- **Tenant flooding.** One tenant fills the upstream queue. FIFO hands it
  every chamber. Mitigation: `canal_fair` round-robin, per-tenant queue
  caps, or per-tenant water accounting. Residual risk: fairness is per
  *identity*, so —
- **Sybil tenants.** Splitting one flooder into many tenant identities
  defeats round-robin fairness proportionally. The model has no identity
  cost; a real system would need one (authentication, quotas per account,
  not per claimed name). The simulation MUST NOT claim fairness results
  generalise past honest identities.
- **Size lying.** A boat declares size 1 and costs the downstream 8.
  Chamber accounting is then fiction. Mitigation in a real system:
  measure actual downstream cost and charge it against future admission.
  In the simulation, size is taken as truth; results assume honest sizes.
- **Chamber hogging.** Legitimately large boats (size near capacity)
  monopolise chambers and, under skip-if-doesn't-fit, may also starve.
  Mitigation: maximum boat size as a fraction of capacity, separate
  chambers/lanes for large boats, or aging so long-waiting large boats
  eventually board.
- **Gate timing.** Arriving just before a loading phase beats arriving
  just after by almost a full cycle. Tenants who can time arrivals gain
  latency advantage; jittered or staggered cycles blunt this. Periodic
  bursts (§8) probe the benign version of this effect.
- **Water exhaustion.** If water is budgeted per window, a flooder can
  force cycles that spend the window's water on its own boats, starving
  later arrivals. Per-tenant water accounting is the corresponding
  mitigation; a single global budget is a shared-fate design and should be
  labelled as one.
- **Starvation generally.** Any policy that can leave a boat waiting
  forever without dropping it is defective. `max_wait` drops, aging, or
  round-robin guarantees MUST bound the wait, and drops MUST be counted
  where operators can see them.

## 11. Metrics

Each run reports, per policy: `completed`, `dropped`, latency mean / p95 /
max (ticks, arrival to downstream departure), `downstream_peak` (max
departures in one tick), `downstream_mean`, `peak_to_mean`,
`downstream_variance`, `jain_fairness` (§6, basis declared),
`water_per_boat` (canal only, else null), `cycles`, and the raw
`departures_per_tick` series. Latency percentiles over few boats are
noisy; the benchmark aggregates over at least five seeds per
scenario/policy pair and reports spread, not just means. A single seed is
an anecdote.

## 12. Honest limits

- **Simulation only.** Discrete ticks, no network, no real clocks, no
  packetisation, no backpressure signalling to upstream, one lock (or a
  few parallel chambers) rather than a network of locks. Nothing here
  validates against a production system.
- **Parameters are illustrative.** Capacity 8, cycle 8 ticks, water 100:
  chosen so the arithmetic is legible (mean rate exactly 1 slot/tick),
  not because any real system looks like that.
- **Arrival processes are synthetic.** Steady/burst/hog shapes expose
  mechanisms; real traffic is self-similar, diurnal, and adversarial in
  ways these scenarios are not.
- **Declared-choice sensitivity.** Release profile (§3.1), skip rule
  (§5.1), partial-cycle rule (§3.2), and Jain basis (§6) each move the
  headline numbers. Comparisons across implementations that chose
  differently are comparisons of choices, not of "the" protocol.
- **No production claims.** This protocol is a lens for thinking about
  batching admission. Token and leaky buckets remain the right default for
  most rate limiting; the canal earns its keep only where §9's "helps"
  conditions genuinely hold, and the benchmark is expected to show it
  losing elsewhere. Those losses are results, not embarrassments, and are
  reported as-is.

## 13. Implementation checklist

An implementation claiming to follow this specification documents, in code
or its README:

1. downstream release profile (§3.1) and the resulting `cycle_ticks`;
2. skip vs stop when the head boat does not fit (§5.1);
3. partial/empty cycle rule and water accounting (§3.2, §4);
4. oversize-boat and `max_wait` drop handling (§5.3);
5. Jain fairness basis (§6);
6. baseline mean-rate arithmetic (§7);
7. determinism: same seed, same result, every run.

## 14. IANA considerations

None. This document is not an IETF RFC and requests no registry action,
no port, no code point, and no one's permission. It is a simulation with
good manners.

---

*Canal Lock Protocol — crazy slate 6 · GeltraxGT · MIT · simulation,
labelled everywhere.*
