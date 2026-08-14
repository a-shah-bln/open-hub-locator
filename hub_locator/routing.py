"""Travel time and place names, from open services.

Two public endpoints, neither of which needs a key:

* OSRM  — driving-time matrix over OpenStreetMap road data
* Photon — reverse geocoding, also OpenStreetMap

Both are courtesy instances run for the community. Respect them: the matrix is
requested once for all points rather than once per point, and reverse geocoding is
called only for the handful of hub locations, never per participant.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

# Both are overridable so that a self-hosted instance can be used instead, which is
# the recommended configuration for real personal data — see README, Data protection.
OSRM_BASE = os.environ.get("OSRM_BASE", "https://router.project-osrm.org").rstrip("/")
PHOTON_BASE = os.environ.get("PHOTON_BASE", "https://photon.komoot.io").rstrip("/")
USER_AGENT = "open-hub-locator/0.1 (+https://github.com/a-shah-bln)"

# The two real limits of the public OSRM instance, established by probing it rather
# than assumed (August 13, 2026):
#
#   sources × destinations ≤ 10,000     101×100 returns {"code":"TooBig"}
#   request URL ≲ 8 KB                  520 coordinates returns HTTP 414
#
# The cell limit is OSRM's own `--max-table-size`; the URL limit comes from the CDN in
# front of the demo server. Neither is a coordinate count, which is why an earlier
# version of this file capped coordinates at 100 and did roughly a quarter of the work
# per request that the service would have allowed.
#
# A self-hosted instance raises the first (`--max-table-size`) and removes the second.
MAX_TABLE_CELLS = int(os.environ.get("OSRM_MAX_TABLE_CELLS", "10000"))
MAX_URL_BYTES = int(os.environ.get("OSRM_MAX_URL_BYTES", "8000"))


class RoutingError(RuntimeError):
    """A routing service could not answer. Never silently substituted."""


def _get(url: str, timeout: int = 120, retries: int = 2) -> dict:
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    raise RoutingError(f"{url.split('?')[0]} failed after {retries + 1} attempts: {last}")


def _coord_str(points: list[tuple[float, float]]) -> str:
    """OSRM wants lon,lat — the reverse of the usual order. A classic source of
    silently wrong results, so the conversion happens in exactly one place."""
    return ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)


def _request_url(
    origins: list[tuple[float, float]],
    destinations: list[tuple[float, float]],
    profile: str = "driving",
) -> str:
    """Build the table URL. One place, so the length estimate cannot drift from it."""
    coords = _coord_str(origins + destinations)
    src_ix = ";".join(str(i) for i in range(len(origins)))
    dst_ix = ";".join(str(len(origins) + i) for i in range(len(destinations)))
    query = urllib.parse.urlencode(
        {"sources": src_ix, "destinations": dst_ix, "annotations": "duration"},
        safe=";",
    )
    return f"{OSRM_BASE}/table/v1/{profile}/{coords}?{query}"


def url_length(n_origins: int, n_destinations: int) -> int:
    """Exact URL length for a chunk of this shape, built the way the real one is."""
    dummy = [(52.123456, 13.123456)] * (n_origins + n_destinations)
    return len(_request_url(dummy[:n_origins], dummy[n_origins:]))


def plan_chunks(n_origins: int, n_destinations: int) -> tuple[int, int, int]:
    """Choose chunk sizes that cover the matrix in the fewest requests.

    Two limits bind, and neither is a coordinate count: the cell budget
    (``sources × destinations``) and the URL length. Both dimensions are chunked, so
    there is no ceiling on either — only a request count, which this returns so a
    caller can price a job before spending anything on it.

    Returns ``(origin_chunk, destination_chunk, requests)``.
    """
    if n_origins < 1 or n_destinations < 1:
        raise ValueError("both dimensions must be at least 1")

    best: tuple[int, int, int] | None = None
    for dst in range(1, n_destinations + 1):
        src = min(n_origins, MAX_TABLE_CELLS // dst)
        if src < 1:
            break  # this destination chunk alone exceeds the cell budget
        # Shrink the origin chunk until the URL fits. Bisect rather than step:
        # the range can be thousands wide.
        lo, hi = 0, src
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if url_length(mid, dst) <= MAX_URL_BYTES:
                lo = mid
            else:
                hi = mid - 1
        src = lo
        if src < 1:
            continue  # even one origin with this many destinations is too long a URL
        requests = -(-n_origins // src) * -(-n_destinations // dst)
        if best is None or requests < best[2]:
            best = (src, dst, requests)

    if best is None:
        raise ValueError(
            f"no chunk shape fits a {n_origins}×{n_destinations} matrix within "
            f"{MAX_TABLE_CELLS} cells and {MAX_URL_BYTES} URL bytes. Reduce the "
            f"number of destinations, or self-host OSRM and raise "
            f"OSRM_MAX_TABLE_CELLS / OSRM_MAX_URL_BYTES."
        )
    return best


def estimate_requests(n_origins: int, n_destinations: int) -> int:
    """How many routing requests a matrix of this shape will cost."""
    return plan_chunks(n_origins, n_destinations)[2]


def duration_matrix(
    origins: list[tuple[float, float]],
    destinations: list[tuple[float, float]],
    profile: str = "driving",
    max_requests: int | None = None,
) -> list[list[float | None]]:
    """Driving time in seconds from every origin to every destination.

    Both dimensions are chunked, so any number of origins and destinations works.
    The cost is requests, not a capability limit: pass ``max_requests`` to refuse a
    job above a budget rather than discovering the size halfway through.

    ``None`` means OSRM could not find a route — an island, a missing road, a
    border it will not cross. The caller must handle it; it is never converted to a
    large number.
    """
    if not origins or not destinations:
        raise ValueError("origins and destinations must both be non-empty")

    src_size, dst_size, requests = plan_chunks(len(origins), len(destinations))
    if max_requests is not None and requests > max_requests:
        raise ValueError(
            f"a {len(origins)}×{len(destinations)} matrix needs {requests} routing "
            f"requests, above the budget of {max_requests}. Raise max_requests, or "
            f"self-host OSRM and raise OSRM_MAX_TABLE_CELLS, which reduces the count "
            f"in proportion."
        )

    matrix: list[list[float | None]] = [
        [None] * len(destinations) for _ in range(len(origins))
    ]
    sent = 0
    for d0 in range(0, len(destinations), dst_size):
        dst_chunk = destinations[d0 : d0 + dst_size]
        for o0 in range(0, len(origins), src_size):
            src_chunk = origins[o0 : o0 + src_size]
            payload = _get(_request_url(src_chunk, dst_chunk, profile))
            if payload.get("code") != "Ok":
                raise RoutingError(
                    f"OSRM returned {payload.get('code')}: {payload.get('message')}"
                )
            for i, row in enumerate(payload["durations"]):
                matrix[o0 + i][d0 : d0 + len(dst_chunk)] = row
            sent += 1
            if sent < requests:
                time.sleep(1)  # courtesy instance
    return matrix


@dataclass(frozen=True)
class Place:
    name: str | None
    city: str | None
    state: str | None
    country: str | None
    country_code: str | None

    def label(self) -> str:
        parts = [p for p in (self.city or self.name, self.state, self.country) if p]
        return ", ".join(parts) if parts else "unnamed location"


def reverse_geocode(lat: float, lon: float) -> Place:
    """A human-readable name for a hub location.

    Called once per hub, never per participant — both to respect the service and
    because participant coordinates have no business being sent anywhere.
    """
    query = urllib.parse.urlencode({"lat": f"{lat:.6f}", "lon": f"{lon:.6f}"})
    payload = _get(f"{PHOTON_BASE}/reverse?{query}", timeout=60)
    features = payload.get("features") or []
    if not features:
        return Place(None, None, None, None, None)
    p = features[0].get("properties", {})
    return Place(
        name=p.get("name"),
        city=p.get("city") or p.get("town") or p.get("village"),
        state=p.get("state"),
        country=p.get("country"),
        country_code=p.get("countrycode"),
    )
