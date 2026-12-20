"""Presidential approval inputs.

National level: an average of public polls from the VoteHub Polling API
(polling.votehub.com, CC BY 4.0) and PollResults.org. One entry per pollster (its latest
poll in the window), weighted by sample size and recency. Internal and partisan polls
are dropped. The average is of approval among all adults, the group the paper
measures, and by default it is taken from the surveys the paper's own figures come
from (sources_average). national_average can also count every pollster, with a poll of
registered or likely voters only put on an all-adults basis by the gap between the
two groups in polls that report both (population_gaps).

State level: the paper uses MRP on survey microdata. No free, automatable feed of
state MRP approval exists, so the source is pluggable:
  - "vote_swing": state = national + k * (Trump 2024 two-party share in state - national)
  - "csv":        pipeline/state_approval.csv (state,approve), e.g. Civiqs or Morning
                  Consult estimates you are licensed to use, or your own MRP output.
                  Its state differences are kept, counted at approval.state_gap_scale (one half, the
                  size of the gaps in the authors' own state estimates) and re-centred on the national
                  average (the states weighted by adult population, pipeline/adult_population.json).
"""
import csv
import datetime as dt
import json
import math
import os
import re
import urllib.parse
import urllib.request

from candidates import same_person


class FeedError(Exception):
    """A read that cannot be taken for the whole feed: not in the feed's form, cut off, or going round in a circle."""


class CutOff(FeedError):
    """A read that ended with fewer polls than the feed's own count of them. What was read is kept in .rows: if the
    feed goes on answering that way, it is the count that is wrong, and the caller may come to take the read."""

    def __init__(self, said, rows):
        super().__init__(said)
        self.rows = rows


VOTEHUB_PAGE = 500     # polls asked for at a time: VoteHub's list gives 50 unless asked for more, and refuses a very large page


def _votehub_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "100-days-out-forecast/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fetch_votehub(url):
    """VoteHub's list of polls, newest first. VoteHub moved its polling API from api.votehub.com to polling.votehub.com
    in December 2026; there the list comes a page at a time, {"items": [...], "total": n}, so every page is read
    (limit and offset are added to the address). The read is refused (CutOff) when the pages end with fewer polls than
    the feed's own count of them, a few short allowed for a poll taken out while they were being read. A poll added
    while they were being read can push one onto the next page, so a short count is read once more before it is
    judged, and a poll that comes twice is kept once. The older forms, a plain list or {"polls": [...]}, still read."""
    sep = "&" if "?" in url else "?"
    out, total = [], None
    for attempt in (1, 2):
        got, total = [], None
        for _ in range(40):
            data = _votehub_get(f"{url}{sep}limit={VOTEHUB_PAGE}&offset={len(got)}")
            if isinstance(data, list):
                return data
            if not isinstance(data, dict):
                raise FeedError("not a list of polls")
            if "items" not in data:
                if not isinstance(data.get("polls"), list):
                    raise FeedError("a page without a list of polls")
                return data["polls"]
            if not isinstance(data["items"], list):
                raise FeedError("a page without a list of polls")
            if isinstance(data.get("total"), int) and not isinstance(data["total"], bool):
                total = data["total"]
            got += data["items"]
            if not data["items"] or (len(got) >= total if total is not None else len(data["items"]) < VOTEHUB_PAGE):
                break
        out, seen = [], set()
        for p in got:
            i = p.get("id") if isinstance(p, dict) else None
            if i is not None:
                if i in seen:
                    continue
                seen.add(i)
            out.append(p)
        short = 0 if total is None else total - len(out)
        if short <= 0 or (attempt == 2 and short <= max(5, total // 50)):
            return out
    raise CutOff(f"cut off: {len(out)} polls read of the {total} the feed says it holds", out)


def _iso(d):
    """'2026-11-09', '2026-11-09T..' or PollResults' '11/9/26' -> '2026-11-09' (or '')."""
    d = str(d or "").strip()
    if "/" in d:
        try:
            m, day, y = (int(x) for x in d.split()[0].split("/"))
            return dt.date(y + 2000 if y < 100 else y, m, day).isoformat()
        except ValueError:
            return ""
    return d[:10]


def _first(d, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return None


def _num(x):
    """A figure as a number, or None when it is not one (a word, nothing at all, not finite)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _normalize_pollresults(res, subject="Donald Trump"):
    """PollResults.org (NYT poll data): camelCase fields, dates like '11/9/26', and each poll
    holds questions -> answers [{politician, yes, no}]. A poll often reports the same question for more
    than one group of people. Returns one VoteHub-shaped dict per group, all adults first (the group the
    paper's surveys describe), then registered, then likely voters; [] if there is nothing to read.
    A question put to part of the sample only (one party's voters, say) is not a national figure and is skipped.
    subject: the president. An answer counts only when it names him (under any spelling, candidates.same_person): one
    that names nobody, or somebody else of the same family name, is not his approval rating."""
    rank = {"a": 0, "rv": 1, "lv": 2, "v": 3}
    by_pop = {}
    for q in _first(res, "questions") or []:
        if str(_first(q, "subpopulation") or "").strip():
            continue
        for a in _first(q, "answers") or []:
            if not same_person(_first(a, "politician", "subject"), subject):
                continue
            yes, no = _num(_first(a, "yes", "approve", "pct")), _num(_first(a, "no", "disapprove"))
            if yes is None or no is None:
                continue
            pop = str(_first(q, "population") or "").lower()
            by_pop.setdefault(pop, {"choice_yes": yes, "choice_no": no, "q": q})
    state = str(_first(res, "state") or "").upper()
    out = []
    for pop in sorted(by_pop, key=lambda p: rank.get(p, 9)):
        b = by_pop[pop]
        out.append({
            "pollster": _first(res, "pollster", "displayName") or "?",
            "end_date": _iso(_first(res, "endDate", "end_date")),
            "sample_size": _first(b["q"], "sampleSize", "sample_size"),
            "population": pop,
            "internal": bool(_first(res, "internal")),
            "partisan": _first(res, "partisan"),
            "url": _first(res, "url"),
            "created_at": _iso(_first(res, "createdAt", "created_at")),
            "state": state if state and state not in ("US", "USA", "NATIONAL") else None,
            "answers": [{"choice": "Approve", "pct": b["choice_yes"]}, {"choice": "Disapprove", "pct": b["choice_no"]}],
            "source": "pollresults",
        })
    return out


def fetch_pollresults(url, max_pages=10):
    """Follow the cursor through up to max_pages pages of 100 polls (newest first).
    The read is refused (FeedError) when it cannot be the whole feed: a page that is not in the feed's form (no list of
    results), a cursor that leads back to a page already read or on from an empty one, or, once the last page is in,
    fewer polls than the feed's own count of them (its "total"; a few short is allowed, for a poll taken out while the
    pages were being read). Reaching max_pages with pages still to come is not refused: the caller warns of it."""
    out, cursor, seen, total = [], None, set(), None
    for _ in range(max_pages):
        full = f"{url}?limit=100" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
        req = urllib.request.Request(full, headers={"User-Agent": "100-days-out-forecast/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            page = json.load(r)
        if not isinstance(page, dict) or not isinstance(page.get("results"), list):
            raise FeedError("a page without a list of results")
        out.extend(page["results"])
        if isinstance(page.get("total"), int) and not isinstance(page["total"], bool):
            total = page["total"]
        cursor = page.get("cursor")
        if not cursor:
            break
        if cursor in seen or not page["results"]:
            raise FeedError(f"the pages go round in a circle after {len(out)} polls")
        seen.add(cursor)
    if not cursor and total is not None and len(out) < total - max(5, total // 50):
        raise CutOff(f"cut off: {len(out)} polls read of the {total} the feed says it holds", out)
    return out


# Words that do not tell one pollster from another: the two feeds write "Marist College" and "Marist University",
# "HarrisX/Harris" and "HarrisX/Harris Poll" for the same pollster.
_NAME_FILLER = {"the", "of", "and", "for", "at", "college", "university", "poll", "polls", "polling", "research",
                "center", "centre", "survey", "surveys", "institute", "strategies", "strategy", "group", "news", "inc",
                "co", "company", "llc", "insights", "opinion", "public", "department", "school", "law"}


def pollster_key(name):
    """A pollster's name with the spelling differences between feeds taken out, for counting each pollster once."""
    words = sorted({w for w in re.findall(r"[a-z0-9]+", str(name or "").lower()) if w not in _NAME_FILLER})
    return " ".join(words) or str(name or "").strip().lower()


def _same_poll(p, q):
    """True when two entries are one poll's figures for one group of people.
    Same end date is required. Under one pollster's name: the same group and either the same sample size or the
    same result; or the same sample size AND result under two group labels (the feeds sometimes label one
    sample differently; the entry already kept stands). Under two different names (one feed names the sponsor,
    the other the firm): the same group, result and sample size together."""
    if _iso(p.get("end_date")) != _iso(q.get("end_date")):
        return False
    pa, pd, qa, qd = (_pct(x.get("answers", []), c) for x in (p, q) for c in ("approve", "disapprove"))
    if None in (pa, pd, qa, qd):
        return False
    same_result = abs(pa - qa) <= 0.6 and abs(pd - qd) <= 0.6
    n1, n2 = float(p.get("sample_size") or 0), float(q.get("sample_size") or 0)
    same_size = n1 > 0 and n1 == n2
    same_group = str(p.get("population") or "").lower() == str(q.get("population") or "").lower()
    if pollster_key(p.get("pollster")) == pollster_key(q.get("pollster")):
        return (same_size or same_result) if same_group else (same_size and same_result)
    return same_group and same_result and same_size


MAX_SAMPLE = 1_000_000     # no national poll has asked a million people; a sample size beyond it is a slip of the keys


def believable(p, pos="approve", neg="disapprove"):
    """None when a poll's figures can be a poll's; otherwise what is wrong with them, in a few words: a share below 0 or
    over 100, the two shares adding to more than 102 (real polls reach 101 by rounding), or a sample size that is
    negative, not a number, or beyond MAX_SAMPLE. A poll that gives no sample size, or gives 0, is still a poll: it
    counts as 600 people, as it always has. A poll that lacks one of its two figures is not judged here: the averages
    already pass over it. pos, neg: the two answers' names ("fav", "unfav" for favorability)."""
    up, down = _pct(p.get("answers"), pos), _pct(p.get("answers"), neg)
    for v in (up, down):
        if v is not None and not 0 <= v <= 100:
            return f"a share of {v:g}%"
    if up is not None and down is not None and up + down > 102:
        return f"shares that add to {up + down:g}%"
    n = p.get("sample_size")
    if n not in (None, "") and not isinstance(n, bool):
        size = _num(n)
        if size is None or size < 0 or size > MAX_SAMPLE:
            return f"a sample size of {str(n)[:20]}"
    return None


def merge_polls(votehub, pollresults_raw, subject="Donald Trump", refused=None):
    """National polls from both sources, plus state polls. A poll is kept once for each group of people it
    reports (all adults, registered voters, likely voters), so its all-adults figures are never lost because
    one feed lists only its voters. A PollResults entry is left out when VoteHub already has that poll for
    that group, whichever way the two feeds spell the pollster's name (see _same_poll).
    subject: the president. A VoteHub entry that names somebody else as its subject is left out, as a PollResults
    answer is (_normalize_pollresults), and so is any entry whose figures cannot be a poll's (believable). Each entry
    left out for either reason is added to `refused`, a list, when one is given: {"pollster", "end_date", "why"}."""
    national, state, kept = [], [], {}

    def add(p):
        national.append(p)
        kept.setdefault(_iso(p.get("end_date")), []).append(p)

    def ok(p):
        why = None
        if not isinstance(p, dict):
            p, why = {}, "not a poll record"
        elif p.get("subject") not in (None, "") and not same_person(p["subject"], subject):
            why = f"about {str(p['subject'])[:40]}"
        else:
            why = believable(p)
        if why and refused is not None:
            refused.append({"pollster": p.get("pollster"), "end_date": _iso(p.get("end_date")), "why": why})
        return not why

    for p in votehub:
        if ok(p):
            add(p)
    for raw in pollresults_raw:
        rows = [p for p in _normalize_pollresults(raw, subject) if ok(p)] if isinstance(raw, dict) else []
        if rows and rows[0]["state"]:
            state.append(rows[0])
            continue
        for p in rows:
            if not any(_same_poll(p, q) for q in kept.get(p["end_date"], [])):
                add(p)
    return national, state


def _pct(answers, choice):
    for a in answers if isinstance(answers, list) else []:
        if isinstance(a, dict) and str(a.get("choice", "")).lower().startswith(choice) and a.get("pct") is not None:
            v = _num(a["pct"])
            if v is not None:
                return v
    return None


# Which of a poll's figures count when it reports more than one group of people: all adults, then registered voters
# ("v", voters, is read as registered voters), then likely voters.
_GROUP_RANK = {"a": 0, "rv": 1, "v": 1, "lv": 2}


def population_gaps(polls, end, days=365, min_polls=20):
    """How much higher polls of voters put approval and disapproval than polls of all adults, measured where a poll
    reports both: one pollster's figures for two groups of people, ending the same day, in the `days` before `end`.
    Internal and partisan polls are left out. Returns {"rv": gap, "v": gap, "lv": gap, "lv_over_rv": gap, "days", "from",
    "to"}, each gap {"approve", "disapprove", "polls"}: the average of voters minus all adults, to be taken off a poll of
    that group. Likely voters are measured against registered voters, which far more polls report beside them, and the
    registered voters' gap is added. A group with fewer than min_polls such polls has no gap (None), and its polls
    cannot be put on an all-adults basis."""
    lo = end - dt.timedelta(days=days)
    seen = {}
    for p in polls:
        if p.get("internal") or p.get("partisan"):
            continue
        d = _iso(p.get("end_date") or p.get("endDate"))
        try:
            if not (lo <= dt.date.fromisoformat(d) <= end):
                continue
        except ValueError:
            continue
        ap, dis = _pct(p.get("answers", []), "approve"), _pct(p.get("answers", []), "disapprove")
        if ap is None or dis is None:
            continue
        seen.setdefault((pollster_key(p.get("pollster")), d), {}).setdefault(str(p.get("population") or "").lower(), (ap, dis))

    def gap(hi, base):
        pairs = [(g[hi][0] - g[base][0], g[hi][1] - g[base][1]) for g in seen.values() if hi in g and base in g]
        if len(pairs) < min_polls:
            return None
        return {"approve": sum(a for a, _ in pairs) / len(pairs), "disapprove": sum(x for _, x in pairs) / len(pairs), "polls": len(pairs)}

    rv = gap("rv", "a")
    lv_rv = gap("lv", "rv") if rv else None
    lv = lv_rv and {"approve": rv["approve"] + lv_rv["approve"], "disapprove": rv["disapprove"] + lv_rv["disapprove"], "polls": lv_rv["polls"]}
    return {"rv": rv, "v": rv, "lv": lv, "lv_over_rv": lv_rv, "days": days, "from": lo.isoformat(), "to": end.isoformat()}


def every_poll_average(polls, start, end, half_life_days=14.0, pooled=False):
    """Every approval poll, of any group of people (all adults, registered or likely voters), as it was asked: the kind
    of figure the main poll trackers show, for comparison on the site; the models do not read it. A poll that reports
    several groups counts once, by its figures for all adults when it has them, as Silver Bulletin's average does."""
    as_asked = {"approve": 0.0, "disapprove": 0.0, "polls": 0}     # no adjustment: national_average's group order only
    return national_average(polls, start, end, half_life_days, pooled=pooled, gaps={"rv": as_asked, "v": as_asked, "lv": as_asked})


def sources_average(polls, start, end, sources, min_sources=2, half_life_days=14.0, pooled=False):
    """The national average from the surveys the paper's own approval figures come from (`sources`, pollster names:
    YouGov, Verasight, AP-NORC and Gallup in 2024), each by its figures for all adults and weighted as national_average
    weights them. With fewer than min_sources of them in the window, every poll of all adults counts instead. The
    result also carries "sources", the ones found in the window, and "fallback", whether every poll of all adults was
    used. The count that is held against min_sources is of surveys, not of spellings: a survey the two feeds name
    differently ("YouGov", "YouGov Poll") is one (sources_found)."""
    keys = {pollster_key(s) for s in sources}
    mine = [p for p in polls if pollster_key(p.get("pollster")) in keys]
    found, r = [], None
    try:
        r = national_average(mine, start, end, half_life_days, populations=["a"], pooled=pooled)
        found = sorted({x["pollster"] for x in r["polls"]})
    except RuntimeError:
        pass
    if r is None or sources_found(found) < min_sources:
        r = national_average(polls, start, end, half_life_days, populations=["a"], pooled=pooled)
        r.update(sources=found, fallback=True)
        return r
    r.update(sources=found, fallback=False)
    return r


def sources_found(names):
    """How many different surveys a list of pollster names holds, each counted once however it is spelled."""
    return len({pollster_key(n) for n in names or []})


def window_for(cfg, today):
    """Official window (June 1 - July 30 of the election year) once it opens; otherwise trailing N days."""
    lo, hi = (dt.date.fromisoformat(d) for d in cfg["election"]["approval_window"])
    if today >= lo:
        return lo, min(today, hi), "official"
    return today - dt.timedelta(days=cfg["approval"]["nowcast_window_days"]), today, "nowcast"


def national_average(polls, start, end, half_life_days=14.0, populations=None, pooled=False, gaps=None):
    """The latest poll from each pollster in the window, weighted by sample size and by age.
    A pollster is counted once however the feeds spell its name (pollster_key).
    populations: when given, only polls of those groups count, e.g. ["a"] for polls of all adults,
    the group the paper's approval figures describe ("rv" registered voters, "lv" likely voters).
    pooled: every poll in the window counts, each by its sample size and nothing else, the way the paper
    pools every survey answer from June and July. Used every day since December 2, 2026 (approval.nowcast_pooled),
    over the last 60 days and then on the paper's window.
    gaps: from population_gaps. When given, polls of voters count too, on an all-adults basis: each voter figure has
    its group's gap taken off, and what the poll reported is kept under "reported". A poll counts by its all-adults
    figures when it reports them, then by registered voters, then likely voters. A group with no gap is left out."""
    want = {str(x).lower() for x in populations} if populations else None
    rank = lambda pop: _GROUP_RANK.get(str(pop or "").lower(), 9)  # noqa: E731
    found = []
    for p in polls:
        if p.get("internal") or p.get("partisan"):
            continue
        pop = str(p.get("population") or "").lower()
        if want is not None and pop not in want:
            continue
        try:
            d = dt.date.fromisoformat(_iso(p.get("end_date") or p.get("endDate")))
        except (KeyError, ValueError, TypeError):
            continue
        if not (start <= d <= end):
            continue
        ap, dis = _pct(p.get("answers", []), "approve"), _pct(p.get("answers", []), "disapprove")
        if ap is None or dis is None:
            continue
        shift = None
        if gaps is not None and pop != "a":
            shift = gaps.get(pop)
            if not shift:
                continue          # no measured gap for this group, so it cannot be put on an all-adults basis
        found.append((p, d, ap, dis, shift))
    # On an all-adults basis, the group a pollster's poll counts by on a given day: adults if it reported them.
    best = {}
    if gaps is not None:
        for p, d, *_ in found:
            k = (pollster_key(p.get("pollster", "?")), d)
            best[k] = min(best.get(k, 9), rank(p.get("population")))
    latest = {}
    for p, d, ap, dis, shift in found:
        name = p.get("pollster", "?")
        who = pollster_key(name)      # one pollster, however the feeds spell its name
        n = float(p.get("sample_size") or 600)
        if gaps is not None:
            # Pooled: each poll once, by the figures of the best group it reported that day; two polls by one pollster
            # that end on the same day are two polls when they differ in size or result. Otherwise the pollster's latest
            # poll, by its best group.
            if pooled and rank(p.get("population")) != best[(who, d)]:
                continue
            key = (who, d, round(n), ap, dis) if pooled else who
            cur = latest.get(key)
            take = cur is None or (not pooled and (d > cur["date"] or (d == cur["date"] and rank(p.get("population")) < rank(cur["population"]))))
        else:
            # Pooled: every poll counts once. Two polls by one pollster that end on the same day are two polls when
            # they differ in size or result; the same entry listed twice is one. With no group chosen a poll's
            # figures for adults and for voters would each count, so there it is one entry per pollster and day.
            key = ((who, d, round(n), ap, dis) if want is not None else (who, d)) if pooled else who
            take = key not in latest or (not pooled and d > latest[key]["date"])
        if take:
            latest[key] = {"date": d, "approve": ap - shift["approve"] if shift else ap, "disapprove": dis - shift["disapprove"] if shift else dis,
                           "n": n, "pollster": name, "url": p.get("url"), "population": p.get("population"),
                           "added": _iso(p.get("created_at") or p.get("createdAt")) or None}
            if shift:
                latest[key]["reported"] = [ap, dis]
    if not latest:
        raise RuntimeError(f"No usable approval polls between {start} and {end}")
    num_a = num_d = den = 0.0
    for e in latest.values():
        if pooled:
            w = e["n"]
        else:
            age = (end - e["date"]).days
            w = math.sqrt(min(e["n"], 3000)) * 0.5 ** (age / half_life_days)
        num_a += w * e["approve"]; num_d += w * e["disapprove"]; den += w
    rows = sorted(latest.values(), key=lambda e: e["date"], reverse=True)
    for r in rows:
        r["date"] = r["date"].isoformat()
    return {"approve": num_a / den, "disapprove": num_d / den,
            "pollsters": len({pollster_key(r["pollster"]) for r in rows}), "polls": rows}


def adult_population(path=None):
    """{state: people aged 18 and over}, from pipeline/adult_population.json."""
    with open(path or os.path.join(os.path.dirname(__file__), "adult_population.json")) as f:
        return {k: float(v) for k, v in json.load(f)["states"].items()}


def state_approval(cfg, national, results2024, csv_path=None, state_polls=None, window=None):
    """Return ({state: approve %}, {state: n polls used}).

    results2024: {abbr: {"share": Dem two-party %, "votes": n}}.
    state_source "state_polls": start from vote_swing, then pull each state toward its own
    approval polls in the window (each poll weighted by sample size, capped at 1,500; the
    vote-swing estimate counts as 1,500 respondents)."""
    a = cfg["approval"]
    states = {k: v for k, v in results2024.items() if len(k) == 2}
    tot = sum(v["votes"] for v in states.values())
    nat_dem = sum(v["share"] * v["votes"] for v in states.values()) / tot
    if a["state_source"] == "csv":
        path = csv_path or os.path.join(os.path.dirname(__file__), "state_approval.csv")
        with open(path) as f:
            listed = [(r["state"].strip().upper(), float(r["approve"])) for r in csv.DictReader(f)]
        raw = dict(listed)
        if "DC" not in raw:
            raise ValueError("state_approval.csv needs all 50 states and DC")
        # The file is written by pipeline/civiqs.py, which checks the figures before it writes them. Read here it is
        # checked again, so that a line changed by hand cannot pass: no state twice, every figure a share from 0 to 100.
        twice = sorted({s for s, _ in listed if sum(1 for t, _ in listed if t == s) > 1})
        odd = sorted(s for s, v in raw.items() if not 0 < v < 100)
        if twice or odd:
            raise ValueError("state_approval.csv: " + "; ".join(x for x in (twice and f"listed twice: {', '.join(twice)}",
                                                                           odd and f"not a share from 0 to 100: {', '.join(odd)}") if x))
        # The national figure is an average of polls of all adults, and a national poll of adults is the average
        # of the states weighted by their adult populations. So that is the average the state figures are centred
        # on, not the one weighted by votes cast (which sat 0.14 points higher in November 2026).
        pop = adult_population()
        ptot = sum(pop[s] for s in states)
        mean = sum(raw[s] * pop[s] for s in states) / ptot
        # The source's gaps are wider than the gaps in the authors' own state estimates, which the model was fitted
        # on: in the two elections where both exist (Trump 2020, Biden 2024) the authors' gap was about half the
        # source's (0.48 times; pipeline/state_gap_scale.py). So each state's gap counts at state_gap_scale.
        # The District of Columbia is not in the source: its gap is an assumption already on the authors' scale.
        k = float(a.get("state_gap_scale", 1.0))
        out = {s: national + (1.0 if s == "DC" else k) * (raw[s] - mean) for s in states}
        shift = national - sum(out[s] * pop[s] for s in states) / ptot      # keep the adult-population mean on the national figure
        out = {s: v + shift for s, v in out.items()}
    else:
        k = a["vote_swing_k"]
        out = {s: national + k * ((100 - v["share"]) - (100 - nat_dem)) for s, v in states.items()}
    used = {}
    if a["state_source"] == "state_polls" and state_polls:
        lo, hi = window if window else (dt.date.min, dt.date.max)
        lo = lo - dt.timedelta(days=a.get("state_poll_extra_days", 60))
        prior_n = a.get("state_prior_n", 1500)
        for st in states:
            num, den = prior_n * out[st], float(prior_n)
            for p in state_polls:
                if str(p["state"]).upper() != st or p.get("internal") or p.get("partisan"):
                    continue
                try:
                    d = dt.date.fromisoformat(_iso(p["end_date"]))
                except ValueError:
                    continue
                if not (lo <= d <= hi):
                    continue
                ap = _pct(p["answers"], "approve")
                n = min(float(p.get("sample_size") or 600), 1500)
                num += n * ap; den += n
                used[st] = used.get(st, 0) + 1
            out[st] = num / den
    return {s: max(1.0, min(99.0, v)) for s, v in out.items()}, used
