"""Fetch the latest data, build model inputs, run the engine, write site data.

    FRED_API_KEY=... python pipeline/update.py
    FRED_API_KEY=... python pipeline/update.py --force             # run the models whether or not anything is new
    python pipeline/update.py --fixtures pipeline/tests/fixtures   # offline test run

The script is run every hour. Each run reads the poll feeds and builds the models' inputs. If those inputs are the same
as the ones the published Nowcast was made from, the run stops there: the models are not run again and nothing is
saved. The first run of each day always goes through, since the poll windows move with the day. The state economic
indexes are read from FRED when a release could be out (economy_due) and from the last good read otherwise.

Every input is gathered automatically:
    economy      FRED (Philadelphia Fed state coincident indexes)
    approval     VoteHub + PollResults.org national polls; state polls when they exist
    candidates   Wikipedia (nominees, running mates, home states, sitting VP);
                 PollResults.org 2028 primary polls (who is being polled, and how they stand)
    VP gap       VoteHub approval of the sitting VP and the president (favorability as fallback)

Writes:
    docs/nowcast.js      window.NOWCAST, read by the site (incl. inputs for the matchup builder)
    docs/history.js      window.NOWCAST_HISTORY, one row per day
    docs/states.js       every state day by day, and docs/week.js, the Nowcast a week ago (pipeline/state_days.py)
    pipeline/history.json
    pipeline/cache/      raw responses from the last run
    pipeline/log/        a fuller record of every day, kept for later research (pipeline/daily_log.py)

Reads, when they exist:
    pipeline/published/desart_2028.json, enns_2028.json    the authors' own published 2028 forecasts, put in by
                         hand with pipeline/put_in.py. Each replaces the site's own run of that model.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import urllib.parse
import urllib.request

import approval  # noqa: E402
import civiqs  # noqa: E402
import candidates  # noqa: E402
import daily_log  # noqa: E402
import economy  # noqa: E402
import state_days  # noqa: E402


def refresh_civiqs_state_approval(csv_path, cache_path, offline=False, fixture=None):
    """State approval from Civiqs's public tracker (pipeline/civiqs.py), written to state_approval.csv.
    If today's read fails, the last good read (pipeline/cache) is used, and failing that the CSV in the
    repository, so the run never stops for this. Returns {"name", "url", "as_of", "live"}."""
    data, live = None, False
    try:
        if offline:           # a test run: the saved fixture, never the network
            data = fixture
        else:
            data, live = civiqs.parse(civiqs.fetch()), True
        if live:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            json.dump(data, open(cache_path, "w"))
            print(f"Civiqs state approval read: 50 states through {data['as_of']}")
    except Exception as e:
        print(f"WARNING: Civiqs state approval not read today ({e}); using the last good copy")
        if cache_path and os.path.exists(cache_path):
            data = json.load(open(cache_path))
    info = {"name": "Civiqs", "url": civiqs.URL, "as_of": None, "live": live}
    if data:
        civiqs.write_csv(data, csv_path)   # the 50 states, and DC by the rule kept there
        info["as_of"] = data.get("as_of") or None
    else:   # the CSV kept in the repository: a Civiqs snapshot, dated in config.json
        info["as_of"] = None
    return info


def in_words(day):
    """'2028-07-30' -> 'July 30, 2028'; '2028-05' -> 'May 2028'. For the sentences the site shows as they are."""
    d = dt.date.fromisoformat(day if len(day) == 10 else day + "-01")
    return f"{d:%B} {d.day}, {d.year}" if len(day) == 10 else f"{d:%B} {d.year}"


def days_old(as_of, today, limit):
    """How many days before `today` a copy kept up by hand was taken, when that is more than `limit`; otherwise None
    (and None when the copy has no date that can be read)."""
    try:
        age = (today - dt.date.fromisoformat(as_of)).days
    except (TypeError, ValueError):
        return None
    return age if age > limit else None


DISTRICTS = {"ME1": "ME", "ME2": "ME", "NE1": "NE", "NE2": "NE", "NE3": "NE"}


def home_code(st, dem, rep):
    return (1 if st == dem else 0) - (1 if st == rep else 0)


def home_lag_weights(cfg):
    """Share of the previous nominees' home-state fade that is applied (the paper uses 1)."""
    c = cfg["candidates"]
    return {"dem": c.get("dem_president_home_lag_weight", 1), "rep": c.get("rep_president_home_lag_weight", 1)}


def econ_summary(raw, last):
    """Monthly picture of the state economies for the site's "latest data" page (the models use the
    weighted averages from economy.py, not this): how many states grew each month, the median state's
    monthly change in its coincident index, and each state's change in the newest month."""
    series = {st: dict(v) for st, v in (raw or {}).items() if v}
    months = sorted({m for v in series.values() for m in v if not last or m <= last})
    monthly = []
    for prev, m in zip(months, months[1:]):
        ch = sorted(100 * (v[m] / v[prev] - 1) for v in series.values() if m in v and prev in v and v[prev])
        if len(ch) >= 40:
            mid = len(ch) // 2
            median = ch[mid] if len(ch) % 2 else (ch[mid - 1] + ch[mid]) / 2   # 50 states: halfway between the middle two
            monthly.append({"m": m, "median": round(median, 3), "up": sum(1 for c in ch if c > 0), "n": len(ch)})
    latest = {}
    if len(months) >= 2:
        prev, m = months[-2], months[-1]
        latest = {st: round(100 * (v[m] / v[prev] - 1), 3) for st, v in series.items() if m in v and prev in v and v[prev]}
    return {"monthly": monthly, "latest": latest}


def build_inputs(cfg, econ_by_delta, approve_by_state, results, codes, vp_shift):
    el, a = cfg["election"], cfg["approval"]
    states = {k: v for k, v in results.items() if len(k) == 2}
    tot = sum(v["votes"] for v in states.values())
    nat = sum(v["share"] * v["votes"] for v in states.values()) / tot
    sign = 1.0 if el["incumbent_party"] == "D" else -1.0
    main = econ_by_delta[cfg["economy"]["delta"]]
    lag_w = home_lag_weights(cfg)
    out = []
    for st, v in states.items():
        out.append({
            "abbr": st, "ev": v["ev"], "pop": v["votes"],
            "inputs": {
                "lagDev": v["share"] - nat,
                "approval": sign * (approve_by_state[st] + vp_shift - a["constant"]),
                "econ": main[st],
                "home": home_code(st, codes["dem_president_home"], codes["rep_president_home"]),
                "homeLag": (lag_w["dem"] if st == codes["dem_president_home_lag"] else 0)
                           - (lag_w["rep"] if st == codes["rep_president_home_lag"] else 0),
                "vpHome": home_code(st, codes["dem_vp_home"], codes["rep_vp_home"]),
                "anderson": 0, "perot": 0,
            },
            "approve": approve_by_state[st],
        })
    districts = [{"abbr": d, "parent": p, "ev": 1,
                  "offset": results[d]["share"] - results[p]["share"]} for d, p in DISTRICTS.items()]
    return out, districts, nat, sign


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


# ---- the authors' own published forecasts (pipeline/published/, put in by hand with pipeline/put_in.py) ----
MODELS = ("enns", "desart")


class PublishedError(Exception):
    """A published forecast's file is there but cannot be read (damaged, or not JSON): not the same as taken out."""


def load_published(cfg, results, folder=None, today=None, unused=None):
    """{"desart": {...}, "enns": {...}} for the authors' published forecasts that have been put in; {} before any.
    Each has "states": {abbr: Democratic share of the two-party vote} and what is known about the publication.
    Three cases are told apart:
      - no file: that forecast is not in (or was taken out by deleting its file);
      - a file that can be read but is not a usable forecast (a state missing, a number that is not a share of the
        vote, a publication day in the future or not before Election Day, an impossible national share or electoral
        vote count): skipped with a warning, and the site's own run of that model stays in. `unused`, a dict when
        given, is told why, by model;
      - a file that cannot be read at all: PublishedError. A damaged file is not a forecast taken out, and the caller
        must not go on as if it were.
    today: the day of the run, for the publication day; without it only the day's form is checked."""
    out, need = {}, [k for k in results if len(k) == 2 and k != "DC"]
    for model in MODELS:
        path = os.path.join(folder or os.path.join(HERE, "published"), f"{model}_{cfg['election']['year']}.json")
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or not isinstance(d.get("states"), dict):
                raise ValueError("no table of states in it")
        except (OSError, ValueError) as e:
            raise PublishedError(f"{os.path.relpath(path, ROOT)} could not be read ({type(e).__name__}: {e})") from e
        try:
            st = {k: float(v) for k, v in d["states"].items() if k in results and len(k) == 2}
            missing = [k for k in need if k not in st]
            odd = [k for k, v in st.items() if not 0 < v < 100]
            if missing or odd:
                raise ValueError(f"missing {missing}" if missing else f"not a share of the vote: {odd}")
            day = dt.date.fromisoformat(d["published"])
            if today and day > today:
                raise ValueError(f"its publication day, {day}, has not come")
            if day >= dt.date.fromisoformat(cfg["election"]["election_day"]):
                raise ValueError(f"published {day}, not before Election Day")
            for key, lo, hi in (("national", 0, 100), ("electoral_votes", 0, 538), ("p_dem_win", 0, 1)):
                if d.get(key) is not None and not (isinstance(d[key], (int, float)) and not isinstance(d[key], bool) and lo <= d[key] <= hi):
                    raise ValueError(f"{key} of {d[key]!r} is not between {lo} and {hi}")
            out[model] = {**{k: v for k, v in d.items() if not k.startswith("_") and k != "states"}, "states": st}
        except Exception as e:  # noqa: BLE001
            print(f"WARNING: {os.path.relpath(path, ROOT)} was not used ({e}); the site's own run of that model stays in")
            if unused is not None:
                unused[model] = str(e)
    return out


def published_id(published):
    """A fingerprint of the published forecasts in use, to tell when one is added, corrected or taken out."""
    return hashlib.sha1(json.dumps(published, sort_keys=True).encode()).hexdigest()[:12] if published else ""


def sources_of(published):
    return {m: "authors' forecast" if m in published else "site run" for m in MODELS}


def run_models(sim_in):
    """Run both models with the same code the site uses (docs/combine.js), so the numbers agree."""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(sim_in, f)
    out = json.loads(subprocess.check_output(["node", os.path.join(HERE, "run_forecast.js"), f.name]))
    os.unlink(f.name)
    return out


def brief(m):
    """A model's headline figures, exactly as the run gave them. Nothing the site prints is rounded here: the pages
    round once, when they print, so a figure reads the same on every page. (Rounded here to two decimals and then
    again on the page to one, 49.846 came out as 49.9 on one page and 49.8 on another.)"""
    return m and {"pDemWin": m["pDemWin"], "pTie": m["pTie"], "demPopular": m["demPopular"]}


def state_rows(res, extra):
    """One row per state and district, as the site reads them, with the run's figures unrounded (see brief).
    extra: {abbr: {"approve", "econ"}} for the states."""
    return [{**s,
             "approve": extra[s["abbr"]]["approve"] if s["abbr"] in extra else None,
             "econ": extra[s["abbr"]]["econ"] if s["abbr"] in extra else None}
            for s in res["states"]]


def results_into(payload, out, extra):
    """Put a run's results into the payload. Returns (the combined result, electoral votes with each state to
    whoever is ahead in it)."""
    res = out["combined"]
    dem_ev_point = sum(s["ev"] for s in res["states"] if s["demShare"] > 50)
    payload["summary"] = {"pDemWin": res["pDemWin"], "pTie": res["pTie"], "demPopular": res["demPopular"],
                          "demEvPoint": dem_ev_point, "simulations": res["simulations"]}
    payload["models"] = {"enns": brief(out["enns"]), "desart": brief(out["desart"]),
                         "polls": out["info"]["polls"] and {"avg": out["info"]["polls"]["avg"], "n": out["info"]["polls"]["n"]}}
    payload["evHistogram"] = [round(x, 5) for x in res["evHistogram"]]
    payload["states"] = state_rows(res, extra)
    return res, dem_ev_point


def own_runs(out, extra):
    """The site's own runs of both models, when an author's published forecast has replaced one of them on the
    site. They go to the daily record only (pipeline/log), so the two can be compared after the election."""
    o = out.get("own")
    if not o:
        return None
    res = o["combined"]
    return {"summary": {"pDemWin": res["pDemWin"], "pTie": res["pTie"], "demPopular": res["demPopular"],
                        "demEvPoint": sum(s["ev"] for s in res["states"] if s["demShare"] > 50)},
            "models": {"enns": brief(o["enns"]), "desart": brief(o["desart"])},
            "states": state_rows(res, extra)}


def final_forecast(payload, out, tickets, desart_final, day, published, updated=None, notes=None):
    """The forecast as posted: the Nowcast as it stands on the publish day. Each half is the authors' own published
    forecast or, where that is not out, the site's own run standing in for it; "sources" says which.
    "desart_polls" describes the polls the site's own run of the long-range model read: the October 2027 polls as they
    were fixed ("fixed_on", the day they really were; "from_saved_copy" when the feed could not be read fresh that
    day), or, if no poll of that month was ever read, the polls the Nowcast was still using ("fixed": false).
    notes: plain sentences on anything the forecast went out without (a source not read that day, a month of the
    economy not yet out); kept under "notes" when there are any, and shown with the forecast."""
    res = out["combined"]
    polls = out["info"]["polls"]
    if desart_final and desart_final.get("frozen") and desart_final.get("polls"):
        ds = {"window": desart_final["window"], "n": len(desart_final["polls"]), "avg": polls and polls["avg"],
              "fixed_on": desart_final.get("as_of"), **({"from_saved_copy": True} if desart_final.get("from_saved_copy") else {})}
    else:
        ds = {"window": (payload.get("h2h") or {}).get("window"), "n": polls["n"] if polls else 0, "avg": polls and polls["avg"], "fixed": False}
    final = {"published": day, "tickets": tickets,
             "approval": payload["approval"], "economy": payload["economy"], "vp": payload["vp"],
             "desart_polls": ds,
             "summary": {"pDemWin": res["pDemWin"], "pTie": res["pTie"], "demPopular": res["demPopular"],
                         "demEvPoint": sum(s["ev"] for s in res["states"] if s["demShare"] > 50)},
             "models": {"enns": brief(out["enns"]), "desart": brief(out["desart"])},
             "evHistogram": [round(x, 5) for x in res["evHistogram"]],
             "states": [dict(s) for s in res["states"]],
             "sources": sources_of(published),
             "authors": {m: {k: v for k, v in p.items() if k != "states"} for m, p in published.items()},
             "published_id": published_id(published)}
    if updated:
        final["updated"] = updated
    if notes:
        final["notes"] = list(notes)
    return final


def write_js(name, comment, var, obj):
    with open(os.path.join(ROOT, "docs", name), "w") as f:
        f.write(f"// {comment}\nwindow.{var} = " + json.dumps(obj) + ";\n")


def late_put_in(cfg, results, today, log_dir=None):
    """After the forecast is posted the daily update stops. One thing can still change it: an author's forecast
    that comes out late replaces the site's own run that stood in for it. The inputs stay as they were frozen.
    Returns True when the posted forecast was redone."""
    frozen_dir = os.path.join(HERE, "frozen")
    fc_path, in_path = os.path.join(frozen_dir, "forecast_2028.json"), os.path.join(frozen_dir, "nowcast_2028.json")
    final = json.load(open(fc_path))
    # The forecast is a forecast of the election: from Election Day on, nothing replaces what was posted, whatever is
    # put in, taken out or damaged in pipeline/published.
    over = today >= dt.date.fromisoformat(cfg["election"]["election_day"])
    unused = {}
    try:
        published = load_published(cfg, results, today=today, unused=unused)
    except PublishedError as e:          # a file that is there and cannot be read: never taken for one that was removed
        if not over:
            raise
        print(f"WARNING: {e}; the posted forecast is not changed after Election Day in any case")
        return False
    if over:
        if unused or published_id(published) != final.get("published_id", ""):
            print(f"WARNING: the files in pipeline/published are not the ones the posted forecast was made from; from Election Day "
                  f"({cfg['election']['election_day']}) on, the posted forecast is not redone")
        return False
    # A file that is there but is not a usable forecast changes nothing, in either direction: the posted forecast is
    # redone only for a forecast that can be used, or for a file deliberately removed.
    if unused:
        raise PublishedError("; ".join(f"pipeline/published/{m}_{cfg['election']['year']}.json is not a usable forecast ({why})" for m, why in unused.items()))
    if published_id(published) == final.get("published_id", ""):
        return False
    if not os.path.exists(in_path):
        print("WARNING: a published forecast was put in after the final forecast was posted, but the frozen inputs "
              "(pipeline/frozen/nowcast_2028.json) are missing, so the posted forecast was left as it is")
        return False
    kept = json.load(open(in_path))
    payload, sim = kept["payload"], kept["sim"]
    payload.pop("published", None)
    payload.pop("model_sources", None)
    if published:
        payload["published"], payload["model_sources"] = published, sources_of(published)
    out = run_models({"N": payload, **sim, "own": bool(published)})
    extra = {s["abbr"]: {"approve": s.get("approve"), "econ": s.get("econ")} for s in payload["states"] if len(s["abbr"]) == 2}
    res, _ = results_into(payload, out, extra)
    final = final_forecast(payload, out, payload["tickets"], payload.get("desart_final"), final["published"], published,
                           updated=today.isoformat(), notes=final.get("notes"))
    json.dump(final, open(fc_path, "w"), indent=1)
    json.dump({"sim": sim, "payload": payload}, open(in_path, "w"))
    write_js("forecast.js", "The final 2028 forecast, frozen on its publish day. Do not edit.", "FORECAST", final)
    write_js("nowcast.js", "Generated by pipeline/update.py. Do not edit.", "NOWCAST", payload)
    try:
        noted = daily_log.record(payload, cfg, today, own=own_runs(out, extra), log_dir=log_dir or daily_log.LOG_DIR)
        print("Daily record: " + (" ".join(noted) if noted else "nothing changed since the last run"))
    except Exception as e:  # noqa: BLE001
        print(f"WARNING: the daily record was not written ({e})")
    try:
        print("State pages: " + state_days.write(log_dir or daily_log.LOG_DIR))
    except Exception as e:  # noqa: BLE001
        print(f"WARNING: the states' day-by-day files were not written ({e})")
    print(f"The posted 2028 forecast was redone with the published forecasts now in ({', '.join(sorted(published)) or 'none'}): "
          f"Dem win {res['pDemWin']:.1%}, Dem popular {res['demPopular']:.2f}%")
    return True


# When the state economic indexes are read from FRED. The Philadelphia Fed publishes them in the morning, Eastern time,
# on a working day, and FRED carries them within the hour. The other hours are there in case a release is late or a
# morning run did not start. Between these hours the last good read (pipeline/cache) is used.
RELEASE_HOURS = (8, 9, 10, 11)     # Monday to Friday
FALLBACK_HOURS = (14, 20)          # every day


FEED_HOLD_DAYS = 7     # a feed that has answered with far fewer polls than before for this long is taken at its word
FEED_KEEPS = 0.9       # a read must hold this share of the polls in the last good copy to replace it


def _poll_ids(rows):
    return {str(r.get("id") or r.get("pollId")) for r in rows or [] if isinstance(r, dict) and (r.get("id") or r.get("pollId"))}


def _is_poll(r):
    """Can this entry of a feed be read as a poll: a record with a day it ended and something that was asked?"""
    if not isinstance(r, dict):
        return False
    try:
        dt.date.fromisoformat(approval._iso(r.get("end_date") or r.get("endDate")))
    except (TypeError, ValueError):
        return False
    asked = r.get("answers") if "answers" in r else r.get("questions")
    return isinstance(asked, list) and bool(asked)


def fresh_or_saved(name, fetch, path, wrap, today, marks, hold_days=FEED_HOLD_DAYS):
    """Today's read of a poll feed if it can be trusted, and the last good copy of it (path, pipeline/cache) if not.
    Returns (the feed's entries, why today's read was not used or None when it was).
    A read is not trusted when it fails; when it is not a list of polls, or nothing in it can be read as one; or when
    it looks short: empty, missing more than a tenth of the polls in the last good copy, or ending with fewer polls than
    the feed's own count of them (approval.CutOff). A feed gains polls day by day and now and then drops one: an
    answer with far fewer is a cut-off or half-built answer much more often than a feed that has really shed them. If
    the feed goes on answering short for hold_days it is taken at its word (marks, a dict kept in
    pipeline/cache/feeds.json, holds the day it began). Only a trusted read replaces the last good copy, so a bad
    answer never costs the copy; without a copy there is nothing to fall back on and a short read stands as it is.
    wrap: the key the copy keeps its list under."""
    last = None
    if path and os.path.exists(path):
        try:
            last = (json.load(open(path)) or {}).get(wrap)
        except (ValueError, AttributeError):
            last = None
        if not isinstance(last, list):
            last = None
    # why: the read cannot be used today. doubt: it can be read but looks short, which now and then is the feed's own
    # doing; such a read is held back, for hold_days at most.
    why, doubt, rows, mark = None, None, None, marks.get(name) or {}
    try:
        rows = fetch()
        if not isinstance(rows, list):
            raise approval.FeedError("not a list of polls")
    except approval.CutOff as e:      # fewer polls than the feed's own count of them
        rows, doubt = e.rows, f"{e}"
    except Exception as e:  # noqa: BLE001  (network faults come in many classes)
        why, rows = f"{e}" or type(e).__name__, None
    held = False
    if rows is not None:
        rows = [r for r in rows if isinstance(r, dict)]
        good, had = sum(1 for r in rows if _is_poll(r)), _poll_ids(last)
        if rows and not good:
            why = f"none of its {len(rows)} entries can be read as a poll"
        elif doubt is None and had and len(had & _poll_ids(rows)) < FEED_KEEPS * len(had):
            doubt = f"it holds {len(had & _poll_ids(rows))} of the {len(had)} polls in the last good copy"
        if why is None and doubt and last:        # with nothing saved, a short read is better than none
            since = dt.date.fromisoformat(mark.get("since") or today.isoformat())
            if (today - since).days >= hold_days:
                print(f"NOTE: {name}: {doubt}, as it has since {since}; the feed is taken at its word")
            else:
                why, held, marks[name] = doubt, True, {"since": since.isoformat(), "why": doubt}
    if why is None:
        marks.pop(name, None)
        if path:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            json.dump({wrap: rows}, open(path, "w"))
        return rows, None
    if not held:
        marks.pop(name, None)          # a read that failed outright is not a feed answering with fewer polls
    return (last if last is not None else []), why


def read_poll_feeds(cfg, fx, cache, degraded, today=None, how=None):
    """The poll feeds and the Wikipedia reader, live or from a folder of fixtures (fx). Returns (approval polls from
    VoteHub, approval polls from PollResults, the 2028 primary and head-to-head polls, whether those came from the last
    good copy, the Wikipedia reader or None for the live one, the favorability reader, the approval reader for another
    subject). A feed that could not be read is named in `degraded`. Used by the whole run and by the live feed alike.
    A live read of any feed that fails, or cannot be trusted (fresh_or_saved), is replaced by the last good copy of
    that feed, and `how`, a dict when given, is told: how["approval"] lists the approval sources not read today, and
    how["subjects"] the other subjects' feeds (the vice president's ratings) not read today."""
    pres_stale = False
    how = how if how is not None else {}
    how.setdefault("approval", []); how.setdefault("subjects", [])
    today = today or dt.datetime.now(ZoneInfo("America/New_York")).date()
    if fx:
        def fx_json(name, default=None):
            p = os.path.join(fx, name)
            return json.load(open(p)) if os.path.exists(p) else default
        vh = fx_json("votehub.json", [])
        polls = vh["polls"] if isinstance(vh, dict) else vh
        pr_raw = (fx_json("pollresults.json", {}) or {}).get("results", [])

        def wiki(title):
            p = os.path.join(fx, "wiki_" + slug(title) + ".txt")
            return open(p).read() if os.path.exists(p) else ""

        def fav(subject_slug, subject_name=None):
            return fx_json(f"fav_{subject_slug}.json", [])

        def appr(subject_slug, subject_name=None):
            return fx_json(f"appr_{subject_slug}.json", [])
        pres_raw = (fx_json("pollresults_president.json", {}) or {}).get("results", [])
        return polls, pr_raw, pres_raw, pres_stale, wiki, fav, appr
    # What each feed has been doing (fresh_or_saved): kept between runs beside the saved copies.
    marks_path = os.path.join(cache, "feeds.json")
    try:
        marks = json.load(open(marks_path)) if os.path.exists(marks_path) else {}
    except ValueError:
        marks = {}
    before = json.dumps(marks, sort_keys=True)

    def keep_marks():
        nonlocal before
        if json.dumps(marks, sort_keys=True) != before and (marks or os.path.exists(marks_path)):
            os.makedirs(cache, exist_ok=True)
            json.dump(marks, open(marks_path, "w"), sort_keys=True)
            before = json.dumps(marks, sort_keys=True)

    # The president's approval polls. Either source can fail on its own: the other is still read today, and the last
    # good copy of the one that failed stands in for it, so that an outage at one source does not move the average.
    polls, why = fresh_or_saved("VoteHub approval polls", lambda: approval.fetch_votehub(cfg["approval"]["votehub_url"]),
                                os.path.join(cache, "votehub.json"), "polls", today, marks)
    if why:
        print(f"WARNING: VoteHub approval polls fetch failed ({why}); using the last good copy ({len(polls)} polls)")
        degraded.append("VoteHub approval polls"); how["approval"].append("VoteHub")

    def pr_read():
        # Every approval poll of the term is read (about 1,200 by December 2026; up to 5,000), so that the weekly
        # history on the Latest data page is worked out from all of them. Ten pages, the limit until December 2026,
        # had begun to leave out the polls of early 2025. The models read only the polls in their window.
        rows = approval.fetch_pollresults(cfg["approval"]["pollresults_url"], max_pages=50)
        if len(rows) >= 5000:
            print("WARNING: the PollResults approval feed filled all 50 pages; older polls may be missing")
        return rows
    pr_raw, why = fresh_or_saved("PollResults approval polls", pr_read, os.path.join(cache, "pollresults.json"), "results", today, marks)
    if why:
        print(f"WARNING: PollResults fetch failed ({why}); using the last good copy ({len(pr_raw)} records)")
        degraded.append("PollResults approval polls"); how["approval"].append("PollResults")
    wiki = None

    # The approval and favorability polls of another subject (the vice president, for the adjustment; the president's
    # favorability beside his). Each is saved like the feeds above, so that a failed read is not taken for a subject
    # nobody has polled.
    def _subject(kind, key):
        def get(subject_slug, subject_name=None):
            # VoteHub now matches a subject by its name as it writes it ("JD Vance"), not by a slug; with no name given, the slug is asked for.
            name = f"VoteHub {kind} polls of {subject_slug}"
            ask = urllib.parse.quote(subject_name or subject_slug)
            rows, why = fresh_or_saved(name, lambda: approval.fetch_votehub(cfg["approval"][key].format(slug=subject_slug, name=ask)),
                                       os.path.join(cache, f"votehub_{kind}_{subject_slug}.json"), "polls", today, marks)
            keep_marks()
            if why:
                print(f"WARNING: {kind} fetch for {subject_slug} failed ({why}); using the last good copy ({len(rows)} polls)")
                degraded.append(f"VoteHub {kind} polls"); how["subjects"].append(f"{kind} of {subject_slug}")
            return rows
        return get
    fav = _subject("favorability", "votehub_fav_url")
    appr = _subject("approval", "votehub_subject_approval_url")

    # 2028 primary and head-to-head polls. Up to 3,000 records are read (the feed holds about 200 today).
    # If today's read fails, comes back empty or cannot be trusted, the last good copy is used, so the polls model does
    # not drop out of the Nowcast for a day; polls still age out of the window as usual.
    def pres_read():
        rows = approval.fetch_pollresults(cfg["approval"]["pollresults_president_url"], max_pages=30)
        if len(rows) >= 3000:
            print("WARNING: the PollResults 2028 feed filled all 30 pages; older polls may be missing")
        return rows
    pres_raw, why = fresh_or_saved("PollResults 2028 polls", pres_read, os.path.join(cache, "pollresults_president.json"), "results", today, marks)
    if why:
        print(f"WARNING: PollResults 2028 polls fetch failed ({why})")
        pres_stale = bool(pres_raw)
        if pres_stale:
            print(f"WARNING: using the last good copy of the PollResults 2028 polls ({len(pres_raw)} records)")
    if pres_stale or not pres_raw:
        degraded.append("PollResults 2028 polls")
    keep_marks()
    return polls, pr_raw, pres_raw, pres_stale, wiki, fav, appr


def off_list(rows, listed, hh, wiki, known=None, failed=None):
    """People in matchups who are off the candidate list, with home states for the home-state effect.
    known, failed: the home states read before and the articles not read today (candidates.home_state_of)."""
    out = []
    for party, key in (("D", "d"), ("R", "r")):
        for name in sorted({m[key] for m in rows} - {n for p, n in listed if p == party}):
            st = hh.get("home_states", {}).get(name)   # set by hand where Wikipedia's infobox misleads
            if not st:
                st, _src = candidates.home_state_of(name, [], wiki, known, failed)
            out.append({"name": name, "party": party, "state": st})
    return out


def wiki_memory(cache):
    """What Wikipedia said the last time it was read (pipeline/cache/wikipedia.json): the home states found for people
    who are not on the candidate list, the tickets and the sitting vice president. A test run keeps none."""
    path = os.path.join(cache, "wikipedia.json") if cache else None
    mem = {}
    if path and os.path.exists(path):
        try:
            mem = json.load(open(path)) or {}
        except ValueError:
            mem = {}
    mem.setdefault("home_states", {})
    return mem, path, json.dumps(mem, sort_keys=True)


def keep_wiki_memory(mem, path, before):
    if path and json.dumps(mem, sort_keys=True) != before and (os.path.exists(path) or mem.get("home_states") or mem.get("last")):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(mem, open(path, "w"), sort_keys=True, indent=1)


def who_is_running(cfg, wiki, mem, today, degraded):
    """The tickets and the sitting vice president as Wikipedia has them today, with what a failed or blanked read would
    have lost put back from the last good one (candidates.keep_last). Returns (the reading, the articles not read)."""
    failed = []
    detected = candidates.detect(cfg, fetch=wiki, known=mem["home_states"], failed=failed)
    detected, _held = candidates.keep_last(detected, mem.get("last"), today, cfg["candidates"].get("nominee_hold_days", 3))
    for n in detected["notes"]:
        print("WARNING:", n)
    if detected["notes"]:
        degraded.append("Wikipedia")
    if detected.get("dem") or detected.get("rep") or detected.get("sitting_vp") or mem.get("last"):
        mem["last"] = {"dem": detected.get("dem") or {}, "rep": detected.get("rep") or {}, "sitting_vp": detected.get("sitting_vp")}
    return detected, failed


# --------------------------------------------------------------------------------------------- the live feed
# docs/live.js: the national head-to-head polls, approval and the nominees as last read. The Margin reads these from
# here, not from the Nowcast, because the Nowcast is fixed for good on its publish day (August 6, 2028) and its polls
# stop a week before that, while The Margin goes on reading polls until the election. The feed is written by every run
# that reads the sources, before that day and after it. Nothing in it enters this site's own models.
LIVE_WHAT = ("The national head-to-head polls, presidential approval and the nominees as last read. Written on every run, "
             "and still written after the academic forecast is fixed, so that a reader never goes without new polls.")


def approval_basis(cfg, national_polls, end):
    """How the national approval average reads polls (config.json, approval.national_basis), as a rule for
    approval_average. All three are of approval among all adults or, for null, as the polls report it.
      "paper": the surveys the paper's own approval figures come from (approval.paper_sources), each by its figures for
               all adults; with fewer than approval.paper_min_sources of them in the window, every poll of all adults.
               From December 2, 2026.
      "a":     every pollster; a poll of voters only is put on an all-adults basis by the gap measured in polls that
               report both, over the approval.population_gap_days before `end` (if too few report both, only polls of
               all adults count). In use for a few hours on December 2, 2026.
      null:    approval.national_populations ([] counts every poll as reported; ["a"] only polls of all adults, the rule
               from November 20 to December 1, 2026)."""
    ac = cfg["approval"]
    if ac.get("national_basis") == "paper":
        return {"kind": "paper", "sources": ac["paper_sources"], "min": ac.get("paper_min_sources", 2)}
    if ac.get("national_basis") == "a":
        gaps = approval.population_gaps(national_polls, end, ac.get("population_gap_days", 365), ac.get("population_gap_min_polls", 20))
        if gaps["rv"]:
            return {"kind": "adjusted", "gaps": gaps}
        print("WARNING: too few polls report both all adults and registered voters to measure the gap between them; "
              "only polls of all adults count in the approval average")
        return {"kind": "groups", "populations": ["a"]}
    return {"kind": "groups", "populations": ac.get("national_populations") or None}


def approval_average(rule, polls, start, end, pooled=False):
    """The national approval average under a rule from approval_basis."""
    if rule["kind"] == "paper":
        return approval.sources_average(polls, start, end, rule["sources"], rule["min"], pooled=pooled)
    if rule["kind"] == "adjusted":
        return approval.national_average(polls, start, end, pooled=pooled, gaps=rule["gaps"])
    return approval.national_average(polls, start, end, populations=rule["populations"], pooled=pooled)


def gaps_brief(gaps):
    """The measured gaps as the site shows them: points taken off a poll of each group, and how many polls they rest on."""
    if not gaps:
        return None
    g = lambda x: x and {"approve": round(x["approve"], 2), "disapprove": round(x["disapprove"], 2), "polls": x["polls"]}  # noqa: E731
    return {"rv": g(gaps["rv"]), "lv": g(gaps["lv"]), "lv_over_rv": g(gaps["lv_over_rv"]), "days": gaps["days"], "window": [gaps["from"], gaps["to"]]}


def june_series(cfg, national_polls, today, rule):
    """Approval as the Nowcast averages it, on each day of June of the election year: the trailing average ending that
    day, worked out from the polls known now, so a poll published late is in it. [] before June begins.
    rule: from approval_basis. A measured gap between voters and all adults is measured up to each day, as the Nowcast
    measured it then, so July's polls do not move June's readings."""
    year, trailing, out = int(cfg["election"]["year"]), cfg["approval"]["nowcast_window_days"], []
    d = dt.date(year, 6, 1)
    while d <= min(today, dt.date(year, 6, 30)):
        r = approval_basis(cfg, national_polls, d) if rule["kind"] == "adjusted" else rule
        try:
            a = approval_average(r, national_polls, d - dt.timedelta(days=trailing), d, pooled=cfg["approval"].get("nowcast_pooled", False))
            out.append({"d": d.isoformat(), "a": round(a["approve"], 1), "dis": round(a["disapprove"], 1)})
        except RuntimeError:
            pass
        d += dt.timedelta(days=1)
    return out


def live_feed(cfg, today, national_polls, rule, nat, window, mode, pooled, pres_raw, pres_stale, registry, tickets, sitting_vp, wiki, academic,
              appr_stale=(), known=None, failed=None):
    """What docs/live.js holds. The head-to-head polls are chosen exactly as the Nowcast chooses them
    (candidates.general_matchups, the same list of people, the same exclusions, the same number of days), except that the
    window ends today whatever the day: it does not stop at the forecast day.
    appr_stale: the approval sources whose polls are a last good copy's today; the feed says so under approval.stale."""
    hh = cfg.get("head_to_head", {})
    lo = today - dt.timedelta(days=hh.get("window_days", 180))
    barred = [cfg["election"]["incumbent_president"]] + hh.get("cannot_run", [])
    rows, skipped = candidates.general_matchups(pres_raw, lo, today, approval._iso, registry, exclude=barred, year=cfg["election"]["year"])
    listed = {(c["party"], c["name"]) for c in registry}
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "as_of": today.isoformat(),
        "what": LIVE_WHAT,
        "academic": academic,
        "approval": {"approve": round(nat["approve"], 1), "disapprove": round(nat["disapprove"], 1),
                     "window": [window[0].isoformat(), window[1].isoformat()], "pollsters": nat["pollsters"],
                     "mode": mode, "pooled": pooled, "populations": rule.get("populations"), "basis": cfg["approval"].get("national_basis"),
                     "sources": nat.get("sources"), "fallback": nat.get("fallback"), "gaps": gaps_brief(rule.get("gaps")),
                     "june": june_series(cfg, national_polls, today, rule), **({"stale": sorted(appr_stale)} if appr_stale else {})},
        "tickets": tickets,
        "sitting_vp": sitting_vp,
        "h2h": {"window": [lo.isoformat(), today.isoformat()], "days": hh.get("window_days", 180), "polls": rows, "skipped": skipped,
                "people": off_list(rows, listed, hh, wiki, known, failed), "stale": pres_stale},
    }


def read_live():
    path = os.path.join(ROOT, "docs", "live.js")
    if not os.path.exists(path):
        return None
    try:
        t = open(path, encoding="utf-8").read()
        return json.loads(t[t.index("{"):t.rindex("}") + 1])
    except ValueError:
        return None


def write_live(feed, degraded=(), flag=True):
    """Write docs/live.js if what it holds has changed (the time it was built is not a change). What could not be read
    this hour keeps its last good value: the polls if the poll feed was not read, the nominees if Wikipedia was not.
    Polls carried over are marked as such (h2h.stale; approval.stale names the approval sources not read), so that
    whoever reads the feed is told what the Nowcast's own page is told.
    flag: False on a run that is not going to publish (an hourly check that stops because a source was not read, the
    published Nowcast standing). The marks are then left as the feed had them: a fault that passes within the hour
    does not rewrite the feed twice, once to say so and once to take it back. A run that publishes sets them.
    Returns True when the file was written."""
    was = read_live()
    if was:
        if "PollResults 2028 polls" in degraded:
            feed["h2h"] = {**was["h2h"], "stale": True} if flag else was["h2h"]
        if not flag:
            feed["approval"].pop("stale", None)
            if (was.get("approval") or {}).get("stale"):
                feed["approval"]["stale"] = was["approval"]["stale"]
        if "Wikipedia" in degraded:
            feed["tickets"], feed["sitting_vp"] = was.get("tickets"), was.get("sitting_vp")
    same = lambda d: {k: v for k, v in d.items() if k != "generated_at"}
    if was and same(was) == same(feed):
        return False
    write_js("live.js", "The live feed: polls, approval and nominees as last read. Generated by pipeline/update.py. Do not edit.", "LIVE", feed)
    return True


def live_only(cfg, results, today, fx, final):
    """After the forecast is posted the models are not run again, but the sources are still read and the live feed still
    written. Returns True when the feed changed."""
    degraded, how = [], {}
    cache = None if fx else os.path.join(HERE, "cache")
    polls, pr_raw, pres_raw, pres_stale, wiki, _fav, _appr = read_poll_feeds(cfg, fx, cache, degraded, today, how)
    national_polls, _state_polls = approval.merge_polls(polls, pr_raw, cfg["election"]["incumbent_president"])
    w_lo, w_hi = today - dt.timedelta(days=cfg["approval"]["nowcast_window_days"]), today
    rule = approval_basis(cfg, national_polls, w_hi)
    was = read_live()
    pooled = cfg["approval"].get("nowcast_pooled", False)
    try:
        nat = approval_average(rule, national_polls, w_lo, w_hi, pooled=pooled)
    except RuntimeError as e:          # no approval poll in the last month: the last average read stands
        if not was:
            print(f"WARNING: the live feed was not written ({e})")
            return False
        nat = {"approve": was["approval"]["approve"], "disapprove": was["approval"]["disapprove"], "pollsters": was["approval"]["pollsters"]}
        w_lo, w_hi = (dt.date.fromisoformat(d) for d in was["approval"]["window"])
    mem, mem_path, mem_was = wiki_memory(cache)
    detected, wiki_failed = who_is_running(cfg, wiki, mem, today, degraded)
    _codes, tickets, _vp_is_nominee = candidates.resolve(cfg, detected)
    cc = cfg["candidates"]
    registry = json.load(open(os.path.join(HERE, "candidates.json")))["candidates"]
    standing = candidates.primary_standing(pres_raw, today - dt.timedelta(days=cc.get("primary_window_days", 120)), today, approval._iso, year=cfg["election"]["year"])
    registry = candidates.merge_registry(registry, standing, fetch=wiki, min_pct=cc.get("primary_min_pct", 3), exclude=[cfg["election"]["incumbent_president"]],
                                         known=mem["home_states"], failed=wiki_failed)
    academic = {"fixed": True, "since": final.get("published"), "updated": final.get("updated"), "sources": final.get("sources")}
    feed = live_feed(cfg, today, national_polls, rule, nat, (w_lo, w_hi), "nowcast", pooled, pres_raw, pres_stale, registry, tickets,
                     detected.get("sitting_vp") or (was or {}).get("sitting_vp"), wiki, academic, how["approval"], mem["home_states"], wiki_failed)
    keep_wiki_memory(mem, mem_path, mem_was)
    if wiki_failed:
        print(f"WARNING: Wikipedia could not be read for {', '.join(sorted(set(wiki_failed)))}; the home states read before are kept")
        degraded.append("Wikipedia")
    # After the forecast is posted every run is of this kind. The first one of a day says what it could not read; a
    # later one that day leaves the feed's marks as they are (write_live).
    changed = write_live(feed, degraded, flag=(was or {}).get("as_of") != today.isoformat())
    print(f"The live feed: {len(feed['h2h']['polls'])} head-to-head polls through {today}, approval {feed['approval']['approve']:.1f}%, "
          f"nominees {[(feed['tickets'][s].get('president') or {}).get('name') for s in ('dem', 'rep')]}: " + ("written" if changed else "nothing new"))
    return changed


def something_to_fix(el, today, polls_fixed):
    """Is something waiting to be fixed for good today, so that every hour's run is made in full? The long-range
    model's polls, from their freeze day through the days a stale feed is given to come back (freeze_retry_days), while
    they are not fixed yet; and the final forecast, from its publish day until it is posted (after which the models are
    not run at all). If the polls still cannot be fixed when those days are over (no poll of October 2027 was ever
    read), the first run of each day goes on trying: the other hours are no longer made whole for it, which would
    publish the same Nowcast every hour for months."""
    freeze_day = dt.date.fromisoformat(el["desart_freeze_day"])
    return bool((freeze_day <= today <= freeze_day + dt.timedelta(days=el.get("freeze_retry_days", 7)) and not polls_fixed)
                or today >= dt.date.fromisoformat(el["publish_day"]))


def economy_due(now, new_day, force=False):
    """Is FRED read on this run? `now` is the time in the East; new_day: the first run of the day."""
    return bool(force or new_day or (now.weekday() < 5 and now.hour in RELEASE_HOURS) or now.hour in FALLBACK_HOURS)


def fingerprint(payload, cfg):
    """A short hash of each thing the models read: the inputs built for them, part by part (without the time they were
    built), the settings, and the code and data files that decide the numbers. Two runs with the same fingerprint give
    the same Nowcast, so the second need not be made. Kept in parts so that a run can say what was new."""
    h = lambda x: hashlib.sha256(json.dumps(x, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()[:16]
    named = {"the day": ["as_of", "mode"], "approval polls": ["approval"], "state economies": ["economy"], "nominees": ["tickets", "sitting_vp"],
             "the vice-president adjustment": ["vp"], "head-to-head polls": ["h2h", "desart_final"], "published forecasts": ["published", "model_sources"]}
    out = {name: h([payload.get(k) for k in keys]) for name, keys in named.items()}
    sc = payload.get("scenario") or {}
    out["candidates and primary polls"] = h(sc.get("candidates"))
    out["model inputs"] = h({k: v for k, v in sc.items() if k != "candidates"})
    # "wikipedia_unread" says only that today's read failed and the last one was kept: what the models read is the same.
    used = {k for keys in named.values() for k in keys} | {"scenario", "generated_at", "wikipedia_unread"}
    out["other inputs"] = h({k: v for k, v in payload.items() if k not in used})
    out["settings"] = h(daily_log.settings(cfg))
    out["code and data files"] = h(daily_log.file_ids())
    return out


def note(key, value):
    """A result for the workflow that started the run."""
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"{key}={value}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", help="read every source from this folder instead of the network")
    ap.add_argument("--force", action="store_true", help="run the models even if no input has changed since the last run")
    ap.add_argument("--today", help="YYYY-MM-DD, defaults to today in US Eastern time")
    ap.add_argument("--log-dir", help="write the daily record here (a test run writes none unless this is given)")
    ap.add_argument("--freeze-in-test", action="store_true",
                    help="let a test run fix and post the forecast on its days, to try those days in a scratch copy")
    ap.add_argument("--gate-in-test", action="store_true",
                    help="let a test run stop when nothing is new, as a live run does, to try that in a scratch copy")
    args = ap.parse_args()

    cfg = json.load(open(os.path.join(HERE, "config.json")))
    live = not args.fixtures or args.freeze_in_test      # a test run fixes and posts nothing unless asked to
    results = json.load(open(os.path.join(HERE, "results_2024.json")))
    # The day is the US Eastern date, not UTC's: a run on a US evening belongs to that day, and the cutoff
    # days (the poll windows, the freeze days, the publish day) start at midnight Eastern.
    now = dt.datetime.now(ZoneInfo("America/New_York"))
    today = dt.date.fromisoformat(args.today) if args.today else now.date()
    # Once the final forecast is posted (Aug 6, 2028), nothing updates again: the last Nowcast is the forecast.
    # The one exception is an author's forecast that comes out after that day (late_put_in).
    fc_posted = os.path.join(HERE, "frozen", "forecast_2028.json")
    if live and os.path.exists(fc_posted):
        trouble = None
        try:
            redone = late_put_in(cfg, results, today, args.log_dir)
        except PublishedError as e:      # a damaged or unusable file: the posted forecast is left exactly as it is
            redone, trouble = False, e
            print(f"ERROR: {e}. The posted forecast was not changed.")
        if not redone:
            print("The final 2028 forecast is published; the Nowcast is frozen with it and the models are not run again.")
        # The polls, approval and the nominees are still read, for the live feed (docs/live.js) that The Margin reads.
        try:
            fed = live_only(cfg, results, today, args.fixtures, json.load(open(fc_posted)))
        except Exception as e:  # noqa: BLE001  the posted forecast is never at risk from the feed
            print(f"WARNING: the live feed was not written this hour ({type(e).__name__}: {e}); the last one stands")
            fed = False
        note("changed", "true" if (redone or fed) else "false")
        if trouble:
            sys.exit(1)                  # the run is marked as failed, so that the file gets looked at
        return
    # Is this the first run of the day? Is something waiting to be fixed for good (the long-range model's polls on
    # their freeze day, the final forecast on its publish day)? Either way the run goes through in full.
    hist_path = os.path.join(HERE, "history.json")
    last_day = max([h["date"] for h in (json.load(open(hist_path)) if os.path.exists(hist_path) else []) if h.get("v") == 5], default="")
    new_day = last_day < today.isoformat()
    waiting = live and something_to_fix(cfg["election"], today, os.path.exists(os.path.join(HERE, "frozen", "desart_2028.json")))
    gated = not args.fixtures or args.gate_in_test       # a test run is never stopped for having nothing new, unless asked to be
    whole_run = bool(args.force or new_day or waiting)   # this run goes through whether or not anything is new
    registry = json.load(open(os.path.join(HERE, "candidates.json")))["candidates"]
    cache = os.path.join(HERE, "cache")
    pres_stale = False   # True when the 2028 polls come from the last good copy, not today's read
    degraded = []        # sources that could not be read fresh today; nothing is frozen for good on such a day
    how = {}             # which feeds' polls are a last good copy's today (read_poll_feeds)
    fx = args.fixtures
    # An author's own published 2028 forecast, once it is out and has been put in (pipeline/put_in.py). Read first: a
    # file that is there but cannot be read stops the run before anything is written, so that a damaged file is never
    # taken for a forecast that was taken out (the published Nowcast stands, and the run is marked as failed).
    try:
        published = load_published(cfg, results, today=today)
    except PublishedError as e:
        print(f"ERROR: {e}. Nothing was changed: the published Nowcast stands until the file can be read or is removed.")
        note("changed", "false")
        sys.exit(1)

    def fx_json(name, default=None):
        p = os.path.join(fx, name)
        return json.load(open(p)) if os.path.exists(p) else default

    if fx:
        fred = lambda sid, key, start: json.load(open(os.path.join(fx, f"{sid}.json")))  # noqa: E731
        cache = None
    else:
        key = os.environ.get("FRED_API_KEY")
        if not key:
            sys.exit("FRED_API_KEY is not set. On GitHub: Settings -> Secrets and variables -> Actions.")
        fred = economy.fetch_fred
        have_all = all(os.path.exists(os.path.join(cache, cfg["economy"]["fred_series_template"].format(state=st) + ".json")) for st in economy.STATES)
        if have_all and not economy_due(now, new_day, args.force or waiting):
            fred = lambda sid, key, start: [tuple(x) for x in json.load(open(os.path.join(cache, f"{sid}.json")))]  # noqa: E731
            print(f"The state economic indexes are not read from FRED at this hour ({now:%A %H:%M} Eastern); the last good read is used.")
    polls, pr_raw, pres_raw, pres_stale, wiki, fav, appr = read_poll_feeds(cfg, fx, cache, degraded, today, how)

    # State-by-state approval from Civiqs's public tracker (CSV source)
    state_info = None
    if cfg["approval"].get("state_source") == "csv":
        if fx or cfg["approval"].get("state_live_read", False):
            state_info = refresh_civiqs_state_approval(os.path.join(HERE, "state_approval.csv"),
                                                       os.path.join(cache, "civiqs_state_approval.json") if cache else None,
                                                       offline=bool(fx),
                                                       fixture=fx_json("civiqs_state_approval.json") if fx else None)
        else:   # no daily request: Civiqs's site turns automatic reads away (HTTP 403), so the dated copy in the
            # repository is used. It is refreshed by hand from a saved copy of the page (pipeline/civiqs.py).
            state_info = {"name": "Civiqs", "url": civiqs.URL, "as_of": None, "live": False}
        if not state_info["as_of"]:
            state_info["as_of"] = cfg["approval"].get("state_csv_as_of")
        state_info["gap_scale"] = float(cfg["approval"].get("state_gap_scale", 1.0))   # the size each state's gap counts at
        # The copy is kept up by hand. Past state_max_age_days the site says so beside its date, and so does this run.
        age = days_old(state_info["as_of"], today, cfg["approval"].get("state_max_age_days", 60))
        if age:
            state_info["old"] = True
            print(f"WARNING: the copy of Civiqs's state approval is {age} days old (through {state_info['as_of']}); the state gaps are that old")

    # Economy and approval
    econ_stale = []
    # The Philadelphia Fed's own file is read whenever FRED is, and used when it runs to a later month (FRED copies it
    # a few days late); a test run reads it from its folder of fixtures if it has one.
    ahead, econ_info = None, {}
    if fx:
        pf_fx = fx_json("philadelphiafed.json")
        if pf_fx is not None:
            ahead = lambda: {st: [tuple(x) for x in pf_fx[st]] for st in economy.STATES}  # noqa: E731
    elif fred is economy.fetch_fred:
        ahead = lambda: economy.read_philadelphia(f"{int(cfg['election']['term_start_month'][:4]) - 1}-12",  # noqa: E731
                                                  cfg["economy"].get("philadelphia_url", economy.PHILADELPHIA_URL))
    econ, econ_last, econ_raw = economy.build_economy(cfg, None if fx else key, cache, fetch=fred, stale=econ_stale, ahead=ahead, info=econ_info, today=today)
    if econ_stale:
        degraded.append("FRED state indexes")
    w_lo, w_hi, mode = approval.window_for(cfg, today)
    left_out = []        # polls whose figures cannot be a poll's, or that are about somebody else (approval.merge_polls)
    national_polls, state_polls = approval.merge_polls(polls, pr_raw, cfg["election"]["incumbent_president"], left_out)
    if left_out:
        print(f"WARNING: {len(left_out)} approval poll{'s were' if len(left_out) > 1 else ' was'} left out: "
              + "; ".join(f"{x['pollster']} {x['end_date']} ({x['why']})" for x in left_out[:6]) + (" ..." if len(left_out) > 6 else ""))
    if pr_raw and not any(p.get("source") == "pollresults" for p in national_polls) and not state_polls:
        print(f"WARNING: could not read any of {len(pr_raw)} PollResults records; check pipeline/cache/pollresults.json")
    # The paper's window (June 1 - July 30, 2028) opens with no polls in it. While it is still open and fewer
    # than official_min_pollsters have a poll in it, the Nowcast keeps its trailing window, so the first days
    # of June do not rest on one or two polls. Once the window has closed it is used whatever it holds.
    trailing = cfg["approval"]["nowcast_window_days"]
    # Which polls count. The paper's approval figures are of all adults, from a few surveys of the general public; the
    # average follows those surveys (config: approval.national_basis, approval.paper_sources; approval_basis).
    rule = approval_basis(cfg, national_polls, w_hi)
    official_wait = None
    if mode == "official" and today <= dt.date.fromisoformat(cfg["election"]["approval_window"][1]):
        need = cfg["approval"].get("official_min_pollsters", 10)
        try:
            got = approval_average(rule, national_polls, w_lo, w_hi)
            have = approval.sources_found(got["sources"]) if rule["kind"] == "paper" else got["pollsters"]
        except RuntimeError:
            have = 0
        if have < need:
            official_wait = {"pollsters": have, "needed": need}
            w_lo, w_hi, mode = today - dt.timedelta(days=trailing), today, "nowcast"
    # Every day the average follows the paper's own rule: every poll in the window counts once, by its sample size alone,
    # as the paper pools every survey answer from June and July. Before the paper's window opens, the window is the last
    # nowcast_window_days (60, the paper's own length); on it, June 1 - July 30, 2028 (config: approval.nowcast_pooled).
    pooled = mode == "official" or cfg["approval"].get("nowcast_pooled", False)
    nat = approval_average(rule, national_polls, w_lo, w_hi, pooled=pooled)
    # For the site's "latest data" page only: the average from every pollster, with polls of voters adjusted to all
    # adults and as reported, to set beside the one the models read. It is worked out the way poll trackers work theirs
    # out, each pollster's latest poll from the last display_window_days, newer polls counting more, whatever the model does.
    nat_all = nat_adj = None
    d_lo = w_hi - dt.timedelta(days=cfg["approval"].get("display_window_days", 30))
    if rule["kind"] != "groups" or rule["populations"]:
        try:
            nat_all = approval.every_poll_average(national_polls, d_lo, w_hi)
            g = approval.population_gaps(national_polls, w_hi, cfg["approval"].get("population_gap_days", 365), cfg["approval"].get("population_gap_min_polls", 20))
            nat_adj = approval.national_average(national_polls, d_lo, w_hi, gaps=g) if g["rv"] else None
        except RuntimeError:
            pass
    # For the site's "latest data" page only: the model's approval figure as it would have stood each week of the term,
    # worked out the way it is worked out today. The models read only today's value.
    appr_trend, span = [], trailing
    t_day = dt.date.fromisoformat(cfg["election"]["term_start_month"] + "-01") + dt.timedelta(days=span)
    while t_day < w_hi:
        try:
            a_t = approval_average(rule, national_polls, t_day - dt.timedelta(days=span), t_day, pooled=cfg["approval"].get("nowcast_pooled", False))
            appr_trend.append({"d": t_day.isoformat(), "a": round(a_t["approve"], 1), "dis": round(a_t["disapprove"], 1)})
        except RuntimeError:
            pass
        t_day += dt.timedelta(days=7)
    appr_trend.append({"d": w_hi.isoformat(), "a": round(nat["approve"], 1), "dis": round(nat["disapprove"], 1)})
    by_state, state_used = approval.state_approval(cfg, nat["approve"], results, state_polls=state_polls, window=(w_lo, w_hi))

    # Who is running, home states, sitting VP. What Wikipedia said the last time it was read is kept (pipeline/cache),
    # so that a day it cannot be read, or a page somebody has blanked, does not take a nominee or a home state away.
    mem, mem_path, mem_was = wiki_memory(None if fx else cache)
    detected, wiki_failed = who_is_running(cfg, wiki, mem, today, degraded)
    codes, tickets, vp_is_nominee = candidates.resolve(cfg, detected)

    # Possible candidates, ordered by 2028 primary polling; new names are added automatically.
    cc = cfg["candidates"]
    p_lo = today - dt.timedelta(days=cc.get("primary_window_days", 120))
    standing = candidates.primary_standing(pres_raw, p_lo, today, approval._iso, year=cfg["election"]["year"])
    registry = candidates.merge_registry(registry, standing, fetch=wiki, min_pct=cc.get("primary_min_pct", 3),
                                         exclude=[cfg["election"]["incumbent_president"]], known=mem["home_states"], failed=wiki_failed)

    # VP gap: (sitting VP net approval) - (president net approval), from surveys that asked about both among the
    # same group of people; favorability if no approval polls
    vpc = cfg["vp_adjustment"]
    sitting_vp = detected.get("sitting_vp") or "JD Vance"
    if mode == "official":
        g_lo, g_hi = w_lo, w_hi
    else:
        g_lo, g_hi = today - dt.timedelta(days=vpc.get("trailing_days", 60)), today
    gap_kind = None
    if vpc.get("mode") == "manual" and vpc.get("vp_net") is not None:
        gap, gap_basis, gap_kind = vpc["vp_net"] - vpc["president_net"], "manual values in config.json", "approval"
    else:
        vp_slug, pres_slug = slug(sitting_vp), slug(cfg["election"]["incumbent_president"])

        def about(rows, who, pos, neg):
            """A subject's polls as read, less any that are about somebody else or carry figures no poll can."""
            return [p for p in rows or [] if isinstance(p, dict) and (p.get("subject") in (None, "") or candidates.same_person(p["subject"], who))
                    and not approval.believable(p, pos, neg)]
        sources = {"approval": (about(appr(vp_slug, sitting_vp), sitting_vp, "approve", "disapprove"), national_polls),
                   "favorability": (about(fav(vp_slug, sitting_vp), sitting_vp, "fav", "unfav"), about(fav(pres_slug, cfg["election"]["incumbent_president"]), cfg["election"]["incumbent_president"], "fav", "unfav"))}
        gap, gap_basis = None, "no approval or favorability polls of the vice president in the window"
        # Prefer job approval with 3 or more polls of the vice president, looking further back if
        # the usual window is thin; then favorability the same way; then whatever there is.
        spans = [vpc.get("trailing_days", 120), 240, 365]
        tries = [(k, d, 3) for k in ("approval", "favorability") for d in spans]
        tries += [("approval", spans[-1], 1), ("favorability", spans[-1], 1)]
        for kind, days, need in tries:
            usual = days == spans[0]
            lo = g_lo if usual else g_hi - dt.timedelta(days=days)   # counted back from the window's end, not from today
            g, basis = candidates.vp_gap(*sources[kind], lo, g_hi, approval._iso, kind, min_vp=need, who=approval.pollster_key)
            if g is not None:
                gap, gap_kind, g_lo = g, kind, lo
                gap_basis = basis if usual else f"{basis} from the last {days} days"
                break
    # ASSUMPTION (not in the paper), daily Nowcast only: a gap measured from few polls is counted only in
    # part, reaching full weight at full_weight_polls polls of the vice president. In the paper's own window
    # (June 1 - July 30, 2028), and so in the final forecast, the gap is applied in full, as the authors do.
    gap_raw, gap_polls, gap_weight = gap, None, 1.0
    if gap is not None and vpc.get("mode") != "manual":
        m = re.search(r"\d+", gap_basis)
        gap_polls = int(m.group()) if m else 0
        full = vpc.get("full_weight_polls", 20)
        gap_weight = min(1.0, gap_polls / full) if full and mode != "official" else 1.0
        if gap_weight < 1:
            gap = gap_raw * gap_weight
            gap_basis += f"; counted at {gap_weight:.0%} of {gap_raw:+.1f} until there are {full} polls"
    applied = (vp_is_nominee or vpc.get("mode") == "manual") and gap is not None
    vp_shift = gap if applied else 0.0

    states, districts, nat_dem, sign = build_inputs(cfg, econ, by_state, results, codes, vp_shift)

    # National head-to-head polls between listed candidates, for the second model (DeSart 2025).
    hh = cfg.get("head_to_head", {})
    # Head-to-head polls stop at the forecast day, by the date they were conducted: one conducted by then
    # still counts if it is published later. The 180-day window ends there too.
    h_hi = min(today, dt.date.fromisoformat(cfg["election"]["forecast_day"]))
    h_lo = h_hi - dt.timedelta(days=hh.get("window_days", 180))
    # Two-term presidents cannot be nominees, so hypothetical matchups naming them are left out.
    barred = [cfg["election"]["incumbent_president"]] + hh.get("cannot_run", [])
    h_refused = []      # pairings whose figures cannot be a poll's (candidates.general_matchups)
    matchups, h_skipped = candidates.general_matchups(pres_raw, h_lo, h_hi, approval._iso, registry, exclude=barred, year=cfg["election"]["year"], refused=h_refused)
    if h_refused:
        print(f"WARNING: {len(h_refused)} head-to-head pairing{'s were' if len(h_refused) > 1 else ' was'} left out: "
              + "; ".join(f"{x['pollster']} {x['date']} ({x['why']})" for x in h_refused[:6]) + (" ..." if len(h_refused) > 6 else ""))
    # People in those matchups who are not on the candidate list still count, as in DeSart's average.
    # Their home states (from Wikipedia) let the polls model spread the home-state effect to them too.
    listed = {(c["party"], c["name"]) for c in registry}
    h2h_people = None   # filled in below, once off_list is defined
    terms = (1 if cfg["election"]["incumbent_party"] == "D" else -1) * cfg["election"].get("incumbent_party_terms", 1)

    h2h_people = off_list(matchups, listed, hh, wiki, mem["home_states"], wiki_failed)

    # The polls model's half of the final forecast, as DeSart publishes it: head-to-head polls conducted in
    # October 2027, frozen a week later (Nov 7, 2027). Until then it is provisional; after, it never changes.
    el = cfg["election"]
    frozen_dir = os.path.join(HERE, "frozen")
    ds_lo, ds_hi = (dt.date.fromisoformat(d) for d in el["desart_poll_window"])
    ds_path = os.path.join(frozen_dir, "desart_2028.json")
    desart_final = None
    if os.path.exists(ds_path) and live:
        desart_final = json.load(open(ds_path))
    elif today >= ds_lo:
        ds_rows, ds_skipped = candidates.general_matchups(pres_raw, ds_lo, ds_hi, approval._iso, registry, exclude=barred, year=cfg["election"]["year"])
        desart_final = {"window": [ds_lo.isoformat(), ds_hi.isoformat()], "polls": ds_rows, "skipped": ds_skipped,
                        "people": off_list(ds_rows, listed, hh, wiki, mem["home_states"], wiki_failed), "terms": terms, "as_of": today.isoformat(), "frozen": False}
        if live and today >= dt.date.fromisoformat(el["desart_freeze_day"]):
            # Not frozen from a stale copy of the polls, unless the feed has been unreadable for a week.
            late = (today - dt.date.fromisoformat(el["desart_freeze_day"])).days >= el.get("freeze_retry_days", 7)
            if ds_rows and pres_raw and (not pres_stale or late):
                desart_final["frozen"] = True
                if pres_stale:      # fixed for good from the last good copy of the feed, after a week without a fresh read: the file says so
                    desart_final["from_saved_copy"] = True
                os.makedirs(frozen_dir, exist_ok=True)
                json.dump(desart_final, open(ds_path, "w"), indent=1)
                print(f"Froze the polls model's half of the final forecast: {len(ds_rows)} polls from {ds_lo} to {ds_hi}")
            else:
                print("WARNING: freeze day for the polls model passed, but the October 2027 polls could not be read fresh; will retry")

    by_abbr = {s["abbr"]: s for s in states}
    r4 = lambda x: round(x, 4)  # noqa: E731
    payload = {
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "as_of": today.isoformat(),
        "mode": mode,
        "fixture_run": bool(fx),
        "approval": {"approve": round(nat["approve"], 1), "disapprove": round(nat["disapprove"], 1),
                     "window": [w_lo.isoformat(), w_hi.isoformat()], "pollsters": nat["pollsters"],
                     "polls": nat["polls"][:25], "trend": appr_trend, "trend_days": span, "official_wait": official_wait, "state_source": cfg["approval"]["state_source"],
                     "populations": rule.get("populations"), "pooled": pooled, "basis": cfg["approval"].get("national_basis"),
                     "sources": nat.get("sources"), "fallback": nat.get("fallback"), "paper_sources": rule.get("sources"),
                     "gaps": gaps_brief(rule.get("gaps")),
                     "all_polls": nat_all and {"approve": round(nat_all["approve"], 1), "disapprove": round(nat_all["disapprove"], 1),
                                               "pollsters": nat_all["pollsters"], "window": [d_lo.isoformat(), w_hi.isoformat()]},
                     "all_adjusted": nat_adj and {"approve": round(nat_adj["approve"], 1), "disapprove": round(nat_adj["disapprove"], 1),
                                                  "pollsters": nat_adj["pollsters"], "window": [d_lo.isoformat(), w_hi.isoformat()]},
                     "state_data": state_info, "state_polls_used": state_used,
                     # Present only on a day a source's polls are its last good copy's (read_poll_feeds).
                     **({"stale": sorted(how["approval"])} if how.get("approval") else {})},
        "economy": {"through": econ_last, "source": econ_info.get("source", "FRED"), "delta": cfg["economy"]["delta"], **econ_summary(econ_raw, econ_last),
                    # Present only when some states' figures are a last good read's because a fresh one could not be used.
                    **({"held": econ_info["held"]} if econ_info.get("held") else {})},
        "tickets": tickets,
        "sitting_vp": sitting_vp,
        "vp": {"gap": None if gap is None else round(gap, 2), "kind": gap_kind, "basis": gap_basis, "applied": applied,
               "raw_gap": None if gap_raw is None else round(gap_raw, 2), "polls": gap_polls, "weight": round(gap_weight, 2),
               "window": [g_lo.isoformat(), g_hi.isoformat()],
               # Present only on a day the vice president's polls could not be read and are the last good copy's.
               **({"stale": True} if how.get("subjects") else {})},
        "h2h": {"window": [h_lo.isoformat(), h_hi.isoformat()], "days": hh.get("window_days", 180),
                "min_polls": hh.get("min_polls", 3), "terms": terms, "polls": matchups, "skipped": h_skipped,
                "people": h2h_people, "stale": pres_stale},
        "desart_final": desart_final,
        # Everything the in-browser ticket picker needs to rerun both models (docs/combine.js).
        "scenario": {
            "constant": cfg["approval"]["constant"], "sign": sign,
            "homeLag": {"dem": codes["dem_president_home_lag"], "rep": codes["rep_president_home_lag"]},
            "homeLagWeight": home_lag_weights(cfg),
            "states": [{"abbr": s["abbr"], "ev": s["ev"], "pop": s["pop"], "lagDev": r4(s["inputs"]["lagDev"]),
                        "approve": r4(s["approve"]), "prior": results[s["abbr"]]["share"]} for s in states],
            "econVariants": [{k: r4(v) for k, v in econ[d].items()} for d in cfg["economy"]["delta_grid"]],
            "districts": [{**d, "offset": r4(d["offset"])} for d in districts],
            "candidates": registry,
        },
    }

    keep_wiki_memory(mem, mem_path, mem_was)
    if wiki_failed:
        print(f"WARNING: Wikipedia could not be read for {', '.join(sorted(set(wiki_failed)))}; the home states read before are kept")
        degraded.append("Wikipedia")
    if "Wikipedia" in degraded:
        payload["wikipedia_unread"] = True      # for the page only (not an input: see fingerprint)

    # An author's own published 2028 forecast, once it is out and has been put in (pipeline/put_in.py), replaces
    # the site's own run of that model: DeSart's the long-range half, Enns and colleagues' the approval half.
    # The site's own runs are still computed and go to the daily record, so the two can be compared later.
    if published:
        payload["published"], payload["model_sources"] = published, sources_of(published)
        print("Published forecasts in use: " + "; ".join(f"{m} ({p.get('short') or p.get('authors')}, published {p['published']})"
                                                           for m, p in published.items()))

    # The live feed (docs/live.js) is written from what this run has read, whether or not the models run below.
    fed = False
    if live or fx:
        try:
            fed = write_live(live_feed(cfg, today, national_polls, rule, nat, (w_lo, w_hi), mode, pooled, pres_raw, pres_stale, registry, tickets, sitting_vp, wiki,
                                       {"fixed": False, "since": None, "updated": None, "sources": sources_of(published)},
                                       how.get("approval") or (), mem["home_states"], []), degraded,
                             flag=not (gated and not whole_run and any(d != "Wikipedia" for d in degraded)))
            keep_wiki_memory(mem, mem_path, mem_was)
        except Exception as e:  # noqa: BLE001  the Nowcast is never at risk from the feed
            print(f"WARNING: the live feed was not written ({type(e).__name__}: {e}); the last one stands")

    # Has anything the models read changed since the published Nowcast was made? If not, stop here: the models are not
    # run again and nothing is saved. A feed that could not be read this hour is not a change either: the published
    # Nowcast stands and the feed is tried again next hour, so a passing fault never moves the numbers. (The first run
    # of a day, a run asked for, and a day on which something is to be fixed for good all go through regardless.)
    fp_path = os.path.join(HERE, "cache", "fingerprint.json")
    fp = fingerprint(payload, cfg)
    if gated and not whole_run:
        unread = sorted({d for d in degraded if d != "Wikipedia"})
        if unread:
            print(f"Not read this hour: {', '.join(unread)}. The published Nowcast stands; the next run tries again.")
            note("changed", "true" if fed else "false")
            return
        was = (json.load(open(fp_path)).get("inputs") if os.path.exists(fp_path) else None) or {}
        what = [k for k in fp if not isinstance(was, dict) or fp[k] != was.get(k)]
        if not what:
            print("Nothing new since the published Nowcast was made: the models are not run again."
                  + (" The live feed has new polls and was written." if fed else ""))
            note("changed", "true" if fed else "false")
            return
        print("New since the published Nowcast: " + ", ".join(what))

    # Run both models on the payload with the same code the site uses, so the numbers agree.
    def pick(role, side, key):
        t = tickets[side].get(key) or {}
        return {"name": t.get("name") or "", "state": codes[role]} if codes[role] else None
    sim = {"n": cfg["simulation"]["n_per_delta"], "seed": cfg["simulation"]["seed"],
           "picks": {"dp": pick("dem_president_home", "dem", "president"), "rp": pick("rep_president_home", "rep", "president"),
                     "dv": pick("dem_vp_home", "dem", "vp"), "rv": pick("rep_vp_home", "rep", "vp")},
           "force_vp_shift": gap if vpc.get("mode") == "manual" and gap is not None else None}
    out = run_models({"N": payload, **sim, "own": bool(published)})
    extra = {a: {"approve": round(s["approve"], 1), "econ": round(s["inputs"]["econ"], 4)} for a, s in by_abbr.items()}
    res, dem_ev_point = results_into(payload, out, extra)

    # The final forecast: the Nowcast as it stands on publish_day (Aug 6, 2028), frozen and never changed after.
    # By then its approval half uses polls conducted June 1 - July 30 (the paper's window) and its polls half the
    # frozen October 2027 set, so the Nowcast that day is each paper's forecast.
    fc_path = os.path.join(frozen_dir, "forecast_2028.json")
    due = live and today >= dt.date.fromisoformat(el["publish_day"])
    days_due = (today - dt.date.fromisoformat(el["publish_day"])).days
    # The long-range half is ready when DeSart's own forecast is in or the October 2027 polls are fixed for the site's
    # run of his model. If it is neither (no poll of that month was ever read), the forecast waits publish_retry_days
    # for it like any other missing input, then goes out as the Nowcast stands, and says so.
    ds_ready = "desart" in published or bool(desart_final and desart_final.get("frozen"))
    if live and os.path.exists(fc_path):
        final = json.load(open(fc_path))
    elif due and not ds_ready and days_due < el.get("publish_retry_days", 3):
        print("WARNING: the final forecast was NOT published today: the long-range half has neither DeSart's own forecast "
              "nor polls from October 2027 fixed for it; will retry")
        final = None
    elif (due and "enns" not in published and econ_last < el["economy_end_month"]
          and days_due < el.get("economy_wait_days", 7)):
        # The approval half is still the site's own run, and its economy runs to June of the election year. If June's
        # figures are not out yet, the forecast waits for them, checking every hour, then is published with what there is.
        until = dt.date.fromisoformat(el["publish_day"]) + dt.timedelta(days=el.get("economy_wait_days", 7))
        print(f"WARNING: the final forecast was NOT published today: the state economic indexes run only through {econ_last}, "
              f"not {el['economy_end_month']}, and the approval model is the site's own run; waiting for them until {until}")
        final = None
    elif due and degraded and days_due < el.get("publish_retry_days", 3):
        # A source could not be read today. The forecast is frozen for good, so it waits for a clean read
        # (the next run, or tomorrow's); after publish_retry_days it is published with what there is.
        print(f"WARNING: the final forecast was NOT published today: could not read {', '.join(sorted(set(degraded)))}; will retry")
        final = None
    elif due:
        # The Nowcast already runs the frozen October 2027 polls as DeSart publishes them, and any published
        # forecast that has been put in. The inputs are kept too, so that an author's forecast that comes out
        # after today can still replace the site's own run that stood in for it (late_put_in).
        # Whatever the forecast goes out without is written into it, in plain words, and shown with it.
        went_without = []
        if "enns" not in published and econ_last < el["economy_end_month"]:
            print(f"WARNING: the final forecast is published with the state economic indexes through {econ_last}: "
                  f"{el['economy_end_month']}'s figures were not out {el.get('economy_wait_days', 7)} days after the publish day")
            went_without.append(f"The state economic indexes run through {in_words(econ_last)}: the figures for {in_words(el['economy_end_month'])} were not out "
                                f"{el.get('economy_wait_days', 7)} days after the forecast was due.")
        if degraded:
            went_without.append(f"Not read on the day it was posted, after {el.get('publish_retry_days', 3)} days of trying: "
                                f"{', '.join(sorted(set(degraded)))}. The last good copy of each was used.")
        if not ds_ready:
            n_used = out["info"]["polls"]["n"] if out["info"]["polls"] else 0
            went_without.append("No head-to-head poll conducted in October 2027 could be read, so the site's run of the long-range model "
                                + (f"rests on the {n_used} polls of the {hh.get('window_days', 180)} days to {in_words(h_hi.isoformat())}." if n_used
                                   else "could not be made: the forecast is the approval model's alone."))
        if "enns" not in published and state_info and state_info.get("old"):
            went_without.append(f"The differences between states in approval are from a copy of Civiqs's tracker taken on {in_words(state_info['as_of'])}.")
        for line in went_without:
            print("NOTE (kept with the forecast): " + line)
        final = final_forecast(payload, out, tickets, desart_final, today.isoformat(), published, notes=went_without)
        os.makedirs(frozen_dir, exist_ok=True)
        json.dump(final, open(fc_path, "w"), indent=1)
        json.dump({"sim": sim, "payload": payload}, open(os.path.join(frozen_dir, "nowcast_2028.json"), "w"))
        print(f"Published the final 2028 forecast: Dem win {res['pDemWin']:.1%}, Dem popular {res['demPopular']:.2f}%")
    else:
        final = None
    if final is not None:
        write_js("forecast.js", "The final 2028 forecast, frozen on its publish day. Do not edit.", "FORECAST", final)

    write_js("nowcast.js", "Generated by pipeline/update.py. Do not edit.", "NOWCAST", payload)

    hist = json.load(open(hist_path)) if os.path.exists(hist_path) else []
    if not fx:
        # v5, from November 20, 2026: the national approval average is of approval among all adults. Days before
        # that counted polls of voters as reported; they are kept in pipeline/history_v4.json and are not part of this
        # series. From December 2, 2026 the average follows the surveys the paper's own figures come from
        # (approval_basis): a change of method within the series, marked on the site's chart; no earlier row is changed.
        # Today's row is replaced; a row dated after today (written by a run stamped with the wrong day) is dropped.
        hist = [h for h in hist if h.get("v") == 5 and h["date"] < today.isoformat()]
        mp = payload["models"]
        # The run's figures go in unrounded, like the day's own page, so the log prints what the page printed.
        hist.append({"v": 5, "date": today.isoformat(), "pDemWin": res["pDemWin"],
                     "demPopular": res["demPopular"], "approve": round(nat["approve"], 1),
                     "econThrough": econ_last,
                     # Added Nov 2026 for the "latest data" page; earlier days lack them.
                     "enns": mp["enns"] and mp["enns"]["pDemWin"], "desart": mp["desart"] and mp["desart"]["pDemWin"],
                     "pollAvg": mp["polls"] and mp["polls"]["avg"], "h2hN": len(matchups),
                     "apprN": nat["pollsters"], "ev": dem_ev_point})
        hist.sort(key=lambda h: h["date"])
        json.dump(hist, open(hist_path, "w"), indent=1)
    with open(os.path.join(ROOT, "docs", "history.js"), "w") as f:
        f.write("window.NOWCAST_HISTORY = " + json.dumps(hist) + ";\n")

    # A fuller record of the day, kept for later research: the whole Nowcast, a row of headline numbers, a row for
    # every state, and what changed since the last run in plain words (pipeline/daily_log.py). The site reads none of
    # it itself; the states' day-by-day files are made from it below. A problem writing it never stops the run.
    # When an author's published forecast has been put in, the site's own runs of the two models are still
    # computed (out["own"]) and recorded here, marked "site run", so the two can be compared after the election.
    if not fx or args.log_dir:
        try:
            noted = daily_log.record(payload, cfg, today, approval_polls=nat["polls"], own=own_runs(out, extra),
                                     log_dir=args.log_dir or daily_log.LOG_DIR)
            print("Daily record: " + (" ".join(noted) if noted else "nothing changed since the last run"))
        except Exception as e:  # noqa: BLE001
            print(f"WARNING: the daily record was not written ({e})")
    # Each state day by day, and the Nowcast of a week ago, for the states' analyses and "Since last week". If this
    # fails, the site keeps the files it had.
    if not fx:
        try:
            print("State pages: " + state_days.write(args.log_dir or daily_log.LOG_DIR))
        except Exception as e:  # noqa: BLE001
            print(f"WARNING: the states' day-by-day files were not written ({e})")
    # Every Nowcast that differs from the one before it is kept for good, each in a file of its own that is never
    # written again (docs/record/, pipeline/daily_log.py). The day's file in pipeline/log/days/ holds only the last.
    if not fx:
        try:
            kept = daily_log.keep_run(payload)
            print("Kept as docs/record/" + kept if kept else "The Nowcast is the same as the last one kept: nothing added to the record.")
        except Exception as e:  # noqa: BLE001
            print(f"WARNING: this run was not added to the record of runs ({e})")
    if gated:
        os.makedirs(os.path.dirname(fp_path), exist_ok=True)
        json.dump({"inputs": fp, "made": payload["generated_at"]}, open(fp_path, "w"))

    s = payload["summary"]
    n_pr = sum(1 for p in national_polls if p.get("source") == "pollresults")
    who = {side: (tickets[side].get("president", {}).get("name"), tickets[side].get("vp", {}).get("name")) for side in tickets}
    print(f"Polls: {len(polls)} from VoteHub, {n_pr} more national from PollResults, {len(state_polls)} state polls")
    print(f"Tickets: {who}; sitting VP {sitting_vp}; VP gap {gap} ({gap_kind}: {gap_basis}), applied={applied}")
    lead = {p: [(r["name"], r["pct"]) for r in rows[:3]] for p, rows in standing.items()}
    print(f"2028 primary polls: {len(pres_raw)} records; leaders {lead}; {sum(1 for c in registry if c.get('auto'))} candidates added")
    print(f"{today} [{mode}] approval {nat['approve']:.1f}% ({nat['pollsters']} pollsters), "
          f"economy through {econ_last}; Dem win {s['pDemWin']:.1%}, Dem popular {s['demPopular']:.2f}%, "
          f"point EV {dem_ev_point}")
    m = payload["models"]
    long_range = ("not run (no polls)" if not m["desart"] else f"{m['desart']['pDemWin']:.1%} "
                  + (f"from {m['polls']['n']} polls averaging {m['polls']['avg']:.1f}% Democratic" if m["polls"] else "from the published forecast (no polls of the site's own)"))
    print(f"Models: approval/economy {m['enns']['pDemWin']:.1%}; head-to-head polls {long_range}; {len(matchups)} matchups in window, {h_skipped} skipped")
    # Said last, once everything above has been written and has printed: a run that stops on the way is never saved.
    if gated:
        note("changed", "true")


if __name__ == "__main__":
    main()
