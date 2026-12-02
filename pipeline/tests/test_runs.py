"""When a run is made, and what is kept of it.

The script runs every hour. It must run the models again when an input has changed and not otherwise, read FRED when a
release could be out, and keep every Nowcast that differs from the one before it in a file that is never written again.

    python pipeline/tests/test_runs.py
"""
import copy
import datetime as dt
import json
import os
import sys
import tempfile
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import daily_log  # noqa: E402
import update  # noqa: E402

ROOT = os.path.join(HERE, "..", "..")
ET = ZoneInfo("America/New_York")


def nowcast():
    text = open(os.path.join(ROOT, "docs", "nowcast.js"), encoding="utf-8").read()
    return json.loads(text[text.index("{"):text.rindex("}") + 1])


def test_fred_is_read_when_a_release_could_be_out():
    at = lambda d, h: dt.datetime(2026, 12, d, h, 17, tzinfo=ET)                 # December 7, 2026 is a Monday
    assert all(update.economy_due(at(7, h), False) for h in (8, 9, 10, 11, 14, 20))
    assert not any(update.economy_due(at(7, h), False) for h in (0, 5, 7, 12, 13, 16, 23))
    assert [h for h in range(24) if update.economy_due(at(12, h), False)] == [14, 20]        # a Saturday: the fallbacks only
    assert update.economy_due(at(12, 3), True) and update.economy_due(at(12, 3), False, force=True)


def test_the_same_inputs_are_not_run_twice():
    cfg = json.load(open(os.path.join(ROOT, "pipeline", "config.json")))
    n = nowcast()
    base = update.fingerprint(n, cfg)
    again = copy.deepcopy(n); again["generated_at"] = "2031-01-01T00:00:00Z"
    assert update.fingerprint(again, cfg) == base                                 # built at another time, nothing in it new
    def new(edit, c=cfg):
        other = copy.deepcopy(n); edit(other)
        f = update.fingerprint(other, c)
        return [k for k in f if f[k] != base[k]]
    assert new(lambda p: p["h2h"]["polls"].append(dict(p["h2h"]["polls"][0], pollster="A new pollster"))) == ["head-to-head polls"]
    assert new(lambda p: p["approval"].update(approve=p["approval"]["approve"] + 0.1)) == ["approval polls"]
    assert new(lambda p: p["scenario"]["states"][0].update(approve=p["scenario"]["states"][0]["approve"] + 0.1)) == ["model inputs"]
    assert new(lambda p: p["scenario"]["econVariants"][0].update(AL=p["scenario"]["econVariants"][0]["AL"] + 0.001)) == ["model inputs"]   # a new month of a state economy
    assert new(lambda p: p["economy"].update(through="2031-01")) == ["state economies"]
    assert new(lambda p: p.update(as_of="2031-01-02")) == ["the day"]
    assert new(lambda p: p["tickets"]["dem"].update(president={"name": "Somebody"})) == ["nominees"]
    assert new(lambda p: p["scenario"]["candidates"][0].update(primary=1.0)) == ["candidates and primary polls"]
    assert new(lambda p: p.update(something_added_later=1)) == ["other inputs"]                                      # nothing the models read can change unseen
    other_cfg = copy.deepcopy(cfg); other_cfg["simulation"]["seed"] = cfg["simulation"]["seed"] + 1
    assert new(lambda p: None, other_cfg) == ["settings"]


def test_every_different_nowcast_is_kept_once():
    n = nowcast(); folder = tempfile.mkdtemp()
    first = daily_log.keep_run(n, folder)
    assert first == n["generated_at"].replace(":", "") + ".json"
    later = copy.deepcopy(n); later["generated_at"] = "2031-01-01T01:00:00Z"
    assert daily_log.keep_run(later, folder) is None                              # the same numbers an hour later: not kept twice
    later["summary"]["pDemWin"] += 0.0004; later["states"][0]["demShare"] += 0.02
    assert daily_log.keep_run(later, folder) is None                              # nor a difference too small to see
    moved = copy.deepcopy(later); moved["generated_at"] = "2031-01-01T02:00:00Z"; moved["summary"]["pDemWin"] = n["summary"]["pDemWin"] + 0.002
    second = daily_log.keep_run(moved, folder)
    assert second == "2031-01-01T020000Z.json"
    one_state = copy.deepcopy(moved); one_state["generated_at"] = "2031-01-01T03:00:00Z"; one_state["states"][5]["demShare"] += 0.3
    third = daily_log.keep_run(one_state, folder)
    assert third and [e["file"] for e in json.load(open(os.path.join(folder, "index.json")))] == [first, second, third]
    before = open(os.path.join(folder, first)).read()
    clash = copy.deepcopy(n); clash["summary"]["pDemWin"] = 0.99                    # the first file's time stamp again, with other numbers
    try:
        daily_log.keep_run(clash, folder)
    except FileExistsError:
        pass
    else:
        raise AssertionError("a kept Nowcast was written over")
    assert open(os.path.join(folder, first)).read() == before and len(json.load(open(os.path.join(folder, "index.json")))) == 3
    kept = json.loads(before)
    assert len(kept["states"]) == len(n["states"]) and kept["dem_win"] == round(n["summary"]["pDemWin"], 4)


def test_a_whole_run_stops_when_nothing_is_new():
    """The script itself, run in a scratch copy on the feeds saved in pipeline/cache. The first run goes through and the
    second finds nothing new and stops before the models. Adding polls the average never counts (a partisan poll, an
    internal one) changes nothing. Taking out the newest poll the published average counts, from every feed that carries
    it, is new; so is a new pollster's poll of all adults. Each time the run goes through and says the approval polls are
    what was new, and the run after it finds nothing new again. The poll taken out is picked from what the run itself
    published, not from one feed, because the average merges two feeds: a poll in one is often in the other too, or
    already replaced by the same pollster's later poll there, and then taking it out of one feed changes nothing. The
    polls added are built by the test, so it does not rest on what the saved feeds happen to hold."""
    import shutil
    import subprocess
    import approval
    scratch = tempfile.mkdtemp()
    for part in ("pipeline", "docs"):
        shutil.copytree(os.path.join(ROOT, part), os.path.join(scratch, part), ignore=shutil.ignore_patterns("node_modules", "__pycache__", "log", "record"))
    feeds = os.path.join(scratch, "feeds"); os.makedirs(feeds)
    for name in os.listdir(os.path.join(scratch, "pipeline", "cache")):
        if name != "fingerprint.json":
            shutil.copy(os.path.join(scratch, "pipeline", "cache", name), feeds)
    os.remove(os.path.join(scratch, "pipeline", "cache", "fingerprint.json")) if os.path.exists(os.path.join(scratch, "pipeline", "cache", "fingerprint.json")) else None
    day = max(h["date"] for h in json.load(open(os.path.join(scratch, "pipeline", "history.json"))))
    def run():
        r = subprocess.run([sys.executable, os.path.join(scratch, "pipeline", "update.py"), "--fixtures", feeds, "--gate-in-test", "--today", day],
                           cwd=scratch, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-800:]
        return r.stdout
    made = lambda: open(os.path.join(scratch, "docs", "nowcast.js")).read()
    published = lambda: json.loads(made()[made().index("{"):made().rindex("}") + 1])["approval"]
    vh_feed, pr_feed = os.path.join(feeds, "votehub.json"), os.path.join(feeds, "pollresults.json")
    def rerun_for_approval(out):
        """The run went through and named the approval polls as new."""
        line = out.split("New since the published Nowcast: ")[1].splitlines()[0] if "New since the published Nowcast: " in out else ""
        return "approval polls" in line and "Dem win" in out
    first = run(); after_first = made()
    assert "Nothing new" not in first and "Dem win" in first
    second = run()
    assert "Nothing new since the published Nowcast was made" in second and "Dem win" not in second and made() == after_first

    # The test's own polls, built here rather than found in the saved feeds, so the test does not depend on what the
    # feeds happen to hold as the polling changes: each ends on the last day of the window the average uses, with a
    # result far from the average, so it would move the average if it were counted.
    last = published()["window"][1]

    def new_poll(pollster, approve, disapprove, **flags):
        return {"id": "regression-test-" + approval.pollster_key(pollster).replace(" ", "-"), "poll_type": "approval", "subject": "donald-trump",
                "pollster": pollster, "sponsors": [], "population": "a", "sample_size": 1500, "internal": False, "partisan": None,
                "start_date": (dt.date.fromisoformat(last) - dt.timedelta(days=2)).isoformat(), "end_date": last,
                "created_at": last + "T12:00:00Z", "url": "https://example.org/" + pollster.lower().replace(" ", "-"),
                "answers": [{"choice": "Approve", "pct": approve}, {"choice": "Disapprove", "pct": disapprove}], **flags}

    # The pollsters the average reads: the paper's own sources when it follows them (config approval.paper_sources).
    ac = json.load(open(os.path.join(scratch, "pipeline", "config.json")))["approval"]
    sources = ac["paper_sources"] if ac.get("national_basis") == "paper" else None

    # Polls the average never counts, a partisan one and an internal one, are not inputs: adding them changes nothing,
    # even from a pollster it reads.
    polls = json.load(open(vh_feed))
    who = sources[0] if sources else "Regression Test Pollster"
    ignored = [dict(new_poll(who, 70.0, 25.0, partisan="REP"), id="regression-test-partisan"), dict(new_poll(who, 70.0, 25.0, internal=True), id="regression-test-internal")]
    json.dump({"polls": polls["polls"] + ignored}, open(vh_feed, "w"))
    assert "Nothing new" in run() and made() == after_first

    # The newest poll the published average counts, taken out of both feeds under whatever name and group each lists it.
    gone = max(published()["polls"], key=lambda p: p["date"])
    ap, dis = gone.get("reported") or (gone["approve"], gone["disapprove"])
    it = {"pollster": gone["pollster"], "end_date": gone["date"], "population": gone.get("population"), "sample_size": gone.get("n"),
          "answers": [{"choice": "Approve", "pct": ap}, {"choice": "Disapprove", "pct": dis}]}
    same = lambda p: not p.get("state") and (approval._same_poll(p, it) or (  # noqa: E731
        approval.pollster_key(p.get("pollster")) == approval.pollster_key(it["pollster"]) and approval._iso(p.get("end_date")) == it["end_date"]))
    polls = json.load(open(vh_feed)); results = json.load(open(pr_feed))
    json.dump({"polls": [p for p in polls["polls"] if not same(p)]}, open(vh_feed, "w"))
    json.dump(dict(results, results=[r for r in results["results"] if not any(same(p) for p in approval._normalize_pollresults(r))]), open(pr_feed, "w"))
    third = run()
    assert rerun_for_approval(third), third[-600:]
    assert not any(p["pollster"] == gone["pollster"] and p["date"] == gone["date"] for p in published()["polls"])
    assert "Nothing new" in run()                                                  # and once that is published, nothing is new again

    # A genuinely new poll of all adults, ending on the last day of the window the average uses: from one of the paper's
    # sources that has no poll ending that day when the average follows them, else from a new pollster.
    counted = published()["polls"]
    fresh = next((s for s in sources if not any(approval.pollster_key(p["pollster"]) == approval.pollster_key(s) and p["date"] == last for p in counted)),
                 None) if sources else "Regression Test Polling"
    polls = json.load(open(vh_feed))
    json.dump({"polls": polls["polls"] + [new_poll(fresh, 20.0, 76.0)]}, open(vh_feed, "w"))
    fourth = run()
    assert rerun_for_approval(fourth), fourth[-600:]
    assert any(p["pollster"] == fresh and p["date"] == last and p["approve"] == 20.0 for p in published()["polls"]), published()["polls"][:3]
    assert "Nothing new" in run()
    shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    test_fred_is_read_when_a_release_could_be_out()
    test_the_same_inputs_are_not_run_twice()
    test_every_different_nowcast_is_kept_once()
    test_a_whole_run_stops_when_nothing_is_new()
    print("ok (when a run is made, and what is kept)")
