"""Group people into regional hubs they can actually reach.

The problem: participants are spread across many countries, and have to be grouped
into a small number of physical meeting points. Which points, and who goes where.

Four decisions the code makes explicit, because each one changes who can attend:

1. **Where the hub sits.** Clusters are found by density (OPTICS on a haversine
   metric), but the hub location is then chosen *by travel time*: every candidate
   location is scored on the driving times of all cluster members to it, and the
   best-scoring candidate wins. Straight-line distance is not used for this —
   it is the proxy this tool exists to replace, and placement is the decision it
   would distort most.

   Candidates are participants' own locations, so a hub is always a real, routable
   place. An arithmetic mean of a cluster can land in the sea, in a closed area, or
   anywhere without a road, and then no route to it exists at all.

2. **What "best" means.** Two defensible objectives, and they do not always agree:
   minimise the *total* travel time of the group, or minimise the *longest* single
   journey. The first is the utilitarian reading of "good for everyone"; the second
   protects whoever would otherwise travel furthest. See ``Objective``.

3. **How people are assigned.** By driving time, again. A participant is assigned
   to the hub quickest to reach, which is not necessarily the hub of the cluster
   they fell into.

4. **When nobody is assigned.** There is a maximum travel time. Beyond it, a
   participant is returned unassigned, for a human to deal with. A "local" hub
   nine hours away is not local, and quietly assigning someone to it hides the
   problem instead of surfacing it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import numpy as np
from sklearn.cluster import OPTICS

from .routing import Place, duration_matrix, estimate_requests, reverse_geocode

EARTH_RADIUS_KM = 6371.0088

# Above this many members, scoring every member as a candidate becomes a large
# request to a courtesy service. The candidate set is then narrowed — and the
# narrowing is reported, never silent.
MAX_CANDIDATES = 40


class Objective(str, Enum):
    """What the hub location is optimised for."""

    TOTAL = "total"
    """Minimise the sum of all members' travel times — the **p-median** objective.

    The utilitarian reading: least collective travel. Can place a hub inside a dense
    sub-group and leave a few members with very long journeys.

    Restricting candidates to participants' own locations is not a compromise here:
    Hakimi's node-optimality theorem (1965) shows that for p-median on a network an
    optimal solution exists at a vertex, so the discrete search loses nothing.
    """

    LONGEST = "longest"
    """Minimise the longest single journey — the **p-center** objective.

    Protects whoever would otherwise travel furthest, at a higher total. The
    objective that matches a travel-time cap, since the cap binds on exactly that
    person. The total under p-center is always greater than or equal to the p-median
    total, which is a property of the two problems rather than of this code.

    One honest limitation: Hakimi's theorem does not carry over to p-center. An
    optimal p-center location can lie in the interior of an edge — a point on a road
    between two participants — so the best location among participant locations may
    be beaten by somewhere nobody lives. This implementation searches participant
    locations only, which keeps every candidate routable and real.
    """


@dataclass(frozen=True)
class Hub:
    index: int
    lat: float
    lon: float
    member_count: int
    place: Place | None = None
    objective: Objective | None = None
    total_seconds: float | None = None
    """Sum of cluster members' travel times to this location."""
    longest_seconds: float | None = None
    """The longest single journey to this location, among cluster members."""
    candidates_considered: int = 0
    note: str = ""

    @property
    def label(self) -> str:
        return self.place.label() if self.place else f"hub {self.index}"


@dataclass(frozen=True)
class Assignment:
    point_index: int
    hub_index: int | None
    travel_seconds: float | None
    reason: str = ""

    @property
    def assigned(self) -> bool:
        return self.hub_index is not None

    @property
    def travel_minutes(self) -> float | None:
        return None if self.travel_seconds is None else self.travel_seconds / 60


@dataclass
class Result:
    hubs: list[Hub]
    assignments: list[Assignment]
    unassigned: list[Assignment] = field(default_factory=list)

    def summary(self) -> str:
        placed = [a for a in self.assignments if a.assigned]
        lines = [
            f"{len(self.hubs)} hubs, {len(placed)} of "
            f"{len(self.assignments)} participants assigned"
        ]
        if placed:
            times = sorted(a.travel_minutes for a in placed)
            median = times[len(times) // 2]
            lines.append(
                f"travel time: median {median:.0f} min, longest {times[-1]:.0f} min"
            )
        obj = next((h.objective for h in self.hubs if h.objective), None)
        if obj:
            lines.append(f"hub placement optimised for: {obj.value} travel time")
        for h in self.hubs:
            extra = ""
            if h.longest_seconds is not None:
                extra = (f" (cluster longest {h.longest_seconds / 60:.0f} min, "
                         f"{h.candidates_considered} candidates scored)")
            lines.append(
                f"  hub {h.index}: {h.label} — {h.member_count} within reach{extra}"
            )
            if h.note:
                lines.append(f"      {h.note}")
        if self.unassigned:
            lines.append(f"{len(self.unassigned)} need a human decision:")
            for a in self.unassigned:
                lines.append(f"  point {a.point_index}: {a.reason}")
        return "\n".join(lines)


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(np.radians, (a[0], a[1], b[0], b[1]))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    return float(2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(h)))


def cluster(
    points: list[tuple[float, float]],
    min_samples: int = 3,
    max_eps_km: float = 400.0,
) -> np.ndarray:
    """Density-based clusters over geographic points. -1 means noise.

    ``max_eps_km`` bounds the neighbourhood OPTICS considers, which is *not* the
    same as bounding cluster size: with the default extraction a cluster can span
    considerably more than this. Cluster extent is constrained downstream by the
    travel-time cap, which is the constraint that actually matters.
    """
    if len(points) < min_samples:
        raise ValueError(
            f"{len(points)} points cannot form a cluster of min_samples={min_samples}"
        )
    coords = np.radians(np.asarray(points, dtype=float))
    model = OPTICS(
        min_samples=min_samples,
        max_eps=max_eps_km / EARTH_RADIUS_KM,
        metric="haversine",
    ).fit(coords)
    return model.labels_


def medoid(points: list[tuple[float, float]]) -> int:
    """Index of the point with the smallest total great-circle distance to the rest.

    Used only to seed the candidate prefilter for very large clusters. Hub
    placement itself is decided on travel time — see ``select_hub_location``.
    """
    if not points:
        raise ValueError("no points")
    if len(points) <= 2:
        return 0
    totals = [sum(haversine_km(p, q) for q in points if q is not p) for p in points]
    return int(np.argmin(totals))


def select_hub_location(
    members: list[tuple[float, float]],
    objective: Objective = Objective.TOTAL,
    max_candidates: int = MAX_CANDIDATES,
) -> tuple[int, float, float, int, str]:
    """Pick the hub location for one cluster, scored on driving time.

    Every member is a source; candidate locations are members too, so the hub is
    always somewhere a road reaches. Returns the winning candidate's index into
    ``members``, its total and longest travel times in seconds, how many candidates
    were considered, and a note if the candidate set was narrowed.

    A candidate that some member cannot reach at all is disqualified: a hub that
    strands part of its own cluster is not a hub.
    """
    if not members:
        raise ValueError("no members")
    if len(members) == 1:
        return 0, 0.0, 0.0, 1, ""

    note = ""
    if len(members) <= max_candidates:
        candidate_idx = list(range(len(members)))
    else:
        # Narrow by distance first — a cheap prefilter, not the decision. The
        # travel-time comparison still decides among what survives.
        seed = medoid(members)
        order = sorted(
            range(len(members)),
            key=lambda i: haversine_km(members[i], members[seed]),
        )
        candidate_idx = sorted(order[:max_candidates])
        note = (
            f"{len(members)} members: {max_candidates} candidate locations scored, "
            "pre-selected by distance from the cluster centre"
        )

    matrix = duration_matrix(members, [members[i] for i in candidate_idx])

    best: tuple[float, float, int] | None = None
    for col, cand in enumerate(candidate_idx):
        times = [row[col] for row in matrix]
        if any(t is None for t in times):
            continue  # strands a member
        total = float(sum(times))
        longest = float(max(times))
        score = total if objective is Objective.TOTAL else longest
        if best is None or score < best[0]:
            best = (score, total if objective is Objective.TOTAL else longest, cand)
            best_total, best_longest, best_cand = total, longest, cand

    if best is None:
        raise ValueError(
            "no candidate location in this cluster is reachable by road from every "
            "member; the cluster needs splitting or a human decision"
        )
    return best_cand, best_total, best_longest, len(candidate_idx), note


def locate_hubs(
    points: list[tuple[float, float]],
    *,
    min_samples: int = 3,
    max_eps_km: float = 400.0,
    max_travel_hours: float = 6.0,
    objective: Objective = Objective.TOTAL,
    max_requests: int | None = 500,
    name_hubs: bool = True,
) -> Result:
    """Find hubs and assign participants to them by driving time.

    Args:
        points: (latitude, longitude) per participant.
        min_samples: minimum participants to form a hub.
        max_eps_km: neighbourhood bound for clustering.
        max_travel_hours: above this, a participant is left unassigned.
        objective: what hub placement optimises. See ``Objective``.
        max_requests: refuse the job if it would cost more routing requests than
            this. ``None`` removes the budget. The cost is reported in the error, so
            raising it is an informed decision rather than a guess.
        name_hubs: reverse-geocode hub locations (one request per hub).
    """
    labels = cluster(points, min_samples=min_samples, max_eps_km=max_eps_km)
    cluster_ids = sorted({int(c) for c in labels if c != -1})
    if not cluster_ids:
        raise ValueError(
            "no clusters found — every point was classified as noise. Try a larger "
            "max_eps_km or a smaller min_samples."
        )

    # Price the whole job before spending anything on it. There is no ceiling on
    # cluster count — both matrix dimensions are chunked — but there is a cost, and
    # discovering it after a request per cluster is the wrong order.
    members_by_cluster = {
        cid: [points[i] for i, c in enumerate(labels) if c == cid]
        for cid in cluster_ids
    }
    planned = sum(
        estimate_requests(len(m), min(len(m), MAX_CANDIDATES))
        for m in members_by_cluster.values()
    ) + estimate_requests(len(points), len(cluster_ids))
    if max_requests is not None and planned > max_requests:
        raise ValueError(
            f"{len(points)} points in {len(cluster_ids)} clusters would cost "
            f"{planned} routing requests, above the budget of {max_requests}. "
            f"Either raise max_requests, or reduce the number of clusters by raising "
            f"min_samples (currently {min_samples}) or max_eps_km — fewer, larger "
            f"hubs cost far less — or self-host OSRM, where the per-request "
            f"coordinate limit can be raised and the count falls quadratically."
        )

    hubs: list[Hub] = []
    for new_index, cid in enumerate(cluster_ids):
        members = members_by_cluster[cid]
        pick, total, longest, considered, note = select_hub_location(
            members, objective=objective
        )
        centre = members[pick]
        hubs.append(
            Hub(
                index=new_index,
                lat=centre[0],
                lon=centre[1],
                member_count=len(members),
                objective=objective,
                total_seconds=total,
                longest_seconds=longest,
                candidates_considered=considered,
                note=note,
            )
        )

    hub_coords = [(h.lat, h.lon) for h in hubs]
    matrix = duration_matrix(points, hub_coords)

    cap_seconds = max_travel_hours * 3600
    assignments: list[Assignment] = []
    unassigned: list[Assignment] = []
    for i, row in enumerate(matrix):
        reachable = [(d, j) for j, d in enumerate(row) if d is not None]
        if not reachable:
            a = Assignment(i, None, None, "no driving route to any hub")
        else:
            best, j = min(reachable)
            if best > cap_seconds:
                a = Assignment(
                    i, None, best,
                    f"nearest hub is {best / 3600:.1f} h away, over the "
                    f"{max_travel_hours:g} h limit",
                )
            else:
                a = Assignment(i, j, best)
        assignments.append(a)
        if not a.assigned:
            unassigned.append(a)

    # Membership counts come from the assignment, not the clustering: a participant
    # can cluster with one group and be quicker to reach another.
    counts = [0] * len(hubs)
    for a in assignments:
        if a.hub_index is not None:
            counts[a.hub_index] += 1

    named: list[Hub] = []
    for h in hubs:
        place = reverse_geocode(h.lat, h.lon) if name_hubs else None
        named.append(
            Hub(
                index=h.index,
                lat=h.lat,
                lon=h.lon,
                member_count=counts[h.index],
                place=place,
                objective=h.objective,
                total_seconds=h.total_seconds,
                longest_seconds=h.longest_seconds,
                candidates_considered=h.candidates_considered,
                note=h.note,
            )
        )

    return Result(hubs=named, assignments=assignments, unassigned=unassigned)
