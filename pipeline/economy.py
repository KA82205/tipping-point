"""State economic conditions, as in Enns et al. (2024) Appendix 2.

Monthly percent change in the Philadelphia Fed State Coincident Index, each month
weighted delta**(15 - q) where q is the quarter of the presidency (q = 1 is the
first quarter, q = 14 the April-June quarter of the election year). The value is
the weighted average of the monthly changes.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

STATES = ["AL","AK","AZ","AR","CA","CO","CT","DE","FL","GA","HI","ID","IL","IN","IA","KS","KY",
          "LA","ME","MD","MA","MI","MN","MS","MO","MT","NE","NV","NH","NJ","NM","NY","NC","ND",
          "OH","OK","OR","PA","RI","SC","SD","TN","TX","UT","VT","VA","WA","WV","WI","WY"]

FRED_URL = "https://api.stlouisfed.org/fred/series/observations"
# The Philadelphia Fed's own file of the state indexes, which FRED copies. FRED posts each month a few days after the
# Philadelphia Fed does, now and then longer; the file is read only when FRED is read, and used only when it is ahead.
PHILADELPHIA_URL = "https://www.philadelphiafed.org/-/media/FRBP/Assets/Surveys-And-Data/coincident/coincident-revised.xls"


def month_index(ym):
    y, m = map(int, ym[:7].split("-"))
    return y * 12 + (m - 1)


def fetch_fred(series_id, api_key, start="2024-12-01", tries=4, wait=3.0):
    """Return [(YYYY-MM, value)] for a FRED series. Missing values ('.') are skipped.

    FRED now and then answers one request in fifty with HTTP 500, or not at all. Those faults pass, so a failed
    read is tried again (after 3, 6 and 12 seconds) before it counts as failed. A request FRED rejects outright
    (a bad key or series name, HTTP 4xx) is not tried again.
    """
    qs = urllib.parse.urlencode({"series_id": series_id, "api_key": api_key,
                                 "file_type": "json", "observation_start": start})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(f"{FRED_URL}?{qs}", timeout=30) as r:
                obs = json.load(r)["observations"]
            break
        except urllib.error.HTTPError as err:
            if (err.code < 500 and err.code != 429) or attempt == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
            if attempt == tries - 1:
                raise
        time.sleep(wait * 2 ** attempt)
    return [(o["date"][:7], float(o["value"])) for o in obs if o["value"] not in (".", "")]


def read_philadelphia(start="2024-12", url=PHILADELPHIA_URL, data=None):
    """The state coincident indexes from the Philadelphia Fed's own file: {state: [(YYYY-MM, index)]} from `start`,
    rounded to two places as FRED gives them. `data`: the file's bytes, for a test. The file is in the older Excel
    format, read with the xlrd package (installed by the workflow); nothing else in the pipeline needs a package."""
    import xlrd
    if data is None:
        req = urllib.request.Request(url, headers={"User-Agent": "tipping-point-forecast/1.0 (+https://ka82205.github.io/tipping-point/)"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
    book = xlrd.open_workbook(file_contents=data)
    sheet = book.sheet_by_name("Indexes") if "Indexes" in book.sheet_names() else book.sheet_by_index(0)
    head = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]
    if head[0].lower() != "date" or not set(STATES) <= set(head):
        raise ValueError(f"the file's columns are not the ones expected: {head[:6]}")
    col = {st: head.index(st) for st in STATES}
    out = {st: [] for st in STATES}
    for r in range(1, sheet.nrows):
        d = xlrd.xldate_as_datetime(sheet.cell_value(r, 0), book.datemode)
        ym = f"{d.year}-{d.month:02d}"
        if ym < start[:7]:
            continue
        for st in STATES:
            v = sheet.cell_value(r, col[st])
            if v not in ("", None):
                out[st].append((ym, round(float(v), 2)))
    return out


def weighted_change(series, term_start, end_month, delta, nowcast=True):
    """series: [(YYYY-MM, index)] sorted, including the month before term_start.

    Returns (value, last_month_used). If data stop before end_month and nowcast is
    True, quarters are shifted so the latest available quarter gets the top weight
    (delta**1), i.e. 'as if the election-year June were the latest month'.
    """
    s = dict(series)
    t0, t_end = month_index(term_start), month_index(end_month)
    months = sorted(m for m in s if t0 <= month_index(m) <= t_end)
    if not months:
        raise ValueError("no data in window")
    last_q = (month_index(months[-1]) - t0) // 3 + 1
    shift = (14 - last_q) if nowcast else 0
    num = den = 0.0
    for m in months:
        prev_i = month_index(m) - 1
        prev = next((v for k, v in s.items() if month_index(k) == prev_i), None)
        if prev is None:
            continue
        pct = 100.0 * (s[m] / prev - 1.0)
        q = (month_index(m) - t0) // 3 + 1 + shift
        w = delta ** (15 - q)
        num += w * pct
        den += w
    return num / den, months[-1]


def build_economy(cfg, api_key=None, cache_dir=None, fetch=fetch_fred, stale=None, ahead=None, info=None):
    """Return {delta: {state: value}}, last_month, raw series. Signed toward the Democrat if configured.

    If a state's series cannot be read today, the last good read of it (cache_dir) is used, and the state is added
    to the list passed as `stale`. Without a last good read the error stands: no state is ever left out or guessed.
    ahead: when given, a reader of the Philadelphia Fed's own file (read_philadelphia). If that file runs to a later
    month than FRED does for every state, its figures are used for all of them, the same numbers FRED posts days
    later; if it cannot be read, FRED's stand. info: a dict told where the figures came from ("source").
    """
    e, el = cfg["economy"], cfg["election"]
    start = f"{int(el['term_start_month'][:4]) - 1}-12-01"
    raw = {}
    for st in STATES:
        sid = e["fred_series_template"].format(state=st)
        saved = os.path.join(cache_dir, f"{sid}.json") if cache_dir else None
        try:
            raw[st] = fetch(sid, api_key, start)
        except Exception as err:      # noqa: BLE001  (network faults come in many classes)
            if not (saved and os.path.exists(saved)):
                raise
            raw[st] = [(m, v) for m, v in json.load(open(saved))]
            if stale is not None:
                stale.append(st)
            print(f"WARNING: could not read {sid} from FRED ({err}); using the last good read, through {raw[st][-1][0]}")
            continue
        if saved:
            os.makedirs(cache_dir, exist_ok=True)
            with open(saved, "w") as f:
                json.dump(raw[st], f)
    source = "FRED"
    if ahead is not None:
        fred_last = min(raw[st][-1][0] for st in STATES)
        try:
            pf = ahead()
            pf_last = min(pf[st][-1][0] for st in STATES)
        except Exception as err:  # noqa: BLE001  a second source never stops the run
            print(f"WARNING: could not read the Philadelphia Fed's file of state indexes ({type(err).__name__}: {err}); FRED's figures are used")
            pf = None
        if pf and pf_last > fred_last:
            print(f"FRED's state indexes run through {fred_last}; the Philadelphia Fed's own file runs through {pf_last}, so its figures are used")
            raw, source = {st: list(pf[st]) for st in STATES}, "Philadelphia Fed"
            if stale is not None:
                stale.clear()          # the figures are fresh from the source, whatever FRED did today
            if cache_dir:
                os.makedirs(cache_dir, exist_ok=True)
                for st in STATES:
                    with open(os.path.join(cache_dir, f"{e['fred_series_template'].format(state=st)}.json"), "w") as f:
                        json.dump(raw[st], f)
    # Which source the saved copies came from, so that an hour that reuses them (FRED is not read every hour) says so.
    marker = os.path.join(cache_dir, "economy_source.json") if cache_dir else None
    if ahead is not None and marker:
        with open(marker, "w") as f:
            json.dump({"source": source}, f)
    elif ahead is None and marker and os.path.exists(marker):
        source = json.load(open(marker)).get("source", source)
    if info is not None:
        info["source"] = source
    sign = -1.0 if (e.get("signed_by_incumbent_party") and el["incumbent_party"] == "R") else 1.0
    out, last = {}, None
    for d in e["delta_grid"]:
        vals = {}
        for st in STATES:
            v, last_m = weighted_change(raw[st], el["term_start_month"], el["economy_end_month"], d)
            vals[st] = sign * v
            last = last_m if last is None or last_m < last else last
        # The Philadelphia Fed has no index for the District of Columbia. As in the authors' data, the District is
        # treated as a state whose index is Maryland's and Virginia's averaged month by month. That is not the same
        # as averaging the two states' finished figures, which gives each state half: averaging the indexes gives
        # each state its share of the two indexes (Virginia 0.47 to 0.51 in the authors' replication file).
        a, b = e["dc_from"]
        other = dict(raw[b])
        dc = [(m, (v + other[m]) / 2) for m, v in raw[a] if m in other]
        vals["DC"] = sign * weighted_change(dc, el["term_start_month"], el["economy_end_month"], d)[0]
        out[d] = vals
    return out, last, raw
