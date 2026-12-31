// The state pages' breakdown (docs/breakdown.js), on the Nowcast as it stands: in every state and district the parts add
// up to the Nowcast's own number, the levers really do bring it to 50%, and the counts of simulated elections hold
// together. Also with an author's published forecast standing in for one half or both, and without head-to-head polls.
// Usage: node pipeline/tests/test_breakdown.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const DOCS = path.join(__dirname, '..', '..', 'docs');
const TP = require(path.join(DOCS, 'combine.js'));
const B = require(path.join(DOCS, 'breakdown.js'));

const text = fs.readFileSync(path.join(DOCS, 'nowcast.js'), 'utf8');
const N = JSON.parse(text.slice(text.indexOf('{'), text.lastIndexOf('}') + 1));
const copy = o => JSON.parse(JSON.stringify(o));
const near = (a, b, tol, what) => assert(Math.abs(a - b) <= tol, `${what}: ${a} against ${b}`);
const picks = Object.fromEntries([['dp', 'dem', 'president'], ['dv', 'dem', 'vp'], ['rp', 'rep', 'president'], ['rv', 'rep', 'vp']]
  .map(([k, side, role]) => { const p = ((N.tickets || {})[side] || {})[role]; return [k, p && p.name ? p : null]; }));

// The state rows as the site reads them, made again for changed inputs. They are the run's own rows: with no head-to-head
// polls there is no long-range half, and a row then has the one number and nothing for either model.
function rerun(M) {
  const r = TP.run(M, picks, { n: 40 });
  M.states = r.combined.states.map(s => ({ ...s }));
  return M;
}
function adds(M, what) {
  let seen = 0;
  M.states.forEach(s => {
    const x = B.explain(M, s.abbr, picks);
    x.parts.forEach(p => assert(Number.isFinite(p.effect), `${what}, ${s.abbr}: the effect of ${p.k} is ${p.effect}`));
    near(x.start + x.parts.reduce((a, p) => a + p.effect, 0), s.demShare, 1e-6, `${what}, ${s.abbr}: the parts against the Nowcast`);
    const shown = B.tenths(x.total, [x.start, ...x.parts.map(p => p.effect)]);
    near(shown.reduce((a, b) => a + b, 0), Math.round(x.total * 10) / 10, 1e-9, `${what}, ${s.abbr}: the figures as printed`);
    [x.start, ...x.parts.map(p => p.effect)].forEach((v, i) => near(shown[i], v, 0.1 + 1e-9, `${what}, ${s.abbr}: a rounded part`));
    seen++;
  });
  return seen;
}

// 1. As the site stands (whatever halves it has today).
const both = N.published && N.published.enns && N.published.desart;
if (!both) console.log(`  the parts add up to the Nowcast's number in ${adds(N, 'today')} states and districts`);

// 2. The levers: put in the approval, or the polls, that explain() names, run the models again, and the state is even.
if (!N.published) {
  const M = rerun(copy(N));
  ['PA', 'AZ', 'OH', 'NE2', 'ME2', 'VA'].forEach(a => B.explain(M, a, picks).levers.forEach(l => {
    const K = copy(M);
    if (l.k === 'approval') K.scenario.states.forEach(s => { s.approve += l.need - l.now; });
    else K.h2h.polls.forEach(p => { p.share += l.need - l.now; });
    near(rerun(K).states.find(s => s.abbr === a).demShare, 50, 1e-6, `${a} with ${l.k} moved to ${l.need.toFixed(1)}`);
  }));
  console.log('  moving approval or the polls to the level named brings the state to 50%');

  // 3. An author's published forecast in place of one half, then both; and a day with no head-to-head polls.
  const held = shift => ({ published: '2027-11-14', short: 'Test', states: Object.fromEntries(M.states.filter(s => s.abbr.length === 2).map(s => [s.abbr, 45 + shift + (s.demShare - 45) * 0.9])) });
  [['desart'], ['enns']].forEach(k => { const K = copy(M); K.published = { [k]: held(1) }; adds(rerun(K), `${k} published`); });
  const P = copy(M); P.published = { desart: held(1), enns: held(-1) }; rerun(P);
  assert.deepStrictEqual(B.explain(P, 'PA', picks).parts, [], 'nothing to take apart once both are published');
  const Q = copy(M); Q.h2h.polls = []; adds(rerun(Q), 'no head-to-head polls');
  assert.deepStrictEqual(B.explain(Q, 'PA', picks).levers.map(l => l.k), ['approval'], 'no polls, no polls lever');
  Q.published = { enns: held(-1) }; rerun(Q);
  assert.deepStrictEqual(B.explain(Q, 'PA', picks).parts, [], 'nothing to take apart when a published forecast is all there is');
  console.log('  they still add up with one half published, and with no head-to-head polls; with both published there are no parts');
}

// 4. The counts of simulated elections.
const run = TP.run(N, picks, { n: 1500, parts: false, keep: 10500 }), C = B.count(run), D = run.combined.draws;
assert.strictEqual(D.n, 10500);
const ties = [...D.ev.slice(0, D.n)].filter(e => e === 269).length / D.n, demWin = [...D.ev.slice(0, D.n)].filter(e => e >= 270).length / D.n;
near(Object.values(C).reduce((a, c) => a + c.decides, 0), 1 - ties, 1e-9, 'one state decides each election that is not tied');
run.combined.states.forEach(s => {
  const c = C[s.abbr];
  near(c.dem, s.pDem, 1e-9, `${s.abbr}: how often the Democrat wins it`);
  // Wins with the state and wins without it make up all the Democrat's wins.
  const without = c.dem < 1 ? 1 - (c.repWinsWithIt === null ? 0 : c.repWinsWithIt) : 0;
  const total = c.dem * (c.demWinsWithIt === null ? 0 : c.demWinsWithIt) + (1 - c.dem) * without;
  assert(total >= demWin - 1e-9 && total <= demWin + ties + 1e-9, `${s.abbr}: wins with and without it, ${total} against ${demWin}`);
  const r = B.range(run, s.abbr);
  assert(r[0] < s.demShare + 0.5 && r[1] > s.demShare - 0.5 && r[1] - r[0] > 5 && r[1] - r[0] < 20, `${s.abbr}: range ${r}`);
});
console.log('  the simulated elections are counted whole: one deciding state each, and wins with and without a state make up all wins');
console.log('test_breakdown: all passed');
