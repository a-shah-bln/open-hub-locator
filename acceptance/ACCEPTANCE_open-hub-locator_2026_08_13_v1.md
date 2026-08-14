# Acceptance Protocol — open-hub-locator — August 13, 2026 — v1

Audited against: ISO/IEC 25051 (product acceptance) · ISO/IEC 25010 (quality model) · ISO 19011 (audit)
Target: `./open-hub-locator` · release candidate, not yet published
Auditor: `/tuev`, strict mode · Python 3.11 · commit at audit start `c0b2d07`

## Verdict:  ✅ DEPLOY-READY  (0 blockers, 3 warnings)

Revised after re-audit: blocker 2's first fix was rejected as a documented limitation
rather than a repair, and replaced. See *Findings fixed during the audit*.

Three findings were fixed before this verdict was issued — two blockers and one
performance defect. They are recorded below under *Findings fixed during the audit*,
because a protocol that reported only the final state would hide what the gate was for.
One of the three was found by the owner questioning the result, not by the gate.

---

## ISO 25051 core

| Criterion | Verdict | Evidence |
|---|---|---|
| Correctness | PASSED | `python3 -m pytest -q` → `39 passed`, exit 0. Placement, assignment, geometry and service behaviour each covered. Live check against OSRM: Berlin→Hamburg 2–5 h band, Munich→Hamburg strictly greater. |
| Completeness | PASSED | Every documented entry point exists and returns the documented structure: `locate_hubs`, `select_hub_location`, `cluster`, `medoid`, `haversine_km`, `duration_matrix`, `reverse_geocode`, `Objective`, `Hub`, `Assignment`, `Result`. CLI exposes `--min-samples --max-eps-km --max-travel-hours --objective --no-names --out`. |
| Robustness | PASSED (after fix) | Six malformed inputs each produce a one-line message and exit 1, no traceback: missing file, directory, non-UTF-8, empty, invalid coordinate, non-numeric, too few points. Unroutable point and over-cap point are reported with reasons, not converted into assignments. |
| Documentation | PASSED | Every quantitative claim in README re-derived: example CLI output regenerated from a live run; the Augsburg→Munich placement change measured; the `total`/`longest` table (Potsdam 356/134 vs Leipzig 393/129) measured; the 40-candidate narrowing matches `MAX_CANDIDATES`. |

---

## Summary

- Checked: 4 core + 8 characteristics + data protection — **Passed 13 · Failed 0 · N/A 2**
- 3 findings fixed during the audit (2 blockers, 1 performance); 3 warnings remain, none blocking.

## Blockers

None open.

### Findings fixed during the audit

1. **[Robustness] A missing input file produced a raw Python traceback.**
   Evidence: `python3 -m hub_locator /tmp/tuev/missing.csv` → `Traceback (most recent call last)`, exit 1.
   Fix: `hub_locator/cli.py::read_points` now handles `FileNotFoundError`, `IsADirectoryError`,
   `PermissionError` and `UnicodeDecodeError` with a message naming the file and the problem.
   Re-verified: `/tmp/tuev/missing.csv: no such file`, exit 1, traceback count 0.
   Regression tests added: 4.

2. **[Reliability] Inputs above ~99 hubs could not be processed at all.**
   Evidence: 1,000 points with default `min_samples=3` produce 147–157 clusters; the
   assignment step chunked only the origin dimension, so more destinations than fitted a
   single request raised `136 destinations leaves no room for origins` — after the run had
   already spent one placement request per cluster against a courtesy service.

   **First attempt, rejected.** The limit was moved earlier and the message improved. That
   made the failure cheap and legible but left the tool unable to do the job, which is a
   documented limitation rather than a fix. Recorded because the distinction is the point of
   this gate.

   Fix: `duration_matrix` now chunks **both** dimensions and stitches the result, so there
   is no ceiling on participants or hubs. `plan_chunks` picks the split that covers the
   matrix in the fewest requests; `estimate_requests` prices a job before anything is sent;
   `max_requests` (default 500) refuses one over budget, naming the cost and the remedies.

   Re-verified three ways: the stitched matrix equals a single-request matrix on synthetic
   data with the limit forced to 12 (`test_matrix_stitches_chunks_into_the_right_answer`);
   the same equality holds against the live OSRM instance with the limit forced to 4, six
   chunks, identical to within one second; and 1,000 points now complete with >99 hubs and
   all 1,000 participants assigned (`test_a_thousand_points_completes`). Cost for the
   load of 1,500 participants and 30 hubs: 5 requests (see finding 3).
   Regression tests added: 8.

3. **[Performance] The per-request limit was modelled wrongly, at roughly a quarter of
   the real allowance.**
   `MAX_COORDS_PER_REQUEST = 100` was an assumption, and the limit is not a coordinate
   count at all. Probing the public instance established two limits:
   `sources × destinations ≤ 10,000` (101×100 → `{"code":"TooBig"}`) and a request URL
   under about 8 KB (520 coordinates → HTTP 414). Found by web research prompted by the
   owner asking whether the approach was right, not by the gate's own checks — recorded
   as such.
   Fix: chunk planning now fills both budgets, with URL length computed by the same
   function that builds the real URL. Cost for 1,500 participants across 30 hubs falls
   from 22 requests to 5; the 1,000-point 147-hub case from 60 to 15.
   Re-verified: every planned chunk shape sent to the live instance — 304×30 at 7,966
   URL bytes, 204×49, 200×50, 20×5 — each returning a correctly shaped, fully populated
   matrix. `test_plan_chunks_uses_the_budget_it_has` asserts at least 90% of the cell
   budget is used, so the same class of cost bug cannot return unnoticed.
   Regression tests added: 3.

## Warnings

1. **[Performance] Throughput is bounded by request pacing against a courtesy service.**
   Local computation is fast — 1,000 points cluster and assign in 445 ms with routing
   stubbed. The remaining constraint is the one-second pace between requests: 5 requests for
   1,500 participants and 30 hubs, 15 for the 1,000-point 147-hub case. Bounded, priced
   before it is spent, and reduced further by self-hosting. A warning rather than a
   finding, because there is nothing left to fix in the code.

2. **[Compatibility] `max_eps_km` does not bound cluster extent.**
   It bounds the neighbourhood OPTICS considers; with the default `xi` extraction a cluster
   can span more. Documented in the `cluster` docstring and constrained downstream by
   `max_travel_hours`, which is the constraint that actually binds. Noted because the
   parameter name invites the wrong reading.

3. **[Usability] Routing quality varies by region and the tool cannot detect where.**
   OSM road coverage and speed tagging are uneven. There is no automated check for this;
   the README instructs validating against known routes before trusting an unfamiliar
   region. Inherent to the data source, not to this code.

---

## Full checklist

| # | Characteristic | Criterion | Verdict | Evidence |
|---|---|---|---|---|
| 1 | Functional suitability | covered by 25051 core | PASSED | 39 tests, exit 0 |
| 2 | Reliability | retry/backoff; no fabricated data; no size ceiling | PASSED | Both matrix dimensions chunked and stitched, verified against a single-request result live. `_get` retries twice with 2 s / 4 s backoff, then raises `RoutingError`; `None` durations are propagated as unassigned, never replaced by a large number; CLI writes no partial result on `RoutingError` |
| 3 | Performance | measured, no timeout risk | PASSED (warning 1) | 50 pts 14 ms · 200 pts 54 ms · 1,000 pts 445 ms, routing stubbed. Live 20-point/5-hub run completes in seconds |
| 4 | Usability / scope | English output; limits stated; unambiguous docstrings | PASSED | `summary()` names the objective, per-hub longest journey and candidate count; unassigned entries carry a reason string |
| 5 | Security | secret scan; dependency audit | PASSED | No tracked `.env`. Pattern scan over all tracked files for `AIza…`, `sk-…`, `gh[pousr]_…`, `AKIA…`, `Bearer …`, JWT, `pat-…`: no matches. No `key=`/`token=`/`password=` literals. `pip-audit -r` on declared ranges: *No known vulnerabilities found*. OSV.dev for the exact versions in use — numpy 2.4.1, scikit-learn 1.8.0: no known vulnerabilities. Outbound hosts limited to `router.project-osrm.org` and `photon.komoot.io` |
| 6 | Maintainability | tests for new logic; compiles clean; deps declared | PASSED | 39 tests; placement and assignment tested separately with the matrix injected, so the suite runs offline; `py_compile` clean on all modules; `numpy>=1.24`, `scikit-learn>=1.3` declared in `pyproject.toml` |
| 7 | Deploy readiness | — | N/A | A library and CLI, not a service. No Dockerfile, no `deploy.sh`, nothing deployed. Release is a `git push` plus `gh repo create` |
| 8 | Compatibility | upstream API shape matches assumptions | PASSED | OSRM `table` with `sources`/`destinations` subsetting verified live (`code: Ok`, 4×2 matrix). Photon `reverse` verified live (`countrycode: DE`). Both endpoints overridable via `OSRM_BASE` / `PHOTON_BASE` |

---

## Data protection

Audited against: GDPR articles · ISO/IEC 27701 (PIMS) · ISO/IEC 27018 (cloud PII).

**Does this tool process personal data?** Yes. Participant coordinates are personal data,
and home locations are among the more sensitive kinds because they cannot be changed after
disclosure.

**A green technical section below does NOT mean GDPR-compliant.** The items under
*Needs DPO/legal* must be signed off by a human before that claim can be made.

### Technically checked

| Criterion | GDPR/ISO | Verdict | Evidence |
|---|---|---|---|
| Data minimisation | Art. 5(1)(c) | PASSED | Interception of all outbound requests shows coordinates only. No ids, names or other CSV columns are transmitted. Photon receives hub coordinates only — never a participant position |
| No PII in logs | Art. 5(1)(f) · 32 | PASSED | `grep` for `print(`/`logging.` across `hub_locator/*.py`: no logging or printing in any library module. The CLI prints hub summaries and writes coordinates only to the operator's own output file |
| Transport encrypted | Art. 32 | PASSED | Both defaults are HTTPS; `_get` performs no downgrade |
| No PII at rest in the repository | Art. 5(1)(c) | PASSED | `git ls-files`: 12 files, example CSV synthetic. `.gitignore` blocks `participants.csv`, `people.csv`, `*_real.csv`, `out*.csv`, `assignments*.csv`, `.env*` |
| Third-party disclosure identified | Art. 13(1)(e) · 28 | PASSED (documented, see warning) | Every participant coordinate is sent to the OSRM instance, in the URL path, and therefore lands in that service's request logs. Measured, not assumed. Documented in README § Data protection with a per-service table |
| Processor substitution possible | Art. 28 | PASSED | `OSRM_BASE` and `PHOTON_BASE` are environment-overridable, so a self-hosted instance keeps coordinates inside the operator's own infrastructure. Verified: override applied |

**Warning — not a blocker, but the material data-protection fact about this tool.**
Using the public OSRM instance discloses every participant's coordinate to a third party
whose hosting jurisdiction this gate did not establish, with no data processing agreement
in place. That is a decision for the controller, not for the tool. For real personal data
the documented and supported configuration is a self-hosted OSRM.

### Needs DPO/legal (open, not "passed")

- [ ] **Art. 6** lawful basis for processing participants' home locations for hub planning
- [ ] **Art. 28** DPA with the routing and geocoding operators — absent for public instances; resolved by self-hosting
- [ ] **Art. 30** RoPA entry, if used on real participant data
- [ ] **Art. 13(1)(e)** participants informed that their location is transmitted to a routing service
- [ ] **Art. 44–49** transfer mechanism, if the chosen instance is hosted outside the EEA — jurisdiction of `router.project-osrm.org` not established by this gate
- [ ] **Art. 5(1)(e) · 17** retention of input and output files; both contain personal data

---

## Reproducibility

```bash
cd ./open-hub-locator
python3 -m pytest -q                                   # 39 passed
python3 -m pytest -q -m "not network"                  # 37 passed, 2 deselected
find . -name '*.py' -not -path './.git/*' -exec python3 -m py_compile {} +
git ls-files | grep -iE '\.env$'                       # empty
git ls-files -z | xargs -0 grep -nIE 'AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|Bearer [A-Za-z0-9._-]{20,}'
printf 'numpy>=1.24\nscikit-learn>=1.3\n' > /tmp/reqs.txt && pip-audit -r /tmp/reqs.txt
python3 -m hub_locator examples/participants_example.csv --max-travel-hours 3
python3 -m hub_locator /nonexistent.csv                # honest message, exit 1
```
