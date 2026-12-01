"""Offline tests for src/fetch_gme.py (HTTP mocked, synthetic prices, no network).
Run: python -m unittest discover -s tests -p 'test_fetch_gme.py' -v"""
import calendar, contextlib, io, sys, tempfile, unittest, zipfile
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import fetch_gme

PAGE_HTML = 'x RequestVerificationToken" type="hidden" value="tok" x "ModuleId":1 x "TabId":2 x'


def month_zip(y, m, last_day):
    """Synthetic hourly file for y-m, days 1..last_day, with 23/24/25 hours as in Europe/Rome."""
    rome = ZoneInfo("Europe/Rome"); rows = []
    for d in range(1, last_day + 1):
        day = pd.Timestamp(y, m, d)
        n = int((day + pd.Timedelta(days=1)).tz_localize(rome).timestamp() - day.tz_localize(rome).timestamp()) // 3600
        rows += [f"<Prezzi><Data>{day:%Y%m%d}</Data><Ora>{h}</Ora><NORD>{100 + h},5</NORD></Prezzi>" for h in range(1, n + 1)]
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(f"{y}{m:02d}01MGPPrezzi.xml", "<NewDataSet>" + "".join(rows) + "</NewDataSet>")
    return b.getvalue()


class Resp:
    def __init__(self, status, content=b"", text=""): self.status_code, self.content, self.text = status, content, text


class FakeGME:
    """data: {(y, m): last published day}; any other month -> 404 {"Message":"NoData"}. Records request timeouts."""
    def __init__(self, data): self.data, self.calls = data, []

    def session_factory(self):
        fake = self
        class S:
            def __init__(self): self.headers = {}
            def get(self, url, params=None, timeout=None):
                fake.calls.append((url, params and params["DataInizio"], timeout))
                if url == fetch_gme.PAGE: return Resp(200, text=PAGE_HTML)
                y, m = int(params["DataInizio"][:4]), int(params["DataInizio"][4:6])
                if (y, m) in fake.data: return Resp(200, month_zip(y, m, fake.data[(y, m)]))
                return Resp(404, b'{"Message":"NoData"}')
        return S


def months(a, b):
    return [(p.year, p.month) for p in pd.period_range(a, b, freq="M")]


@contextlib.contextmanager
def fake(data):
    g = FakeGME(data); out = io.StringIO()
    with mock.patch.object(fetch_gme.requests, "Session", g.session_factory()), mock.patch.object(fetch_gme.time, "sleep"), \
         contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        yield g, out


class TestNoData(unittest.TestCase):
    def test_a_final_month_nodata_continues(self):
        with fake({(2026, 10): 31, (2026, 11): 30}) as (g, out):
            z = fetch_gme.download("2026-10", "2026-12")
        self.assertEqual(sorted(z), [(2026, 10), (2026, 11)])
        self.assertIn("SKIP month 2026-12: NoData (not yet published)", out.getvalue())
        self.assertIn("\n::warning::SKIP month 2026-12: NoData\n", out.getvalue())
        self.assertEqual(sum(1 for c in g.calls if c[1] == "20261201"), fetch_gme.TRIES)  # retried before skipping
        self.assertTrue(all(c[2] == 30 for c in g.calls))  # 30 s timeout on every request

    def test_b_middle_month_nodata_fails(self):
        with fake({(2026, 10): 31, (2026, 12): 1}) as (g, out):
            with self.assertRaisesRegex(RuntimeError, r"^FATAL fetch_gme: month 2026-11 failed after 4 attempts; url=.*NoData"):
                fetch_gme.download("2026-10", "2026-12")
        self.assertNotIn("SKIP", out.getvalue())

    def test_c_final_month_nodata_not_after_last_parsed_day_fails(self):
        # the October file already holds complete days of November, so November is not "after the last complete day"
        orig = month_zip
        def spill(y, m, last):
            if (y, m) != (2026, 10): return orig(y, m, last)
            b = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(orig(2026, 10, 31))) as a, zipfile.ZipFile(io.BytesIO(orig(2026, 11, 2))) as n, zipfile.ZipFile(b, "w") as z:
                z.writestr("20261001MGPPrezzi.xml", a.read("20261001MGPPrezzi.xml")); z.writestr("20261101MGPPrezzi.xml", n.read("20261101MGPPrezzi.xml"))
            return b.getvalue()
        with mock.patch(__name__ + ".month_zip", spill), fake({(2026, 10): 31}) as (g, out):
            with self.assertRaisesRegex(RuntimeError, r"^FATAL fetch_gme: month 2026-11 failed"):
                fetch_gme.download("2026-10", "2026-11")
        self.assertNotIn("SKIP", out.getvalue())

    def test_e_gap_last_day_oct31_final_month_dec_fails(self):
        # November answers 200 but holds no complete day, so the last parsed day is 2026-10-31; December (NoData) is not month(10-31 + 1 day)
        with fake({(2026, 10): 31, (2026, 11): 0}) as (g, out):
            with self.assertRaisesRegex(RuntimeError, r"^FATAL fetch_gme: month 2026-12 failed after 4 attempts"):
                fetch_gme.download("2026-10", "2026-12")
        self.assertNotIn("SKIP", out.getvalue())

    def test_f_gap_partial_previous_month_fails(self):
        # last parsed day 2026-11-15 (November only partly published): December NoData was skipped by the looser rule, now fails
        with fake({(2026, 10): 31, (2026, 11): 15}) as (g, out):
            with self.assertRaisesRegex(RuntimeError, r"^FATAL fetch_gme: month 2026-12 failed after 4 attempts"):
                fetch_gme.download("2026-10", "2026-12")
        self.assertNotIn("SKIP", out.getvalue())

    def test_c2_final_month_nodata_with_nothing_parsed_fails(self):
        with fake({}) as (g, out):
            with self.assertRaisesRegex(RuntimeError, r"^FATAL fetch_gme: month 2026-12 failed"):
                fetch_gme.download("2026-12", "2026-12")

    def test_d_month_end_replay_2026_11_30_0952_utc(self):
        now = pd.Timestamp("2026-11-30 09:52:24")  # run 46394638297; same args as forecast.yml: date -u -d '-740 days' / '+1 day' +%Y-%m
        start, end = f"{now - pd.Timedelta(days=740):%Y-%m}", f"{now + pd.Timedelta(days=1):%Y-%m}"
        self.assertEqual((start, end), ("2024-11", "2026-12"))
        data = {ym: calendar.monthrange(*ym)[1] for ym in months("2024-11", "2026-11")}  # GME had published through 2026-11-30, nothing for December
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(fetch_gme, "ROOT", Path(tmp)), \
             mock.patch.object(fetch_gme, "RAW", Path(tmp) / "data" / "raw"), fake(data) as (g, out):
            (Path(tmp) / "data").mkdir()
            rc = fetch_gme.main([start, end])
            df = pd.read_csv(Path(tmp) / "data" / "gme_nord.csv", parse_dates=["date"])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("SKIP month 2026-12: NoData (not yet published)", out.getvalue())
        self.assertIn("\n::warning::SKIP month 2026-12: NoData\n", out.getvalue())
        self.assertEqual((df.date.min(), df.date.max()), (pd.Timestamp("2024-11-01"), pd.Timestamp("2026-11-30")))
        self.assertEqual(df.groupby("date").size().loc["2026-10-25"], 25)  # DST day parsed as before


class TestLibraryVsCli(unittest.TestCase):
    def test_session_failure_raises_in_library_and_exits_1_in_cli(self):
        def boom(*a, **k): raise ConnectionError("stall")
        with mock.patch.object(fetch_gme, "session", boom), mock.patch.object(fetch_gme.time, "sleep"), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, r"^FATAL fetch_gme: could not open GME session after 4 attempts"):
                fetch_gme.download("2026-10", "2026-11")
            err = io.StringIO()
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(fetch_gme, "RAW", Path(tmp)), contextlib.redirect_stderr(err):
                self.assertEqual(fetch_gme.main(["2026-10", "2026-11"]), 1)
            self.assertIn("FATAL fetch_gme", err.getvalue())

    def test_score_path_unchanged(self):
        # fetch_prices_memory (used by src/score.py): original 60 s / 120 s timeouts, lenient, no SKIP logic
        with fake({(2026, 11): 30}) as (g, out):
            px = fetch_gme.fetch_prices_memory("2026-11", "2026-12")
        self.assertEqual(px.index.get_level_values(0).max(), pd.Timestamp("2026-11-30"))
        self.assertEqual({c[2] for c in g.calls if c[0] == fetch_gme.PAGE}, {60})
        self.assertEqual({c[2] for c in g.calls if c[0] == fetch_gme.API}, {120})
        self.assertNotIn("SKIP", out.getvalue())
        with fake({}) as (g, out):  # a bare session() failure still propagates as the original exception type
            with mock.patch.object(fetch_gme.requests, "Session", side_effect=ConnectionError("x")):
                with self.assertRaises(ConnectionError):
                    fetch_gme.session()


if __name__ == "__main__":
    unittest.main()
