"""What the pipeline does when a source answers badly: a feed that is down, cut off or half built, a poll with
figures no poll can have, a page somebody has blanked, a file that cannot be read.

The rule throughout: a bad answer is never taken for news. The last good copy of that source stands in for it, the
site says so, and nothing that was good is written over. None of these checks touches an answer that is in order, so
on an ordinary day the numbers are exactly what they were before the checks existed.

    python pipeline/tests/test_guards.py
"""
import datetime as dt
import io
import json
import os
import sys
import tempfile
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import approval  # noqa: E402
import candidates  # noqa: E402
import put_in  # noqa: E402
import update  # noqa: E402

ROOT = os.path.join(HERE, "..", "..")
CFG = json.load(open(os.path.join(ROOT, "pipeline", "config.json")))
RES = json.load(open(os.path.join(ROOT, "pipeline", "results_2024.json")))
D = dt.date.fromisoformat
DAY = D("2026-12-16")


# ---------------------------------------------------------------------------------------------- polls as the feeds send them
def vh(i, day="2026-12-01", approve=40, dis=55, **more):
    """One VoteHub approval poll."""
    return {"id": f"v{i}", "poll_type": "approval", "subject": "Donald Trump", "pollster": f"Pollster {i}", "population": "a", "sample_size": 1000,
            "end_date": day, "created_at": day, "answers": [{"choice": "Approve", "pct": approve}, {"choice": "Disapprove", "pct": dis}], **more}


def pr(i, day="12/1/26", yes=40, no=55, who="Donald Trump", n=1000, pop="a", name=None):
    """One PollResults approval record."""
    return {"pollId": f"p{i}", "pollster": name or f"Firm {i}", "state": "US", "endDate": day, "createdAt": day, "internal": "", "partisan": "",
            "questions": [{"population": pop, "subpopulation": "", "sampleSize": n, "answers": [{"politician": who, "yes": yes, "no": no}]}]}


def match(i, d=("Gavin Newsom", "DEM", 48), r=("JD Vance", "REP", 44), others=(), day="12/1/26", sub="", **more):
    """One PollResults record with a general-election question."""
    return {"pollId": f"m{i}", "pollster": f"Firm {i}", "state": "US", "endDate": day, "createdAt": day, "internal": "", "cycle": "2028",
            "officeType": "U.S. President", "type": "president",
            "questions": [{"stage": "general", "population": "rv", "subpopulation": sub, "sampleSize": 1000,
                           "answers": [{"candidateName": n, "party": p, "pct": v} for n, p, v in (d, r, *others)]}], **more}


class Pages:
    """PollResults' feed, a page at a time, for approval.fetch_pollresults (in place of the network)."""

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def __call__(self, req, timeout=None):
        url = req.full_url
        cur = url.split("cursor=")[1] if "cursor=" in url else None
        self.asked.append(cur)
        return io.BytesIO(json.dumps(self.pages[cur]).encode())


def read_pages(pages, **kw):
    real = approval.urllib.request.urlopen
    approval.urllib.request.urlopen = Pages(pages)
    try:
        return approval.fetch_pollresults("https://example.org/feed", **kw)
    finally:
        approval.urllib.request.urlopen = real


def test_a_read_that_is_not_the_whole_feed_is_refused():
    """The feed comes in pages of 100 and says how many polls it holds. A read is refused when a page is not in the
    feed's form, when the pages lead back to one already read, and when the last page arrives with fewer polls than
    the feed says it has. A read a poll or two short of the count is the whole feed: polls are taken out now and then."""
    rows = [pr(i) for i in range(250)]
    page = lambda a, b, nxt, total=250: {"results": rows[a:b], "limit": 100, "count": b - a, "total": total, "cursor": nxt}  # noqa: E731
    whole = {None: page(0, 100, "c1"), "c1": page(100, 200, "c2"), "c2": page(200, 250, None)}
    assert read_pages(whole) == rows
    for bad, said in (({None: {"limit": 100, "count": 0, "total": 250}}, "without a list of results"),          # an answer with no polls in it at all
                      ({None: ["not", "the", "feed"]}, "without a list of results"),
                      ({None: page(0, 100, "c1"), "c1": page(100, 200, "c1")}, "round in a circle"),               # the cursor does not move on
                      ({None: page(0, 100, None)}, "cut off: 100 polls read of the 250"),                         # the cursor is missing after one page
                      ({None: page(0, 100, "c1"), "c1": {"results": [], "cursor": "c2", "total": 250}}, "round in a circle")):
        try:
            read_pages(bad)
        except approval.FeedError as e:
            assert said in str(e), (said, str(e))
        else:
            raise AssertionError(f"a read that is not the whole feed was accepted ({said})")
    assert len(read_pages({None: page(0, 100, "c1"), "c1": page(100, 200, "c2"), "c2": page(200, 248, None)})) == 248     # two short of the count
    assert len(read_pages(whole, max_pages=2)) == 200          # the page limit is the caller's to warn of, not a fault


def test_a_bad_read_never_replaces_the_last_good_copy():
    """Today's read replaces the last good copy only when it can be trusted. A read that fails, holds nothing that can
    be read as a poll, comes back empty, or has lost more than a tenth of the polls the copy holds, is set aside and
    the copy is used and left as it is. If the feed goes on answering with fewer polls for a week it is taken at its
    word. A feed that has dropped a poll or two, or gained some, is simply the feed."""
    with tempfile.TemporaryDirectory() as d:
        path, marks = os.path.join(d, "feed.json"), {}
        take = lambda fetch, day=DAY: update.fresh_or_saved("The feed", fetch, path, "polls", day, marks)  # noqa: E731
        good = [vh(i) for i in range(100)]
        assert take(lambda: good) == (good, None) and json.load(open(path)) == {"polls": good} and marks == {}
        kept = open(path).read()

        def down():
            raise OSError("HTTP Error 503: Service Unavailable")
        for fetch, said in ((down, "503"), (lambda: {"error": "try later"}, "not a list of polls"), (lambda: [{}], "none of its 1 entries"),
                            (lambda: [], "it holds 0 of the 100"), (lambda: good[:40], "it holds 40 of the 100")):
            rows, why = take(fetch)
            assert rows == good and said in why and open(path).read() == kept, (said, why)
        assert marks["The feed"]["since"] == "2026-12-16"                       # the day the feed began answering with fewer
        rows, why = take(lambda: good[:40], D("2026-12-22"))                    # six days on: still set aside
        assert rows == good and why and marks["The feed"]["since"] == "2026-12-16"
        rows, why = take(lambda: good[:40], D("2026-12-23"))                    # a week on: the feed is taken at its word
        assert rows == good[:40] and why is None and marks == {} and json.load(open(path)) == {"polls": good[:40]}
        json.dump({"polls": good}, open(path, "w"))

        def short():                                                              # the feed's own count says more than it gave
            raise approval.CutOff("cut off: 97 polls read of the 130 the feed says it holds", good[:97])
        rows, why = take(short)
        assert rows == good and "cut off: 97" in why and marks["The feed"]["since"] == "2026-12-16" and json.load(open(path)) == {"polls": good}
        rows, why = take(short, D("2026-12-23"))                                  # the count is still wrong a week on: the read is taken
        assert rows == good[:97] and why is None and marks == {}
        json.dump({"polls": good}, open(path, "w"))
        fewer, more = good[:95], good + [vh(i) for i in range(100, 130)]
        assert take(lambda: fewer) == (fewer, None) and take(lambda: more) == (more, None) and marks == {}
        os.remove(path)                                                           # nothing saved: nothing to fall back on
        rows, why = take(down)
        assert rows == [] and "503" in why and not os.path.exists(path)


def _feeds(vote, appr_pages, pres, subjects=None):
    """Stand-ins for the two fetchers, so that update.read_poll_feeds runs its live path without the network."""
    def fetch_votehub(url):
        key = next((k for k in (subjects or {}) if k in url), None)
        got = (subjects or {})[key] if key else vote
        if isinstance(got, Exception):
            raise got
        return got

    def fetch_pollresults(url, max_pages=10):
        got = pres if url.endswith("/president") else appr_pages
        if isinstance(got, Exception):
            raise got
        return got
    return fetch_votehub, fetch_pollresults


class Read:
    """update.read_poll_feeds on its live path, the two fetchers replaced for as long as the block lasts."""

    def __init__(self, d, vote, appr, pres, subjects=None):
        self.d, self.stand_ins = d, _feeds(vote, appr, pres, subjects)

    def __enter__(self):
        self.real = approval.fetch_votehub, approval.fetch_pollresults
        approval.fetch_votehub, approval.fetch_pollresults = self.stand_ins
        self.degraded, self.how = [], {}
        (self.polls, self.pr_raw, self.pres_raw, self.stale, _wiki, self.fav, self.appr) = update.read_poll_feeds(CFG, None, self.d, self.degraded, DAY, self.how)
        return self

    def __exit__(self, *a):
        approval.fetch_votehub, approval.fetch_pollresults = self.real


def test_one_source_down_does_not_move_the_average():
    """The approval average reads two feeds. When one cannot be read, the other is still read today and the last good
    copy of the one that failed stands in for it: the polls the average counts are the same polls, and the run is told
    which source they came from. The same holds for the 2028 polls and for the vice president's ratings. Before, an
    outage at one approval source on the first run of a day left the average resting on the other source alone."""
    V, P, H = [vh(i) for i in range(30)], [pr(i) for i in range(40)], [match(i) for i in range(20)]
    VP = [vh(f"vp{i}", subject="JD Vance") for i in range(6)]
    vp_feed = "poll_type=approval&subject=jd-vance"
    down = OSError("HTTP Error 503: Service Unavailable")
    with tempfile.TemporaryDirectory() as d:
        with Read(d, V, P, H, {vp_feed: VP, "subject=nobody-polled": []}) as r:
            assert (r.polls, r.pr_raw, r.pres_raw, r.stale, r.degraded) == (V, P, H, False, []) and r.how == {"approval": [], "subjects": []}
            assert r.appr("jd-vance") == VP and r.degraded == [] and not os.path.exists(os.path.join(d, "feeds.json"))
        saved = {n: open(os.path.join(d, n)).read() for n in os.listdir(d)}
        assert set(saved) == {"votehub.json", "pollresults.json", "pollresults_president.json", "votehub_approval_jd-vance.json"}
        unchanged = lambda: {n: open(os.path.join(d, n)).read() for n in saved} == saved  # noqa: E731

        with Read(d, V, down, H) as r:                                                                 # one approval source down
            assert (r.polls, r.pr_raw, r.pres_raw, r.stale) == (V, P, H, False) and r.degraded == ["PollResults approval polls"] and r.how["approval"] == ["PollResults"]
        with Read(d, [], P, H) as r:                                                                   # the other answers with an empty list
            assert r.polls == V and r.pr_raw == P and r.degraded == ["VoteHub approval polls"] and r.how["approval"] == ["VoteHub"]
        with Read(d, down, down, H) as r:                                                              # both down: both copies
            assert r.polls == V and r.pr_raw == P and sorted(r.how["approval"]) == ["PollResults", "VoteHub"]
        for bad in (down, [{}], [], H[:5]):                                                            # the 2028 polls: down, blank, empty, cut short
            with Read(d, V, P, bad) as r:
                assert r.pres_raw == H and r.stale is True and r.degraded == ["PollResults 2028 polls"] and r.how["approval"] == [], bad
        if os.path.exists(os.path.join(d, "feeds.json")):                                              # (a feed answering with fewer polls is dated there)
            os.remove(os.path.join(d, "feeds.json"))
        assert unchanged()
        with Read(d, V, P, H, {vp_feed: down, "subject=nobody-polled": []}) as r:                      # the vice president's ratings
            assert r.appr("jd-vance") == VP and r.degraded == ["VoteHub approval polls"] and r.how["subjects"] == ["approval of jd-vance"] and unchanged()
            assert r.fav("nobody-polled") == [] and r.how["subjects"] == ["approval of jd-vance"]      # a subject with no polls is not a failed read


def test_the_feed_others_read_says_what_was_carried_over():
    """docs/live.js is read by The Margin. When the 2028 polls in it are carried over from the last good read, the feed
    says so (h2h.stale), as the Nowcast's own page does: before, the carried-over polls were marked as fresh. An hourly
    check that is not going to publish leaves the marks as they were, so that a fault that passes within the hour does
    not rewrite the feed twice."""
    real = update.ROOT
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "docs"))
        update.ROOT = d
        try:
            feed = lambda h2h, **appr: {"generated_at": "now", "as_of": "2026-12-16", "approval": {"approve": 34.4, **appr},   # noqa: E731
                                        "tickets": {}, "sitting_vp": "JD Vance", "h2h": h2h}
            was = {"window": ["2026-06-18", "2026-12-15"], "polls": [{"d": "A", "r": "B", "share": 51.0}], "stale": False}
            assert update.write_live(feed(dict(was))) is True and update.read_live()["h2h"]["stale"] is False
            today = {"window": ["2026-06-19", "2026-12-16"], "polls": [], "stale": True}              # built from nothing: the read failed
            assert update.write_live(feed(dict(today)), ["PollResults 2028 polls"], flag=False) is False       # an hourly check that will stop
            assert update.read_live()["h2h"] == was
            assert update.write_live(feed(dict(today)), ["PollResults 2028 polls"]) is True                    # a run that publishes
            assert update.read_live()["h2h"] == {**was, "stale": True}
            assert update.write_live(feed(dict(today)), ["PollResults 2028 polls"], flag=False) is False       # still down an hour later: no rewrite
            assert update.write_live(feed(dict(was))) is True and update.read_live()["h2h"]["stale"] is False  # read again: fresh
            assert update.write_live(feed(dict(was), stale=["PollResults"])) is True                           # an approval source not read, on a run that publishes
            assert update.write_live(feed(dict(was)), ["PollResults approval polls"], flag=False) is False     # the next hour: the mark stays as it was
            assert update.read_live()["approval"]["stale"] == ["PollResults"]
            assert update.write_live(feed(dict(was))) is True and "stale" not in update.read_live()["approval"]
        finally:
            update.ROOT = real


def test_figures_no_poll_can_have_are_left_out():
    """A share below 0 or above 100, two shares that add to more than 102, a sample size that is negative, not a number
    or beyond a million: such an entry is a slip somewhere between the pollster and the feed, and it is left out of
    every average. A poll with no sample size, or with one given as 0, is still a poll and counts as 600 people, as it
    always has. Real polls add to 101 by rounding; those stay."""
    ok = approval.believable
    assert ok(vh(1)) is None and ok(vh(1, approve=44, dis=57)) is None and ok(vh(1, sample_size=None)) is None and ok(vh(1, sample_size=0)) is None
    assert ok(vh(1, sample_size="1500")) is None and ok({"answers": []}) is None
    for bad, said in ((vh(1, approve=114), "114%"), (vh(1, dis=-3), "-3%"), (vh(1, approve=71, dis=61), "add to 132%"), (vh(1, sample_size=-500), "sample size of -500"),
                      (vh(1, sample_size="lots"), "sample size of lots"), (vh(1, sample_size=2_000_000), "sample size of 2000000")):
        assert said in ok(bad), (said, ok(bad))
    assert approval.believable({"answers": [{"choice": "Favorable", "pct": 130}, {"choice": "Unfavorable", "pct": 40}]}, "fav", "unfav")
    # In the average: the same polls with and without one impossible entry give the same figure, and the entry is named.
    good = [vh(i, approve=38 + i % 3, dis=58) for i in range(8)]
    lo, hi = D("2026-11-01"), D("2026-12-16")
    left = []
    nat, _ = approval.merge_polls(good + [vh(99, approve=114, dis=30), vh(98, sample_size=-900), "not a poll", vh(97, approve=float("nan"))],
                                  [pr(1, yes=140, no=20), pr(2, yes="n/a", no=50), pr(3, n=-5)], refused=left)
    a, b = approval.national_average(nat, lo, hi, pooled=True), approval.national_average(good, lo, hi, pooled=True)
    assert (a["approve"], a["disapprove"], len(a["polls"])) == (b["approve"], b["disapprove"], 8)
    assert sorted(x["why"] for x in left) == ["a sample size of -5", "a sample size of -900", "a share of 114%", "a share of 140%", "not a poll record"], left
    # No size, and a size of 0, count as 600 people each, exactly as before.
    two = [vh(1, approve=30, sample_size=0), vh(2, approve=50, dis=45, sample_size=None)]
    assert approval.national_average(approval.merge_polls(two, [])[0], lo, hi, pooled=True)["approve"] == 40.0


def test_a_poll_about_somebody_else_is_not_the_presidents():
    """An approval entry counts when it names the president, under any spelling of his name. One that names nobody, or
    another person of the same family name, is not his approval rating: before, the first passed and so did the second."""
    same = candidates.same_person
    assert all(same("Donald Trump", n) for n in ("Donald Trump", "Donald J. Trump", "President Donald John Trump", "donald-trump", "DONALD TRUMP"))
    assert not any(same("Donald Trump", n) for n in ("", None, "Trump", "Donald Trump Jr.", "Melania Trump", "Eric Trump", "JD Vance"))
    assert same("George W. Bush", "George Bush") and not same("George W. Bush", "George P. Bush") and same("JD Vance", "J. D. Vance")
    counted = lambda who: bool(approval._normalize_pollresults(pr(1, who=who)))  # noqa: E731
    assert counted("Donald Trump") and counted("Donald J. Trump") and not counted("") and not counted("Donald Trump Jr.") and not counted("Melania Trump")
    left = []
    nat, _ = approval.merge_polls([vh(1), vh(2, subject="JD Vance"), vh(3, subject="donald-trump"), {k: v for k, v in vh(4).items() if k != "subject"}], [], refused=left)
    assert [p["id"] for p in nat] == ["v1", "v3", "v4"] and left[0]["why"] == "about JD Vance"


def test_one_survey_under_two_names_is_one_survey():
    """The approval average follows the paper's surveys when at least two of them have a poll in the window. The two
    feeds spell some names differently. Two spellings of one survey are one survey: before, they counted as two and
    kept the wider fallback from being used."""
    lo, hi, src = D("2026-11-01"), D("2026-12-16"), ["YouGov", "Verasight", "AP-NORC", "Gallup"]
    one = [vh(1, pollster="YouGov", approve=36), vh(2, pollster="YouGov Poll", approve=38, day="2026-12-05"), vh(3, pollster="Ipsos", approve=44)]
    r = approval.sources_average(one, lo, hi, src, 2, pooled=True)
    assert r["fallback"] is True and r["sources"] == ["YouGov", "YouGov Poll"] and approval.sources_found(r["sources"]) == 1 and len(r["polls"]) == 3
    r = approval.sources_average(one + [vh(4, pollster="Gallup", approve=35)], lo, hi, src, 2, pooled=True)
    assert r["fallback"] is False and approval.sources_found(r["sources"]) == 2 and len(r["polls"]) == 3            # Ipsos is not one of the paper's


def test_only_national_two_candidate_questions_with_real_figures_count():
    """A head-to-head poll counts when it is a national question of this election between one named Democrat and one
    named Republican, put to the whole sample, with shares a poll can have. Left out: one party's voters, another
    year's or another office's poll, an impossible share, anyone who cannot run again under any spelling of the name,
    and a question that names a third candidate whether or not a share is given for them."""
    reg = [{"name": "Gavin Newsom", "party": "D", "state": "CA"}, {"name": "JD Vance", "party": "R", "state": "OH"}]
    cannot = ["Donald Trump", "Barack Obama"]
    run = lambda rows, refused=None: candidates.general_matchups(rows, D("2026-10-01"), D("2026-12-16"), approval._iso, reg, exclude=cannot, year=2028, refused=refused)  # noqa: E731
    rows, skipped = run([match(1)])
    assert [(r["d"], r["r"], r["share"]) for r in rows] == [("Gavin Newsom", "JD Vance", round(100 * 48 / 92, 2))] and skipped == 0
    none = lambda rec: run([rec]) == ([], 0)  # noqa: E731
    assert none(match(2, sub="Republicans")) and none(match(3, cycle="2024")) and none(match(4, officeType="Governor")) and none("not a record")
    refused = []
    for i, (d, r) in enumerate(((50, -2), (140, 43), (62, 45), ("n/a", 44))):
        assert run([match(10 + i, d=("Gavin Newsom", "DEM", d), r=("JD Vance", "REP", r))], refused) == ([], 0)
    assert len(refused) == 4 and refused[1]["why"] == "shares of 140 and 43"
    barred = lambda name, party="REP": run([match(20, r=(name, party, 44))] if party == "REP" else [match(20, d=(name, party, 48))])  # noqa: E731
    assert barred("Donald Trump") == ([], 1) and barred("Donald J. Trump") == ([], 1) and barred("Barack H. Obama", "DEM") == ([], 1)
    assert len(barred("Donald Trump Jr.")[0]) == 1 and len(barred("Michelle Obama", "DEM")[0]) == 1          # they can run
    assert run([match(30, others=[("Aaron Rodgers", "IND", 9)])] ) == ([], 1) and run([match(31, others=[("Aaron Rodgers", "IND", None)])]) == ([], 1)
    for label in ("Don't know", "Would not vote", "Someone else", "Cannot vote"):                              # not candidates: the pairing counts
        assert len(run([match(40, others=[(label, "NONE", 6)])])[0]) == 1, label
    # Primary polls read the same way: another year's record and an impossible share are passed over.
    prim = lambda pct, **kw: {"pollster": "A", "state": "US", "endDate": "12/1/26", "cycle": "2028", "officeType": "U.S. President", **kw,   # noqa: E731
                              "questions": [{"stage": "primary", "subpopulation": "d", "answers": [{"candidateName": "Gavin Newsom", "party": "DEM", "pct": pct},
                                                                                                   {"candidateName": "Wes Moore", "party": "DEM", "pct": 20}, {"candidateName": "Andy Beshear", "party": "DEM", "pct": 10}]}]}
    st = lambda rec: candidates.primary_standing([rec], D("2026-10-01"), D("2026-12-16"), approval._iso, year=2028)["D"]  # noqa: E731
    assert [r["name"] for r in st(prim(30))] == ["Gavin Newsom", "Wes Moore", "Andy Beshear"] and [r["name"] for r in st(prim(300))] == ["Wes Moore", "Andy Beshear"]
    assert st(prim(30, cycle="2024")) == []


def test_a_day_wikipedia_cannot_be_read_costs_nobody_a_home_state():
    """Someone added from the primary polls, or met in a head-to-head poll, gets a home state from Wikipedia. A home
    state does not change, so the one read before is kept for a day Wikipedia cannot be read or its page no longer gives
    one. Before, such a day dropped the person from the candidate list for that run, and the forecast moved."""
    page = lambda title: "{{Infobox officeholder\n| office = Member of the Michigan Senate\n| birth_place = [[Egypt]]\n}}"  # noqa: E731

    def down(title):
        raise OSError("HTTP Error 503")
    known, failed = {}, []
    assert candidates.home_state_of("Abdul El-Sayed", [], page, known, failed) == ("MI", "Wikipedia infobox (office)") and known == {"Abdul El-Sayed": "MI"}
    assert candidates.home_state_of("Abdul El-Sayed", [], down, known, failed) == ("MI", candidates.LAST_READ) and failed == ["Abdul El-Sayed"]
    assert candidates.home_state_of("Abdul El-Sayed", [], lambda t: "", known, []) == ("MI", candidates.LAST_READ)       # the page gives none today
    assert candidates.home_state_of("Abdul El-Sayed", [], down) == (None, None)                                        # nothing read before
    standing = {"D": [{"name": "Abdul El-Sayed", "pct": 4.0, "polls": 3}]}
    assert [c["name"] for c in candidates.merge_registry([], standing, fetch=down, known=known, failed=failed)] == ["Abdul El-Sayed"]
    assert candidates.merge_registry([], standing, fetch=down) == []
    people = update.off_list([{"d": "Hunter Biden", "r": "JD Vance"}], {("R", "JD Vance")}, {}, down, {"Hunter Biden": "DE"}, [])
    assert people == [{"name": "Hunter Biden", "party": "D", "state": "DE"}]


def test_a_blanked_page_does_not_take_a_nominee_away():
    """The nominees are read from Wikipedia's article on the election, and the vice-president adjustment depends on
    them. A day the article cannot be read, the tickets are the last ones read. If the article is read and a nominee
    it named is gone, with nobody in their place, that is a blanked page far more often than a withdrawal: the nominee
    is kept, marked, for three days, and then the page is taken at its word. A new name is taken at once."""
    vance = {"name": "JD Vance", "state": "OH", "state_source": "Wikipedia infobox (home_state)"}
    rubio = {"name": "Marco Rubio", "state": "FL", "state_source": "candidates.json"}
    last = {"dem": {}, "rep": {"president": vance, "vp": rubio}, "sitting_vp": "JD Vance"}
    read = lambda rep=None, vp="JD Vance", notes=(): {"dem": {}, "rep": dict(rep or {}), "sitting_vp": vp, "notes": list(notes)}  # noqa: E731
    keep = lambda now, day="2028-08-06", was=last: candidates.keep_last(now, was, D(day), 3)  # noqa: E731
    same, notes = keep(read({"president": vance, "vp": rubio}))
    assert same["rep"] == last["rep"] and notes == []                                                # an ordinary day: nothing to put back
    assert keep(read(), was=None)[0]["rep"] == {}                                                    # before anybody is nominated: nothing to keep
    out, notes = keep(read(notes=["Could not read the election article: HTTP Error 503"], vp=None))  # the article and the vice president's, both unread
    assert out["rep"] == last["rep"] and out["sitting_vp"] == "JD Vance" and notes == []
    out, notes = keep(read())                                                                        # read, and the ticket is gone
    assert out["rep"]["president"] == {**vance, "held_since": "2028-08-06"} and out["rep"]["vp"] == {**rubio, "held_since": "2028-08-06"}
    assert len(notes) == 2 and "kept from the last read until 2028-08-09" in notes[0] and out["notes"] == notes
    held = {"dem": {}, "rep": out["rep"], "sitting_vp": "JD Vance"}
    assert keep(read(), "2028-08-08", held)[0]["rep"]["president"]["held_since"] == "2028-08-06"     # two days on: still kept, from the same day
    gone, notes = keep(read(), "2028-08-09", held)                                                   # three days on: the page is taken at its word
    assert gone["rep"] == {} and notes == []
    back, notes = keep(read({"president": vance, "vp": rubio}), "2028-08-07", held)                  # the page is restored: no mark is left
    assert back["rep"] == {"president": vance, "vp": rubio} and notes == []
    haley = {"name": "Nikki Haley", "state": "SC", "state_source": "candidates.json"}
    new, notes = keep(read({"president": haley}))                                                    # another nominee: taken at once, running mate and all
    assert new["rep"] == {"president": haley} and notes == []
    out, _ = keep(read({"president": {"name": "J. D. Vance", "state": None, "state_source": None}, "vp": rubio}))
    assert out["rep"]["president"]["state"] == "OH" and out["rep"]["president"]["state_source"] == candidates.LAST_READ   # the home state read before


def test_the_state_figures_file_is_checked_when_it_is_read():
    """pipeline/state_approval.csv is written by the Civiqs reader, which checks it first. Read by the model it is
    checked again: a state listed twice, or a figure that is not a share, stops the run before it is used."""
    cfg = {"approval": {"state_source": "csv", "state_gap_scale": 0.5}}
    rows = list(__import__("csv").DictReader(open(os.path.join(ROOT, "pipeline", "state_approval.csv"))))
    with tempfile.TemporaryDirectory() as d:
        def run(changed):
            path = os.path.join(d, "s.csv")
            with open(path, "w") as f:
                f.write("state,approve\n" + "".join(f"{r['state']},{r['approve']}\n" for r in changed))
            return approval.state_approval(cfg, 40.0, RES, csv_path=path)[0]
        assert len(run(rows)) == 51
        pa = next(r for r in rows if r["state"] == "PA")
        for bad, said in ((rows + [{"state": "PA", "approve": "12"}], "listed twice: PA"), ([r for r in rows if r is not pa] + [{"state": "PA", "approve": "250"}], "not a share from 0 to 100: PA")):
            try:
                run(bad)
            except ValueError as e:
                assert said in str(e), str(e)
            else:
                raise AssertionError("a state approval file with " + said + " was used")


def test_a_copy_kept_by_hand_says_when_it_is_old():
    """The state approval copy is refreshed by hand. The site gives its date; once the copy is more than 60 days old
    the site says that too, and so does the run."""
    assert update.days_old("2026-12-14", D("2026-12-16"), 60) is None and update.days_old("2026-12-14", D("2027-02-12"), 60) is None
    assert update.days_old("2026-12-14", D("2027-02-13"), 60) == 61 and update.days_old(None, DAY, 60) is None and update.days_old("soon", DAY, 60) is None
    assert (update.in_words("2028-07-30"), update.in_words("2028-05")) == ("July 30, 2028", "May 2028")


def test_a_file_that_cannot_be_read_is_not_a_forecast_taken_out():
    """An author's published forecast is a file in pipeline/published. No file: the forecast is not in. A file that
    reads but is not a usable table (a state missing, a share that is not one, a day that has not come or is not
    before Election Day, an impossible total): not used, and the site's own run stays, with a warning. A file that
    cannot be read at all is neither: the run stops, so that a damaged file is never taken for one that was removed."""
    states = {k: v["share"] + 1.0 for k, v in RES.items() if len(k) == 2 and k != "DC"}
    doc = put_in.build("desart", states, "2027-11-14", url="https://example.org/forecast", national=51.2, electoral_votes=289, chance=0.61)
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "desart_2028.json")
        put = lambda x: open(path, "w").write(x if isinstance(x, str) else json.dumps(x))  # noqa: E731
        load = lambda today=D("2027-11-20"), unused=None: update.load_published(CFG, RES, d, today, unused)  # noqa: E731
        assert load() == {}
        put(doc)
        assert list(load()) == ["desart"] and load()["desart"]["national"] == 51.2
        for bad in ('{"model": "desart", "states": {"OH": 4', "", "[1, 2, 3]", '{"model": "desart"}'):          # cut short, empty, not a forecast file
            put(bad)
            try:
                load()
            except update.PublishedError as e:
                assert "desart_2028.json could not be read" in str(e)
            else:
                raise AssertionError("a file that cannot be read was passed over as if it were not there")
        for change, said in (({"states": {k: v for k, v in states.items() if k != "OH"}}, "missing ['OH']"), ({"states": {**states, "PA": 250}}, "not a share of the vote"),
                             ({"published": "2027-12-25"}, "has not come"), ({"published": "2028-11-07"}, "not before Election Day"),
                             ({"national": 122}, "national of 122"), ({"electoral_votes": 600}, "electoral_votes of 600"), ({"p_dem_win": 1.2}, "p_dem_win of 1.2")):
            put({**doc, **change})
            unused = {}
            assert load(D("2028-12-01") if "Election" in said else D("2027-11-20"), unused) == {} and said in unused["desart"], (said, unused)
    # The same details are checked when the forecast is put in (pipeline/put_in.py).
    ok = lambda **kw: put_in.check_details(kw.pop("published", "2027-11-14"), kw.pop("today", D("2027-11-20")), D("2028-11-07"), **kw)  # noqa: E731
    ok(); ok(national=51.2, electoral_votes=289, chance=0.61)
    for kw in ({"published": "2027-12-25"}, {"published": "2028-11-07", "today": D("2028-11-20")}, {"published": "2028-10-30", "today": D("2028-11-07")},
               {"published": "last week"}, {"national": 122}, {"electoral_votes": 600}, {"chance": 1.2}):
        try:
            ok(**kw)
        except SystemExit:
            pass
        else:
            raise AssertionError(f"put_in accepted {kw}")
    try:                                                    # every state the same number: stopped as a table, not by a division
        put_in.check({k: 50.0 for k in states}, RES)
    except SystemExit as e:
        assert "same number" in str(e)
    else:
        raise AssertionError("a flat table was accepted")


def test_the_forecast_says_what_it_went_out_without():
    """The final forecast is posted on its day with what there is. Whatever it went out without is written into it in
    plain words and shown with it; the day the long-range polls were really fixed is kept too. And it is posted even
    if no poll of October 2027 was ever read, where before it never would have been."""
    combined = {"pDemWin": 0.61, "pTie": 0.001, "demPopular": 51.1, "evHistogram": [0.5, 0.5], "states": [{"abbr": "PA", "ev": 19, "demShare": 51.0}]}
    out = lambda polls: {"combined": combined, "enns": combined, "desart": combined if polls else None, "info": {"polls": polls}}  # noqa: E731
    payload = {"approval": {}, "economy": {"through": "2028-05"}, "vp": {}, "h2h": {"window": ["2028-02-01", "2028-07-30"]}}
    fixed = {"window": ["2027-10-01", "2027-10-31"], "polls": [{"share": 51.0}] * 17, "frozen": True, "as_of": "2027-11-14", "from_saved_copy": True}
    f = update.final_forecast(payload, out({"avg": 51.6, "n": 17}), {}, fixed, "2028-08-13", {}, notes=["The state economic indexes run through 2028-05."])
    assert f["desart_polls"] == {"window": ["2027-10-01", "2027-10-31"], "n": 17, "avg": 51.6, "fixed_on": "2027-11-14", "from_saved_copy": True}
    assert f["notes"] == ["The state economic indexes run through 2028-05."] and f["summary"]["demEvPoint"] == 19
    f = update.final_forecast(payload, out({"avg": 52.0, "n": 31}), {}, None, "2028-08-09", {})          # no October poll was ever fixed
    assert f["desart_polls"] == {"window": ["2028-02-01", "2028-07-30"], "n": 31, "avg": 52.0, "fixed": False} and "notes" not in f
    f = update.final_forecast(payload, out(None), {}, {"window": ["2027-10-01", "2027-10-31"], "polls": [], "frozen": False}, "2028-08-09", {})
    assert f["desart_polls"]["n"] == 0 and f["desart_polls"]["fixed"] is False and f["models"]["desart"] is None


def test_a_note_that_a_source_was_not_read_is_not_an_input():
    """The hourly check runs the models again when an input has changed. A note that Wikipedia was not read today, with
    the last reading kept, changes nothing the models read, so it starts no run; a source whose polls are a last good
    copy's is recorded with the polls, so that the run after it comes back says so no longer."""
    text = open(os.path.join(ROOT, "docs", "nowcast.js"), encoding="utf-8").read()
    n = json.loads(text[text.index("{"):text.rindex("}") + 1])
    base = update.fingerprint(n, CFG)
    assert update.fingerprint({**n, "wikipedia_unread": True}, CFG) == base
    marked = update.fingerprint({**n, "approval": {**n["approval"], "stale": ["a source made up for this test"]}}, CFG)
    assert [k for k in base if base[k] != marked[k]] == ["approval polls"]
    # The daily record says so in words, the day a source is not read and the day it is read again.
    import daily_log
    plain = {**n, "approval": {k: v for k, v in n["approval"].items() if k != "stale"}, "h2h": {**n["h2h"], "stale": False}}
    for k in ("wikipedia_unread",):
        plain.pop(k, None)
    plain["vp"], plain["economy"] = {k: v for k, v in n["vp"].items() if k != "stale"}, {k: v for k, v in n["economy"].items() if k != "held"}
    down = {**plain, "approval": {**plain["approval"], "stale": ["PollResults"]}, "economy": {**plain["economy"], "held": ["OH"]}, "wikipedia_unread": True}
    rec = lambda x: {"nowcast": x, "date": "2026-12-16"}  # noqa: E731
    assert daily_log.describe_changes(rec(plain), rec(plain)) == []
    assert daily_log.describe_changes(rec(plain), rec(down)) == ["Not read on this run, so the last good copy was used: the approval polls from PollResults, the state indexes of OH, Wikipedia."]
    assert daily_log.describe_changes(rec(down), rec(down)) == [] and daily_log.describe_changes(rec(down), rec(plain)) == ["Read again: the approval polls from PollResults, the state indexes of OH, Wikipedia."]


class VoteHubPages:
    """VoteHub's list as polling.votehub.com gives it, for approval.fetch_votehub (in place of the network): newest first,
    {"items": [...], "total": n}, a page at a time by the limit and offset in the address. before(n) runs ahead of the
    n-th request, to let a test change the list while the pages are being read."""

    def __init__(self, feed, before=None, say_total=None, ignore_paging=False):
        self.feed, self.before, self.say_total, self.ignore_paging, self.asked = feed, before, say_total, ignore_paging, []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.asked.append(url)
        if self.before:
            self.before(len(self.asked), self.feed)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        limit, offset = (50, 0) if self.ignore_paging else (int(q["limit"][0]), int(q["offset"][0]))
        total = len(self.feed) if self.say_total is None else self.say_total
        return io.BytesIO(json.dumps({"items": self.feed[offset:offset + limit], "total": total}).encode())


def read_votehub(feed, url="https://polling.votehub.com/polls?poll_type=approval&subject=Donald%20Trump", **kw):
    """approval.fetch_votehub over a stand-in list; returns (what it read, the stand-in, to see what was asked)."""
    real = approval.urllib.request.urlopen
    stand_in = approval.urllib.request.urlopen = VoteHubPages(feed, **kw)
    try:
        return approval.fetch_votehub(url), stand_in
    finally:
        approval.urllib.request.urlopen = real


def test_votehub_is_read_a_page_at_a_time_and_the_whole_list_or_nothing():
    """VoteHub's list now comes 50 polls to a page unless the address asks for more, with the number it holds in all.
    Every page is read, so that the average does not rest on the newest 50. The read is refused when the pages end with
    fewer polls than the list says it holds (a few short are the list: polls are taken out now and then); a poll added
    while the pages are read, which pushes one onto the next page, is met by reading once more; a poll that comes twice
    counts once. The older forms of the answer still read, and an answer in no form we know is refused."""
    feed = [vh(i) for i in range(1234)]
    got, asked = read_votehub(feed)
    assert got == feed and len(asked.asked) == 3
    assert all("limit=500" in u and u.startswith("https://polling.votehub.com/polls?poll_type=approval&subject=Donald%20Trump&") for u in asked.asked)
    assert [u.rsplit("offset=", 1)[1] for u in asked.asked] == ["0", "500", "1000"]
    assert read_votehub([])[0] == [] and read_votehub(feed[:5])[0] == feed[:5]

    late = vh("late")                         # a poll arrives between the second and the third page
    def arrives(n, rows):
        if n == 3:
            rows.insert(0, late)
    got, asked = read_votehub(list(feed), before=arrives)
    assert len(got) == 1235 and got[0] == late and len({p["id"] for p in got}) == 1235 and len(asked.asked) == 6, (len(got), len(asked.asked))

    got, _ = read_votehub(feed, say_total=1238)               # four short of its own count: the whole list
    assert got == feed
    for bad, said in ((dict(say_total=1300), "cut off: 1234 polls read of the 1300"),            # more short than that
                      (dict(ignore_paging=True), "cut off: 50 polls read of the 1234")):         # an answer that ignores the pages
        try:
            read_votehub(feed, **bad)
        except approval.CutOff as e:
            assert said in str(e) and isinstance(e, approval.FeedError) and e.rows, (said, str(e))
        else:
            raise AssertionError(f"a list that is not the whole of it was accepted ({said})")

    for form in (feed[:7], {"polls": feed[:7]}):              # the forms before December 2026
        real = approval.urllib.request.urlopen
        approval.urllib.request.urlopen = lambda req, timeout=None, form=form: io.BytesIO(json.dumps(form).encode())
        try:
            assert approval.fetch_votehub("https://example.org/polls?x=1") == feed[:7]
        finally:
            approval.urllib.request.urlopen = real
    for form, said in (("a string", "not a list of polls"), ({"detail": "gone"}, "without a list of polls"), ({"items": "no"}, "without a list of polls")):
        real = approval.urllib.request.urlopen
        approval.urllib.request.urlopen = lambda req, timeout=None, form=form: io.BytesIO(json.dumps(form).encode())
        try:
            approval.fetch_votehub("https://example.org/polls?x=1")
        except approval.FeedError as e:
            assert said in str(e), (said, str(e))
        else:
            raise AssertionError(f"an answer in no known form was read ({said})")
        finally:
            approval.urllib.request.urlopen = real


def test_the_vice_president_is_asked_for_by_name():
    """VoteHub matches a subject by its name as it writes it ("JD Vance"), and finds nobody under a slug ("jd-vance").
    The readers of another subject's polls are given the name, which is what goes into the address, and keep the slug
    for the copy they save. With no name they ask for the slug, as before. The three addresses are VoteHub's new one."""
    for key in ("votehub_url", "votehub_fav_url", "votehub_subject_approval_url"):
        assert CFG["approval"][key].startswith("https://polling.votehub.com/polls?poll_type="), key
    VP = [vh(f"vp{i}", subject="JD Vance") for i in range(6)]
    with tempfile.TemporaryDirectory() as d:
        with Read(d, [vh(i) for i in range(30)], [pr(i) for i in range(40)], [match(i) for i in range(20)],
                  {"poll_type=approval&subject=JD%20Vance": VP, "poll_type=favorability&subject=JD%20Vance": VP[:2],
                   "poll_type=favorability&subject=Donald%20Trump": VP[:3]}) as r:
            assert r.appr("jd-vance", "JD Vance") == VP and r.fav("jd-vance", "JD Vance") == VP[:2]
            assert r.fav("donald-trump", "Donald Trump") == VP[:3] and r.degraded == []
            asked, inner = [], approval.fetch_votehub                 # what the address says: the name when there is one, else the slug
            approval.fetch_votehub = lambda url: (asked.append(url), inner(url))[1]
            r.appr("jd-vance")
            r.appr("jd-vance", "JD Vance")
            assert [u.rsplit("subject=", 1)[1] for u in asked] == ["jd-vance", "JD%20Vance"], asked
        assert {"votehub_approval_jd-vance.json", "votehub_favorability_jd-vance.json", "votehub_favorability_donald-trump.json"} <= set(os.listdir(d))


if __name__ == "__main__":
    test_a_read_that_is_not_the_whole_feed_is_refused()
    test_a_bad_read_never_replaces_the_last_good_copy()
    test_votehub_is_read_a_page_at_a_time_and_the_whole_list_or_nothing()
    test_the_vice_president_is_asked_for_by_name()
    test_one_source_down_does_not_move_the_average()
    test_the_feed_others_read_says_what_was_carried_over()
    test_figures_no_poll_can_have_are_left_out()
    test_a_poll_about_somebody_else_is_not_the_presidents()
    test_one_survey_under_two_names_is_one_survey()
    test_only_national_two_candidate_questions_with_real_figures_count()
    test_a_day_wikipedia_cannot_be_read_costs_nobody_a_home_state()
    test_a_blanked_page_does_not_take_a_nominee_away()
    test_the_state_figures_file_is_checked_when_it_is_read()
    test_a_copy_kept_by_hand_says_when_it_is_old()
    test_a_file_that_cannot_be_read_is_not_a_forecast_taken_out()
    test_the_forecast_says_what_it_went_out_without()
    test_a_note_that_a_source_was_not_read_is_not_an_input()
    print("ok (a bad answer from a source is never taken for news)")
