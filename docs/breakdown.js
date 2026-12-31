/*
 * What is behind one state's number, for the state pages. Nothing here changes the Nowcast: it takes the two models'
 * own equations (engine.js, combine.js) apart for one state, and counts the simulated elections that state goes with.
 *
 *   explain(N, abbr, picks)   the state's expected vote as a starting point plus the effect of each input, and how far
 *                             approval or the polls would have to go to bring it to 50%
 *   count(run)                for every state, how often winning it goes with winning the election, and how often it is
 *                             the state that decides it. run: a TP.run result made with `keep`
 *   range(run, abbr)          the middle 90% of a state's simulated votes
 *
 * Tested by pipeline/tests/test_breakdown.js: the parts add up to the Nowcast's own number in every state.
 */
(function (root) {
  const SPASE = root.SPASE || require(require('path').join(__dirname, 'engine.js'));
  const TP = root.TP || require(require('path').join(__dirname, 'combine.js'));
  const EVEN_POLLS = 50;   // head-to-head polls that favor nobody; approval's own neutral level is N.scenario.constant

  /*
   * Both models are sums, so a state's number comes apart exactly. Each input is measured from the level at which it
   * favors neither party: approval at the model's own baseline, an economy that is not growing, polls at 50-50, no
   * candidate's home state. What is left with every input there is the starting point: how the state voted last time.
   * Each model has half the weight, so each effect is half of what it is in its model.
   *
   * A half that is an author's own published forecast has no inputs to take apart: it is one part, measured from the
   * other half's starting point. With nothing but published forecasts in it there is nothing to take apart, and parts is empty.
   */
  function explain(N, abbr, picks = {}) {
    const S = N.scenario, c = SPASE.coef, d = TP.DESART, P = N.published || {};
    const district = (S.districts || []).find(x => x.abbr === abbr) || null, whole = district ? district.parent : abbr;
    const st = S.states.find(x => x.abbr === whole), row = N.states.find(x => x.abbr === abbr), base = N.states.find(x => x.abbr === whole);
    if (!st || !row || !base) return null;
    const info = TP.run(N, picks, { n: 1, parts: false }).info;   // the vice-president adjustment and the polls in use
    const pubE = !!(P.enns && P.enns.states), pubD = !!(P.desart && P.desart.states), hasD = base.desart != null;
    const wE = hasD ? 0.5 : 1, wD = 1 - wE, offset = district ? district.offset : 0;
    const enns = hasD ? base.enns : base.demShare;   // without head-to-head polls that model is the whole Nowcast, and a row has one number
    const out = { abbr, whole, total: row.demShare, offset, start: null, parts: [], levers: [], info };
    if (pubE && (pubD || !hasD)) return out;

    const approval = st.approve + info.vpShift, econ = S.econVariants[Math.floor(S.econVariants.length / 2)][whole];
    const E0 = c('constant') + c('lagDev') * st.lagDev, eA = c('approval') * S.sign * (approval - S.constant), eE = c('econ') * econ;
    const polls = info.polls ? info.polls.avg : null, terms = (N.h2h && N.h2h.terms) || 0;
    const D0 = d.constant + d.prior * st.prior + d.polls * EVEN_POLLS + d.terms * terms, dP = polls == null ? 0 : d.polls * (polls - EVEN_POLLS);
    const add = (k, effect, value) => out.parts.push({ k, effect, value });

    out.start = offset + (pubE ? D0 : pubD ? E0 : wE * E0 + (hasD ? wD * D0 : 0));
    let home = 0;
    if (!pubE) {
      add('approval', wE * eA, approval);
      add('economy', wE * eE, S.sign * econ);   // in the state's own terms again: above zero is growth
      home += wE * (enns - E0 - eA - eE);
    }
    if (hasD && !pubD) { add('polls', wD * dP, polls); home += wD * (base.desart - D0 - dP); }
    add('home', home, null);
    if (pubE) add('published-enns', wE * (enns - D0), enns);
    if (pubD) add('published-desart', wD * (base.desart - E0), base.desart);

    // How far one input would have to go, with everything else as it is, to bring the expected vote to 50%.
    const gap = 50 - out.total, frozen = !!(N.desart_final && N.desart_final.frozen);
    if (!pubE) out.levers.push({ k: 'approval', now: approval, need: approval + gap / (wE * c('approval') * S.sign), perTen: Math.abs(10 * wE * c('approval')) });
    if (hasD && !pubD && !frozen && polls != null) out.levers.push({ k: 'polls', now: polls, need: polls + gap / (wD * d.polls), perTen: 10 * wD * d.polls });
    return out;
  }

  // Figures to one decimal that still add up to the total as printed: each is rounded down, and the tenths left over go
  // to the ones that lost the most.
  function tenths(total, values) {
    const t = values.map(v => v * 10), f = t.map(Math.floor);
    let left = Math.round(total * 10) - f.reduce((a, b) => a + b, 0);
    const order = t.map((v, i) => [v - f[i], i]).sort((a, b) => b[0] - a[0]);
    for (let k = 0; left > 0 && order.length; k = (k + 1) % order.length, left--) f[order[k][1]]++;
    for (let k = order.length - 1; left < 0 && order.length; k = (k + order.length - 1) % order.length, left++) f[order[k][1]]--;
    return f.map(v => v / 10);
  }

  // Shares are kept in hundredths of a point; a state is the Democrat's above 5000 (engine.js).
  function count(run) {
    const D = run.combined.draws, U = D.units, n = U.length, evs = U.map(a => run.combined.states.find(s => s.abbr === a).ev);
    const dem = new Float64Array(n), demBoth = new Float64Array(n), repBoth = new Float64Array(n), decides = new Float64Array(n);
    const order = U.map((_, i) => i);
    for (let i = 0; i < D.n; i++) {
      const o = i * n, demWin = D.ev[i] >= 270, repWin = 538 - D.ev[i] >= 270;
      for (let u = 0; u < n; u++) {
        if (D.shares[o + u] > 5000) { dem[u]++; if (demWin) demBoth[u]++; } else if (repWin) repBoth[u]++;
      }
      if (!demWin && !repWin) continue;   // 269 to 269: no state decides it
      // The state that takes the winner past 270, counting from the winner's safest state.
      const side = demWin ? -1 : 1;
      order.sort((a, b) => side * (D.shares[o + a] - D.shares[o + b]));
      for (let k = 0, sum = 0; k < n; k++) { sum += evs[order[k]]; if (sum >= 270) { decides[order[k]]++; break; } }
    }
    const out = {};
    U.forEach((a, u) => {
      const rep = D.n - dem[u];
      out[a] = { n: D.n, dem: dem[u] / D.n, demWinsWithIt: dem[u] ? demBoth[u] / dem[u] : null, repWinsWithIt: rep ? repBoth[u] / rep : null, decides: decides[u] / D.n };
    });
    return out;
  }
  function range(run, abbr) {
    const D = run.combined.draws, u = D.units.indexOf(abbr), n = D.units.length;
    if (u < 0) return null;
    const x = new Int16Array(D.n);
    for (let i = 0; i < D.n; i++) x[i] = D.shares[i * n + u];
    x.sort();
    const at = q => x[Math.min(D.n - 1, Math.max(0, Math.round(q * (D.n - 1))))] / 100;
    return [at(0.05), at(0.95)];
  }

  const api = { explain, tenths, count, range };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.BREAKDOWN = api;
})(typeof window !== 'undefined' ? window : globalThis);
