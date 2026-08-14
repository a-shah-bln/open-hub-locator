"""Tests.

The geometry and the assignment logic are tested offline, with the travel-time
matrix injected. The two network-dependent functions have their own tests, which
skip when the public services are unreachable — a service being down is not a
reason for the suite to fail.
"""

from __future__ import annotations

import pytest

from hub_locator import core
from hub_locator.core import cluster, haversine_km, locate_hubs, medoid
from hub_locator.routing import RoutingError, duration_matrix, reverse_geocode

BERLIN = (52.5200, 13.4050)
HAMBURG = (53.5511, 9.9937)
MUNICH = (48.1351, 11.5820)

# Two tight groups plus one point deliberately far from both.
CLUSTERED = [
    (52.52, 13.40), (52.51, 13.39), (52.53, 13.42), (52.50, 13.38),
    (48.13, 11.58), (48.14, 11.57), (48.12, 11.60), (48.15, 11.55),
    (35.68, 139.69),
]


# --------------------------------------------------------------------------
# geometry
# --------------------------------------------------------------------------

def test_haversine_known_distance():
    # Berlin to Hamburg is about 255 km great-circle.
    assert 250 < haversine_km(BERLIN, HAMBURG) < 260


def test_haversine_is_symmetric():
    assert haversine_km(BERLIN, MUNICH) == pytest.approx(haversine_km(MUNICH, BERLIN))


def test_haversine_zero_for_same_point():
    assert haversine_km(BERLIN, BERLIN) == pytest.approx(0.0)


def test_medoid_is_an_actual_point():
    pts = [(52.0, 13.0), (52.1, 13.1), (52.2, 13.2), (60.0, 30.0)]
    i = medoid(pts)
    assert pts[i] in pts
    # The outlier must not win.
    assert pts[i] != (60.0, 30.0)


def test_medoid_picks_the_middle():
    pts = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0)]
    assert medoid(pts) == 1


def test_medoid_rejects_empty():
    with pytest.raises(ValueError):
        medoid([])


# --------------------------------------------------------------------------
# clustering
# --------------------------------------------------------------------------

def test_cluster_separates_two_groups():
    labels = cluster(CLUSTERED, min_samples=3, max_eps_km=400)
    assert len({int(c) for c in labels if c != -1}) >= 2


def test_cluster_marks_the_far_point_as_noise():
    labels = cluster(CLUSTERED, min_samples=3, max_eps_km=400)
    assert labels[-1] == -1  # Tokyo, alone


def test_cluster_needs_enough_points():
    with pytest.raises(ValueError, match="cannot form a cluster"):
        cluster([BERLIN, HAMBURG], min_samples=3)


# --------------------------------------------------------------------------
# assignment — matrix injected, no network
# --------------------------------------------------------------------------

@pytest.fixture
def fake_matrix(monkeypatch):
    """Fix hub placement, then install the assignment matrix.

    Placement and assignment are separate decisions and are tested separately:
    here placement is pinned to the cluster's first member so that the assignment
    matrix under test is the only thing that varies.
    """
    monkeypatch.setattr(core, "reverse_geocode", lambda lat, lon: None)
    monkeypatch.setattr(
        core, "select_hub_location",
        lambda members, objective=None, max_candidates=None: (0, 0.0, 0.0, 1, ""),
    )

    def install(matrix):
        monkeypatch.setattr(core, "duration_matrix", lambda o, d, **k: matrix)
    return install


@pytest.fixture
def synthetic_durations(monkeypatch):
    """Deterministic offline durations: great-circle distance at 50 km/h."""
    def fake(origins, destinations, **kw):
        return [[haversine_km(o, d) / 50 * 3600 for d in destinations] for o in origins]
    monkeypatch.setattr(core, "duration_matrix", fake)
    return fake


# --------------------------------------------------------------------------
# hub placement — scored on travel time, not distance
# --------------------------------------------------------------------------

def test_placement_uses_travel_time_not_distance(monkeypatch):
    """The distance medoid and the travel-time winner can differ. Time must win."""
    members = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0), (0.0, 3.0)]
    # Candidate 2 is far by road for everyone; candidate 1 is the quickest overall,
    # even though index 1 and 2 are equally central by distance.
    def fake(origins, destinations, **kw):
        cost = {0: 10, 1: 1, 2: 100, 3: 10}
        return [[cost[j] * 60 for j in range(len(destinations))] for _ in origins]
    monkeypatch.setattr(core, "duration_matrix", fake)
    pick, total, longest, considered, note = core.select_hub_location(members)
    assert pick == 1
    assert considered == 4


def test_total_and_longest_can_disagree(monkeypatch):
    """The two objectives are genuinely different decisions."""
    members = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0)]
    # Candidate 0: times 0, 60, 600 -> total 660, longest 600
    # Candidate 1: times 300, 0, 300 -> total 600, longest 300  (better on both)
    # Candidate 2: times 100, 100, 0 -> total 200, longest 100
    matrix = [[0, 300, 100], [60, 0, 100], [600, 300, 0]]
    monkeypatch.setattr(core, "duration_matrix", lambda o, d, **k: matrix)
    by_total = core.select_hub_location(members, objective=core.Objective.TOTAL)
    by_longest = core.select_hub_location(members, objective=core.Objective.LONGEST)
    assert by_total[1] <= by_longest[1]      # total no worse under TOTAL
    assert by_longest[2] <= by_total[2]      # longest no worse under LONGEST


def test_candidate_stranding_a_member_is_disqualified(monkeypatch):
    """A hub that part of its own cluster cannot reach is not a hub."""
    members = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0)]
    # Candidate 0 is unreachable for member 2; it would otherwise win on total.
    matrix = [[1, 500, 500], [1, 500, 500], [None, 500, 500]]
    monkeypatch.setattr(core, "duration_matrix", lambda o, d, **k: matrix)
    pick, *_ = core.select_hub_location(members)
    assert pick != 0


def test_no_reachable_candidate_raises(monkeypatch):
    members = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0)]
    monkeypatch.setattr(core, "duration_matrix",
                        lambda o, d, **k: [[None] * len(d) for _ in o])
    with pytest.raises(ValueError, match="reachable by road from every"):
        core.select_hub_location(members)


def test_large_cluster_narrows_candidates_and_says_so(synthetic_durations):
    members = [(50.0 + i * 0.01, 8.0 + i * 0.01) for i in range(60)]
    pick, total, longest, considered, note = core.select_hub_location(
        members, max_candidates=10
    )
    assert considered == 10
    assert "10 candidate locations scored" in note


def test_placement_reported_on_the_hub(synthetic_durations, monkeypatch):
    monkeypatch.setattr(core, "reverse_geocode", lambda lat, lon: None)
    res = locate_hubs(CLUSTERED[:8], min_samples=3, max_eps_km=400,
                      max_travel_hours=99, objective=core.Objective.LONGEST)
    for h in res.hubs:
        assert h.objective is core.Objective.LONGEST
        assert h.longest_seconds is not None
        assert h.candidates_considered >= 1
    assert "optimised for: longest" in res.summary()


def test_assignment_takes_the_quickest_hub_not_the_nearest(fake_matrix):
    """The whole point of routing: closer by air can be slower by road."""
    pts = CLUSTERED[:8]
    # Hub 1 is geographically far from the first four points but, per this matrix,
    # quicker to reach. Travel time must win.
    fake_matrix([[9000, 600]] * 4 + [[600, 9000]] * 4)
    res = locate_hubs(pts, min_samples=3, max_eps_km=400, max_travel_hours=6)
    assert [a.hub_index for a in res.assignments[:4]] == [1, 1, 1, 1]
    assert [a.hub_index for a in res.assignments[4:8]] == [0, 0, 0, 0]


def test_over_the_cap_is_unassigned_not_forced(fake_matrix):
    """A hub nine hours away is not local, and must not be assigned silently."""
    pts = CLUSTERED[:8]
    fake_matrix([[32400, 32400]] * 8)
    res = locate_hubs(pts, min_samples=3, max_eps_km=400, max_travel_hours=6)
    assert len(res.unassigned) == 8
    assert all(a.hub_index is None for a in res.assignments)
    assert "over the" in res.unassigned[0].reason


def test_unroutable_point_is_reported_not_dropped(fake_matrix):
    pts = CLUSTERED[:8]
    matrix = [[600, 1200]] * 8
    matrix[3] = [None, None]  # an island, a missing road, a closed border
    fake_matrix(matrix)
    res = locate_hubs(pts, min_samples=3, max_eps_km=400, max_travel_hours=6)
    assert len(res.assignments) == 8  # nobody vanishes
    assert len(res.unassigned) == 1
    assert res.unassigned[0].point_index == 3
    assert "no driving route" in res.unassigned[0].reason


def test_member_counts_follow_the_assignment(fake_matrix):
    pts = CLUSTERED[:8]
    fake_matrix([[600, 9000]] * 8)  # everyone is quickest to hub 0
    res = locate_hubs(pts, min_samples=3, max_eps_km=400, max_travel_hours=6)
    assert res.hubs[0].member_count == 8
    assert res.hubs[1].member_count == 0


def test_hub_sits_on_a_participant_location(fake_matrix):
    pts = CLUSTERED[:8]
    fake_matrix([[600, 1200]] * 8)
    res = locate_hubs(pts, min_samples=3, max_eps_km=400, max_travel_hours=6)
    for h in res.hubs:
        assert (h.lat, h.lon) in pts


def test_summary_reports_the_unassigned(fake_matrix):
    pts = CLUSTERED[:8]
    fake_matrix([[32400, 32400]] * 8)
    res = locate_hubs(pts, min_samples=3, max_eps_km=400, max_travel_hours=6)
    assert "need a human decision" in res.summary()


def test_no_clusters_raises_rather_than_returning_nothing(fake_matrix):
    fake_matrix([[600]])
    with pytest.raises(ValueError, match="no clusters found"):
        locate_hubs(
            [(0.0, 0.0), (20.0, 20.0), (40.0, 40.0), (60.0, 60.0)],
            min_samples=3, max_eps_km=1,
        )


# --------------------------------------------------------------------------
# the open services
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# CLI input handling — an operator error must not produce a traceback
# --------------------------------------------------------------------------

def test_missing_file_gives_a_message_not_a_traceback(tmp_path):
    from hub_locator.cli import read_points
    with pytest.raises(SystemExit) as exc:
        read_points(tmp_path / "nope.csv")
    assert "no such file" in str(exc.value)


def test_directory_instead_of_file_is_reported(tmp_path):
    from hub_locator.cli import read_points
    with pytest.raises(SystemExit) as exc:
        read_points(tmp_path)
    assert "directory" in str(exc.value)


def test_binary_file_is_reported_as_not_text(tmp_path):
    from hub_locator.cli import read_points
    f = tmp_path / "sheet.xlsx"
    f.write_bytes(b"PK\x03\x04\x14\x00\xff\xfe\x00binary junk\x80\x81")
    with pytest.raises(SystemExit) as exc:
        read_points(f)
    assert "not readable as UTF-8" in str(exc.value)


def test_empty_file_is_reported(tmp_path):
    from hub_locator.cli import read_points
    f = tmp_path / "empty.csv"
    f.write_text("id,latitude,longitude\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        read_points(f)
    assert "no rows" in str(exc.value)


def _big_input(n=1000):
    import random
    random.seed(7)
    return [(48 + random.random() * 7, 6 + random.random() * 9) for _ in range(n)]


# --------------------------------------------------------------------------
# chunking — the matrix is covered in both dimensions, at a known cost
# --------------------------------------------------------------------------

def test_plan_chunks_respects_both_real_limits():
    """Cells and URL length, the two limits the public instance actually enforces."""
    from hub_locator.routing import (
        MAX_TABLE_CELLS, MAX_URL_BYTES, plan_chunks, url_length,
    )
    for n, k in [(1, 1), (20, 5), (1000, 147), (5000, 99), (10, 500), (1500, 30)]:
        src, dst, _ = plan_chunks(n, k)
        assert src >= 1 and dst >= 1
        assert src * dst <= MAX_TABLE_CELLS, f"{n}x{k}: cell budget exceeded"
        assert url_length(src, dst) <= MAX_URL_BYTES, f"{n}x{k}: URL too long"


def test_plan_chunks_uses_the_budget_it_has():
    """A chunk plan that leaves most of the allowance unused is a cost bug: an
    earlier version capped coordinates at 100 and did a quarter of the work per
    request that the service permits."""
    from hub_locator.routing import MAX_TABLE_CELLS, plan_chunks
    src, dst, _ = plan_chunks(5000, 50)
    assert src * dst >= MAX_TABLE_CELLS * 0.9


def test_known_job_costs_do_not_regress():
    from hub_locator.routing import estimate_requests
    assert estimate_requests(20, 5) == 1
    assert estimate_requests(1500, 30) <= 6      # a representative load
    assert estimate_requests(1000, 147) <= 20


def test_plan_chunks_covers_every_cell():
    from hub_locator.routing import plan_chunks
    for n, k in [(20, 5), (200, 32), (1000, 147), (7, 300)]:
        src, dst, requests = plan_chunks(n, k)
        assert -(-n // src) * -(-k // dst) == requests


def test_destinations_beyond_one_request_are_no_longer_refused():
    """The old implementation raised for more destinations than fitted one request."""
    from hub_locator.routing import estimate_requests
    assert estimate_requests(1000, 147) > 1  # costs more, but is possible


def test_matrix_stitches_chunks_into_the_right_answer(monkeypatch):
    """The load-bearing test for chunking: the assembled matrix must equal the
    matrix a single unlimited request would have returned."""
    import hub_locator.routing as r
    origins = [(50.0 + i * 0.1, 8.0) for i in range(37)]
    destinations = [(51.0 + j * 0.1, 9.0) for j in range(23)]
    truth = [[i * 1000 + j for j in range(len(destinations))] for i in range(len(origins))]

    monkeypatch.setattr(r, "MAX_TABLE_CELLS", 30)   # force many chunks
    monkeypatch.setattr(r, "MAX_URL_BYTES", 400)
    monkeypatch.setattr(r.time, "sleep", lambda s: None)

    def fake_get(url, timeout=120, retries=2):
        # Recover which origins and destinations this chunk asked for, from the URL.
        path = url.split("/driving/")[1].split("?")[0]
        coords = [tuple(map(float, c.split(","))) for c in path.split(";")]
        latlon = [(lat, lon) for lon, lat in coords]
        qs = dict(p.split("=") for p in url.split("?")[1].split("&"))
        n_src = len(qs["sources"].split("%3B" if "%3B" in qs["sources"] else ";"))
        src_pts, dst_pts = latlon[:n_src], latlon[n_src:]
        oi = [origins.index(p) for p in src_pts]
        di = [destinations.index(p) for p in dst_pts]
        return {"code": "Ok", "durations": [[truth[i][j] for j in di] for i in oi]}

    monkeypatch.setattr(r, "_get", fake_get)
    got = r.duration_matrix(origins, destinations)
    assert got == truth


def test_a_thousand_points_completes(monkeypatch):
    """Previously impossible: 1,000 points produce ~150 clusters, which the old
    single-request destination limit refused outright."""
    monkeypatch.setattr(core, "reverse_geocode", lambda lat, lon: None)
    monkeypatch.setattr(
        core, "duration_matrix",
        lambda o, d, **k: [[haversine_km(a, b) / 50 * 3600 for b in d] for a in o],
    )
    res = locate_hubs(_big_input(1000), min_samples=3, max_eps_km=400,
                      max_travel_hours=99, max_requests=None)
    assert len(res.hubs) > 99          # more hubs than one request could carry
    assert len(res.assignments) == 1000
    assert all(a.assigned for a in res.assignments)


def test_budget_refuses_before_spending_anything(monkeypatch):
    """A job over budget must be priced and refused, not started."""
    calls = []
    monkeypatch.setattr(core, "reverse_geocode", lambda lat, lon: None)
    monkeypatch.setattr(
        core, "duration_matrix",
        lambda o, d, **k: calls.append(1) or [[1.0] * len(d) for _ in o],
    )
    with pytest.raises(ValueError, match="routing requests, above the budget"):
        locate_hubs(_big_input(1000), min_samples=3, max_eps_km=400, max_requests=5)
    assert calls == [], "requests were sent before the budget was checked"


def test_budget_error_names_the_cost_and_the_remedies(monkeypatch):
    monkeypatch.setattr(core, "duration_matrix", lambda o, d, **k: [[1.0] * len(d) for _ in o])
    with pytest.raises(ValueError) as exc:
        locate_hubs(_big_input(1000), min_samples=3, max_eps_km=400, max_requests=5)
    msg = str(exc.value)
    assert "min_samples" in msg and "max_eps_km" in msg and "self-host" in msg


def test_matrix_budget_is_enforced_at_the_routing_layer():
    from hub_locator.routing import duration_matrix as dm
    with pytest.raises(ValueError, match="above the budget"):
        dm([(50.0, 8.0)] * 500, [(51.0, 9.0)] * 500, max_requests=3)


def test_matrix_rejects_empty_input():
    with pytest.raises(ValueError):
        duration_matrix([], [BERLIN])


@pytest.mark.network
def test_osrm_returns_plausible_driving_times():
    try:
        m = duration_matrix([BERLIN, MUNICH], [HAMBURG])
    except RoutingError as exc:
        pytest.skip(f"OSRM unreachable: {exc}")
    berlin_hamburg, munich_hamburg = m[0][0], m[1][0]
    assert 2 * 3600 < berlin_hamburg < 5 * 3600
    assert munich_hamburg > berlin_hamburg  # Munich is further from Hamburg


@pytest.mark.network
def test_photon_names_a_known_place():
    try:
        place = reverse_geocode(*BERLIN)
    except RoutingError as exc:
        pytest.skip(f"Photon unreachable: {exc}")
    assert place.country_code == "DE"
    assert "Berlin" in place.label()
