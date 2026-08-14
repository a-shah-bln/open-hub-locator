# open-hub-locator

Group people into regional hubs they can actually reach — using OpenStreetMap data
only. No API key, no per-query cost, no dependency on a commercial mapping provider.

Given the locations of participants, it finds hub locations, assigns each person to
the hub that is quickest to reach **by road**, and tells you who cannot reach any
hub within a limit you set.

```bash
$ python -m hub_locator examples/participants_example.csv --max-travel-hours 3
5 hubs, 20 of 20 participants assigned
travel time: median 63 min, longest 134 min
hub placement optimised for: total travel time
  hub 0: Potsdam, Brandenburg, Deutschland — 5 within reach (cluster longest 134 min, 5 candidates scored)
  hub 1: Hamburg, Deutschland — 5 within reach (cluster longest 86 min, 4 candidates scored)
  hub 2: Düsseldorf, Nordrhein-Westfalen, Deutschland — 3 within reach (cluster longest 55 min, 3 candidates scored)
  hub 3: Karlsruhe, Baden-Württemberg, Deutschland — 4 within reach (cluster longest 92 min, 4 candidates scored)
  hub 4: München, Bayern, Deutschland — 3 within reach (cluster longest 107 min, 3 candidates scored)
```

Where people are spread over long distances, the question "which hub is local for
this person" decides who can attend at all.

## Four decisions it makes explicit

**Where the hub sits.** Clusters are found by density, but the hub location is
chosen *by travel time*: every candidate is scored on the driving times of all
cluster members to it. Straight-line distance is not used for this. On the example
data it changes an answer — for the southern German cluster the distance-central
location is Augsburg, while by road the best location for the group is Munich.

Candidates are participants' own locations, so a hub is always a real, routable
place. An arithmetic mean can land in the sea, in a closed area, or anywhere without
a road, and then no route to it exists at all — which is what forces mean-based
implementations into fallback searches around a point they invented themselves. A
candidate that any cluster member cannot reach at all is disqualified.

**What "best" means.** These are the two classic facility-location objectives, and
they disagree. `total` is the **p-median** problem: minimise the sum of everyone's
travel. `longest` is the **p-center** problem: minimise the worst single journey.

| Objective | Hub for the eastern cluster | Total travel | Longest journey |
|---|---|---|---|
| `total` — p-median (default) | Potsdam | 356 min | 134 min |
| `longest` — p-center | Leipzig | 393 min | 129 min |

Minimising the longest journey cuts the worst trip by 5 minutes and costs the group
37 minutes in total. That direction is guaranteed, not a coincidence: the p-center
total is always greater than or equal to the p-median total. Neither is correct.
`total` optimises collective efficiency; `longest` protects whoever would otherwise
travel furthest, and matches a travel-time cap, because the cap binds on exactly
that person. Pick deliberately — `--objective longest`.

Restricting candidate locations to participants' own positions costs nothing for
p-median: Hakimi's node-optimality theorem shows an optimal solution exists at a
vertex. It is a real restriction for p-center, where the optimum can sit in the
middle of a road between two people. Stated rather than hidden.

**How people are assigned.** By driving time again, to the hub quickest to reach,
which is not necessarily the hub of the cluster they fell into. The whole matrix is
one request, which is what makes routing affordable as the assignment criterion
rather than an afterthought.

**When nobody is assigned.** There is a maximum travel time. Beyond it, a person is
returned unassigned with a reason, for a human to deal with. A "local" hub nine
hours away is not local, and quietly assigning someone to it hides the problem
rather than surfacing it.

## Install

Python 3.10+, numpy and scikit-learn.

```bash
git clone https://github.com/a-shah-bln/open-hub-locator
cd open-hub-locator
pip install -e ".[dev]"
python -m pytest tests/ -q
```

## Use

```python
from hub_locator import locate_hubs, Objective

result = locate_hubs(
    [(52.52, 13.40), (53.55, 9.99), ...],
    min_samples=3,                      # smallest group that justifies a hub
    max_eps_km=400,                     # clustering neighbourhood bound
    max_travel_hours=6,                 # above this, nobody is assigned
    objective=Objective.LONGEST,        # or TOTAL, the default
)

print(result.summary())
for a in result.unassigned:
    print(a.point_index, a.reason)
```

Input CSV needs a latitude and a longitude column; `lat`/`lon`, `y`/`x` and the
full names are all recognised. An `id` column is carried through to the output.

```bash
python -m hub_locator people.csv --min-samples 5 --max-travel-hours 4 \
    --objective longest --out assignments.csv
```

## What it does not do

- **It does not use traffic data.** Times are free-flow estimates from road
  geometry and speed tags. Treat them as a comparison between options, not as a
  departure-time prediction.
- **It does not know where OpenStreetMap is thin.** Road coverage and speed tagging
  vary by region, and the routing is only as good as the map underneath. Validate
  against a handful of routes you know before trusting the numbers in an unfamiliar
  region — this matters most in exactly the places where a commercial provider is
  also weak.
- **It does not fill gaps.** An unroutable point is reported as unroutable. A point
  over the travel-time limit is reported as over the limit. Neither is silently
  converted into an assignment.
- **It does not decide anything.** Where the hubs go, and who is expected to travel
  how far, are decisions with consequences for who can participate. This tool makes
  them visible and comparable.

## Data protection

**Read this before running it on real people's addresses.**

Participant coordinates are personal data. Home locations are among the more
sensitive kinds, because they are hard to change once disclosed.

**What leaves your machine.** To compute travel times, *every participant
coordinate* is sent to the routing service — and OSRM's API carries coordinates in
the URL path, so they appear in that service's request logs like any other URL.
Reverse geocoding is different: only the handful of hub locations is sent, never a
participant's own position.

| Service | Receives | Does not receive |
|---|---|---|
| OSRM | every participant coordinate | names, ids, any other field |
| Photon | hub coordinates only | participant coordinates, names, ids |

Nothing else is transmitted. No ids, no names, no other columns; the library
modules contain no logging and no telemetry at all.

**If that is not acceptable — and for real personal data it often is not —
self-host OSRM** from a regional OpenStreetMap extract. It is a Docker container
and a download, the coordinates then never leave your infrastructure, and the rate
limits go away with them. Point the package at it by setting `OSRM_BASE`.

Under GDPR terms: sending coordinates to a public instance makes its operator a
processor, with no data processing agreement in place and no established hosting
jurisdiction. That is a decision for whoever is accountable for the data, not one
this tool can make. It is stated here so the decision is at least visible.

This repository itself contains no participant data and no credentials. The example
CSV is synthetic. `.gitignore` blocks the obvious filenames for real ones.

## Services used

| Service | Purpose | Notes |
|---|---|---|
| [OSRM](https://project-osrm.org) | driving-time matrix | public demo instance; no key |
| [Photon](https://photon.komoot.io) | reverse geocoding of hub locations | public instance; no key |

Both are courtesy instances run for the community, so cost is treated as a first-class
concern rather than a limit.

The travel-time matrix is chunked in **both** dimensions and stitched back together,
so there is no ceiling on the number of participants or hubs — only a request count.

Two limits bind, and neither is a coordinate count. Both were established by probing
the public instance rather than assumed: **sources × destinations ≤ 10,000**
(101×100 returns `TooBig`) and a **request URL under about 8 KB** (520 coordinates
returns HTTP 414). Chunk sizes are chosen to fill both budgets, and the cost is
computed before anything is sent — `max_requests` (default 500) refuses a job over
budget, naming the price and what to change.

| Job | Chunk shape | Requests |
|---|---|---|
| 20 participants, 5 hubs | 20 × 5 | 1 |
| 200 participants, 32 hubs | 200 × 32 | 1 |
| 1,500 participants, 30 hubs | 304 × 30 | 5 |
| 1,000 participants, 147 hubs | 204 × 49 | 15 |
| 5,000 participants, 50 hubs | 200 × 50 | 25 |

Requests are paced one second apart, and geocoding runs once per hub. For clusters
above 40 members the candidate set for placement is narrowed by distance first, and
the narrowing is reported in the output rather than applied silently.

Self-hosting OSRM lifts the cell limit (`--max-table-size`) and removes the URL
limit, cutting the request count in proportion — and it keeps participant
coordinates on your own infrastructure, which matters more. Set `OSRM_BASE`, and
`OSRM_MAX_TABLE_CELLS` to match your server.

## Licence

Code: MIT (see [LICENSE](LICENSE)). Routing and geocoding derive from
OpenStreetMap, © OpenStreetMap contributors, under the Open Database License.
