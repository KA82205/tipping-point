"""Reproduce Table A-2 of the supplementary appendix: California 2024, delta = 0.55."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from economy import weighted_change  # noqa: E402

CA = [("2020-12", 139.31), ("2021-01", 140.16), ("2021-02", 141.24), ("2021-03", 142.27),
      ("2021-04", 143.14), ("2021-05", 144.58), ("2021-06", 145.25), ("2021-07", 146.91),
      ("2021-08", 148.39), ("2021-09", 149.97), ("2021-10", 151.9), ("2021-11", 153.37),
      ("2021-12", 154.37), ("2022-01", 155.56), ("2022-02", 157.25), ("2022-03", 158.8),
      ("2022-04", 159.86), ("2022-05", 160.54), ("2022-06", 161.23), ("2022-07", 162.0),
      ("2022-08", 162.71), ("2022-09", 162.61), ("2022-10", 162.38), ("2022-11", 162.46),
      ("2022-12", 162.54), ("2023-01", 162.62), ("2023-02", 163.02), ("2023-03", 163.37),
      ("2023-04", 163.79), ("2023-05", 164.28), ("2023-06", 164.4), ("2023-07", 164.4),
      ("2023-08", 164.54), ("2023-09", 164.44), ("2023-10", 164.6), ("2023-11", 165.01),
      ("2023-12", 165.47), ("2024-01", 165.62), ("2024-02", 165.67), ("2024-03", 166.05),
      ("2024-04", 166.45), ("2024-05", 167.21), ("2024-06", 167.68)]


def test_table_a2():
    v, last = weighted_change(CA, "2021-01", "2024-06", 0.55, nowcast=False)
    assert last == "2024-06"
    # Paper: 0.224461996. The table's index values are rounded to 2 decimals,
    # so allow a small tolerance.
    assert abs(v - 0.224461996) < 0.002, v


def test_nowcast_shift_full_data_is_identity():
    a, _ = weighted_change(CA, "2021-01", "2024-06", 0.55, nowcast=True)
    b, _ = weighted_change(CA, "2021-01", "2024-06", 0.55, nowcast=False)
    assert a == b


def test_dc_is_the_two_indexes_averaged():
    """The District of Columbia has no index of its own. As in the authors' data it is a state whose index is
    Maryland's and Virginia's averaged month by month, which is not the average of their two finished figures."""
    from economy import STATES, build_economy
    fake = {st: CA for st in STATES}
    fake["MD"] = [(m, 0.9 * v) for m, v in CA]                               # California's growth at a lower level
    fake["VA"] = [(m, 150.0 + 0.9 * i) for i, (m, _) in enumerate(CA)]       # another path and another level
    cfg = {"economy": {"fred_series_template": "{state}PHCI", "delta_grid": [0.55], "dc_from": ["MD", "VA"],
                       "signed_by_incumbent_party": True},
           "election": {"term_start_month": "2021-01", "economy_end_month": "2024-06", "incumbent_party": "R"}}
    out, last, _ = build_economy(cfg, fetch=lambda sid, key, start: fake[sid[:2]])
    v = out[0.55]
    both = [(m, (a + b) / 2) for (m, a), (_, b) in zip(fake["MD"], fake["VA"])]
    want = -weighted_change(both, "2021-01", "2024-06", 0.55)[0]             # signed: a Republican is president
    assert last == "2024-06"
    assert abs(v["DC"] - want) < 1e-12, (v["DC"], want)
    assert abs(v["DC"] - (v["MD"] + v["VA"]) / 2) > 1e-4, "the two ways should differ when the indexes do"
    assert min(v["MD"], v["VA"]) < v["DC"] < max(v["MD"], v["VA"])
    assert abs(v["CA"] + weighted_change(CA, "2021-01", "2024-06", 0.55)[0]) < 1e-12   # the states are untouched


def test_a_failed_read_uses_the_last_good_one():
    """FRED answers some requests with HTTP 500. A state whose series cannot be read today keeps its last good read,
    is reported as stale, and its saved copy is left alone; with no saved copy the error stands."""
    import json
    import tempfile
    from economy import STATES, build_economy
    cfg = {"economy": {"fred_series_template": "{state}PHCI", "delta_grid": [0.55], "dc_from": ["MD", "VA"]},
           "election": {"term_start_month": "2021-01", "economy_end_month": "2024-06", "incumbent_party": "D"}}
    good = lambda sid, key, start: CA                                                 # noqa: E731

    def down_for_ohio(sid, key, start):
        if sid.startswith("OH"):
            raise OSError("HTTP Error 500: Internal Server Error")
        return CA
    with tempfile.TemporaryDirectory() as d:
        want, _, _ = build_economy(cfg, cache_dir=d, fetch=good)                      # a good day fills the saved copies
        before = open(os.path.join(d, "OHPHCI.json")).read()
        stale = []
        got, last, raw = build_economy(cfg, cache_dir=d, fetch=down_for_ohio, stale=stale)
        assert stale == ["OH"] and got == want and last == "2024-06"
        assert [tuple(x) for x in raw["OH"]] == CA and open(os.path.join(d, "OHPHCI.json")).read() == before
        assert json.load(open(os.path.join(d, "CAPHCI.json")))[-1] == list(CA[-1])
    with tempfile.TemporaryDirectory() as d:                                          # nothing saved: no state is guessed
        try:
            build_economy(cfg, cache_dir=d, fetch=down_for_ohio)
        except OSError:
            pass
        else:
            raise AssertionError("a state with no data must stop the run")


def test_fred_is_asked_again_after_a_server_error():
    """A 500 or a timeout is tried again; a rejected request (HTTP 400) is not."""
    import io
    import json
    import urllib.error
    import economy
    calls, real = [], economy.urllib.request.urlopen
    body = json.dumps({"observations": [{"date": "2026-09-01", "value": "101.5"}, {"date": "2026-10-01", "value": "."}]}).encode()

    def flaky(url, timeout=None):
        calls.append(url)
        if len(calls) < 3:
            raise urllib.error.HTTPError(url, 500, "Internal Server Error", None, None)
        return io.BytesIO(body)

    def rejected(url, timeout=None):
        calls.append(url)
        raise urllib.error.HTTPError(url, 400, "Bad Request", None, None)
    try:
        economy.urllib.request.urlopen = flaky
        assert economy.fetch_fred("OHPHCI", "key", wait=0) == [("2026-09", 101.5)] and len(calls) == 3
        calls.clear(); economy.urllib.request.urlopen = rejected
        try:
            economy.fetch_fred("OHPHCI", "key", wait=0)
        except urllib.error.HTTPError:
            assert len(calls) == 1
        else:
            raise AssertionError("a rejected request must raise")
    finally:
        economy.urllib.request.urlopen = real


def test_the_philadelphia_feds_own_file_when_fred_is_behind():
    """FRED copies the Philadelphia Fed's state indexes a few days late. When the Philadelphia Fed's own file runs to a
    later month for every state, its figures are used for all of them, the saved copies hold them, and an hour that
    reuses the saved copies says where they came from. When the file is not ahead, cannot be read, or lacks a state,
    FRED's figures stand. A failed FRED read does not count as stale when the file has the newer figures."""
    import json
    import tempfile
    from economy import STATES, build_economy
    cfg = {"economy": {"fred_series_template": "{state}PHCI", "delta_grid": [0.55], "dc_from": ["MD", "VA"]},
           "election": {"term_start_month": "2021-01", "economy_end_month": "2024-06", "incumbent_party": "D"}}
    behind = CA[:-1]                                                                   # FRED a month short
    fred = lambda sid, key, start: behind                                              # noqa: E731
    the_file = lambda: {st: CA for st in STATES}                                       # noqa: E731
    with tempfile.TemporaryDirectory() as d:
        info, stale = {}, []
        down = lambda sid, key, start: (_ for _ in ()).throw(OSError("HTTP Error 500")) if sid.startswith("OH") else behind  # noqa: E731
        build_economy(cfg, cache_dir=d, fetch=fred)                                    # a good day first, so OH has a saved copy
        out, last, raw = build_economy(cfg, cache_dir=d, fetch=down, stale=stale, ahead=the_file, info=info)
        assert last == "2024-06" and info == {"source": "Philadelphia Fed"} and stale == [] and [tuple(x) for x in raw["OH"]] == CA
        assert json.load(open(os.path.join(d, "OHPHCI.json")))[-1] == list(CA[-1]), "the saved copies hold the newer figures"
        info = {}                                                                      # an hour when neither is read
        saved = lambda sid, key, start: [tuple(x) for x in json.load(open(os.path.join(d, sid + ".json")))]  # noqa: E731
        assert build_economy(cfg, cache_dir=d, fetch=saved, info=info)[1] == "2024-06" and info == {"source": "Philadelphia Fed"}
        info = {}                                                                      # FRED catches up: FRED's figures again
        assert build_economy(cfg, cache_dir=d, fetch=lambda sid, key, start: CA, ahead=the_file, info=info)[1] == "2024-06"
        assert info == {"source": "FRED"}
    for ahead in (lambda: {st: behind for st in STATES},                               # not ahead
                  lambda: (_ for _ in ()).throw(OSError("HTTP Error 403: Forbidden")),  # cannot be read
                  lambda: {st: CA for st in STATES if st != "WY"}):                    # a state missing
        info = {}
        assert build_economy(cfg, fetch=fred, ahead=ahead, info=info)[1] == "2024-05" and info == {"source": "FRED"}


def _cfg():
    return {"economy": {"fred_series_template": "{state}PHCI", "delta_grid": [0.55], "dc_from": ["MD", "VA"]},
            "election": {"term_start_month": "2021-01", "economy_end_month": "2024-06", "incumbent_party": "D"}}


def test_a_series_is_checked_before_it_is_used_or_saved():
    """A read of a state's index is used, and replaces the last good read, only when it has the form of a series: months
    in order, none twice, every index a number above zero. Anything else is a read that failed: the last good read of
    that state stands, the state is reported, and the saved copy is not touched. Before, an index of zero went into the
    model as a fall of 100% in a month, and an empty answer wiped the saved copy."""
    import datetime as dt
    import tempfile
    from economy import build_economy, read_error
    assert read_error(CA) is None and read_error([list(r) for r in CA]) is None
    bad = {"no figures": [], "an index of 0 in 2024-06": CA[:-1] + [("2024-06", 0)], "an index of -3.5": CA[:-1] + [("2024-06", -3.5)],
           "an index of nan": CA[:-1] + [("2024-06", float("nan"))], "an index of '167.68'": CA[:-1] + [("2024-06", "167.68")],
           "2024-06 is listed twice": CA + [("2024-06", 170.0)], "out of order at 2024-03": CA + [("2024-03", 166.0)], "not a list of months": [("June 2024", 1.0)]}
    for said, rows in bad.items():
        assert said in (read_error(rows) or ""), (said, read_error(rows))
    cfg, day = _cfg(), dt.date(2024, 7, 24)
    good = lambda sid, key, start: CA                                                 # noqa: E731
    with tempfile.TemporaryDirectory() as d:
        want, _, _ = build_economy(cfg, cache_dir=d, fetch=good, today=day)
        before = open(os.path.join(d, "OHPHCI.json")).read()
        for said, rows in bad.items():
            stale, info = [], {}
            got, last, raw = build_economy(cfg, cache_dir=d, fetch=lambda sid, key, start: rows if sid.startswith("OH") else CA, stale=stale, info=info, today=day)
            assert stale == ["OH"] and got == want and last == "2024-06" and open(os.path.join(d, "OHPHCI.json")).read() == before, said
    try:                                                                              # nothing saved to fall back on: the run stops
        build_economy(cfg, fetch=lambda sid, key, start: bad["no figures"])
    except ValueError as e:
        assert "no figures" in str(e)
    else:
        raise AssertionError("a state with no figures must stop the run")


def test_a_read_cannot_lose_a_month_or_leap_alone():
    """A new read of a state's index adds months to the last good read and revises its figures. It does not lose a month
    that read has, and it does not move by more than 20% in a month on its own: in 47 years of all fifty indexes no
    state has, outside the spring of 2020, when every state moved together (economy.BIG_MOVE). A read that does either
    is held back and the last good read stands, with the state reported. If the source goes on reading the same way
    for a week it is taken at its word, once, and not questioned again each hour after that."""
    import datetime as dt
    import json
    import tempfile
    from economy import HOLD_DAYS, big_moves, build_economy
    cfg, start = _cfg(), dt.date(2024, 7, 24)
    states = __import__("economy").STATES
    assert big_moves({st: CA for st in states}) == {}
    spike = CA[:-1] + [("2024-06", 240.0)]                                            # one state alone, up 44% in a month
    assert list(big_moves({st: spike if st == "OH" else CA for st in states})) == ["OH"]
    crash = CA[:-2] + [("2024-05", CA[-3][1] * 0.6), ("2024-06", CA[-3][1] * 0.72)]   # every state down 40%, then up 20%: an upheaval, not a slip
    assert big_moves({st: crash for st in states}) == {}
    lone = {st: CA + [("2024-07", 240.0)] if st == "OH" else CA for st in states}     # a month only one state has says nothing of the others
    assert list(big_moves(lone)) == ["OH"]
    no_file = lambda: (_ for _ in ()).throw(OSError("no file today"))                 # noqa: E731  (the second source, unread, so the day's state is kept)
    for what, rows in (("a leap", spike), ("a lost month", [r for r in CA if r[0] != "2024-03"])):
        with tempfile.TemporaryDirectory() as d:
            want, _, _ = build_economy(cfg, cache_dir=d, fetch=lambda sid, key, s: CA, ahead=no_file, today=start)
            before = open(os.path.join(d, "OHPHCI.json")).read()
            odd = lambda sid, key, s: rows if sid.startswith("OH") else CA            # noqa: E731
            for days in (0, 3, HOLD_DAYS - 1):                                        # held back, day after day, dated from the first
                stale, info = [], {}
                got, _, _ = build_economy(cfg, cache_dir=d, fetch=odd, stale=stale, ahead=no_file, info=info, today=start + dt.timedelta(days=days))
                marker = json.load(open(os.path.join(d, "economy_source.json")))
                assert stale == ["OH"] and info["held"] == ["OH"] and got == want and open(os.path.join(d, "OHPHCI.json")).read() == before, (what, days)
                assert marker["held"] == ["OH"] and marker["waiting"] == {"OH": start.isoformat()}, marker
            info = {}                                                                 # an hour that reuses the saved copies still says which state is behind
            build_economy(cfg, cache_dir=d, fetch=lambda sid, key, s: [tuple(x) for x in json.load(open(os.path.join(d, sid + ".json")))], info=info, today=start)
            assert info == {"source": "FRED", "held": ["OH"]}
            stale, info = [], {}                                                      # a week on, still reading that way: taken at its word
            got, _, raw = build_economy(cfg, cache_dir=d, fetch=odd, stale=stale, ahead=no_file, info=info, today=start + dt.timedelta(days=HOLD_DAYS))
            assert stale == [] and "held" not in info and [tuple(x) for x in raw["OH"]] == rows and got != want, what
            assert [tuple(x) for x in json.load(open(os.path.join(d, "OHPHCI.json")))] == rows
            marker = json.load(open(os.path.join(d, "economy_source.json")))
            assert "waiting" not in marker and "held" not in marker and (marker.get("taken") == {"OH": ["2024-06"]} if what == "a leap" else "taken" not in marker), marker
            stale = []                                                                # and the next read of the same figures is not held back again
            build_economy(cfg, cache_dir=d, fetch=odd, stale=stale, ahead=no_file, today=start + dt.timedelta(days=HOLD_DAYS + 1))
            assert stale == [] and "waiting" not in json.load(open(os.path.join(d, "economy_source.json"))), what
    with tempfile.TemporaryDirectory() as d:                                          # held back one day, in order the next: nothing is left waiting
        build_economy(cfg, cache_dir=d, fetch=lambda sid, key, s: CA, ahead=no_file, today=start)
        build_economy(cfg, cache_dir=d, fetch=lambda sid, key, s: spike if sid.startswith("OH") else CA, ahead=no_file, today=start)
        build_economy(cfg, cache_dir=d, fetch=lambda sid, key, s: CA, ahead=no_file, today=start + dt.timedelta(days=1))
        assert json.load(open(os.path.join(d, "economy_source.json"))) == {"source": "FRED"}


def test_every_state_is_judged_over_the_same_months():
    """A release caught half posted gives some states a month the others do not have yet. Every state is then judged
    through the earliest month any state's series ends in, the month the site names, until the rest are out. Before,
    the states that had the new month were judged with it under the old month's name. And the Philadelphia Fed's own
    file is used only when its figures pass the same checks as FRED's."""
    from economy import STATES, build_economy
    cfg = _cfg()
    cfg["election"]["economy_end_month"] = "2024-12"
    whole, last, _ = build_economy(cfg, fetch=lambda sid, key, s: CA)
    early = CA + [("2024-07", 168.2)]
    got, last2, raw = build_economy(cfg, fetch=lambda sid, key, s: early if sid[:2] in ("OH", "MD") else CA)
    assert (last, last2) == ("2024-06", "2024-06") and got == whole and raw["OH"][-1][0] == "2024-07"
    info = {}                                                                         # the Philadelphia Fed's file a month ahead, with a slip in it
    slipped = lambda: {st: early[:-1] + [("2024-07", 0.0)] if st == "TX" else early for st in STATES}   # noqa: E731
    got, last3, _ = build_economy(cfg, fetch=lambda sid, key, s: CA, ahead=slipped, info=info)
    assert last3 == "2024-06" and got == whole and info == {"source": "FRED"}
    info = {}
    assert build_economy(cfg, fetch=lambda sid, key, s: CA, ahead=lambda: {st: early for st in STATES}, info=info)[1] == "2024-07" and info == {"source": "Philadelphia Fed"}


def test_fred_behind_the_philadelphia_feds_file_is_not_a_fault():
    """Each month the Philadelphia Fed posts its indexes a few days before FRED copies them. In those days FRED's
    series are a month shorter than the saved copies of the Fed's file. That is not a read that lost a month: while the
    file can be read it is the day's source, and on an hour it cannot, the saved copies of it stand, with no state
    reported, until FRED has the month too. (Before, such an hour gave the month back, and the next took it again.)
    The same shortfall against saved copies of FRED's own is a fault: FRED answering with an older set of figures."""
    import datetime as dt
    import json
    import tempfile
    from economy import STATES, build_economy
    cfg, day = _cfg(), dt.date(2024, 7, 20)
    behind = lambda sid, key, s: CA[:-1]                                              # noqa: E731  FRED, through May
    the_file = lambda: {st: CA for st in STATES}                                      # noqa: E731  the Philadelphia Fed's file, through June
    no_file = lambda: (_ for _ in ()).throw(OSError("HTTP Error 403: Forbidden"))     # noqa: E731
    marker = lambda d: json.load(open(os.path.join(d, "economy_source.json")))        # noqa: E731
    with tempfile.TemporaryDirectory() as d:
        build_economy(cfg, cache_dir=d, fetch=behind, ahead=no_file, today=day)                         # before the file has June: FRED's May
        stale, info = [], {}
        want, last, _ = build_economy(cfg, cache_dir=d, fetch=behind, stale=stale, ahead=the_file, info=info, today=day)
        assert (last, stale, info) == ("2024-06", [], {"source": "Philadelphia Fed"})
        for days, ahead in ((1, the_file), (2, no_file), (3, no_file), (9, no_file), (10, the_file)):   # FRED stays behind for days, the file read or not
            stale, info = [], {}
            got, last, _ = build_economy(cfg, cache_dir=d, fetch=behind, stale=stale, ahead=ahead, info=info, today=day + dt.timedelta(days=days))
            assert (got, last, stale, info) == (want, "2024-06", [], {"source": "Philadelphia Fed"}), days
            assert marker(d) == {"source": "Philadelphia Fed"} and json.load(open(os.path.join(d, "OHPHCI.json")))[-1][0] == "2024-06"
        stale, info = [], {}                                                                            # FRED has June: FRED's figures again
        got, last, _ = build_economy(cfg, cache_dir=d, fetch=lambda sid, key, s: CA, stale=stale, ahead=no_file, info=info, today=day + dt.timedelta(days=11))
        assert (got, last, stale, info) == (want, "2024-06", [], {"source": "FRED"}) and marker(d) == {"source": "FRED"}
        stale, info = [], {}                                                                            # and now a shorter answer from FRED is a fault
        got, last, _ = build_economy(cfg, cache_dir=d, fetch=behind, stale=stale, ahead=no_file, info=info, today=day + dt.timedelta(days=12))
        assert (got, last) == (want, "2024-06") and sorted(stale) == sorted(STATES) and info == {"source": "FRED", "held": sorted(STATES)}


if __name__ == "__main__":
    v, _ = weighted_change(CA, "2021-01", "2024-06", 0.55, nowcast=False)
    print(f"California 2024: {v:.9f} (paper 0.224461996)")
    test_table_a2(); test_nowcast_shift_full_data_is_identity(); test_dc_is_the_two_indexes_averaged()
    test_a_failed_read_uses_the_last_good_one(); test_fred_is_asked_again_after_a_server_error()
    test_the_philadelphia_feds_own_file_when_fred_is_behind()
    test_a_series_is_checked_before_it_is_used_or_saved(); test_a_read_cannot_lose_a_month_or_leap_alone()
    test_every_state_is_judged_over_the_same_months(); test_fred_behind_the_philadelphia_feds_file_is_not_a_fault(); print("ok")
