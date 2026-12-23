"""Reproduces the Method page's comparison with other national forecasts: each model's miss on the national two-party
vote in 2008 to 2024, next to the two-model average the Nowcast uses.

  python pipeline/national_models.py            prints the table                      (needs numpy)
  python pipeline/national_models.py --check    also compares it with the Method page

Every figure is the share of the two-party vote won by the candidate of the party in the White House. A model is scored
on a forecast published before the election where one was found. Where none was, it is rerun: refitted on the elections
before that one only, with that year's inputs. Reruns are marked with an asterisk on the page.

Where the forecasts come from
  Issues and Leaders   Graefe. 2012 (Nov 5), 2016 (Oct 10), 2020 (Aug 19) and 2024 (Election Eve): table 1 and text of
                       Graefe (2025), doi:10.1177/20531680251367314. 2008 is rerun from the Election Eve scores in
                       table 1 of Graefe (2016), doi:10.1177/2053168016679364. The typical miss of the model's fit on
                       Election Eve and 100 days out is worked out from the R2 of each in table 2 of Graefe (2025).
  Big-issue            Graefe and Armstrong. 2012 is the Election Eve forecast given in Graefe and Armstrong (2014),
                       doi:10.1017/psrm.2013.28; 2024 is the last daily one, https://pollyvote.com/data/us24/bigissue.csv.
                       2008, 2016 and 2020 are rerun from the figures behind PollyVote's table of past elections,
                       https://datawrapper.dwcdn.net/pM3Uq/, which average the last 100 days. PollyVote carried live
                       forecasts from the model in 2016 and 2020 as well, but no final figure for either was found.
  Time for Change      Abramowitz. 2008 and 2012 as tabulated in appendix 1 of Graefe (2014), doi:10.1093/poq/nfu008; 2016:
                       PS: Political Science & Politics; 2024: Sabato's Crystal Ball, where he had Harris ahead by 2.6
                       points. For 2020 he published electoral votes only.
  Political Economy    Lewis-Beck and Tien. 2008 and 2012 (then the Jobs Model) from the same appendix; 2016, 2020 and 2024:
                       PS: Political Science & Politics. They also put out two other forecasts: a revision later in 2008,
                       with Obama at 52.0, and in 2012 a second model, the Proxy Model, with Obama at 52.7
                       (doi:10.1017/S1049096512001485).
  Vote equation        Fair. The forecasts he made before each election: table 5 (ex ante) of his 2022 paper,
                       https://fairmodel.econ.yale.edu/rayfair/pdf/2022d.PDF, and for 2024 his note in Political Science Today.
  13 keys              Lichtman's keys do not give a vote share. Armstrong and Cuzan (2006), https://ssrn.com/abstract=913015,
                       turn them into one with a line fitted to the number of keys that favor the party in office. That line is
                       refitted here for each election. Key counts: https://en.wikipedia.org/wiki/The_Keys_to_the_White_House.
  Votes                https://en.wikipedia.org/wiki/List_of_United_States_presidential_candidates_by_number_of_votes_received

The checks at the top of main() stop the script if a refit no longer gives the equation its authors printed.
"""
import html
import os
import re
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
YEARS = [2008, 2012, 2016, 2020, 2024]

# Votes for the Democrat and the Republican. 1912: Taft and Roosevelt are added together, as Armstrong and Cuzan do.
VOTES = {
    1860: (1380202, 1855993), 1864: (1812807, 2211317), 1868: (2708744, 3013790), 1872: (2834761, 3597439),
    1876: (4288546, 4034142), 1880: (4444976, 4453337), 1884: (4914482, 4856905), 1888: (5534488, 5443633),
    1892: (5553898, 5176108), 1896: (6509052, 7112138), 1900: (6370932, 7228864), 1904: (5083880, 7630557),
    1908: (6408979, 7678335), 1912: (6296284, 3486242 + 4122721), 1916: (9126868, 8548728), 1920: (9139661, 16144093),
    1924: (8386242, 15723789), 1928: (15015464, 21427123), 1932: (22821277, 15761254), 1936: (27752648, 16679543),
    1940: (27313945, 22347744), 1944: (25612916, 22017929), 1948: (24179347, 21991292), 1952: (27375090, 34075529),
    1956: (26028028, 35579180), 1960: (34220984, 34108157), 1964: (43127041, 27175754), 1968: (31271839, 31783783),
    1972: (29173222, 47168710), 1976: (40831881, 39148634), 1980: (35480115, 43903230), 1984: (37577352, 54455472),
    1988: (41809476, 48886597), 1992: (44909889, 39104550), 1996: (47401185, 39197469), 2000: (50999897, 50456002),
    2004: (59028444, 62040610), 2008: (69498516, 59948323), 2012: (65915795, 60933504), 2016: (65853514, 62984828),
    2020: (81283501, 74223975), 2024: (75017613, 77302580),
}
DEMOCRAT_IN_OFFICE = {1860, 1888, 1896, 1916, 1920, 1936, 1940, 1944, 1948, 1952, 1964, 1968, 1980, 1996, 2000, 2012, 2016, 2024}
SHARE = {y: 100 * (d if y in DEMOCRAT_IN_OFFICE else r) / (d + r) for y, (d, r) in VOTES.items()}

# Keys that went against the party in office, of 13.
KEYS_AGAINST = dict(zip(range(1860, 2025, 4), [
    7, 3, 2, 3, 9, 4, 7, 5, 6, 8, 3, 0, 3, 6, 3, 8, 4, 3, 8, 1, 2, 2, 5, 8, 1, 9, 3, 8, 4, 8, 8, 2, 3, 6, 5, 5, 4, 9, 3, 6, 7, 4]))

# PollyVote's table of past elections: its forecast, from V = 25.4 + 54.5 x support on the most important issue. The table
# rounds the support to a whole percent, so the unrounded support is worked back from the forecast.
BIG_ISSUE_TABLE = {1972: 58.8, 1976: 49.5, 1980: 45.1, 1984: 54.5, 1988: 52.5, 1992: 44.7, 1996: 55.7, 2000: 55.3, 2004: 52.0,
                   2008: 48.6, 2012: 51.7, 2016: 51.9, 2020: 48.1}
BIG_ISSUE = {y: (f - 25.4) / 54.5 for y, f in BIG_ISSUE_TABLE.items()}

# Issue-handling and leadership scores on Election Eve.
ISSUES_LEADERS = {1972: (61.6, 66.7), 1976: (46.7, 53.8), 1980: (42.3, 43.0), 1984: (55.3, 71.2), 1988: (56.4, 51.2), 1992: (40.2, 56.6),
                  1996: (60.0, 54.3), 2000: (52.6, 49.5), 2004: (51.2, 57.0), 2008: (44.1, 47.3), 2012: (51.9, 52.2)}

# How well the model fits the elections from 1972 to 2020 with the polls of each day: R2, table 2 of Graefe (2025).
ISSUES_LEADERS_R2 = {"Election Eve": 0.965, "100 days out": 0.335}

PUBLISHED = {
    "Issues and Leaders": {2012: 51.3, 2016: 52.1, 2020: 48.6, 2024: 49.8},
    "Big-issue model": {2012: 51.4, 2024: 50.29},
    "Time for Change": {2008: 45.7, 2012: 50.6, 2016: 48.6, 2024: 51.3},
    "Political Economy model": {2008: 49.9, 2012: 48.2, 2016: 51.0, 2020: 43.3, 2024: 48.1},
    "13 keys as a vote share": {},
    "Vote equation": {2008: 48.1, 2012: 49.0, 2016: 44.0, 2020: 52.1, 2024: 49.5},
}
# The two-model average: the second column of the Method page's table "The Nowcast's miss on the national vote", from
# backtest_2008_2024.py. Back-tests for 2008 to 2016, the average of the two published forecasts for 2020 and 2024. It adds
# up the 50 states. Scored on the official national vote, as the other models are, it gives the same two averages.
SITE = {2008: 0.4, 2012: 0.1, 2016: 0.3, 2020: 2.5, 2024: 0.7}
SITE_BACKTESTS = {2008, 2012, 2016}


def fit(inputs, years):
    """Least squares of the share won by the party in office on the inputs, over the years given."""
    X = np.array([[1.0, *np.atleast_1d(inputs[y])] for y in years])
    return np.linalg.lstsq(X, np.array([SHARE[y] for y in years]), rcond=None)[0]


def rerun(inputs, year):
    """The model's forecast for a year when it is fitted on the elections before that year only."""
    b = fit(inputs, [y for y in inputs if y < year])
    return float(b @ np.array([1.0, *np.atleast_1d(inputs[year])]))


def table():
    """Rows of (model, {year: miss}, years that are back-tests)."""
    favor = {y: 13 - n for y, n in KEYS_AGAINST.items()}
    inputs = {"Issues and Leaders": ISSUES_LEADERS, "Big-issue model": BIG_ISSUE, "13 keys as a vote share": favor}
    rows = [("The Nowcast", dict(SITE), set(SITE_BACKTESTS))]
    for name, given in PUBLISHED.items():
        forecast, reruns = dict(given), set()
        for y in YEARS:
            if y not in forecast and name in inputs and y in inputs[name]:
                forecast[y] = rerun(inputs[name], y)
                reruns.add(y)
        rows.append((name, {y: abs(forecast[y] - SHARE[y]) for y in YEARS if y in forecast}, reruns))
    rows.append(("50–50 every time", {y: abs(50 - SHARE[y]) for y in YEARS}, set()))
    mean = lambda m, years: float(np.mean([m[y] for y in years])) if all(y in m for y in years) else None  # noqa: E731
    out = [(n, m, r, mean(m, YEARS), mean(m, [y for y in YEARS if y != 2020]), mean(m, [2020, 2024])) for n, m, r in rows]
    return sorted(out, key=lambda row: (row[3] is None, row[3] or 0))           # by the average over all five


def cells(row):
    """A row as the page prints it."""
    _, miss, reruns, five, four, _ = row
    number = lambda x: "—" if x is None else f"{x:.1f}"  # noqa: E731
    return [number(miss.get(y)) + ("*" if y in reruns else "") for y in YEARS] + [number(five), number(four)]


def text(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def body(page, start):
    """The rows of the first table after a mark in the page's text: [(first cell, [the other cells])]."""
    found = re.search(re.escape(start) + r".*?<tbody>(.*?)</tbody>", page, re.S)
    if not found:
        sys.exit(f"FAIL: not on the Method page: {start}")
    return [(text(re.sub(r"<span>.*?</span>", "", re.search(r"<th[^>]*>(.*?)</th>", row, re.S).group(1))),
             [text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)])
            for row in re.findall(r"<tr[^>]*>(.*?)</tr>", found.group(1), re.S)]


def check_page(rows):
    page = open(os.path.join(HERE, "..", "docs", "index.html"), encoding="utf-8").read()
    record = dict(body(page, "<caption>The Nowcast's miss on the national vote, in points</caption>"))
    if any(record[str(y)][1] != f"{SITE[y]:.1f}" for y in YEARS):
        sys.exit("FAIL: the Nowcast's row is not the second column of the track record")
    shown, wanted = body(page, 'id="others-table"'), [(row[0], cells(row)) for row in rows]
    if shown != wanted:
        for a, b in zip(shown, wanted):
            if a != b:
                print("page  ", a, "\nscript", b)
        sys.exit("FAIL: the Method page's comparison table and this script disagree")
    print("The Method page's table matches.")


def main():
    keys = fit({y: 13 - n for y, n in KEYS_AGAINST.items()}, range(1860, 2005, 4))
    assert round(keys[0], 1) == 37.3 and round(keys[1], 1) == 1.8, keys               # Armstrong and Cuzan: 37.3 + 1.8 per key
    leaders = fit(ISSUES_LEADERS, ISSUES_LEADERS)
    assert abs(leaders[0] - 9.6) < 0.15 and abs(leaders[1] - 0.5) < 0.02, leaders      # Graefe (2016): 9.6, and 0.5 for issues
    printed = [61, 44, 36, 53, 50, 36, 56, 55, 49, 43, 48, 49, 42]
    assert all(abs(100 * s - p) < 0.65 for s, p in zip(BIG_ISSUE.values(), printed))    # PollyVote's rounded support

    rows = table()
    print("Miss on the national two-party vote, in points (* back-test)")
    print(f"{'':26}" + "".join(f"{y:>7}" for y in YEARS) + "   all five   without 2020   2020 and 2024 only")
    for row in rows:
        c = cells(row)
        last = "—" if row[5] is None else f"{row[5]:.1f}"
        print(f"{row[0]:26}" + "".join(f"{x:>7}" for x in c[:5]) + f"{c[5]:>11}{c[6]:>15}{last:>21}")
    spread = np.var([SHARE[y] for y in range(1972, 2021, 4)])
    early = {day: float(np.sqrt((1 - r2) * spread)) for day, r2 in ISSUES_LEADERS_R2.items()}
    print("Issues and Leaders, typical miss of its fit over 1972 to 2020: " + ", ".join(f"{d} {m:.1f}" for d, m in early.items()))
    if "--check" in sys.argv:
        check_page(rows)


if __name__ == "__main__":
    main()
