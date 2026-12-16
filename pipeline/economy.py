"""State economic conditions, as in Enns et al. (2024) Appendix 2.

Monthly percent change in the Philadelphia Fed State Coincident Index, each month
weighted delta**(15 - q) where q is the quarter of the presidency (q = 1 is the
first quarter, q = 14 the April-June quarter of the election year). The value is
the weighted average of the monthly changes.
"""
import datetime as dt
import json
import math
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


# What a state's index can and cannot do, measured on every month of all fifty indexes from 1979 to October 2026
# (28,632 monthly changes). Outside the spring of 2020 no index moved more than 7.5% in a month (Louisiana, the month of
# Hurricane Katrina). In April 2020 the median state fell 14.8% and Nevada 56.1%, and in the two months after it indexes
# rose by up to 30.6%. So a change of more than BIG_MOVE in a month is believed when the states as a group are in
# upheaval, the median state's own change beyond UPHEAVAL that month or in one of the three before it, and held back
# otherwise: it is then one state's figure against forty-nine, which is a slip far more often than an event.
BIG_MOVE = 20.0      # percent in a month
UPHEAVAL = 5.0       # percent in a month, the median state
HOLD_DAYS = 7        # a read that is held back and goes on reading the same way is taken at its word after this long


def read_error(rows):
    """What is wrong with a series as read, in a few words, or None when it has the form of one: a list of
    (YYYY-MM, index), months in order with none twice, every index a finite number above zero."""
    if not isinstance(rows, (list, tuple)) or not rows:
        return "no figures"
    last = ""
    for r in rows:
        if not isinstance(r, (list, tuple)) or len(r) != 2 or not isinstance(r[0], str) or len(r[0]) != 7 or r[0][4] != "-":
            return "not a list of months and figures"
        if r[0] <= last:
            return f"{r[0]} is listed twice" if r[0] == last else f"the months are out of order at {r[0]}"
        last = r[0]
        if isinstance(r[1], bool) or not isinstance(r[1], (int, float)) or not math.isfinite(r[1]) or r[1] <= 0:
            return f"an index of {r[1]!r} in {r[0]}"
    return None


def monthly_changes(rows):
    """{month: percent change from the month before}, for the months whose month before is listed too."""
    return {m: 100.0 * (v / v0 - 1.0) for (m0, v0), (m, v) in zip(rows, rows[1:]) if month_index(m) - month_index(m0) == 1}


def big_moves(series):
    """{state: [(month, percent change)]}: each change of more than BIG_MOVE in a month that the other states do not
    bear out (see BIG_MOVE above). series: {state: rows} for every state, each already in the form of a series."""
    ch = {st: monthly_changes(rows) for st, rows in series.items()}
    median = {}
    for m in sorted({m for c in ch.values() for m in c}):
        v = sorted(c[m] for c in ch.values() if m in c)
        if 2 * len(v) > len(ch):       # a month only a few states have says nothing of the states as a group
            median[month_index(m)] = v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2
    upheaval = lambda m: any(abs(median.get(month_index(m) - k, 0.0)) > UPHEAVAL for k in range(4))  # noqa: E731
    out = {st: [(m, c) for m, c in sorted(c.items()) if abs(c) > BIG_MOVE and not upheaval(m)] for st, c in ch.items()}
    return {st: v for st, v in out.items() if v}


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


def build_economy(cfg, api_key=None, cache_dir=None, fetch=fetch_fred, stale=None, ahead=None, info=None, today=None):
    """Return {delta: {state: value}}, last_month, raw series. Signed toward the Democrat if configured.

    If a state's series cannot be read today, the last good read of it (cache_dir) is used, and the state is added
    to the list passed as `stale`. Without a last good read the error stands: no state is ever left out or guessed.
    A read is checked before it is used or saved, and one that fails a check is treated as a read that failed:
      - it must have the form of a series (read_error): months in order, none twice, every index above zero;
      - it may add months to the last good read and revise its figures, but not lose a month that read has;
      - it may not move by more than BIG_MOVE in a month unless the other states bear that out (big_moves).
    The last two can, once in a great while, be true of a real release. A read held back for either reason that still
    reads the same way HOLD_DAYS later is taken at its word. `today`: the day, for counting those days.
    Every state is judged over the same months: if the states' series end in different months (a release caught half
    posted), the months after the earliest of those ends are not counted for any state.
    ahead: when given, a reader of the Philadelphia Fed's own file (read_philadelphia). If that file runs to a later
    month than FRED does for every state, its figures are today's for all of them, the same numbers FRED posts days
    later, and they pass the same checks; if it cannot be read, or has not the form of fifty series, FRED's stand.
    (While FRED is behind, its shorter series are not held against the saved copies of the file's.) info: a dict told
    where the figures came from ("source") and which states' figures are the last good read's because today's could
    not be used ("held").
    """
    e, el = cfg["economy"], cfg["election"]
    start = f"{int(el['term_start_month'][:4]) - 1}-12-01"
    today = today or dt.date.today()
    sid_of = lambda st: e["fred_series_template"].format(state=st)  # noqa: E731
    path_of = lambda st: os.path.join(cache_dir, f"{sid_of(st)}.json") if cache_dir else None  # noqa: E731
    marker = os.path.join(cache_dir, "economy_source.json") if cache_dir else None
    was = {}
    if marker and os.path.exists(marker):
        try:
            was = json.load(open(marker)) or {}
        except ValueError:
            was = {}
    waiting = dict(was.get("waiting") or {})      # {state: the day a read of it was first held back}, see HOLD_DAYS
    taken = {st: list(v) for st, v in (was.get("taken") or {}).items()}   # {state: months whose big move was taken at its word}

    def saved_copy(st):
        p = path_of(st)
        if not (p and os.path.exists(p)):
            return None
        rows = [(m, v) for m, v in json.load(open(p))]
        return rows if read_error(rows) is None else None

    # 1. FRED, state by state. A read that fails, or has not the form of a series, is a read that failed.
    fred, failed, saved = {}, {}, {}
    for st in STATES:
        saved[st] = saved_copy(st)
        try:
            got = [(m, v) for m, v in fetch(sid_of(st), api_key, start)]
        except Exception as err:      # noqa: BLE001  (network faults come in many classes)
            if saved[st] is None:
                raise
            failed[st] = str(err)
            continue
        bad = read_error(got)
        if bad:
            if saved[st] is None:
                raise ValueError(f"{sid_of(st)}: {bad}")
            failed[st] = f"the read was refused: {bad}"
            continue
        fred[st] = got

    # 2. Whose figures are today's. The Philadelphia Fed's own file, when it runs to a later month than FRED does for
    #    every state (FRED copies it a few days late) and has the form of fifty series; otherwise FRED's.
    source, fresh = "FRED", dict(fred)
    if ahead is not None:
        fred_last = min((fred.get(st) or saved[st])[-1][0] for st in STATES)
        try:
            pf = ahead()
            pf = {st: [(m, v) for m, v in pf[st]] for st in STATES}
            pf_last = min(pf[st][-1][0] for st in STATES)
            if pf_last > fred_last:
                bad = next((f"{st}: {read_error(pf[st])}" for st in STATES if read_error(pf[st])), None)
                if bad:
                    raise ValueError(bad)
                print(f"FRED's state indexes run through {fred_last}; the Philadelphia Fed's own file runs through {pf_last}, so its figures are used")
                source, fresh, failed = "Philadelphia Fed", pf, {}      # fresh from the source, whatever FRED did today
        except Exception as err:  # noqa: BLE001  a second source never stops the run
            print(f"WARNING: could not read the Philadelphia Fed's file of state indexes ({type(err).__name__}: {err}); FRED's figures are used")
    place = "FRED" if source == "FRED" else "the Philadelphia Fed's file"

    # 3. Today's figures against the last good read of each state: no month lost, no leap that the other states do
    #    not bear out. A read that fails either is held back, for HOLD_DAYS at most.
    def hold(st, why, months=()):
        """Is this read held back? Not once it has read the same way for HOLD_DAYS, and not when there is nothing else."""
        since = dt.date.fromisoformat(waiting.get(st) or today.isoformat())
        if saved[st] is None or (today - since).days >= HOLD_DAYS:
            if saved[st] is not None:
                print(f"NOTE: {sid_of(st)} has read the same way since {since} ({why}); it is taken at its word")
                if months:
                    taken[st] = sorted(set(taken.get(st, [])) | set(months))
            waiting.pop(st, None)
            return False
        waiting[st] = since.isoformat()
        failed[st] = f"the read was refused: {why}"
        return True

    lost_of = lambda st: sorted(set(m for m, _ in saved[st] or []) - set(m for m, _ in fresh[st]))  # noqa: E731
    # FRED a month behind the saved copies of the Philadelphia Fed's own file is the ordinary state of the days between
    # the two postings, on an hour the file itself could not be read. It is not a read that lost a month: the saved
    # copies simply stand until FRED has the month too.
    behind = set()
    for st in list(fresh):
        lost = lost_of(st)
        if lost and source == "FRED" and was.get("source") == "Philadelphia Fed" and lost[0] > fresh[st][-1][0]:
            behind.add(st)
            del fresh[st]
            continue
        if lost and hold(st, f"it has no figure for {lost[0]}" + (f" and {len(lost) - 1} more months" if len(lost) > 1 else "") + ", which the last good read has"):
            del fresh[st]
    # A big move already taken at its word (after HOLD_DAYS) is not questioned again each time the series is read.
    odd = {st: [x for x in v if x[0] not in taken.get(st, [])] for st, v in big_moves({st: fresh.get(st) or saved[st] for st in STATES}).items()}
    for st in list(fresh):
        if odd.get(st):
            m, c = odd[st][0]
            if hold(st, f"a {'rise' if c > 0 else 'fall'} of {abs(c):.0f}% in {m} that no other state shows", [x[0] for x in odd[st]]):
                del fresh[st]
        elif st in waiting and not lost_of(st):
            waiting.pop(st)           # a read that passes every check is no longer waiting

    # 4. What is used, and what is saved: only a read that passed replaces the last good one.
    raw = {}
    for st in STATES:
        if st in fresh:
            raw[st] = fresh[st]
            if path_of(st):
                os.makedirs(cache_dir, exist_ok=True)
                with open(path_of(st), "w") as f:
                    json.dump(raw[st], f)
        else:
            raw[st] = saved[st]
            if st in behind:
                continue
            if stale is not None:
                stale.append(st)
            print(f"WARNING: could not read {sid_of(st)} from {place} ({failed[st]}); using the last good read, through {raw[st][-1][0]}")
    if behind:
        print(f"FRED's state indexes do not yet run as far as the last read of the Philadelphia Fed's own file ({max(saved[st][-1][0] for st in behind)}) "
              f"for {len(behind)} states; that read is used until FRED has the month")
    # Which source the saved copies came from, and which states' figures are a last good read's because a fresh one
    # could not be used, so that an hour that reuses the saved copies (FRED is not read every hour) says so too.
    held = sorted(st for st in STATES if st not in fresh and st not in behind)
    if not fresh and was.get("source"):
        source = was["source"]        # nothing new was taken from either: the saved copies are what they were
    if ahead is not None and marker:
        now = {"source": source, **({"held": held} if held else {}), **({"waiting": waiting} if waiting else {}), **({"taken": taken} if taken else {})}
        with open(marker, "w") as f:
            json.dump(now, f)
    elif ahead is None and marker and was:
        source, held = was.get("source", source), list(was.get("held") or [])
    if info is not None:
        info["source"] = source
        if held:
            info["held"] = held
    # Every state over the same months: nothing after the earliest month any state's series ends in.
    common = min(raw[st][-1][0] for st in STATES)
    if any(raw[st][-1][0] != common for st in STATES):
        ahead_of = sorted(st for st in STATES if raw[st][-1][0] > common)
        print(f"NOTE: {len(ahead_of)} states' indexes run past {common} ({', '.join(ahead_of[:6])}{' ...' if len(ahead_of) > 6 else ''}); "
              f"every state is judged through {common} until the rest are out")
    used = {st: [(m, v) for m, v in raw[st] if m <= common] for st in STATES}
    sign = -1.0 if (e.get("signed_by_incumbent_party") and el["incumbent_party"] == "R") else 1.0
    out, last = {}, None
    for d in e["delta_grid"]:
        vals = {}
        for st in STATES:
            v, last_m = weighted_change(used[st], el["term_start_month"], el["economy_end_month"], d)
            vals[st] = sign * v
            last = last_m if last is None or last_m < last else last
        # The Philadelphia Fed has no index for the District of Columbia. As in the authors' data, the District is
        # treated as a state whose index is Maryland's and Virginia's averaged month by month. That is not the same
        # as averaging the two states' finished figures, which gives each state half: averaging the indexes gives
        # each state its share of the two indexes (Virginia 0.47 to 0.51 in the authors' replication file).
        a, b = e["dc_from"]
        other = dict(used[b])
        dc = [(m, (v + other[m]) / 2) for m, v in used[a] if m in other]
        vals["DC"] = sign * weighted_change(dc, el["term_start_month"], el["economy_end_month"], d)[0]
        out[d] = vals
    return out, last, raw
