"""Command line interface.

    python -m hub_locator examples/participants_example.csv
    python -m hub_locator people.csv --max-travel-hours 4 --min-samples 5
    python -m hub_locator people.csv --out assignments.csv
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from .core import Objective, locate_hubs
from .routing import RoutingError

LAT_KEYS = ("latitude", "lat", "y")
LON_KEYS = ("longitude", "lon", "lng", "long", "x")


def _find_key(fieldnames: list[str], candidates: tuple[str, ...]) -> str:
    lowered = {f.lower().strip(): f for f in fieldnames}
    for c in candidates:
        if c in lowered:
            return lowered[c]
    raise SystemExit(
        f"could not find a column for {candidates[0]} — looked for {list(candidates)}, "
        f"found {fieldnames}"
    )


def read_points(path: Path) -> tuple[list[dict], list[tuple[float, float]], str]:
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except FileNotFoundError:
        raise SystemExit(f"{path}: no such file") from None
    except IsADirectoryError:
        raise SystemExit(f"{path} is a directory, not a CSV file") from None
    except PermissionError:
        raise SystemExit(f"{path}: not readable") from None
    except UnicodeDecodeError:
        raise SystemExit(
            f"{path} is not readable as UTF-8 text — is it a spreadsheet rather "
            "than a CSV export?"
        ) from None
    if not rows:
        raise SystemExit(f"{path} has no rows")
    fields = list(rows[0].keys())
    lat_key = _find_key(fields, LAT_KEYS)
    lon_key = _find_key(fields, LON_KEYS)
    id_key = next((f for f in fields if f.lower().strip() in ("id", "name", "ref")), "")

    points: list[tuple[float, float]] = []
    for n, r in enumerate(rows, start=2):
        try:
            lat, lon = float(r[lat_key]), float(r[lon_key])
        except (TypeError, ValueError):
            raise SystemExit(f"{path} line {n}: cannot read coordinates") from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise SystemExit(f"{path} line {n}: {lat},{lon} is not a valid coordinate")
        points.append((lat, lon))
    return rows, points, id_key


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="hub_locator",
        description="Group participants into regional hubs by driving time, "
        "using OpenStreetMap data only.",
    )
    p.add_argument("csv", type=Path, help="CSV with latitude and longitude columns")
    p.add_argument("--min-samples", type=int, default=3,
                   help="minimum participants to form a hub (default 3)")
    p.add_argument("--max-eps-km", type=float, default=400.0,
                   help="clustering neighbourhood bound in km (default 400)")
    p.add_argument("--max-travel-hours", type=float, default=6.0,
                   help="above this a participant is left unassigned (default 6)")
    p.add_argument("--objective", choices=[o.value for o in Objective],
                   default=Objective.TOTAL.value,
                   help="what hub placement optimises: 'total' travel time of the "
                        "group, or the 'longest' single journey (default total)")
    p.add_argument("--no-names", action="store_true",
                   help="skip reverse geocoding of hub locations")
    p.add_argument("--out", type=Path, default=None,
                   help="write per-participant assignments to this CSV")
    args = p.parse_args(argv)

    rows, points, id_key = read_points(args.csv)

    try:
        result = locate_hubs(
            points,
            min_samples=args.min_samples,
            max_eps_km=args.max_eps_km,
            max_travel_hours=args.max_travel_hours,
            objective=Objective(args.objective),
            name_hubs=not args.no_names,
        )
    except RoutingError as exc:
        print(f"routing failed: {exc}", file=sys.stderr)
        print("no partial result is written — a hub list built on a failed matrix "
              "would look complete and be wrong.", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(result.summary())

    if args.out:
        with args.out.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "latitude", "longitude", "hub", "hub_location",
                        "travel_minutes", "note"])
            for a in result.assignments:
                row = rows[a.point_index]
                hub = result.hubs[a.hub_index] if a.assigned else None
                w.writerow([
                    row.get(id_key, a.point_index) if id_key else a.point_index,
                    points[a.point_index][0],
                    points[a.point_index][1],
                    hub.index if hub else "",
                    hub.label if hub else "",
                    f"{a.travel_minutes:.0f}" if a.travel_minutes is not None else "",
                    a.reason,
                ])
        print(f"\nwritten to {args.out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
