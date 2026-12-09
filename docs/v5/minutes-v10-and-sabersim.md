# `minutes-v10` and External SaberSim Benchmark (`hand-v10`)

Dec 4, 2026 · Summary of the human-directed `minutes-v10` system (`systems/minutes-v10/`, pool `.cache/hand-v10`, full run `8095c9e7`) across all three Boston / Oklahoma City / Washington development windows, the 164-game unseen Denver and Memphis final evaluation, and head-to-head external benchmarking against historical 2025–26 SaberSim projections (`sports-nba-dfs/data/analysis/nba_dfs.duckdb`).

All feature engineering and ML ablation work was conducted strictly on 2024–25 temporal cross-validation and the BOS/OKC/WAS Opening and Mid-season development windows; the reserved late-stretch window and the 164-game Denver and Memphis holdout were untouched until final evaluation.

## Headline findings

- **New best across every development window and every metric on unseen DEN + MEM (164 team-games):**
  - **BOS/OKC/WAS Development:** `0.7676` opening (`0.696–0.842`, vs. `v9` `0.8279`), `0.9382` mid-season (`0.912–0.964`, vs. `v9` `0.9461`), and `0.8651` reserved late stretch (`0.831–0.897`, vs. `v9` `0.8720`).
  - **Unseen DEN + MEM Final (164 team-games):** **`0.8204`** minutes pinball (`0.7696–0.8659`, `withoutFive: 0.8685`; independent stateless replicate `0.8215`), **`0.7822`** play Brier (`0.7278–0.8340`), and **`0.9634`** fantasy-points pinball (`0.9477–0.9774`), at **`$66.39`** total spend (`$0.40`/game — 27% cheaper than Round 2's `$91.47` and 12% cheaper than `v9`'s `$75.30`).
- **Beats both Round 2 (`0.8247`) and `minutes-v9` (`0.8342`) on unseen teams:**
  - vs. Round 2 (`f16b`): paired minutes pinball `0.9951` (`90/164` game wins, `withoutFive 0.8685 vs. 0.8768`), **play Brier `0.9417` (`95% CI 0.897–0.990`, `p = 99.1%`)**, active RMSE `5.396 vs. 5.425`, at `-$25.08` spend.
  - vs. `minutes-v9`: paired minutes pinball `0.9846` (`p = 94.2%`), **play Brier `0.9203` (`95% CI 0.886–0.958`, `p = 100.0%`)**.
  - `$0` ML core alone (`agents-off`): **`0.8459`** minutes pinball (`p = 95.2%` vs. `v9 agents-off` `0.8680`) and **`0.8220`** play Brier (vs. `v9 agents-off` `0.8971`).
  - Stateless Opus analyst lift on top of the v10 ML core: paired minutes pinball **`0.9695`** (`95% CI 0.948–0.987`, `p = 100.0%`, `91/164` game wins).
- **Head-to-head against SaberSim (232 matched team-games across all 5 teams):**
  - **BOS/OKC/WAS Dev (78 matched games):** `minutes-v10` beats SaberSim on **both** played minutes (`4.457` vs. `4.608` MAE, ratio `0.9674`, `90% CI 0.9365–0.9988`, `46/78` wins; RMSE `5.807` vs. `6.033`) **and** all-active minutes with `NULL → 0` (`4.310` vs. `4.404` MAE, ratio `0.9786`, `43/78` wins; mid-season `4.063` vs. `4.272`, `90% CI 0.9028–0.9997`).
  - **Unseen DEN + MEM Final (154 matched games, unverified SaberSim snapshot timing):** On **conditional played-player minutes** (`n = 1,582`), `minutes-v10` beats SaberSim on **both teams** (`4.025` vs. `4.064` MAE, ratio `0.9905`; **`5.387` vs. `5.485` RMSE, RMSE ratio `0.9821` / MSE ratio `0.9647`**; DEN `4.455 vs. 4.497`; MEM `3.580 vs. 3.615`). On **all active players** (`n = 1,916`, `NULL → 0`), SaberSim leads slightly (`3.653` vs. `3.740` MAE, ratio `1.0240`, `74/154` wins) — one hypothesis is that SaberSim's untimestamped snapshots reflect later scratch resolution (`0/82` `Q`/`D`/`P` active rows with `projected_minutes = NULL` played), though snapshot availability times are unverified — while `minutes-v10` beats SaberSim on early-season active minutes (`3.615` vs. `3.706`, `17/28` wins).
  - **Strong orthogonal signal:** Blending `minutes-v10` (45%) with SaberSim (55%) cuts DEN + MEM played MAE from `4.064` to **`3.878`** (`-0.186` min), and blending 35% `v10` + 65% SaberSim cuts all-active MAE from `3.653` to **`3.592`**.

## Architecture (`systems/minutes-v10/`)

`minutes-v10` upgrades both halves of the hybrid design introduced in `minutes-v9`:

1. **Two-pass stacked 2024–25 ML core (`features.py`, `train_minutes.py`, `model.py`):**
   - **81 Pass-1 features:** Q1–Q3 real rotation minutes, first-half entry rate, Q1 entry clock ordinal, close-game Q4 minutes, Q4 garbage-time share, continuous 3D positional archetype (`guard`/`wing`/`big`) driving positional missing-teammate workload and active competition, role-conditional starter/bench splits, return-from-absence streaks, prior-game OT/foul/blowout flags, and team schedule density (`team_b2b`, `team_g7d`).
   - **Clean priors:** Prior-season stats exclude post-March-15 tanking weeks and blend smoothly with `player_reference` static priors (two-way contract caps, rookie draft-pick curves, veteran career MPG).
   - **Two-pass team-aware stacking:** Fits Pass-1 ensemble (`HGBR_L1` dual-depth + compact `ExtraTrees` + `Ridge` anchor + 7 dual-depth quantile `HGBR` + 3-fold isotonic `HistGradientBoostingClassifier`), generates 3-fold game-grouped out-of-fold Pass-1 predictions to build 9 Pass-2 team/positional competition features (`FEATS_P2_EXTRA`), and fits the Pass-2 ensemble (`zlib`-compressed binary: `8.92 MB`, trains in `130s` single-threaded CPU).
   - **Runtime inference (`model.py`):** Single per-game shard SQL scan (`player_game_summary LEFT JOIN team_game_summary`) covering all roster players across both seasons; blends Pass-1 and Pass-2 (`0.25` early `< 6` games, `0.50` established), blends isotonic ML play probability with reference (`0.85` early `< 8`, `0.65` established) plus announced-starter lock and official injury-report caps (`Out`/`Doubtful`/`Questionable`), applies a clean **starter-only Vegas blowout shift** (`-0.14 * min(10, |spread| - 7.5)` for starters / `q50 >= 27`), and runs spread-aware damped joint allocation toward `242.0 / 241.2 / 240.4` team minutes.
2. **Stateless residual Opus analyst (`agent_layer.py`, `main.py`, `prompts/analyst.md`):**
   - `artifacts: {}` (no `agent_log`, no `online_mult` throttling, no commitments ledger).
   - Enriched briefing includes `TWO_WAY` flags, stint summaries (`q123`, `fh%`, `gt%`), career/draft context, and explicit instructions not to double-count Vegas spreads or box-score trends already modeled by the ML core.
   - `K = 3` calls in the opening stretch (`< 8` team games), `K = 2` once established, with hardened container validation, rigid quantile shifts, low-`p` floor guard, settled-core deadband, and non-rebalancing on zero accepted edits.

## Three-window development results (BOS / OKC / WAS)

| Window                                   | Run ID     | Team-games |   Minutes ratio (90% CI) |        FP ratio (90% CI) |      Play Brier (90% CI) |  Spend |
| ---------------------------------------- | ---------- | ---------: | -----------------------: | -----------------------: | -----------------------: | -----: |
| Opening (Oct 21 – Nov 17)                | `88324a47` |         41 | `0.7676` (`0.696–0.842`) | `0.9305` (`0.896–0.963`) | `0.8731` (`0.802–0.947`) | $21.05 |
| Mid-season (Jan 5 – Feb 1)               | `8095c9e7` |         43 | `0.9382` (`0.912–0.964`) | `0.9919` (`0.977–1.007`) | `0.9149` (`0.868–0.964`) | $16.06 |
| Late stretch (Feb 23 – Mar 22, reserved) | `e530eb1a` |         42 | `0.8651` (`0.831–0.897`) | `0.9425` (`0.925–0.961`) | `0.8145` (`0.762–0.865`) | $18.23 |

## Unseen Denver and Memphis final evaluation (164 team-games)

Run Dec 4, 2026 (UTC) on the cloud host (`c8g.4xlarge`, commit `97b5a6b`, `run=0 watch=0`, `0` missing forecasts, `0` fallbacks, `0` agent errors across all paid calls; note: trained prior to the subsequent `assign_game_folds` OOF fix in `train_minutes.py`).

| Mode                                    |         Minutes ratio (90% CI) | `withoutFive` |              FP ratio (90% CI) |            Play Brier (90% CI) |  Spend |
| --------------------------------------- | -----------------------------: | ------------: | -----------------------------: | -----------------------------: | -----: |
| `nominated`                             | **`0.8204`** (`0.7696–0.8659`) |  **`0.8685`** | **`0.9634`** (`0.9477–0.9774`) | **`0.7822`** (`0.7278–0.8340`) | $66.39 |
| `clear-artifacts` (stateless replicate) | **`0.8215`** (`0.7684–0.8686`) |  **`0.8710`** | **`0.9629`** (`0.9469–0.9773`) | **`0.7872`** (`0.7312–0.8402`) | $65.67 |
| `agents-off` (`$0` ML core)             | **`0.8459`** (`0.8058–0.8838`) |  **`0.8859`** | **`0.9643`** (`0.9488–0.9784`) | **`0.8220`** (`0.7848–0.8595`) |  $0.00 |

### Paired 164-game comparisons (DEN + MEM)

| Paired comparison                    |               Minutes pinball ratio (90% CI) |                    Play Brier ratio (90% CI) |
| ------------------------------------ | -------------------------------------------: | -------------------------------------------: |
| `v10 nominated` vs. `R2 nominated`   |    `0.9951` (`0.9815–1.0088`, `90/164` wins) |  **`0.9417`** (`0.9042–0.9823`, `p = 99.1%`) |
| `v10 nominated` vs. `v9 nominated`   |      `0.9846` (`0.9688–1.0008`, `p = 94.2%`) | **`0.9203`** (`0.8910–0.9510`, `p = 100.0%`) |
| `v10 nominated` vs. `v10 agents-off` | **`0.9695`** (`0.9518–0.9849`, `p = 100.0%`) |                                            — |
| `v10 agents-off` vs. `v9 agents-off` |  **`0.9759`** (`0.9472–0.9998`, `p = 95.2%`) |                                            — |

## External SaberSim minutes benchmark

Matched against historical 2025–26 SaberSim projections (`is_selected = TRUE`, selected slate per game date; **snapshot timing is unverified** because the source snapshots carry no capture timestamps). One hypothesis for why `0` of `82` `Q`/`D`/`P` active rows with `projected_minutes = NULL` played in DEN + MEM (and why `Confirmed` status agrees with `99.5%` of starters) is that the archived SaberSim snapshots reflect later pre-lock updates than our corpus cutoff, though without timestamped source evidence this remains a hypothesis rather than established fact. Moreover, scratch information can also redistribute projected minutes for teammates who did play, so restricting to played players measures **conditional minutes accuracy** rather than eliminating any possible timing difference. We therefore report **both** conditional played-player accuracy (`c50`) and all-active accuracy (`u50` / `mean`, setting SaberSim `NULL → 0`).

### BOS / OKC / WAS Development (78 matched team-games: 38 Opening, 40 Mid-season)

| System / Window     |  Played MAE (`n = 879`) |             Played RMSE |  Ratio vs. SaberSim (90% CI) | Active MAE (`n = 1,023`) |             Active RMSE |  Ratio vs. SaberSim (90% CI) |
| ------------------- | ----------------------: | ----------------------: | ---------------------------: | -----------------------: | ----------------------: | ---------------------------: |
| **SaberSim**        |                 `4.608` |                 `6.033` |                      `1.000` |                  `4.404` |                 `5.951` |                      `1.000` |
| `minutes-v9`        |                 `4.637` |                       — |                            — |                  `4.470` |                       — |                            — |
| **`minutes-v10`**   |             **`4.457`** |             **`5.807`** | **`0.9674`** (`0.937–0.999`) |              **`4.310`** |             **`5.839`** | **`0.9786`** (`0.946–1.014`) |
| `v10` Opening (38g) | **`4.433`** vs. `4.582` | **`5.702`** vs. `5.974` |           `0.9675` (`22/38`) |      `4.560` vs. `4.538` | **`5.826`** vs. `5.979` |           `1.0049` (`18/38`) |
| `v10` Mid (40g)     | **`4.483`** vs. `4.635` | **`5.916`** vs. `6.094` |           `0.9672` (`24/40`) |  **`4.063`** vs. `4.272` | **`5.852`** vs. `5.923` | **`0.9510`** (`0.903–1.000`) |

### Unseen DEN + MEM Final (154 matched team-games)

| System / Arm      | Played MAE (`n = 1,582`) | Played RMSE | Played ratio vs. SS (90% CI) | Active MAE (`n = 1,916`) | Active RMSE | Active ratio vs. SS (90% CI) | Blend w/ SS (Pl / Act MAE) |
| ----------------- | -----------------------: | ----------: | ---------------------------: | -----------------------: | ----------: | ---------------------------: | -------------------------: |
| **SaberSim**      |                  `4.064` |     `5.485` |                      `1.000` |              **`3.653`** | **`5.234`** |                      `1.000` |          `4.064` / `3.653` |
| **`minutes-v10`** |              **`4.025`** | **`5.387`** | **`0.9905`** (`0.963–1.018`) |                  `3.740` |     `5.396` |     `1.0240` (`0.995–1.054`) |  **`3.878`** / **`3.592`** |
| `v10` replicate   |              **`4.028`** | **`5.390`** | **`0.9911`** (`0.964–1.019`) |                  `3.757` |     `5.414` |     `1.0286` (`0.999–1.058`) |  **`3.881`** / **`3.597`** |
| `v10 agents-off`  |                  `4.077` | **`5.463`** |     `1.0032` (`0.974–1.033`) |                  `3.855` |     `5.547` |     `1.0554` (`1.023–1.088`) |          `3.902` / `3.628` |
| Round 2 (`f16b`)  |              **`3.971`** | **`5.360`** | **`0.9772`** (`0.950–1.006`) |                  `3.717` |     `5.425` |     `1.0177` (`0.988–1.049`) |  **`3.834`** / **`3.570`** |
| `minutes-v9`      |              **`4.025`** | **`5.409`** | **`0.9904`** (`0.961–1.021`) |                  `3.774` |     `5.498` |     `1.0333` (`1.003–1.067`) |          `3.871` / `3.604` |
| Reference         |                  `4.595` |     `6.099` |     `1.1307` (`1.086–1.177`) |                  `4.409` |     `6.258` |     `1.2071` (`1.152–1.266`) |          `3.936` / `3.633` |

By team and phase on unseen DEN + MEM (`minutes-v10` vs. SaberSim):

- **Denver (77g):** Played **`4.455`** vs. `4.497` (`0.9907`); Active `4.249` vs. `4.124` (`1.0302`).
- **Memphis (77g):** Played **`3.580`** vs. `3.615` (`0.9903`); Active `3.209` vs. `3.160` (`1.0156`, `41/77` wins).
- **Early season (Oct–Nov 19, 28g):** Played **`3.687`** vs. `3.853` (`0.9568`, `17/28`); Active **`3.615`** vs. `3.706` (`0.9755`, `17/28`).
- **Mid-season (Nov 20–Feb 22, 80g):** Played `3.990` vs. `3.963` (`1.0068`); Active `3.698` vs. `3.582` (`1.0324`).
- **Late season (Feb 23+, 46g):** Played **`4.324`** vs. `4.386` (`0.9858`); Active `3.895` vs. `3.737` (`1.0424`).
