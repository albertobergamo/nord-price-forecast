"""Check src/lear.py reproduces the frozen H2b predictions (power-it/data/h2b_predictions.csv) to 1e-6.
Usage: python tests/test_equivalence.py [PRICES_CSV PREDICTIONS_CSV [N_DAYS]]
Default inputs are the frozen H2b snapshot the reference predictions were made from (power-it/data/gme_nord_h2b.csv, h2b_predictions.csv,
override the folder with POWER_IT_DATA), checked against pinned sha256. Missing frozen data fails locally; with env CI=true it is skipped
loudly (unittest.SkipTest + stderr "SKIPPED: frozen H2b data not on runner"), since the data is gitignored and never on a runner. Not data/gme_nord.csv: that is the live, rolling ~740-day download
and does not cover the 2024-03.. reference dates plus the 728+7-day lookback. A hash mismatch or uncovered input always fails."""
import hashlib, os, sys, unittest
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from lear import load_prices, forecast_day, WIN, LAGS

DATA = Path(os.environ.get("POWER_IT_DATA", Path(__file__).resolve().parent.parent.parent / "power-it" / "data"))
FROZEN = {DATA / "gme_nord_h2b.csv": "1bfd97bdd25fc3a661784ad7a1c62eb2a36c21f3f73c265485615c47de1bbb6a",
          DATA / "h2b_predictions.csv": "7efa833b75585258f1c99f61f12781be651df76b043f6450b580a821918c9135"}


def run(prices=None, preds=None, n=5):
    if prices is None:
        missing = [str(f) for f in FROZEN if not f.exists()]
        if missing and os.environ.get("CI") == "true":
            msg = f"SKIPPED: frozen H2b data not on runner ({', '.join(missing)})"
            print(msg, file=sys.stderr, flush=True)
            raise unittest.SkipTest(msg)
        for f, h in FROZEN.items():
            assert f.exists(), f"frozen input missing: {f} (set POWER_IT_DATA)"
            assert hashlib.sha256(f.read_bytes()).hexdigest() == h, f"{f} is not the frozen H2b snapshot (sha256 mismatch)"
        prices, preds = FROZEN
    days, R, Pi = load_prices(prices)
    ref = pd.read_csv(preds, parse_dates=["date"])
    sample = sorted(ref.date.unique())[::len(ref.date.unique()) // n][:n]
    assert len(sample) == n, (len(sample), n)
    for D in sample:  # coverage check: D and the full calibration window + lags must be in the prices file
        assert days[0] <= D - pd.Timedelta(days=WIN + max(LAGS)) and days[-1] >= D, \
            f"{prices} covers {days[0].date()}..{days[-1].date()}, need {(D - pd.Timedelta(days=WIN + max(LAGS))).date()}..{D.date()}"
    worst = 0
    for D in sample:
        # emulate live mode: truncate data at D-1 and append a NaN row for D
        k = list(days).index(D)
        d2 = days[:k].append(pd.DatetimeIndex([D])); R2 = np.vstack([R[:k], np.full((1, 24), np.nan)]); P2 = np.vstack([Pi[:k], np.full((1, 24), np.nan)])
        p = forecast_day(d2, R2, P2, D)
        r = ref[ref.date == D].sort_values("hour")["lear"].to_numpy()
        assert len(r) == 24, (D, len(r))
        worst = max(worst, float(np.max(np.abs(p - r)))); print(D.date(), "max abs diff", np.max(np.abs(p - r)))
    assert worst < 1e-6, worst
    print("EQUIVALENT")


class TestEquivalence(unittest.TestCase):
    def test_frozen_h2b(self):
        run()


if __name__ == "__main__":
    a = sys.argv[1:]
    try:
        run(*(a[:2] or [None, None]), int(a[2]) if len(a) > 2 else 5)
    except unittest.SkipTest:
        sys.exit(0)
