"""Download GME MGP hourly price files (anonymous front-end API) and parse NORD into data/gme_nord.csv.

Raw GME data stays local (gitignored): GME terms allow personal, non-commercial use only; source: Gestore dei Mercati Energetici S.p.A.
Usage: fetch_gme.py START_YYYY-MM END_YYYY-MM [--lenient]
CLI (forecast workflow): 30 s timeout per request, 1 attempt + 3 retries with exponential backoff, exit 1 with a FATAL message on failure.
A 404 {"Message":"NoData"} is tolerated only for the final requested month, only if that month starts after the last complete day
already downloaded in this run and is exactly the month of (that day + 1) (month-end run before GME has published the next day). Any other failure is fatal, as before.
"""
import calendar, io, re, sys, time, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
import json
from zoneinfo import ZoneInfo
import pandas as pd, requests

BASE = "https://gme.mercatoelettrico.org"
PAGE = BASE + "/en-us/Home/Results/Electricity/MGP/Download/Download?valore=Prezzi"
API = BASE + "/DesktopModules/GmeDownload/API/ExcelDownload/downloadzipfile"
ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
TIMEOUT = 30  # CLI: seconds per HTTP request
TRIES = 4  # CLI: 1 attempt + 3 retries, backoff 10/20/40 s


class NoDataError(RuntimeError):
    """GME answered 404 {"Message":"NoData"} (month not published yet). Same message as before, so existing callers see no difference."""


def session(timeout=60):
    s = requests.Session(); s.headers["User-Agent"] = "Mozilla/5.0"
    html = s.get(PAGE, timeout=timeout).text
    s.headers.update({"RequestVerificationToken": re.search(r'RequestVerificationToken" type="hidden" value="([^"]+)"', html).group(1),
                      "ModuleId": re.search(r'ModuleId":(\d+)', html).group(1), "TabId": re.search(r'TabId":(\d+)', html).group(1)})
    return s


def _is_nodata(r):
    try:
        return r.status_code == 404 and json.loads(r.content) == {"Message": "NoData"}
    except ValueError:
        return False


def fetch_month_bytes(s, y, m, timeout=120):
    last = calendar.monthrange(y, m)[1]
    p = dict(DataInizio=f"{y}{m:02d}01", DataFine=f"{y}{m:02d}{last}", Date=f"{y}{m:02d}01", Mercato="MGP", Settore="Prezzi", FiltroDate="InizioFine")
    r = s.get(API, params=p, timeout=timeout)
    if r.status_code != 200 or r.content[:2] != b"PK":
        raise (NoDataError if _is_nodata(r) else RuntimeError)(f"{y}-{m:02d} status={r.status_code} head={r.content[:100]!r}")
    return r.content


def fetch_month(s, y, m):
    (RAW / f"{y}{m:02d}.zip").write_bytes(fetch_month_bytes(s, y, m))


def fetch_prices_memory(start, end, lenient=True):
    """Return NORD hourly prices as a Series indexed by (date, hour), held in memory only (nothing is written to disk)."""
    import io
    rows = []
    s = session()
    y, m = map(int, start.split("-")); ye, me = map(int, end.split("-"))
    while (y, m) <= (ye, me):
        for t in range(4):
            try:
                z = zipfile.ZipFile(io.BytesIO(fetch_month_bytes(s, y, m)))
                for n in z.namelist():
                    if re.fullmatch(r"\d{8}MGPPrezzi\.xml", n):  # hourly file only
                        for el in ET.fromstring(z.read(n)).iter("Prezzi"):
                            rows.append((el.findtext("Data"), int(el.findtext("Ora")), float(el.findtext("NORD").replace(",", "."))))
                break
            except Exception as e:
                print("retry", y, m, str(e)[:150], flush=True)  # error text only, never prices
                if t == 3:
                    if lenient: break
                    raise
                time.sleep(10 * (t + 1)); s = session()
        m += 1
        if m == 13: y, m = y + 1, 1
        time.sleep(0.5)
    df = pd.DataFrame(rows, columns=["date", "hour", "nord"])
    df["date"] = pd.to_datetime(df["date"], format="%Y%m%d")
    return df.drop_duplicates(["date", "hour"]).set_index(["date", "hour"])["nord"].sort_index()


def open_session(timeout=TIMEOUT, tries=TRIES):
    """session() with retries; raises RuntimeError("FATAL ...") after the last attempt."""
    for t in range(tries):
        try:
            return session(timeout)
        except Exception as e:
            print(f"retry session attempt {t + 1}/{tries} url={PAGE} error={str(e)[:150]}", flush=True)
            if t == tries - 1:
                raise RuntimeError(f"FATAL fetch_gme: could not open GME session after {tries} attempts; url={PAGE}; last error: {str(e)[:300]}") from e
            time.sleep(10 * 2 ** t)


def last_complete_day(zips):
    """Last date with all hours (23/24 in Europe/Rome, hours 1..24 as in src/forecast.py) in the hourly files of the given zip bytes; None if none."""
    hours = {}
    for b in zips:
        z = zipfile.ZipFile(io.BytesIO(b))
        for n in z.namelist():
            if re.fullmatch(r"\d{8}MGPPrezzi\.xml", n):  # hourly file only
                for el in ET.fromstring(z.read(n)).iter("Prezzi"):
                    h = int(el.findtext("Ora"))
                    if 1 <= h <= 24:
                        hours.setdefault(el.findtext("Data"), set()).add(h)
    rome = lambda d: d.tz_localize(ZoneInfo("Europe/Rome"))  # same expected-hours rule as src/forecast.py
    expected = lambda d: min(24, int((rome(d + pd.Timedelta(days=1)) - rome(d)) / pd.Timedelta(hours=1)))
    full = [pd.Timestamp(d) for d, hs in hours.items() if len(hs) == expected(pd.Timestamp(d))]
    return max(full) if full else None


def download(start, end, lenient=False, timeout=TIMEOUT, tries=TRIES):
    """Return {(y, m): zip bytes} for START..END (YYYY-MM). Raises RuntimeError("FATAL ...") on failure (unless lenient)."""
    out = {}
    s = open_session(timeout, tries)
    y, m = map(int, start.split("-")); ye, me = map(int, end.split("-"))
    while (y, m) <= (ye, me):
        for t in range(tries):
            try:
                out[(y, m)] = fetch_month_bytes(s, y, m, timeout); break
            except Exception as e:
                print(f"retry {y} {m} attempt {t + 1}/{tries}", str(e)[:150], flush=True)
                if t == tries - 1:
                    if isinstance(e, NoDataError) and (y, m) == (ye, me):
                        last = last_complete_day(out.values())
                        nxt = last + pd.Timedelta(days=1) if last is not None else None
                        if nxt is not None and pd.Timestamp(y, m, 1) > last and (nxt.year, nxt.month) == (y, m):  # exactly the month of (last day + 1)
                            print(f"SKIP month {y}-{m:02d}: NoData (not yet published)", flush=True)
                            print(f"::warning::SKIP month {y}-{m:02d}: NoData", flush=True); break
                    if lenient: break
                    raise RuntimeError(f"FATAL fetch_gme: month {y}-{m:02d} failed after {tries} attempts; url={API}; last error: {str(e)[:300]}") from e
                time.sleep(10 * 2 ** t); s = open_session(timeout, tries)
        m += 1
        if m == 13: y, m = y + 1, 1
        time.sleep(0.5)
    return out


def parse():
    rows = []
    for zf in sorted(RAW.glob("*.zip")):
        z = zipfile.ZipFile(zf)
        for n in z.namelist():
            if re.fullmatch(r"\d{8}MGPPrezzi\.xml", n):  # hourly file only
                for el in ET.fromstring(z.read(n)).iter("Prezzi"):
                    rows.append((el.findtext("Data"), int(el.findtext("Ora")), float(el.findtext("NORD").replace(",", "."))))
    df = pd.DataFrame(rows, columns=["date", "hour", "nord"])
    df["date"] = pd.to_datetime(df["date"], format="%Y%m%d")
    df = df.sort_values(["date", "hour"]).drop_duplicates(["date", "hour"]).reset_index(drop=True)
    df.to_csv(ROOT / "data" / "gme_nord.csv", index=False)
    return df


def main(argv):
    RAW.mkdir(parents=True, exist_ok=True)
    lenient = "--lenient" in argv
    try:
        zips = download(argv[0], argv[1], lenient)
    except RuntimeError as e:
        print(e, file=sys.stderr, flush=True)
        return 1
    for (y, m), b in zips.items():
        (RAW / f"{y}{m:02d}.zip").write_bytes(b)
    df = parse()
    print("parsed", len(df), df.date.min().date(), df.date.max().date())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
