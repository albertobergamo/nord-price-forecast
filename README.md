# nord-price-forecast

Live forward test of a frozen LEAR model (Lago et al., 2021) forecasting hourly day-ahead prices of the Italian NORD zone (GME MGP).

- `forecasts/D.csv`: forecast for delivery day D, committed by a GitHub Actions bot before 10:00 UTC on D-1 (in practice the evening of D-2), before the day-ahead auction for D closes.
- `scores.csv`: one row per delivery day: on-time flag and daily mean absolute error of LEAR, naive-1 and naive-7 (no prices), appended daily after the results are published.
- Dashboard: GitHub Pages (latest published forecast curve; running daily-MAE chart of LEAR vs naive-1 and naive-7).
- Pre-registration: [PREREG_FWD2.md](PREREG_FWD2.md) (active; 60 delivery days 2026-11-28 .. 2027-01-26; PASS rule fixed in advance). [PREREG_FWD.md](PREREG_FWD.md) is invalid, see Status.

## Status
- Active test: [PREREG_FWD2.md](PREREG_FWD2.md), 60 delivery days 2026-11-28 .. 2027-01-26, evaluated once with `src/fwd_evaluate.py` after the last day is scored. PASS iff MAE_LEAR <= 0.9 x best naive and one-sided Diebold-Mariano p < 0.05; more than 6 missing days = INVALID.
- [PREREG_FWD.md](PREREG_FWD.md) (window from 2026-11-08) is INVALID: 8 of 60 delivery days missing because GitHub delayed the scheduled runs (declared 2026-11-23). Its daily rows stay in `scores.csv` and are not part of the FWD2 evaluation.
- PREREG_FWD2's Procedure section says "after 2027-01-06", carried over from PREREG_FWD. The binding window is the one in its Test window section, so the evaluation runs after 2027-01-26 (noted here before any FWD2 result).

## Data and terms
Market data: Gestore dei Mercati Energetici S.p.A. (GME), day-ahead market (MGP) results. GME data is for personal, non-commercial use and must be cited. This repository contains no GME prices: the forecast job downloads them to its temporary runner disk only, and the scoring job holds them in memory only. What is published is the forecast itself and daily mean absolute errors.

Not investment advice. Research project.

## Layout
- `src/lear.py` frozen model; `src/fetch_gme.py` download/parse; `src/forecast.py` forecast; `src/score.py` scoring (daily rows only); `src/fwd_evaluate.py` pre-registered evaluation.
- `tests/test_equivalence.py` checks the model against the original research forecasts.

## Verification
For each `forecasts/D.meta.json` (D = delivery day), check that the forecast was produced by a GitHub run that started before 10:00 UTC on D-1:

```bash
D=2026-11-12                                   # delivery day to check
RUN=$(jq -r .run_id forecasts/$D.meta.json)
gh run view $RUN --json createdAt,headSha,conclusion,event
git log --diff-filter=A --format='%H %an %cI %s' -- forecasts/$D.csv   # commit that added the CSV
```

The forecast is verified if all of these hold:
1. `createdAt` of the run is before `(D-1)T10:00:00Z`, and `conclusion` is `success`.
2. `generated_at_utc` in the sidecar is also before `(D-1)T10:00:00Z`.
3. The commit that added `forecasts/D.csv` is authored by `github-actions[bot]` and its subject ends with `(run <run_id>)`.
4. That commit also contains `forecasts/D.meta.json`, and `headSha` of the run is its ancestor: `git merge-base --is-ancestor <headSha> <commit>`.

5. OpenTimestamps: `ots verify forecasts/$D.csv.ots` reports a Bitcoin attestation (block time) and it is compared with the publication of the MGP results for D. GME publishes the general provisional MGP results "not earlier than 12:55 of day D-1" (final results not earlier than 13:05), Italian local time, i.e. 11:55 UTC in winter (CET) and 10:55 UTC in summer (CEST); the MGP sitting closes at 12:00 of D-1 (Technical Rule no. 03 rev. 14 MPE, art. 2 "Timing of activities for the MGP session": https://gme.mercatoelettrico.org/Portals/0/Documents/en-US/20260113DTF03rev14MPE_en.pdf; same closing time in the GME Vademecum, updated 31 Jan 2026: https://www.mercatoelettrico.org/Portals/0/Documents/en-us/20260131VademecumBorsaElettrica_En.pdf). Note that 12:55 is a lower bound, not a fixed publication time: results cannot appear earlier, they may appear later.
   - Attestation before 12:55 local time of D-1: no look-ahead is possible.
   - Attestation after: weak evidence only; checks 1-4 remain decisive.
   Proofs are created pending by CI and completed in place by the single `ots upgrade` pass in `scripts/archive_runs.sh`; commit the upgraded `.ots` files. `ots verify` needs a local Bitcoin Core node (or use the web verifier at opentimestamps.org with the CSV and the `.ots`). The block time lags the run by hours (calendar aggregation). A missing `.ots` (the stamp step is best effort) does not invalidate a forecast. If the stamp fails, a later scheduled run (crons 13:17, 17:17, 21:17, 01:17 and 05:17 UTC) stamps the already-committed CSV (the step runs whenever the newest CSV has no `.ots`), so that `.ots` is later than the forecast run.

Note: `headSha` is the commit the run checked out when it started, so it does not contain `forecasts/D.csv`; the CSV is created by the run and committed at its end (check 3-4).

GitHub deletes run logs after 90 days by default. Run `scripts/archive_runs.sh` (writes `audit/runs.json`) at the end of the test and in any case by 2027-02-01, then commit the file.

## Changelog (infrastructure only)
See [CHANGELOG.md](CHANGELOG.md).
