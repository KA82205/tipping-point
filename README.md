# Tipping Point

**Live site: https://ka82205.github.io/tipping-point/** (checked every hour, updated when a poll or a figure is new)

A personal, non-commercial forecast of the 2028 US presidential election. It runs two published
models state by state and averages them half and half, a method called the
**Equal-Weight Average of State Estimates (EASE)**:

- the **State Presidential Approval/State Economy Model** (Enns, Colner, Kumar & Lagodny,
  *PS: Political Science & Politics*, 2024, doi:10.1017/S1049096524000994, CC BY-NC 4.0), and
- the **Long-Range State-Level Forecast Model** (DeSart, *PS: Political Science & Politics*, 2025,
  doi:10.1017/S1049096524000805).

Until the final forecast the site shows a daily **Nowcast**: what the two models say on the data each
would use today. The site's Method page documents every equation, test and departure from the papers.

## Layout

- `docs/` is the website (plain HTML/CSS/JS, no build step). `docs/engine.js` is the approval and
  fundamentals model and the simulation; `docs/combine.js` adds the long-range model and averages
  the two. The same code runs in the update and in the browser. `docs/breakdown.js` takes a state's
  number apart for the state pages; it changes nothing in the Nowcast.
- `pipeline/` fetches the data, builds the model inputs, runs both models and writes
  `docs/nowcast.js` and `docs/history.js`. It also keeps a daily record in `pipeline/log/` and every
  Nowcast that differed from the one before it in `docs/record/` (see below).
  `pipeline/published/` holds the authors' own 2028 forecasts once they are out and have been put in.
- `.github/workflows/update.yml` runs the pipeline every hour and on every push. When an input has
  changed it commits the new data and deploys `docs/` to GitHub Pages; when nothing has, it stops
  before the models are run (see "When it runs").

The FRED key lives in a repository secret named `FRED_API_KEY`
(Settings → Secrets and variables → Actions), so it never appears in the public code.

## Dates

Days are US Eastern dates. Each model keeps its paper's own cutoff, judged by the day a poll was
conducted.

| When | What happens |
|---|---|
| Until November 7, 2027 | Long-range model: head-to-head polls conducted in the last 180 days |
| November 7, 2027 | Long-range model fixed on polls conducted in October 2027, as DeSart does (`pipeline/frozen/desart_2028.json`). When DeSart publishes his own 2028 forecast, his state forecasts replace this run |
| Until June 1, 2028 | Approval model: approval polls from the last 60 days, pooled as the paper pools its window, latest economic month |
| June 2028 | Approval model switches to polls conducted June 1 to July 30, 2028, once two of the paper's surveys have a poll in that window; economy through June |
| August 6, 2028 | The site's own runs are frozen (`pipeline/frozen/forecast_2028.json`, `docs/forecast.js`) and the updates stop. The forecast is posted with whatever the authors have published by then |

**The final forecast is the authors' own** (set November 20, 2026). It will be the average of the two
forecasts the authors themselves publish for 2028: DeSart's, about a year before the election, and
Enns and colleagues', about 100 days before it. The site's own runs of the two models are for the
Nowcast. They stand in for a published forecast until it is out, or if it never is, and are marked
as stand-ins. Both models are refitted with the 2024 results, as their authors refit before each
forecast. If an author revises the model itself, the site's run switches to the revised version and
says so on the Method page.

### When the authors publish

1. **DeSart publishes his 2028 forecast (expected November 2027).** His state forecasts replace the
   site's own run of his model as the long-range half and stay fixed. From then on the Nowcast is the
   average of his published forecasts and the site's run of the approval model, so it moves
   only with approval and the economy.
2. **Enns and colleagues publish theirs (expected late July 2028).** Their state forecasts replace the
   site's own run of their model. The forecast is then final: the average of the two published
   forecasts, state by state, fixed until the election. The chance of winning comes from the site's
   simulation around those averaged state forecasts, as on the Archive's 2020 page.
3. **August 6, 2028, whatever has been published.** The site's own runs are frozen and the daily
   update stops. A forecast that is not out yet is stood in for by the site's own run, marked as a
   stand-in, and replaced if it comes out later. The approval model's stand-in uses state economies
   through June 2028, whose figures usually reach FRED about July 23: if they are not out on August 6,
   the posting waits for them, checking every hour, for up to a week (`election.economy_wait_days`),
   then goes ahead with what there is and says which month it used.
4. **After the election.** The final forecast is scored against the official results and added to
   the Archive and the track record. The daily record (below) also allows a comparison of the
   authors' forecasts with the site's own runs.

**Putting a published forecast in.** The numbers have to be read from the authors' table, data file
or chart by hand. The rest is one command and one commit:

```
python pipeline/put_in.py desart his_table.csv --published 2027-11-14 --url https://...
python pipeline/put_in.py enns their_table.csv --published 2028-07-29 --url https://...
```

The table has one row per state: the state, by name or two letters, and the Democratic share of the
two-party vote (`--values rep` or `--values margin` if it gives the Republican share or the
Democratic lead; `--dem-column` and `--rep-column` if it gives each party's share of all votes). The
command checks that all 50 states are there and that the numbers follow the 2024 results as a state
forecast must, shows how they sit against the site's own run, and writes
`pipeline/published/desart_2028.json` or `enns_2028.json`. Commit that file. From the next run:

- that half of every state's number is the published forecast, held at its published value
  (`docs/combine.js`), and the site says so wherever it names the models;
- the site's own run of the model is still computed and goes on into the daily record, in the
  `site_run` columns;
- the District of Columbia and any state the authors leave out keep the site's own number, and
  Maine's and Nebraska's districts follow their state.

Deleting the file takes the forecast out again. A forecast put in after August 6, 2028 still replaces
the stand-in for it: the next run redoes the posted forecast from the inputs frozen that day
(`pipeline/frozen/nowcast_2028.json`). Tried on the two forecasts the authors published for 2024, this
gives the Archive's 2024 figures (`pipeline/tests/test_uncertainty.js`).

## When it runs

The pipeline is started every hour. Each run reads the poll feeds and builds the models' inputs, then
compares a fingerprint of those inputs, the settings and the code with the fingerprint of the run
that made the published Nowcast (`pipeline/cache/fingerprint.json`). The time a run was made is not
part of the fingerprint.

- **Nothing new:** the run stops there. The models are not run again, nothing is saved and the site
  is not deployed.
- **Something new** (a poll in or out, a new month of state economies, a nominee, a setting, the
  code): both models are run, the data are saved and the site is deployed.
- **The first run of each day** always goes through, because the poll windows move with the day. So
  does a run started by hand or by a push, and every run on a day when something is to be fixed for
  good (the long-range model's polls on November 7, 2027, and for a week after if they could not be
  fixed that day; the final forecast from August 6, 2028 until it is posted).
- **A feed that cannot be read this hour** is not a change. Outside the day's first run the published
  Nowcast stands and the feed is tried again next hour, so a passing fault never moves the numbers.
  The day's first run uses the last good copy of that feed and says so on the page (see "When a
  source answers badly" below).
- **FRED** is read when a release of the state indexes could be out: on working days at 8, 9, 10 and
  11 in the morning, Eastern time, at 2 and 8 in the afternoon and evening of every day, and on the
  day's first run. Between those hours the last good read in `pipeline/cache/` is used. Each time
  FRED is read, so is the Philadelphia Fed's own file of the same indexes; when it runs to a later
  month (FRED copies it a few days late), its figures are used for every state until FRED catches up.
- **The cutoffs do not move.** The long-range model still takes only polls conducted in October 2027,
  fixed on November 7, 2027; the approval model's last run still takes polls conducted June 1 to
  July 30, 2028; and once the final forecast is posted nothing runs again. Checking more often
  changes how soon a poll inside a window is seen, not which polls count.

A failed scheduled run is tried again the next hour. It is marked as failed at 7 a.m., 1 p.m. and
7 p.m. Eastern only, so a fault that lasts is reported three times a day and a passing one not at all.

**"Every hour" is what is asked of GitHub, not what GitHub promises.** GitHub starts scheduled runs when it has
room. From November 20 to 25, 2026 the two daily starts asked for here began 6 to 12 hours late. A late run loses
nothing but time, since every run is complete in itself, but how often the checks really happen is GitHub's doing.
A run started from outside (the "Run workflow" button, or a call to GitHub's API by a clock somewhere else) starts
at once; "Run workflow" has a box to make the run as the hourly check does.

The Margin reads the Nowcast. If this repository has a secret named `DISPATCH_TOKEN` (a token allowed
to start workflows in the `the-margin` repository), The Margin is told as soon as a new Nowcast is
live; without it The Margin finds the change at its own next hourly check.

## When a source answers badly

A bad answer is never taken for news. Every source is checked before it is used, and only a read
that passes replaces the last good copy kept in `pipeline/cache/`. None of the checks touches an
answer that is in order.

- **Poll feeds** (VoteHub and PollResults approval, the 2028 polls, the vice president's ratings). A
  read is set aside when it fails, when a page is not in the feed's form, when the pages stop short
  of the count the feed gives or lead back to one already read, when nothing in it can be read as a
  poll, or when it holds fewer than nine in ten of the polls in the last good copy. The copy stands in,
  the Nowcast names the source (`approval.stale`, `h2h.stale`, `vp.stale`), and `docs/live.js` carries
  the same marks. A feed that goes on answering with fewer polls for a week is taken at its word.
- **Single polls.** An entry with a share below 0 or above 100, shares that add to more than 102, or
  a sample size that is negative or beyond a million is left out and named in the run's log; so is an
  approval entry that names nobody or somebody other than the president. A head-to-head question
  counts only if it is a national question of this election put to the whole sample.
- **State indexes.** A series must have the form of one (months in order, every index above zero),
  may not lose a month the last good read has, and may not move more than 20% in a month unless the
  states as a group do (the limits come from every month of all fifty indexes since 1979). A read
  held back for either of the last two that still reads the same a week later is taken at its word.
  If the states' series end in different months, every state is judged through the earliest of them.
- **Wikipedia.** The last reading is kept in `pipeline/cache/wikipedia.json`. A home state read
  before is kept on a day the article cannot be read; the tickets are kept through such a day, and
  for three days if the page stops naming a nominee without naming another.
- **Files kept by hand.** The copy of Civiqs's state figures is marked on the site once it is more
  than 60 days old. A published forecast's file that cannot be read stops the run (it is not taken
  for a forecast that was removed); one that reads but is not a usable table is not used.
- **The final forecast** is posted on its day with what there is and says, in its own text, what it
  went out without (`notes` in `docs/forecast.js`). From Election Day on it is not redone.

`pipeline/tests/test_guards.py` tries each of these, and `pipeline/tests/test_freeze.py` runs the two
years ahead with things missing.

## The record

**Every Nowcast, kept.** Each Nowcast that differs from the one before it (a tenth of a point in the
chance, a twentieth of a point in the popular vote, another electoral count, or the same in any one
state) is written to `docs/record/` in a file of its own, named for the time it was made, and never
opened for writing again. `docs/record/index.json` lists them. The files are on the site, at
`record/index.json`.

**The daily record.** For later research, every run that goes through also writes to `pipeline/log/`
(`pipeline/daily_log.py`). `pipeline/state_days.py` makes two small files for the site from it:
`docs/states.js`, every state day by day, and `docs/week.js`, the Nowcast as it stood a week ago.

- `daily.csv`: one row a day, the headline numbers and the inputs behind them
- `states.csv`: one row a day for every state and district
- `changes.csv`: one row each time something changed, saying what in plain words: polls in or out, a
  new month of state economies, a new copy of the state approval figures, a setting, the code
- `days/YYYY-MM-DD.json`: the whole Nowcast as it stood at the end of that day

The record starts on November 20, 2026. Earlier runs are in the repository's history only.

**The site's own runs stay in the record.** The plain columns are what the site shows; the columns
that start with `site_run` are the site's own runs of the two models. Until an author's 2028 forecast
is put on the site the two are the same. From then on the plain columns hold the authors' forecast
for that model (`approval_model_from` and `long_range_from` say so) and the `site_run` columns keep
the site's own run. After the election that allows a three-way comparison with the result: the
authors' forecasts, the site's own runs on the day before each was published, and the site's own
runs on the last day (decided November 20, 2026).

## Data sources

| Input | Source | Updates |
|---|---|---|
| State economies | Philadelphia Fed State Coincident Indexes via FRED (`{ST}PHCI`), or the Philadelphia Fed's own file when it runs to a later month than FRED (`economy.read_philadelphia`; needs `xlrd`) | When a release could be out (see "When it runs") |
| National Trump approval | VoteHub and PollResults.org (both CC BY 4.0), merged; the polls of all adults from the paper's own sources (YouGov, Verasight, AP-NORC, Gallup), averaged | Every hour |
| State-by-state approval | A copy of Civiqs's state tracker in `pipeline/state_approval.csv`; only the gaps between states are used, counted at half (`approval.state_gap_scale`) and re-centred on the national average with each state weighted by its adult population (`pipeline/adult_population.json`) | By hand every few weeks: a saved copy of the page uploaded to `pipeline/inbox` (see below) |
| Head-to-head polls, primary polls | PollResults.org 2028 feed | Every hour |
| Nominees, running mates, home states, sitting VP | Wikipedia infoboxes, with `pipeline/candidates.json` as the curated list | Every hour |
| Vice-president adjustment | VoteHub job approval of the sitting VP and the president (favorability as fallback), compared in surveys that asked about both among the same group of people | Every hour |
| 2024 results, district offsets | Certified 2024 results (`pipeline/results_2024.json`) | Fixed |

**National approval.** The paper estimates approval among all adults: its model covers ages 18 and
up, is weighted to census population counts, and is built from a few surveys of the general public
(Gallup, AP-NORC, Verasight and YouGov in 2024). The national average is taken from those same
surveys, each by its figures for all adults (`config.json → approval.national_basis`, `"paper"`,
and `approval.paper_sources`; `approval.sources_average`), so that the Nowcast follows what the
authors' own forecast will rest on. With fewer than two of them in the window, every poll of all
adults counts. History: before November 20, 2026 every poll counted as reported, about 3 points
higher for Trump on net; from November 20 every poll of all adults; on December 2, for a few hours,
every pollster with polls of voters adjusted to all adults (`national_basis` `"a"`,
`population_gaps`), and then the paper's sources. The Latest data page still shows the every-pollster
figures for comparison. The daily history restarted on November 20 (`pipeline/history.json`; the
earlier days are in `pipeline/history_v4.json`) and goes on through the December 2 change, which is
marked on the site's chart. Every day the average pools every poll of those surveys from the last 60
days, the length of the paper's window, each by its sample size alone, as the paper pools every
survey answer from June and July (`approval.nowcast_window_days`, `approval.nowcast_pooled`); until
December 2, 2026 it took each pollster's latest poll from the last 30 days, newer polls counting
more. The Nowcast moves to the paper's own window (June 1 to July 30, 2028) once two of the surveys
have a poll in it (`approval.official_min_pollsters`). The Latest data page's reference figure,
every poll as asked, is still each pollster's latest from the last 30 days (`display_window_days`).

**Approval baseline.** The model reads approval minus a baseline that the authors re-choose before
each forecast: the value that best fits the earlier elections. Their file uses 44 for 2024; with
2024 added the same rule gives 43 (`config.json → approval.constant`, and the fits in
`docs/engine.js`). The site used 44 until November 20, 2026.

**State approval.** The paper estimates approval in each state with MRP on survey microdata. No
free feed publishes that, so `config.json → approval.state_source` is set to `csv`: a dated copy of
Civiqs's public state tracker. Civiqs's site turns away automatic reads and offers no data service, so
the copy is not refreshed daily. It is refreshed by hand every few weeks, with nothing but a browser: open
the tracker page, open its source (Ctrl+U), save it (Ctrl+S), and give the saved file to the
[converter page](https://ka82205.github.io/tipping-point/civiqs.html) (`docs/civiqs.html`). The converter reads the
file inside the browser, sends it nowhere, and makes a data file with nothing in it but the fifty figures to two
decimals, their date and the tracker's address; its button opens GitHub with that file filled in under
[`pipeline/inbox`](pipeline/inbox), ready to commit. The commit starts a run that checks the file (its exact form, all
50 states, the right tracker, a date not earlier than the copy held, no state more than 15 points from
it), rewrites the copy and its date, empties the inbox, runs the models, publishes, and tells The
Margin. A file that fails a check changes nothing and the run is marked failed, with the reason in
`pipeline/inbox/LAST.md`. The saved page itself is not taken in and should not be uploaded: it carries the
scripts, settings and service keys Civiqs's site sends every browser, which GitHub's scanner reports and which
stay in a public repository's history after the file is deleted (one such page was uploaded on November 26, 2026,
before the converter existed; see `pipeline/inbox/README.md`). On a computer, with nothing uploaded, the same is
`python pipeline/civiqs.py "saved page.html"`. No other public source
was found to stand in: Morning Consult's state tracker is monthly, pools three months of interviews and
puts its data behind a paid plan, and YouGov publishes no regular state-by-state series. Civiqs licenses
what it publishes under Creative Commons BY-NC-SA 3.0. G. Elliott Morris's Trump Approval Explorer has state MRP estimates, but its page
says the data may not be republished without written permission. Neither is read automatically
unless its owner agrees. To run the Nowcast with no state source at all, set `approval.state_source`
to `vote_swing`: each state then gets the national average shifted by its 2024 vote. The Method
page reports what that changes.

**How far apart the states sit.** The model was fitted on the authors' own state estimates, whose
gaps between states are narrower than Civiqs's: 0.56 times as wide for Trump in 2020 and 0.35 times
for Biden in 2024, 0.48 times with the two together. So each state's gap from the Civiqs average
counts at half (`config.json → approval.state_gap_scale`; 1 would count it in full). Run before the
fact, the authors' model missed the average state by 3.89 points in 2020 and 1.73 in 2024 with
Civiqs's gaps in full, by 3.60 and 1.16 with them at half, and by 3.75 and 1.37 with the authors'
own figures. `python pipeline/state_gap_scale.py <replication folder> <first-term Trump page> <Biden page>`
reproduces this from the authors' replication file and saved copies of the page source of Civiqs's
two finished trackers; neither is kept in this repository.

## State pages and "Since last week"

Every state and district has an analysis of its own inside the Nowcast tab, at an address like `#pennsylvania`
(`#pa` works too): the odds, where its number comes from, what would bring it to a coin flip, what winning
it goes with in the simulations, its line day by day, and how the method did there in 2008 to 2024. "Since last
week" is on the Overview and compares today with the end of the day a week before. Both are worked out in the
browser from the published Nowcast and the daily record. The Method page says how.

## Run locally

```
python pipeline/tests/test_economy.py           # reproduces the paper's Table A-2
python pipeline/tests/test_candidates.py        # nominee detection and head-to-head counting
python pipeline/tests/test_runs.py              # when a run is made: the script run three times in a scratch copy
python pipeline/tests/test_guards.py            # what a bad answer from a source does: last good copies, impossible figures
python pipeline/tests/test_freeze.py            # the two years ahead on simulated dates, with and without things missing
python pipeline/tests/test_state_days.py        # the files behind the state pages and "Since last week"
node pipeline/tests/test_uncertainty.js         # reproduces the paper's 2024 odds (Harris about 27 in 100)
node pipeline/tests/test_breakdown.js           # each state's parts add up to its number, in all 56
python pipeline/tests/make_fixtures.py          # fake data for an offline run...
python pipeline/update.py --fixtures pipeline/tests/fixtures   # ...shown with a TEST DATA flag
python pipeline/update.py                       # live data (needs FRED_API_KEY)
python pipeline/put_in.py desart TABLE.csv --published DATE   # put an author's published forecast on the site
python pipeline/backtest_2008_2024.py FOLDER    # the Method page's track record and checks, from the papers' replication files
python pipeline/make_archive.py FOLDER          # the Archive page's 2008 to 2020, state by state (docs/archive.js)
python pipeline/midterms.py FOLDER              # the Method page's check of midterms, from a clone of fivethirtyeight/election-results
python pipeline/national_models.py --check      # the Method page's comparison with other national forecasts, checked against the page
```

Build `docs/data.js` and `docs/us-states.js` first (see the workflow), then open
`docs/index.html`. Restore `docs/nowcast.js` after a fixture run.

## Checks against the papers

- Refitting each model on its paper's years reproduces the published coefficients exactly; the
  site then adds 2024 (`docs/engine.js`, `docs/combine.js`).
- Rerunning the authors' simulation on their replication data gives Harris 27 in 100 for 2024, as
  published. DeSart's equation with his own independent errors reproduces his published 2024
  simulation (256 Democratic electoral votes on average).
- The paper prints its 2024 state forecasts only as a chart (Figure A-2);
  `pipeline/extract_fig_a2.py` reads the chart's vector paths, and the recovered values match every
  call and rating in the paper and Trump's 312 electoral votes.
- Back-tests of 2008 to 2024, each election forecast from earlier elections only, are on the
  Method page next to the forecasts the authors actually published. The approval model's back-tests
  keep the Southern-states term its authors used through 2020, as their own code does; the script
  first checks that this reproduces the accuracy the paper reports. `pipeline/backtest_2008_2024.py`
  reproduces them, with a last-election baseline, the tests of other weights and of states moving
  together, and a check of the simulated ranges, from the replication files on Harvard Dataverse
  (doi:10.7910/DVN/PBGFOF and doi:10.7910/DVN/HZGLY9; the data are not stored here).
- The Archive page shows every one of those elections state by state, scored on the 50 states.
  For 2020 and 2024 it shows the forecasts the authors published and their average. Enns and
  Lagodny's 2020 state forecasts are printed only as a chart; `pipeline/extract_fig3_2020.py` reads
  its dots and reproduces the article's 290 electoral votes, 54.5% national vote and 59-in-100
  chance (`pipeline/forecast_2020_fig3.json`). DeSart's 2020 forecast is from his replication file
  (`pipeline/forecast_2020_desart.json`). 2008, 2012 and 2016 had no published state forecasts, so
  they are the same back-tests as the track record, labeled as back-tests. State results are
  official counts (`pipeline/results_2008_2020.json`). `pipeline/make_archive.py` writes
  `docs/archive.js`. The Nowcast began in November 2026 and forecast none of these elections.
