"""The files behind the states' analyses: which days are kept, which day is "a week ago", and that every figure in them is
the record's own.

    python pipeline/tests/test_state_days.py
"""
import datetime as dt
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import daily_log  # noqa: E402
import state_days  # noqa: E402


def read(path):
    text = open(path, encoding="utf-8").read()
    return json.loads(text[text.index("=") + 1:].strip().rstrip(";"))


def fake(first, days, missing=()):
    """A record of `days` days: the state's vote rises a tenth of a point a day."""
    d0 = dt.date.fromisoformat(first)
    dates = [(d0 + dt.timedelta(days=i)).isoformat() for i in range(days)]
    dates = [d for d in dates if d not in missing]
    daily = [{**{c: "" for c in daily_log.DAILY_FIELDS}, "date": d, "dem_win": "0.5", "tie": "0.001", "dem_popular_vote": "51",
              "dem_electoral_votes": "286", "trump_approve": "34.5", "economy_through": "2026-11"} for d in dates]
    states = [{**{c: "" for c in daily_log.STATE_FIELDS}, "date": d, "state": s, "nowcast_dem_share": str(50 + i / 10), "dem_win": "0.6213"}
              for i, d in enumerate(dates) for s in ("PA", "ME2")]
    return daily, states


def test_days_kept():
    all_days = [(dt.date(2026, 11, 20) + dt.timedelta(days=i)).isoformat() for i in range(626)]
    kept = state_days.kept_days(all_days)
    assert kept[0] == "2026-11-20" and kept[-1] == all_days[-1] and kept == sorted(kept)
    assert kept[-90:] == all_days[-90:], "the last 90 days are all there"
    older = kept[1:-90]
    assert older and all(dt.date.fromisoformat(d).weekday() == 0 for d in older), "before that, Mondays"
    assert len(kept) < 170 and state_days.kept_days([]) == [] and state_days.kept_days(all_days[:30]) == all_days[:30]


def test_week_ago():
    daily, states = fake("2026-11-20", 12)                                                       # to December 1
    w = state_days.week_ago(daily, states)
    assert (w["date"], w["to"]) == ("2026-11-24", "2026-12-01") and w["states"]["PA"][0] == 50.4 and w["states"]["ME2"][5] is None
    daily, states = fake("2026-11-20", 12, missing=("2026-11-24", "2026-11-23"))                   # no record a week ago: the day before it
    assert state_days.week_ago(daily, states)["date"] == "2026-11-22"
    daily, states = fake("2026-11-20", 7)                                                        # the first week
    assert state_days.week_ago(daily, states) is None and state_days.week_ago([], []) is None


def test_tickets():
    tmp = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(tmp, "days"))
        with open(os.path.join(tmp, "days", "2028-07-01.json"), "w", encoding="utf-8") as f:
            json.dump({"nowcast": {"tickets": {"dem": {"president": {"name": "A. Person", "state": "OH"}, "vp": None}, "rep": {}}}}, f)
        assert state_days.tickets(tmp, "2028-07-01") == {"dem": {"president": "A. Person"}, "rep": {}}
        assert state_days.tickets(tmp, "2028-07-02") is None, "no file for that day: nothing is claimed about who was running"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_real_record():
    """Both files as the record on hand makes them: the newest day is the Nowcast the site shows, and the week-ago file is that day's own rows."""
    tmp = tempfile.mkdtemp()
    try:
        print("  " + state_days.write(docs=tmp))
        s, w = read(os.path.join(tmp, "states.js")), read(os.path.join(tmp, "week.js"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    N = json.loads((lambda t: t[t.index("{"):t.rindex("}") + 1])(open(os.path.join(state_days.DOCS, "nowcast.js"), encoding="utf-8").read()))
    n = len(s["days"])
    assert len(s["states"]) == 56 and all(len(x[k]) == n for x in s["states"].values() for k in ("vote", "chance", "approval", "long"))
    if s["days"][-1] == N["as_of"]:
        for x in N["states"]:
            got = s["states"][x["abbr"]]
            assert abs(got["vote"][-1] - x["demShare"]) < 0.0051 and abs(got["chance"][-1] - x["pDem"]) < 0.0006, x["abbr"]
    if w:
        assert (dt.date.fromisoformat(w["to"]) - dt.date.fromisoformat(w["date"])).days >= 7 and len(w["states"]) == 56
        if w["date"] in s["days"]:
            i = s["days"].index(w["date"])
            assert all(w["states"][a][0] == s["states"][a]["vote"][i] for a in w["states"])


if __name__ == "__main__":
    test_days_kept()
    test_week_ago()
    test_tickets()
    test_the_real_record()
    print("test_state_days: all passed")
