"""Reproduces the Method page's check of midterms: does a state's midterm result tell you anything about its next
presidential vote, beyond what the last presidential vote already tells you?

Uses FiveThirtyEight's compiled official results (not stored in this repository):
  git clone https://github.com/fivethirtyeight/election-results FOLDER
Then:  python pipeline/midterms.py FOLDER        (standard library only)

The six midterms from 2002 to 2022, each with the presidential race two years before and two years after it, in
the 50 states. All shares are Democratic shares of the two-party vote.

  president   each state's statewide result; national = the 50 states added up by votes
  House       each state's mean over its districts of each district's two-party share. A seat no Republican ran for
              counts as 75% Democratic, a seat no Democrat ran for as 25% (Gelman and King's rule for uncontested
              seats). Louisiana is read from its November all-party election. National = the mean of all districts.
  statewide   each Senate and governor race in a midterm with a Democrat and a Republican on the ballot
A candidate's votes on more than one ballot line (New York's fusion lines) are added together; a candidate counts as
Democratic or Republican by the larger of the two lines. Special elections to the House are left out.

What it prints
  1. Carry-over: each state's midterm swing (its House share minus the nation's, in the midterm, minus the same in
     the presidential year before) against its presidential swing (its presidential share minus the nation's, after
     the midterm, minus the same before). Both are centred within each midterm year. The slope is the share of a
     midterm swing that shows up in the next presidential vote.
  2. Whether that helps: each state's next presidential lean forecast as its last presidential lean, alone and plus
     slope x midterm swing, the slope fitted on the other five midterms; root mean square error over the six.
  3. Midterm sweeps against the last presidential vote: a state that voted one way for president, then elected the
     other party in every Senate and governor race held there in the next midterm. How many then voted that way for
     president two years later, and how close those states had been the time before.
  4. The national House vote in each midterm against the next presidential popular vote.
"""
import collections, csv, math, os, statistics as st, sys

STATES = ['AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'FL', 'GA', 'HI', 'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA',
          'ME', 'MD', 'MA', 'MI', 'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ', 'NM', 'NY', 'NC', 'ND', 'OH', 'OK',
          'OR', 'PA', 'RI', 'SC', 'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'WA', 'WV', 'WI', 'WY']
MIDTERMS = [2002, 2006, 2010, 2014, 2018, 2022]


def read(folder, name):
    with open(os.path.join(folder, name), encoding='utf-8', errors='replace') as f:
        return list(csv.DictReader(f))


def two_sides(race):
    """Democratic and Republican votes in one race, adding each candidate's ballot lines together.
    Returns (dem, rep, a Democrat ran, a Republican ran); a candidate listed as unopposed with no count still ran."""
    cands = collections.defaultdict(lambda: {'DEM': 0.0, 'REP': 0.0, 'other': 0.0, 'unopposed': None})
    for r in race:
        c = cands[r['candidate_id'] or ('row', r['id'])]
        line = r['ballot_party'] if r['ballot_party'] in ('DEM', 'REP') else 'other'
        c[line] += float(r['votes']) if r['votes'] else 0.0
        if r['unopposed'] == 'true' and r['ballot_party'] in ('DEM', 'REP'):
            c['unopposed'] = r['ballot_party']
    dem = rep = 0.0
    ran = {'DEM': False, 'REP': False}
    for c in cands.values():
        if c['DEM'] == 0 and c['REP'] == 0:
            if c['unopposed']:
                ran[c['unopposed']] = True
            continue
        if c['DEM'] >= c['REP']:
            dem += c['DEM'] + c['REP'] + c['other']; ran['DEM'] = True
        else:
            rep += c['DEM'] + c['REP'] + c['other']; ran['REP'] = True
    return dem, rep, ran['DEM'], ran['REP']


def races(rows, keep):
    out = collections.defaultdict(list)
    for r in rows:
        if r['state_abbrev'] in STATES and keep(r):
            out[(int(r['cycle']), r['state_abbrev'], r['race_id'])].append(r)
    return out


def main(folder):
    # ------------------------------------------------------------------ president
    P = {}
    by_state = collections.defaultdict(dict)
    for (y, s, rid), race in races(read(folder, 'election_results_presidential.csv'),
                                   lambda r: r['stage'] == 'general' and r['special'] != 'true').items():
        d, rp, _, _ = two_sides(race)
        by_state[y][s] = (d, rp)
    for y, st_ in by_state.items():
        if len(st_) == 50:
            nat = sum(d for d, rp in st_.values()) / sum(d + rp for d, rp in st_.values())
            P[y] = {'nat': 100 * nat, 'st': {s: 100 * d / (d + rp) for s, (d, rp) in st_.items()}}

    # ------------------------------------------------------------------ House
    def house_keep(r):
        y = int(r['cycle'])
        if r['special'] == 'true' or y % 2 or y < 2000:
            return False
        if r['state_abbrev'] == 'LA':
            return r['stage'] == 'jungle primary' or (r['stage'] == 'general' and y in (2008, 2010))
        return r['stage'] == 'general'
    seats = collections.defaultdict(lambda: collections.defaultdict(list))
    for (y, s, rid), race in races(read(folder, 'election_results_house.csv'), house_keep).items():
        d, rp, ran_d, ran_r = two_sides(race)
        if d > 0 and rp > 0:
            seats[y][s].append(100 * d / (d + rp))
        elif ran_d and not ran_r:
            seats[y][s].append(75.0)
        elif ran_r and not ran_d:
            seats[y][s].append(25.0)
    H = {}
    for y, st_ in seats.items():
        allseats = [v for vs in st_.values() for v in vs]
        H[y] = {'nat': st.mean(allseats), 'st': {s: st.mean(vs) for s, vs in st_.items()}}

    # ------------------------------------------------------------------ Senate and governor, midterms
    statewide = collections.defaultdict(list)          # (year, state) -> [(winner, share)]
    for name in ('election_results_senate.csv', 'election_results_gubernatorial.csv'):
        keep = lambda r: int(r['cycle']) in MIDTERMS and (r['stage'] == 'general' or (r['stage'] == 'jungle primary' and r['state_abbrev'] == 'LA'))
        for (y, s, rid), race in races(read(folder, name), keep).items():
            d, rp, _, _ = two_sides(race)
            if d > 0 and rp > 0:
                statewide[(y, s)].append(('D' if d > rp else 'R', 100 * d / (d + rp)))

    PL = lambda y, s: P[y]['st'][s] - P[y]['nat']
    HL = lambda y, s: H[y]['st'][s] - H[y]['nat']

    def centred(d):
        m = st.mean(d.values())
        return {k: v - m for k, v in d.items()}

    swing, after = {}, {}
    for M in MIDTERMS:
        swing[M] = centred({s: HL(M, s) - HL(M - 2, s) for s in STATES})
        after[M] = centred({s: PL(M + 2, s) - PL(M - 2, s) for s in STATES})

    def slope(Ms, weight=None):
        num = sum((weight or {}).get(s, 1) * swing[M][s] * after[M][s] for M in Ms for s in STATES)
        den = sum((weight or {}).get(s, 1) * swing[M][s] ** 2 for M in Ms for s in STATES)
        return num / den

    xs = [swing[M][s] for M in MIDTERMS for s in STATES]; ys = [after[M][s] for M in MIDTERMS for s in STATES]
    r = st.correlation(xs, ys)
    b = slope(MIDTERMS)
    districts = {s: len(seats[2022][s]) for s in STATES}
    print('1. Carry-over, 300 state results')
    print(f'   share of a midterm swing that shows up in the next presidential vote: {b:.2f} '
          f'(weighted by House seats {slope(MIDTERMS, districts):.2f}); correlation {r:.2f}')
    print('   by midterm:', {M: round(slope([M]), 2) for M in MIDTERMS})

    base_sq, with_sq = [], []
    for M in MIDTERMS:
        b_other = slope([m for m in MIDTERMS if m != M])
        base_sq += [after[M][s] ** 2 for s in STATES]
        with_sq += [(after[M][s] - b_other * swing[M][s]) ** 2 for s in STATES]
    print('2. Placing states in the next presidential race (root mean square error, points)')
    print(f'   last presidential map alone {math.sqrt(st.mean(base_sq)):.2f} | with the midterm swing added {math.sqrt(st.mean(with_sq)):.2f}')

    sweeps = []
    for (y, s), won in sorted(statewide.items()):
        before = P[y - 2]['st'][s]
        parties = {w for w, _ in won}
        if len(parties) == 1 and parties != {'D' if before > 50 else 'R'}:
            party = parties.pop()
            later = P[y + 2]['st'][s]
            sweeps.append((y, s, party, before, later, ('D' if later > 50 else 'R') == party))
    kept = [x for x in sweeps if x[5]]
    print('3. Midterm sweeps against the last presidential vote')
    print(f'   {len(sweeps)} sweeps; the state then voted that way for president in {len(kept)}')
    print(f'   how far from 50-50 those {len(kept)} had been the time before: at most {max(abs(x[3] - 50) for x in kept):.1f} points')
    far = [x for x in sweeps if abs(x[3] - 50) > max(abs(k[3] - 50) for k in kept)]
    print(f'   sweeps in states farther from 50-50 than that: {len(far)}, of which voted that way for president: {sum(x[5] for x in far)}')
    for y, s, party, before, later, k in sweeps:
        print(f'     {y} {s} swept by {party}: {y - 2} {before:.1f} -> {y + 2} {later:.1f} {"(followed through)" if k else ""}')

    gen = collections.defaultdict(dict)
    for row in read(folder, 'election_results_generichouse.csv'):
        if row['stage'] == 'general' and row['state_abbrev'] == '' and row['ballot_party'] in ('DEM', 'REP'):
            gen[int(row['cycle'])][row['ballot_party']] = float(row['votes'])
    same = 0
    print('4. National House vote at the midterm, and the next presidential popular vote')
    for M in MIDTERMS:
        hv = 100 * gen[M]['DEM'] / (gen[M]['DEM'] + gen[M]['REP'])
        same += (hv > 50) == (P[M + 2]['nat'] > 50)
        print(f'   {M}: House {hv:.1f} -> {M + 2} president {P[M + 2]["nat"]:.1f}')
    print(f'   the midterm House vote winner won the next presidential popular vote {same} times in {len(MIDTERMS)}')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
