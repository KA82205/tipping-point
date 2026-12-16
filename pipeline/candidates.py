"""Who is running: nominees, running mates, home states, the sitting vice president,
and the vice-presidential approval adjustment. All detected automatically.

Nominees and running mates come from the infobox of Wikipedia's "2028 United States
presidential election" article (nominee1/2, party1/2, home_state1/2, running_mate1/2),
which editors fill in once the conventions pick the tickets. A running mate's home state
is read from their own article's infobox, then from pipeline/candidates.json.

The sitting vice president comes from the "Vice President of the United States" infobox.

VP adjustment (paper, Appendix 6): when the sitting VP is a nominee, state approval of the
president is shifted by (VP net rating - president net rating), measured in surveys that asked about
both among the same group of people. VoteHub carries job-approval
polls of the vice president, which is what the paper used for 2000 and 2024; if none fall in
the window, favorability is used instead, as the paper did for 1988.

Possible candidates: PollResults.org's 2028 primary polls say who is being polled and how
they stand. That orders the choices in the site's ticket picker and adds anyone new.

Anything set in config.json "candidates" (non-null) overrides what is detected.
"""
import datetime as dt
import json
import os
import re
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
WIKI_API = "https://en.wikipedia.org/w/api.php"
UA = {"User-Agent": "TippingPointForecast/1.0 (personal non-commercial election site; github.com/KA82205)"}

STATE_ABBR = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA", "Colorado": "CO",
    "Connecticut": "CT", "Delaware": "DE", "District of Columbia": "DC", "Washington, D.C.": "DC", "Florida": "FL",
    "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID", "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS",
    "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME", "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI",
    "Minnesota": "MN", "Mississippi": "MS", "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
    "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY", "North Carolina": "NC",
    "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA", "Rhode Island": "RI",
    "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX", "Utah": "UT", "Vermont": "VT",
    "Virginia": "VA", "Washington": "WA", "West Virginia": "WV", "Wisconsin": "WI", "Wyoming": "WY",
}


def wiki_lead(title, fetch=None):
    """Wikitext of an article's lead section (where the infobox lives)."""
    if fetch:
        return fetch(title)
    qs = urllib.parse.urlencode({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                                 "rvsection": 0, "titles": title, "format": "json", "formatversion": 2,
                                 "redirects": 1})
    req = urllib.request.Request(f"{WIKI_API}?{qs}", headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        pages = json.load(r)["query"]["pages"]
    rev = pages[0].get("revisions") if pages else None
    return rev[0]["slots"]["main"]["content"] if rev else ""


def _unlink(s):
    """'[[JD Vance|J. D. Vance]]' -> 'J. D. Vance'; strips refs, templates and markup."""
    s = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>|<!--.*?-->", "", s or "", flags=re.S)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"'''?|<[^>]+>", "", s)
    return s.strip()


def _link_target(s):
    m = re.search(r"\[\[([^|\]]+)", s or "")
    return m.group(1).strip() if m else _unlink(s)


def infobox_fields(wikitext):
    fields = {}
    for m in re.finditer(r"^\s*\|\s*([a-z_]+\d*)\s*=\s*(.*)$", wikitext or "", flags=re.M):
        fields.setdefault(m.group(1), m.group(2).strip())
    return fields


def state_in(text):
    """First US state named in text, as a two-letter code."""
    text = _unlink(text)
    best = None
    for name, ab in STATE_ABBR.items():
        i = text.find(name)
        if i >= 0 and (best is None or i < best[0]) and not (name == "Washington" and "Washington, D.C." in text[i:i + 16]):
            best = (i, ab)
    return best[1] if best else None


LAST_READ = "the last good read of Wikipedia"


def home_state_of(name, registry, fetch=None, known=None, failed=None):
    """A politician's home state: candidates.json first (curated), then their Wikipedia infobox.
    known: {name: state} from earlier reads. A home state does not change, so when today's read fails, or the article no
    longer gives one, the last one read is kept; a state found today is put in `known`. failed: a list that is given the
    name when the article could not be read at all."""
    for c in registry:
        if c["name"].lower() == name.lower() or name.lower() in [a.lower() for a in c.get("aliases", [])]:
            return c["state"], "candidates.json"
    before = (known or {}).get(name)
    try:
        f = infobox_fields(wiki_lead(name, fetch))
    except Exception:
        if failed is not None:
            failed.append(name)
        return (before, LAST_READ) if before else (None, None)
    keys = [k for k in f if re.fullmatch(r"(state|office|constituency)\d*|residence", k)]
    for key in keys + (["birth_place"] if "birth_place" in f else []):
        st = state_in(f[key])
        if st:
            if known is not None:
                known[name] = st
            return st, f"Wikipedia infobox ({key})"
    return (before, LAST_READ) if before else (None, None)


def detect(cfg, fetch=None, known=None, failed=None):
    """Return the tickets, home states and sitting VP. Never raises; failures leave nulls.
    known, failed: the home states read before and the list of articles that could not be read (home_state_of)."""
    registry = json.load(open(os.path.join(HERE, "candidates.json")))["candidates"]
    out = {"dem": {}, "rep": {}, "sitting_vp": None, "source": "Wikipedia", "checked": dt.date.today().isoformat(),
           "notes": []}
    try:
        f = infobox_fields(wiki_lead(cfg["election"].get("wiki_article", "2028 United States presidential election"), fetch))
        for i in ("1", "2", "3"):
            party = f.get("party" + i, "")
            side = "dem" if "Democratic" in party else "rep" if "Republican" in party else None
            nominee = _unlink(f.get("nominee" + i, ""))
            if not side or not nominee or nominee.upper() in ("TBD", "TBA"):
                continue
            hs = state_in(f.get("home_state" + i, ""))
            pres = {"name": nominee, "state": hs, "state_source": "Wikipedia infobox (home_state)" if hs else None}
            if not hs:
                pres["state"], pres["state_source"] = home_state_of(_link_target(f.get("nominee" + i, "")), registry, fetch, known, failed)
            out[side]["president"] = pres
            rm_raw = f.get("running_mate" + i, "")
            if _unlink(rm_raw):
                st, src = home_state_of(_link_target(rm_raw), registry, fetch, known, failed)
                out[side]["vp"] = {"name": _unlink(rm_raw), "state": st, "state_source": src}
    except Exception as e:
        out["notes"].append(f"Could not read the election article: {e}")
    try:
        vf = infobox_fields(wiki_lead("Vice President of the United States", fetch))
        out["sitting_vp"] = _unlink(vf.get("incumbent", "")) or None
    except Exception as e:
        out["notes"].append(f"Could not read the sitting vice president: {e}")
    return out


def _norm(n):
    return re.sub(r"[^a-z]", "", (n or "").lower())


_TITLES = {"president", "vice", "former", "sen", "senator", "gov", "governor", "rep", "representative", "mr", "mrs", "ms", "dr", "secretary", "mayor"}
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


def name_parts(name):
    """'Donald J. Trump Jr.' -> ('donald', ['j'], 'trump', 'jr'): first name, middle names or initials, last name,
    suffix. A title in front (President, Sen.) is dropped. None when there is no name to read."""
    words = re.findall(r"[a-z]+", str(name or "").lower().replace("'", "").replace("\u2019", ""))
    while len(words) > 1 and words[0] in _TITLES:
        words.pop(0)
    suffix = words.pop() if len(words) > 2 and words[-1] in _SUFFIXES else ""
    if not words:
        return None
    return words[0], words[1:-1], words[-1] if len(words) > 1 else "", suffix


def same_person(a, b):
    """Do two spellings name one person? The first name, last name and suffix agree, and where both give a middle name
    or initial those agree too. So "Donald Trump", "Donald J. Trump" and "President Donald John Trump" are one person,
    while "Donald Trump Jr." is another, and so is "George P. Bush" beside "George W. Bush"."""
    if _norm(a) and _norm(a) == _norm(b):
        return True
    x, y = name_parts(a), name_parts(b)
    if not x or not y or (x[0], x[2], x[3]) != (y[0], y[2], y[3]) or not x[2]:
        return False
    return all(m[0] == n[0] for m, n in zip(x[1], y[1]))


def keep_last(detected, last, today, hold_days=3):
    """Today's reading of Wikipedia with what a bad read would have lost put back from the last good one.
    detected: from detect(). last: {"dem": {...}, "rep": {...}, "sitting_vp": name} as last read, or None.
      - The election article could not be read: both tickets are the last ones read.
      - The vice president's article could not be read, or names nobody: the last one read.
      - The article was read and no longer names a nominee or running mate it named before, with no one in their place:
        that is a blanked or vandalised page far more often than a withdrawal, so the person is kept, marked with the
        day they went missing ("held_since"), for hold_days. After that the page is taken at its word. A different
        name in their place is taken at once.
      - A nominee or running mate still named but with no home state read today keeps the home state read before.
    Returns (the reading to use, notes for the run log). Each note counts as Wikipedia not read today."""
    out = {**detected, "dem": dict(detected.get("dem") or {}), "rep": dict(detected.get("rep") or {}), "notes": list(detected.get("notes") or [])}
    if not last:
        return out, []
    notes = []
    unread = any("election article" in n for n in out["notes"])
    for side in ("dem", "rep"):
        was, now = last.get(side) or {}, out[side]
        if unread:
            if was:
                out[side] = dict(was)
            continue
        for role in ("president", "vp"):
            old, new = was.get(role), now.get(role)
            if role == "vp" and not same_person((was.get("president") or {}).get("name"), (now.get("president") or {}).get("name")):
                continue                                  # another nominee, or none: the running mate is read afresh
            if old and old.get("name") and not new:
                since = dt.date.fromisoformat(old.get("held_since") or today.isoformat())
                if (today - since).days < hold_days:
                    now[role] = {**old, "held_since": since.isoformat()}
                    until = since + dt.timedelta(days=hold_days)
                    notes.append(f"Wikipedia no longer names {old['name']} on the {'Democratic' if side == 'dem' else 'Republican'} ticket; "
                                 f"kept from the last read until {until.isoformat()}, in case the page was blanked")
            elif old and new and same_person(old.get("name"), new.get("name")) and not new.get("state") and old.get("state"):
                now[role] = {**new, "state": old["state"], "state_source": LAST_READ}
    if not out.get("sitting_vp") and last.get("sitting_vp"):
        out["sitting_vp"] = last["sitting_vp"]
    out["notes"] += notes
    return out, notes


def resolve(cfg, detected):
    """Model inputs: config overrides win over detection. Returns (codes, ticket, vp_is_nominee)."""
    c = cfg["candidates"]
    tickets = {"dem": dict(detected.get("dem", {})), "rep": dict(detected.get("rep", {}))}
    for side in ("dem", "rep"):
        for role in ("president", "vp"):
            key = f"{side}_{'president' if role == 'president' else 'vp'}_home"
            if c.get(key):
                tickets[side][role] = {**tickets[side].get(role, {}), "state": c[key], "state_source": "config.json override"}
    codes = {
        "dem_president_home": tickets["dem"].get("president", {}).get("state"),
        "rep_president_home": tickets["rep"].get("president", {}).get("state"),
        "dem_vp_home": tickets["dem"].get("vp", {}).get("state"),
        "rep_vp_home": tickets["rep"].get("vp", {}).get("state"),
        "dem_president_home_lag": c["dem_president_home_lag"],
        "rep_president_home_lag": c["rep_president_home_lag"],
    }
    vp = _norm(detected.get("sitting_vp"))
    vp_is_nominee = bool(vp) and any(_norm(tickets[s].get("president", {}).get("name")) == vp for s in ("dem", "rep"))
    return codes, tickets, vp_is_nominee


def vp_gap(vp_polls, pres_polls, start, end, iso, kind="favorability", min_vp=1, who=None):
    """Average (VP net - president net) rating, from approval or favorability polls.
    A pair is one survey that asked about both among the same group of people (all adults, registered voters
    or likely voters): the paper compares the two "asked in the same way in the same surveys". A survey that
    reports more than one group counts once, by its all-adults figures when it has them for both.
    With fewer than three such surveys the two averages are compared instead, each group with itself, as long
    as at least min_vp polls of the vice president are in the window.
    who: turns a pollster's name into the key it is matched on (approval.pollster_key); default lower case."""
    pos, neg = ("approve", "disapprove") if kind == "approval" else ("fav", "unfav")
    name = who or (lambda n: str(n or "").lower())

    def nets(polls):
        rows = {}
        for p in polls or []:
            d = iso(p.get("end_date"))
            try:
                day = dt.date.fromisoformat(d)
            except ValueError:
                continue
            if not (start <= day <= end) or p.get("internal") or p.get("partisan"):
                continue
            up = down = None
            for a in p.get("answers", []):
                ch = str(a.get("choice", "")).lower()
                if ch.startswith(pos) and a.get("pct") is not None:
                    up = float(a["pct"])
                elif ch.startswith(neg) and a.get("pct") is not None:
                    down = float(a["pct"])
            if up is not None and down is not None:
                rows.setdefault((name(p.get("pollster", "")), d), {}).setdefault(str(p.get("population") or "").lower(), up - down)
        return rows
    order = {"a": 0, "rv": 1, "lv": 2}
    a, b = nets(vp_polls), nets(pres_polls)
    paired = []
    for k, groups in a.items():
        both = sorted(set(groups) & set(b.get(k, {})), key=lambda g: order.get(g, 9))
        if both:
            paired.append(groups[both[0]] - b[k][both[0]])
    if len(paired) >= 3:
        return sum(paired) / len(paired), f"{len(paired)} polls that asked about both"
    if a and b and len(a) >= min_vp:
        num = cnt = 0.0
        for g in sorted({x for groups in a.values() for x in groups}):
            va = [groups[g] for groups in a.values() if g in groups]
            vb = [groups[g] for groups in b.values() if g in groups]
            if va and vb:
                num += len(va) * (sum(va) / len(va) - sum(vb) / len(vb))
                cnt += len(va)
        if cnt:
            return num / cnt, f"averages of {len(a)} and {len(b)} polls"
    return None, f"no {kind} polls in the window"


NOT_A_PERSON = ("undecided", "other", "someone else", "none", "not sure", "don't know", "dont know", "refused",
                "would not vote", "no one", "unsure")
# A party label in place of a person: "Generic Democrat", "the Republican nominee", "Democratic candidate".
_GENERIC_WORDS = ("generic", "nominee", "candidate")


def _share(x):
    """A percentage as a number, or None when it is not one."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def is_generic(name):
    n = name.lower().strip()
    return any(w in n for w in _GENERIC_WORDS) or n in ("democrat", "republican", "democratic", "the democrat", "the republican")


def primary_standing(raw, start, end, iso, year=None):
    """National 2028 primary polling from PollResults.org records.
    Each pollster's latest poll in the window, per party; a candidate's figure is the average
    over the polls that included them. Returns {"D": [{name, pct, polls}], "R": [...]}.
    A record of another election or office is passed over, as in general_matchups, and so is an answer whose share is
    not a number from 0 to 100."""
    latest = {}
    for res in raw or []:
        if not isinstance(res, dict):
            continue
        if str(res.get("state") or "").upper() not in ("US", "USA", "NATIONAL", "") or res.get("internal"):
            continue
        if year and str(res.get("cycle") or year).strip() != str(year):
            continue
        if "president" not in str(res.get("officeType") or res.get("type") or "president").lower():
            continue
        try:
            day = dt.date.fromisoformat(iso(res.get("endDate") or res.get("end_date")))
        except ValueError:
            continue
        if not (start <= day <= end):
            continue
        for q in res.get("questions") or []:
            if not isinstance(q, dict) or str(q.get("stage") or "").lower() != "primary":
                continue
            answers = [a for a in q.get("answers") or [] if a.get("candidateName") and a.get("pct") is not None
                       and _share(a["pct"]) is not None and 0 <= _share(a["pct"]) <= 100]
            sub = str(q.get("subpopulation") or "").lower()
            party = "D" if sub.startswith("d") else "R" if sub.startswith("r") else None
            if not party and answers:
                tags = [str(a.get("party") or "").upper()[:1] for a in answers]
                party = max(("D", "R"), key=tags.count) if tags.count("D") != tags.count("R") else None
            if not party or len(answers) < 2:
                continue
            key = (party, str(res.get("pollster") or "").lower())
            if key not in latest or day > latest[key][0] or (day == latest[key][0] and len(answers) > len(latest[key][1])):
                latest[key] = (day, answers)
    out = {}
    for party in ("D", "R"):
        polls = [v[1] for k, v in latest.items() if k[0] == party]
        tally = {}
        for answers in polls:
            for a in answers:
                name = str(a["candidateName"]).strip()
                if any(w in name.lower() for w in NOT_A_PERSON):
                    continue
                t = tally.setdefault(_norm(name), {"name": name, "sum": 0.0, "polls": 0})
                t["sum"] += float(a["pct"]); t["polls"] += 1
        need = 2 if len(polls) >= 3 else 1
        rows = [{"name": t["name"], "pct": round(t["sum"] / t["polls"], 1), "polls": t["polls"]}
                for t in tally.values() if t["polls"] >= need]
        out[party] = sorted(rows, key=lambda r: -r["pct"])
    return out


def general_matchups(raw, start, end, iso, registry, exclude=(), year=None, refused=None):
    """National general-election head-to-head polls between one named Democrat and one named Republican,
    from PollResults.org records. One row per pairing a poll tested, as DeSart counts them: every matchup
    with data counts, on the candidate list or not. A pairing is skipped if it names a third candidate
    or a generic "Democrat"/"Republican", or anyone in exclude (people who cannot run again, such as a
    two-term president, under any spelling of the name: same_person). Names on the list are given in the list's spelling.
    Not counted at all, as a state poll is not: a record of another election (year: the election's year, checked where
    the record gives its cycle) or of another office, and a question put to part of the sample only (one party's
    voters). A pairing with a figure that cannot be a poll's (a share below 0 or over 100, the two adding to more than
    102) is left out and named in `refused`, a list, when one is given.
    Returns ([{d, r, share, date, pollster, added, url}], skipped), newest first; share = Democratic two-party %."""
    names = {}
    for c in registry:
        for n in [c["name"]] + list(c.get("aliases", [])):
            names[(c["party"], _norm(n))] = c["name"]
    rank = {"lv": 0, "rv": 1}
    barred = lambda n: any(same_person(n, x) for x in exclude)  # noqa: E731
    best, skipped = {}, 0
    for res in raw or []:
        if not isinstance(res, dict):
            continue
        if str(res.get("state") or "").upper() not in ("US", "USA", "NATIONAL", "") or res.get("internal"):
            continue
        if year and str(res.get("cycle") or year).strip() != str(year):
            continue                             # another election's poll
        if "president" not in str(res.get("officeType") or res.get("type") or "president").lower():
            continue                             # another office's poll
        try:
            day = dt.date.fromisoformat(iso(res.get("endDate") or res.get("end_date")))
        except ValueError:
            continue
        if not (start <= day <= end):
            continue
        for q in res.get("questions") or []:
            if not isinstance(q, dict) or str(q.get("stage") or "").lower() != "general":
                continue
            if str(q.get("subpopulation") or "").strip():
                continue                         # one party's voters, or another part of the sample: not a national figure
            side, generic = {"D": [], "R": [], "other": []}, False
            for a in q.get("answers") or []:
                name = str(a.get("candidateName") or "").strip()
                if not name or any(w in name.lower() for w in NOT_A_PERSON):
                    continue
                tag = str(a.get("party") or "").upper()[:1]
                if a.get("pct") is None:
                    if tag not in ("D", "R", "N", "") and not is_generic(name):
                        side["other"].append(a)  # a third candidate named in the question, whatever share is given
                    continue
                if is_generic(name):
                    generic = True
                    continue
                if tag in ("D", "R"):
                    side[tag].append(a)
                elif tag not in ("N", ""):      # a named independent or third-party candidate
                    side["other"].append(a)
            if generic or len(side["D"]) != 1 or len(side["R"]) != 1 or side["other"]:
                skipped += 1
                continue
            d, r = side["D"][0], side["R"][0]
            dn = names.get(("D", _norm(d["candidateName"]))) or str(d["candidateName"]).strip()
            rn = names.get(("R", _norm(r["candidateName"]))) or str(r["candidateName"]).strip()
            dp, rp = _share(d["pct"]), _share(r["pct"])
            if dp is None or rp is None or not (0 <= dp <= 100 and 0 <= rp <= 100) or dp + rp > 102:
                if refused is not None:
                    refused.append({"pollster": str(res.get("pollster") or ""), "date": day.isoformat(), "d": dn, "r": rn,
                                    "why": f"shares of {d['pct']!r} and {r['pct']!r}"})
                continue
            tot = dp + rp
            if tot <= 0 or barred(d["candidateName"]) or barred(r["candidateName"]):
                skipped += 1
                continue
            key = (str(res.get("pollster") or ""), day, dn, rn)
            pop = rank.get(str(q.get("population") or "").lower(), 2)
            if key not in best or pop < best[key][0]:   # one row per poll and pairing: likely voters first
                best[key] = (pop, round(100 * dp / tot, 2),
                             iso(res.get("createdAt") or res.get("created_at") or "") or None, res.get("url") or None)
    # added: the day PollResults listed the poll (for the site's "latest data" page; the models ignore it).
    rows = [{"d": k[2], "r": k[3], "share": v[1], "date": k[1].isoformat(), "pollster": k[0],
             "added": v[2], "url": v[3]} for k, v in best.items()]
    return sorted(rows, key=lambda x: (x["date"], x["pollster"], x["d"], x["r"]), reverse=True), skipped


def merge_registry(registry, standing, fetch=None, min_pct=3.0, max_new=8, exclude=(), known=None, failed=None):
    """Attach primary-poll standing to the candidate list, and add anyone polling at min_pct or
    more who is not on it yet (home state from their Wikipedia infobox; skipped if not found).
    known, failed: the home states read before and the articles that could not be read today (home_state_of), so that
    a person added on an earlier day is not dropped on a day Wikipedia cannot be read."""
    out = [dict(c) for c in registry]
    skip = {_norm(x) for x in exclude}
    for party, rows in (standing or {}).items():
        added = 0
        for r in rows:
            key = _norm(r["name"])
            hit = next((c for c in out if c["party"] == party and
                        key in [_norm(c["name"])] + [_norm(a) for a in c.get("aliases", [])]), None)
            if hit:
                hit["primary"], hit["primary_polls"] = r["pct"], r["polls"]
            elif key not in skip and r["pct"] >= min_pct and added < max_new:
                st, _src = home_state_of(r["name"], [], fetch, known, failed)
                if st:
                    out.append({"name": r["name"], "party": party, "state": st, "primary": r["pct"],
                                "primary_polls": r["polls"], "auto": True})
                    added += 1
    return out
