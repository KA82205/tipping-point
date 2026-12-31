"""The day-by-day files behind each state's analysis and "Since last week", made from the daily record (pipeline/log).

  docs/states.js   window.STATE_DAYS: for every state and district, day by day, the expected Democratic vote, the
                   Democrat's chance, and the vote each model gives on its own. The last 90 days are there in full and
                   one day a week before that, so the file stays small however long the series gets. The site loads it
                   only when a state's analysis is opened.
  docs/week.js     window.WEEK_AGO: the Nowcast as it stood at the end of the day a week before the newest one, with
                   its inputs, for the site to compare with today's. null in the first week.

Nothing is worked out here: every figure is a row of pipeline/log/daily.csv or states.csv, which daily_log.py writes, and
the nominees known a week ago are the ones in that day's own file (pipeline/log/days).
Run by update.py after the record of the day is written, or by hand: python pipeline/state_days.py
"""
import csv
import datetime as dt
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LOG_DIR = os.path.join(HERE, "log")
DOCS = os.path.join(ROOT, "docs")

FULL_DAYS = 90        # every day this recent is kept; before that, Mondays only
WEEK = 7

# What the state file holds: its key there, the column in states.csv, and the decimals kept.
SERIES = [("vote", "nowcast_dem_share", 2), ("chance", "dem_win", 3),
          ("approval", "approval_model_dem_share", 2), ("long", "long_range_dem_share", 2)]
WEEK_COLUMNS = ["nowcast_dem_share", "dem_win", "approval_model_dem_share", "long_range_dem_share", "trump_approval_used", "economy"]


def rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def num(x, digits=None):
    if x is None or x == "":
        return None
    v = float(x) if digits is None else round(float(x), digits)
    return int(v) if v == int(v) else v


def kept_days(days, full=FULL_DAYS):
    """The days shown: the first, every Monday, and all of the last `full` days up to the newest."""
    days = sorted(days)
    if not days:
        return []
    edge = (dt.date.fromisoformat(days[-1]) - dt.timedelta(days=full - 1)).isoformat()
    return [d for d in days if d == days[0] or d >= edge or dt.date.fromisoformat(d).weekday() == 0]


def series(states):
    """{"days": [...], "states": {state: {"vote": [...], ...}}}: one figure per day in each list, None where a day has none."""
    by = {}
    for r in states:
        by.setdefault(r["state"], {})[r["date"]] = r
    days = kept_days({r["date"] for r in states})
    return {"days": days, "states": {s: {k: [num((d.get(day) or {}).get(col), n) for day in days] for k, col, n in SERIES}
                                     for s, d in by.items()}}


def week_ago(daily, states):
    """The Nowcast at the end of the newest day at least a week before the last one in the record. None if there is none."""
    if not daily:
        return None
    to = max(r["date"] for r in daily)
    limit = (dt.date.fromisoformat(to) - dt.timedelta(days=WEEK)).isoformat()
    then = [r for r in daily if r["date"] <= limit]
    if not then:
        return None
    r = max(then, key=lambda x: x["date"])
    model = lambda k: {"chance": num(r.get(k + "_dem_win")), "vote": num(r.get(k + "_dem_popular_vote")), "from": r.get(k + "_from")}  # noqa: E731
    return {"date": r["date"], "to": to, "mode": r["mode"], "chance": num(r["dem_win"]), "tie": num(r["tie"]), "vote": num(r["dem_popular_vote"]),
            "electoral_votes": num(r["dem_electoral_votes"]), "approval_model": model("approval_model"), "long_range": model("long_range"),
            "trump_approve": num(r["trump_approve"]), "polls_average": num(r["head_to_head_dem_average"]), "polls": num(r["head_to_head_matchups"]),
            "economy_through": r["economy_through"], "state_approval_copy": r["state_approval_copy"],
            "states": {x["state"]: [num(x.get(c)) for c in WEEK_COLUMNS] for x in states if x["date"] == r["date"]}}


def tickets(log_dir, day):
    """The nominees and running mates known at the end of that day, {"dem": {"president": name}, "rep": {}}, from the
    whole Nowcast kept for it. None without that file."""
    try:
        with open(os.path.join(log_dir, "days", day + ".json"), encoding="utf-8") as f:
            t = json.load(f)["nowcast"]["tickets"]
        return {side: {role: p["name"] for role, p in (t.get(side) or {}).items() if p and p.get("name")} for side in ("dem", "rep")}
    except (OSError, ValueError, KeyError):
        return None


def write_js(path, comment, var, obj):
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"// {comment}\nwindow.{var} = " + json.dumps(obj, separators=(",", ":")) + ";\n")


def write(log_dir=LOG_DIR, docs=DOCS):
    """Write both files. Returns what was written, in words."""
    daily, states = rows(os.path.join(log_dir, "daily.csv")), rows(os.path.join(log_dir, "states.csv"))
    s, w = series(states), week_ago(daily, states)
    if w:
        w["tickets"] = tickets(log_dir, w["date"])
    write_js(os.path.join(docs, "states.js"), "Every state day by day, from the daily record. Generated by pipeline/state_days.py. Do not edit.", "STATE_DAYS", s)
    write_js(os.path.join(docs, "week.js"), "The Nowcast a week before the newest one. Generated by pipeline/state_days.py. Do not edit.", "WEEK_AGO", w)
    return f"{len(s['states'])} states over {len(s['days'])} days; a week ago is {w['date'] if w else 'before the record starts'}"


if __name__ == "__main__":
    print("State pages: " + write())
