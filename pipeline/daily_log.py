"""A daily record of the Nowcast, kept for later research. The site does not read it; the states' day-by-day files it does
read (docs/states.js, docs/week.js) are made from daily.csv and states.csv by pipeline/state_days.py.

Every run of pipeline/update.py that is not a test run writes here:

  pipeline/log/days/YYYY-MM-DD.json   the whole Nowcast as it stood at the end of that day (a later run on the same
                                      day replaces it), with every poll in the approval average, the settings and
                                      a fingerprint of the code and data files that decide the numbers
  pipeline/log/daily.csv              one row a day: the headline numbers and the inputs behind them
  pipeline/log/states.csv             one row a day for every state and district
  pipeline/log/changes.csv            one row for each run in which something changed, saying what in plain words:
                                      polls in or out, a new month of state economies, a new copy of the state
                                      approval figures (refreshed by hand), a setting, the code

Two sets of numbers are kept side by side. The plain columns are what the site shows. The columns that start
with site_run are the site's own runs of the two published models. Until an author's own 2028 forecast is put on
the site (pipeline/put_in.py) the two sets are the same. From then on the plain columns hold the authors' forecast
for that model (approval_model_from / long_range_from say "authors' forecast") and the site_run columns go on
holding the site's own run. After the election that allows three things to be compared with the result: the
authors' forecasts, the site's own runs on the day before each was published, and the site's own runs on the last
day. (Decided November 20, 2026.)
"""
import csv
import datetime as dt
import glob
import hashlib
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LOG_DIR = os.path.join(HERE, "log")

# The files that decide the numbers. A change in any of them is noted in changes.csv.
CODE_FILES = ["pipeline/update.py", "pipeline/approval.py", "pipeline/economy.py", "pipeline/candidates.py",
              "pipeline/run_forecast.js", "docs/engine.js", "docs/combine.js"]
DATA_FILES = ["pipeline/state_approval.csv", "pipeline/adult_population.json", "pipeline/candidates.json"]

FOLDER_NOTE = """# The daily record

Kept for later research. The daily run writes them (`pipeline/daily_log.py`); do not edit them by hand. The site does
not read them itself: the charts in each state's analysis and "Since last week" come from `daily.csv` and `states.csv`
through `pipeline/state_days.py`.

- `daily.csv`: one row a day. The Democrat's chance, the popular vote, the electoral count, each model on its
  own, and the inputs behind them. Opens in Excel.
- `states.csv`: one row a day for every state and district.
- `changes.csv`: one row each time something changed, saying what: polls in or out, a new month of state
  economies, a new copy of the state approval figures, a setting, the code.
- `days/`: the whole Nowcast as it stood at the end of each day.

Days are US Eastern dates. The record starts on November 20, 2026.

Two sets of numbers sit side by side. The plain columns are what the site shows. The columns that start with
`site_run` are the site's own runs of the two models. Until an author's own 2028 forecast is put on the site the
two sets are the same. From then on the plain columns hold the authors' forecast for that model (the columns
`approval_model_from` and `long_range_from` say so) and the `site_run` columns keep the site's own run. After the
election that allows a three-way comparison with the result: the authors' forecasts, the site's own runs on the
day before each was published, and the site's own runs on the last day.
"""

DAILY_FIELDS = ["date", "last_run_utc", "mode", "dem_win", "tie", "dem_popular_vote", "dem_electoral_votes",
                "approval_model_dem_win", "approval_model_dem_popular_vote", "approval_model_from",
                "long_range_dem_win", "long_range_dem_popular_vote", "long_range_from",
                "trump_approve", "trump_disapprove", "approval_pollsters", "approval_polls",
                "approval_window_start", "approval_window_end",
                "head_to_head_dem_average", "head_to_head_matchups", "economy_through",
                "vp_adjustment", "vp_gap_measured", "vp_polls", "vp_weight",
                "state_approval_copy", "state_gap_scale", "dem_nominee", "rep_nominee",
                "site_run_dem_win", "site_run_dem_popular_vote", "site_run_dem_electoral_votes",
                "site_run_approval_model_dem_win", "site_run_approval_model_dem_popular_vote",
                "site_run_long_range_dem_win", "site_run_long_range_dem_popular_vote"]
STATE_FIELDS = ["date", "state", "electoral_votes", "nowcast_dem_share", "dem_win", "rating",
                "approval_model_dem_share", "approval_model_dem_win", "long_range_dem_share", "long_range_dem_win",
                "trump_approval_used", "economy",
                "site_run_nowcast_dem_share", "site_run_dem_win",
                "site_run_approval_model_dem_share", "site_run_long_range_dem_share"]
CHANGE_FIELDS = ["time_utc", "date", "dem_win_before", "dem_win_after", "what_changed"]


def settings(cfg, prefix=""):
    """The settings as one flat {name: value}, without the notes (keys that start with an underscore)."""
    out = {}
    for k, v in cfg.items():
        if k.startswith("_"):
            continue
        if isinstance(v, dict):
            out.update(settings(v, prefix + k + "."))
        else:
            out[prefix + k] = v
    return out


def file_ids(root=ROOT, names=tuple(CODE_FILES + DATA_FILES)):
    """{file: a short fingerprint of its contents} for the files that decide the numbers."""
    out = {}
    for n in names:
        p = os.path.join(root, n)
        if os.path.exists(p):
            with open(p, "rb") as f:
                out[n] = hashlib.sha1(f.read()).hexdigest()[:10]
    return out


def _day(iso, year=False):
    d = dt.date.fromisoformat(str(iso)[:10])
    return f"{d:%B} {d.day}, {d.year}" if year else f"{d:%b} {d.day}"


def _month(ym):
    return f"{dt.date.fromisoformat(ym + '-15'):%B %Y}"


def _some(items, limit=4):
    items = list(items)
    return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def _pct(x):
    return "none" if x is None else f"{x:.1f}%"


def _in_out(came, went):
    return "".join(f"; {word}: {_some(names)}" for word, names in (("in", came), ("out", went)) if names)


def describe_changes(prev, cur):
    """What differs between two records, in plain sentences. Empty when nothing that matters changed."""
    a, b = prev["nowcast"], cur["nowcast"]
    out = []

    # The approval average: which polls are in it, and where it stands.
    key = lambda p: (p.get("pollster"), p.get("date"), p.get("population"), p.get("approve"), p.get("disapprove"), p.get("n"))  # noqa: E731
    pa = prev.get("approval_polls") or a["approval"].get("polls") or []
    pb = cur.get("approval_polls") or b["approval"].get("polls") or []
    name = lambda p: f"{p.get('pollster')} to {_day(p['date'])}"  # noqa: E731
    came = [name(p) for p in pb if key(p) not in {key(q) for q in pa}]
    went = [name(p) for p in pa if key(p) not in {key(q) for q in pb}]
    la, lb = a["approval"].get("approve"), b["approval"].get("approve")
    # How polls of voters are read (config: approval.national_basis). A change there moves many polls in or out at once.
    voters = lambda n: ("paper" if n["approval"].get("basis") == "paper" else "converted" if n["approval"].get("gaps")  # noqa: E731
                        else "left out" if n["approval"].get("populations") == ["a"] else "as reported")
    # How the polls in the window are weighed (config: approval.nowcast_pooled, nowcast_window_days), outside the paper's window.
    def span(n):
        w = n["approval"].get("window") or []
        try:
            return (dt.date.fromisoformat(w[1]) - dt.date.fromisoformat(w[0])).days
        except (IndexError, TypeError, ValueError):
            return None
    pooling = lambda n: (bool(n["approval"].get("pooled")), span(n))  # noqa: E731
    if voters(a) != voters(b):
        how = {"paper": "follows the surveys the paper's own figures come from", "converted": "counts polls of voters, put on an all-adults basis",
               "left out": "counts only polls of all adults", "as reported": "counts every poll as reported"}[voters(b)]
        out.append(f"Change of method: the approval average now {how}: {_pct(lb)} approve (was {_pct(la)}).")
    elif a.get("mode") != "official" and b.get("mode") != "official" and pooling(a) != pooling(b):
        how = (f"counts every poll of the last {span(b)} days once, by its sample size alone, as the paper pools its own window" if b["approval"].get("pooled")
               else f"takes each pollster's latest poll from the last {span(b)} days, newer polls counting more")
        out.append(f"Change of method: the approval average now {how}: {_pct(lb)} approve (was {_pct(la)}).")
    elif came or went or la != lb:
        level = f"{_pct(lb)} approve (was {_pct(la)})" if la != lb else f"still {_pct(lb)} approve"
        out.append(f"Approval average: {level}{_in_out(came, went) or ', same polls a day older'}.")

    # Head-to-head polls.
    key = lambda p: (p.get("pollster"), p.get("date"), p.get("d"), p.get("r"), p.get("share"))  # noqa: E731
    ha, hb = (a.get("h2h") or {}).get("polls") or [], (b.get("h2h") or {}).get("polls") or []
    name = lambda p: f"{p.get('pollster')} {_day(p['date'])} ({p.get('d')} v {p.get('r')})"  # noqa: E731
    came = [name(p) for p in hb if key(p) not in {key(q) for q in ha}]
    went = [name(p) for p in ha if key(p) not in {key(q) for q in hb}]
    ma, mb = (a.get("models") or {}).get("polls") or {}, (b.get("models") or {}).get("polls") or {}
    # Compared to two decimals: records before November 21, 2026 hold the average rounded, later ones in full.
    shown = lambda m: (None if m.get("avg") is None else round(m["avg"], 2), m.get("n"))  # noqa: E731
    if came or went or shown(ma) != shown(mb):
        now = f"Democrats average {_pct(mb.get('avg'))} in {mb.get('n', 0)} matchups" if mb else "none in the window"
        was = f"{_pct(ma.get('avg'))} in {ma.get('n', 0)}" if ma else "none"
        out.append(f"Head-to-head polls: {now} (was {was}){_in_out(came, went)}.")

    # State economies.
    ea, eb = (a.get("economy") or {}).get("through"), (b.get("economy") or {}).get("through")
    econ = lambda n: {s["abbr"]: s.get("econ") for s in n.get("states") or []}  # noqa: E731
    if ea != eb:
        out.append(f"State economies: now through {_month(eb)} (was {_month(ea)}).")
    elif econ(a) != econ(b):
        # Either the source revised a month it had already published, or the site's own sums changed.
        recoded = (prev.get("files") or {}).get("pipeline/economy.py") != (cur.get("files") or {}).get("pipeline/economy.py")
        out.append("State economy figures changed with the code that works them out, same month." if recoded
                   else "State economy figures revised by their source, same month.")

    # The copy of the state approval figures, which is refreshed by hand.
    sa, sb = a["approval"].get("state_data") or {}, b["approval"].get("state_data") or {}
    if sa.get("as_of") != sb.get("as_of") or sa.get("name") != sb.get("name"):
        out.append(f"State approval figures refreshed: {sb.get('name') or 'no source'} copy of "
                   f"{_day(sb['as_of'], True) if sb.get('as_of') else 'no date'} "
                   f"(was {_day(sa['as_of'], True) if sa.get('as_of') else 'none'}).")
    elif prev.get("files", {}).get("pipeline/state_approval.csv") != cur.get("files", {}).get("pipeline/state_approval.csv"):
        out.append("State approval figures changed without a new date.")

    # The vice-president adjustment.
    va, vb = a.get("vp") or {}, b.get("vp") or {}
    pick = lambda v: tuple(v.get(k) for k in ("gap", "raw_gap", "polls", "weight", "kind", "applied"))  # noqa: E731
    gap = lambda v: "none" if v.get("gap") is None else f"{v['gap']:+.1f}"  # noqa: E731
    if pick(va) != pick(vb):
        out.append(f"Vice-president adjustment: {gap(vb)} points (was {gap(va)}); {vb.get('basis') or 'no polls'}.")

    # Who is running.
    if a.get("tickets") != b.get("tickets"):
        who = lambda side, role: (((b.get("tickets") or {}).get(side) or {}).get(role) or {}).get("name") or "not chosen"  # noqa: E731
        out.append(f"Tickets: Democrats {who('dem', 'president')} and {who('dem', 'vp')}; "
                   f"Republicans {who('rep', 'president')} and {who('rep', 'vp')}.")
    if a.get("sitting_vp") != b.get("sitting_vp"):
        out.append(f"Sitting vice president: {b.get('sitting_vp')} (was {a.get('sitting_vp')}).")
    ca = {c["name"]: c for c in (a.get("scenario") or {}).get("candidates") or []}
    cb = {c["name"]: c for c in (b.get("scenario") or {}).get("candidates") or []}
    if set(cb) - set(ca):
        out.append(f"Candidates added: {_some(sorted(set(cb) - set(ca)))}.")
    if set(ca) - set(cb):
        out.append(f"Candidates dropped: {_some(sorted(set(ca) - set(cb)))}.")
    if any(ca[n].get("primary") != cb[n].get("primary") for n in set(ca) & set(cb)):
        vp, note = b.get("sitting_vp"), ""
        if vp in ca and vp in cb and ca[vp].get("primary") != cb[vp].get("primary"):
            note = f": {vp} at {_pct(cb[vp].get('primary'))} of his party's field (was {_pct(ca[vp].get('primary'))})"
        out.append(f"Primary polling updated{note}.")

    # The calendar switches.
    if a.get("mode") != b.get("mode"):
        out.append("The approval model now uses the paper's window, polls conducted June 1 to July 30, 2028."
                   if b.get("mode") == "official" else f"Mode: {b.get('mode')} (was {a.get('mode')}).")
    if not (a.get("desart_final") or {}).get("frozen") and (b.get("desart_final") or {}).get("frozen"):
        out.append("The long-range model's polls are now fixed: those conducted in October 2027.")
    # An author's own published forecast put in, corrected or taken out.
    half = {"desart": "long-range", "enns": "approval"}
    pa, pb = a.get("published") or {}, b.get("published") or {}
    for m in ("desart", "enns"):
        who = (pb.get(m) or pa.get(m) or {}).get("short") or (pb.get(m) or pa.get(m) or {}).get("authors") or m
        if m in pb and m not in pa:
            out.append(f"The {half[m]} half is now the forecast {who} published on {_day(pb[m]['published'], True)}, "
                       "put in by hand; the site's own run of that model stays in the site_run columns.")
        elif m in pa and m not in pb:
            out.append(f"The forecast {who} published was taken out; the {half[m]} half is the site's own run again.")
        elif m in pa and pa[m] != pb[m]:
            out.append(f"The forecast {who} published was corrected.")

    # A source that could not be read, so that the last good copy of it was used, and one that is read again.
    def not_read(n):
        got = [f"the approval polls from {x}" for x in (n.get("approval") or {}).get("stale") or []]
        got += ["the 2028 polls"] if (n.get("h2h") or {}).get("stale") else []
        got += ["the vice president's ratings"] if (n.get("vp") or {}).get("stale") else []
        held = (n.get("economy") or {}).get("held") or []
        got += [f"the state indexes of {_some(held, 6)}"] if held else []
        return got + (["Wikipedia"] if n.get("wikipedia_unread") else [])
    ra, rb = not_read(a), not_read(b)
    if rb and rb != ra:
        out.append(f"Not read on this run, so the last good copy was used: {_some(rb, 8)}.")
    elif ra and not rb:
        out.append(f"Read again: {_some(ra, 8)}.")

    # Settings, code and data files.
    s0, s1 = prev.get("settings") or {}, cur.get("settings") or {}
    diff = [f"{k} {json.dumps(s0.get(k)) if k in s0 else '(not set)'} to {json.dumps(s1.get(k)) if k in s1 else '(removed)'}"
            for k in sorted(set(s0) | set(s1)) if s0.get(k) != s1.get(k) or (k in s0) != (k in s1)]
    if diff:
        out.append(f"Settings changed: {_some(diff, 6)}.")
    f0, f1 = prev.get("files") or {}, cur.get("files") or {}
    code = [n for n in CODE_FILES if f0.get(n) != f1.get(n)]
    data = [n for n in DATA_FILES if f0.get(n) != f1.get(n) and n != "pipeline/state_approval.csv"]
    if code:
        out.append(f"Code changed: {_some(code, 8)}.")
    if data:
        out.append(f"Data file changed: {_some(data, 8)}.")

    if not out and (a.get("summary") or {}).get("pDemWin") != (b.get("summary") or {}).get("pDemWin"):
        out.append("No new data: the polls are a day older, which shifts their weights a little."
                   if prev.get("date") != cur.get("date") else
                   "The numbers moved with none of the listed inputs changing; most likely a correction in one of the feeds.")
    return out


def _upsert(path, fields, rows, day):
    """Rewrite a table with this day's rows replacing any it already had. Columns added later go on the right."""
    header, old = list(fields), []
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            r = csv.DictReader(f)
            have = list(r.fieldnames or [])
            header = have + [c for c in fields if c not in have]
            old = [x for x in r if x.get("date") != day]
    rows = old + [{k: ("" if v is None else v) for k, v in row.items()} for row in rows]
    rows.sort(key=lambda x: x["date"])          # a stable sort: the states keep their order within a day
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header, restval="", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def record(payload, cfg, today, approval_polls=None, own=None, log_dir=LOG_DIR, root=ROOT):
    """Write the day's record. Returns what changed since the last record, as sentences (empty: nothing changed).
    own: the site's own runs ({"summary", "models", "states"}) when an author's published forecast has replaced
    one of them on the site; left out, the site's own runs are what the site shows."""
    day = today.isoformat()
    days_dir = os.path.join(log_dir, "days")
    os.makedirs(days_dir, exist_ok=True)
    cur = {"date": day, "nowcast": payload, "settings": settings(cfg), "files": file_ids(root)}
    if approval_polls is not None and len(approval_polls) > len(payload["approval"].get("polls") or []):
        cur["approval_polls"] = approval_polls       # the site's copy shows the first 25 only
    if own:
        cur["own"] = own

    earlier = sorted(f for f in glob.glob(os.path.join(days_dir, "*.json")) if os.path.basename(f)[:10] <= day)
    prev = None
    if earlier:
        with open(earlier[-1], encoding="utf-8") as f:
            prev = json.load(f)
    changes = ["Record starts."] if prev is None else describe_changes(prev, cur)

    with open(os.path.join(days_dir, day + ".json"), "w", encoding="utf-8") as f:
        json.dump(cur, f, separators=(",", ":"))

    N, s, m, ap, vp = payload, payload["summary"], payload.get("models") or {}, payload["approval"], payload.get("vp") or {}
    sd, src = ap.get("state_data") or {}, payload.get("model_sources") or {}
    polls_avg = m.get("polls") or {}
    who = lambda side: (((N.get("tickets") or {}).get(side) or {}).get("president") or {}).get("name")  # noqa: E731
    model = lambda k, f: (m.get(k) or {}).get(f)  # noqa: E731
    # The site's own runs: given separately once an author's forecast is in, otherwise what the site shows.
    o = own or {"summary": s, "models": m, "states": N.get("states") or []}
    os_, om = o["summary"], o.get("models") or {}
    omodel = lambda k, f: (om.get(k) or {}).get(f)  # noqa: E731
    own_state = {x["abbr"]: x for x in o.get("states") or []}
    # The tables keep shares to two decimals and chances to four. The day's file (days/) has every figure in full.
    r2 = lambda x: None if x is None else round(x, 2)  # noqa: E731
    r4 = lambda x: None if x is None else round(x, 4)  # noqa: E731
    _upsert(os.path.join(log_dir, "daily.csv"), DAILY_FIELDS, [{
        "date": day, "last_run_utc": N.get("generated_at"), "mode": N.get("mode"),
        "dem_win": round(s["pDemWin"], 4), "tie": round(s["pTie"], 4),
        "dem_popular_vote": round(s["demPopular"], 2), "dem_electoral_votes": s["demEvPoint"],
        "approval_model_dem_win": r4(model("enns", "pDemWin")), "approval_model_dem_popular_vote": r2(model("enns", "demPopular")),
        "approval_model_from": src.get("enns", "site run"),
        "long_range_dem_win": r4(model("desart", "pDemWin")), "long_range_dem_popular_vote": r2(model("desart", "demPopular")),
        "long_range_from": src.get("desart", "site run"),
        "trump_approve": ap.get("approve"), "trump_disapprove": ap.get("disapprove"),
        "approval_pollsters": ap.get("pollsters"), "approval_polls": len(cur.get("approval_polls") or ap.get("polls") or []),
        "approval_window_start": (ap.get("window") or [None, None])[0], "approval_window_end": (ap.get("window") or [None, None])[1],
        "head_to_head_dem_average": r2(polls_avg.get("avg")), "head_to_head_matchups": polls_avg.get("n"),
        "economy_through": (N.get("economy") or {}).get("through"),
        "vp_adjustment": vp.get("gap"), "vp_gap_measured": vp.get("raw_gap"), "vp_polls": vp.get("polls"), "vp_weight": vp.get("weight"),
        "state_approval_copy": sd.get("as_of"), "state_gap_scale": sd.get("gap_scale"),
        "dem_nominee": who("dem"), "rep_nominee": who("rep"),
        "site_run_dem_win": round(os_["pDemWin"], 4), "site_run_dem_popular_vote": round(os_["demPopular"], 2),
        "site_run_dem_electoral_votes": os_["demEvPoint"],
        "site_run_approval_model_dem_win": r4(omodel("enns", "pDemWin")), "site_run_approval_model_dem_popular_vote": r2(omodel("enns", "demPopular")),
        "site_run_long_range_dem_win": r4(omodel("desart", "pDemWin")), "site_run_long_range_dem_popular_vote": r2(omodel("desart", "demPopular")),
    }], day)
    _upsert(os.path.join(log_dir, "states.csv"), STATE_FIELDS, [{
        "date": day, "state": x["abbr"], "electoral_votes": x.get("ev"), "nowcast_dem_share": r2(x.get("demShare")),
        "dem_win": r4(x.get("pDem")), "rating": x.get("rating"),
        "approval_model_dem_share": r2(x.get("enns")), "approval_model_dem_win": r4(x.get("ennsP")),
        "long_range_dem_share": r2(x.get("desart")), "long_range_dem_win": r4(x.get("desartP")),
        "trump_approval_used": x.get("approve"), "economy": x.get("econ"),
        "site_run_nowcast_dem_share": r2((own_state.get(x["abbr"]) or {}).get("demShare")),
        "site_run_dem_win": r4((own_state.get(x["abbr"]) or {}).get("pDem")),
        "site_run_approval_model_dem_share": r2((own_state.get(x["abbr"]) or {}).get("enns")),
        "site_run_long_range_dem_share": r2((own_state.get(x["abbr"]) or {}).get("desart")),
    } for x in N.get("states") or []], day)

    if changes:
        path = os.path.join(log_dir, "changes.csv")
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=CHANGE_FIELDS)
            if new:
                w.writeheader()
            w.writerow({"time_utc": N.get("generated_at"), "date": day,
                        "dem_win_before": "" if prev is None else round(prev["nowcast"]["summary"]["pDemWin"], 4),
                        "dem_win_after": round(s["pDemWin"], 4), "what_changed": " ".join(changes)})

    note, have = os.path.join(log_dir, "README.md"), None
    if os.path.exists(note):
        with open(note, encoding="utf-8") as f:
            have = f.read()
    if have != FOLDER_NOTE:
        with open(note, "w", encoding="utf-8") as f:
            f.write(FOLDER_NOTE)
    return changes


# ---------------------------------------------------------------------------------------------- every Nowcast, kept
RECORD_DIR = os.path.join(ROOT, "docs", "record")


def run_summary(payload):
    """The numbers of one Nowcast: the headline, each model, the inputs behind them, and every state."""
    s, m, ap = payload["summary"], payload.get("models") or {}, payload["approval"]
    model = lambda k: None if not m.get(k) else {"dem_win": round(m[k]["pDemWin"], 4), "dem_popular_vote": round(m[k]["demPopular"], 2)}  # noqa: E731
    polls = m.get("polls") or {}
    return {"made": payload["generated_at"], "date": payload["as_of"], "mode": payload.get("mode"),
            "dem_win": round(s["pDemWin"], 4), "dem_popular_vote": round(s["demPopular"], 2), "dem_electoral_votes": s["demEvPoint"],
            "approval_model": model("enns"), "long_range": model("desart"),
            "head_to_head": {"dem_average": None if polls.get("avg") is None else round(polls["avg"], 2), "polls": polls.get("n")},
            "trump_approve": ap.get("approve"), "trump_disapprove": ap.get("disapprove"), "economy_through": (payload.get("economy") or {}).get("through"),
            "sources": payload.get("model_sources") or {},
            "states": {x["abbr"]: [round(x["demShare"], 2), round(x["pDem"], 4)] for x in payload.get("states") or []}}


def run_differs(a, b):
    """Is Nowcast a different from b in anything a reader could see? A tenth of a point in the chance, a twentieth of a
    point in the popular vote, another electoral count, or the same in any one state."""
    if abs(a["dem_win"] - b["dem_win"]) >= 0.001 or abs(a["dem_popular_vote"] - b["dem_popular_vote"]) >= 0.05:
        return True
    if a["dem_electoral_votes"] != b["dem_electoral_votes"] or set(a["states"]) != set(b["states"]) or a["sources"] != b["sources"]:
        return True
    return any(abs(a["states"][k][0] - b["states"][k][0]) >= 0.05 or abs(a["states"][k][1] - b["states"][k][1]) >= 0.005 for k in a["states"])


def keep_run(payload, folder=RECORD_DIR):
    """Keep this Nowcast if it differs from the last one kept. Each is a file of its own, written once and never opened
    for writing again; index.json lists them. Returns the file's name, or None if the Nowcast is the same."""
    os.makedirs(folder, exist_ok=True)
    index_path = os.path.join(folder, "index.json")
    index = []
    if os.path.exists(index_path):
        with open(index_path, encoding="utf-8") as f:
            index = json.load(f)
    cur = run_summary(payload)
    if index:
        with open(os.path.join(folder, index[-1]["file"]), encoding="utf-8") as f:
            if not run_differs(cur, json.load(f)):
                return None
    name = cur["made"].replace(":", "") + ".json"
    with open(os.path.join(folder, name), "x", encoding="utf-8") as f:      # "x": fails rather than replace a file already kept
        json.dump(cur, f, separators=(",", ":"))
    index.append({k: cur[k] for k in ("made", "date", "dem_win", "dem_popular_vote", "dem_electoral_votes")} | {"file": name})
    with open(index_path, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=0)
    return name
