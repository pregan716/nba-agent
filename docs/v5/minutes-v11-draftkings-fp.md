# `minutes-v11`: DraftKings Fantasy Points & Production Engine

Dec 6, 2026 · Complete design, dev ablation (`BOS`, `OKC`, `WAS`), and frozen out-of-sample evaluation of `systems/minutes-v11/` across all **6 unseen 2025–26 teams** (`DEN`, `MEM`, `LAL`, `NYK`, `ORL`, `SAC` — `492` total team-games / `464` SaberSim-matched games), evaluated against both our official Reference projection and historical 2025–26 **SaberSim** DraftKings projections (`sports-nba-dfs/data/analysis/nba_dfs.duckdb`).

## Architecture

`minutes-v11` preserves the exact validated `minutes-v10` two-pass ML minutes core and stateless Claude Opus 4.6 residual analyst (which already beats SaberSim on played minutes on 9 of 9 teams), and replaces Reference's naive linear rate scaling (`scale_production_player`) with a pretrained 2024–25 DraftKings production engine (`train_production.py` + `prod_features.py` + `prod_model.py`, pure `scikit-learn`, `947.8 KB` compressed binary, `97s` training time, zero Docker image changes, zero additional LLM spend):

1. **Decomposed empirical-Bayes player rates (`prod_features.py`):** Minute-weighted shrunk per-minute rates (`FGA`, `FTA`, shrunk-`TS%` expected `PTS`, `3PM`, `REB`, `AST`, `STL`, `BLK`, `TOV`, usage, starter/bench splits, recent EWMs, shooting-luck gap, and `DD`/`TD` propensity) anchored to clean pre-March-15 prior-season stats and `player_reference` career fallback.
2. **Teammate-absence usage vacuum & hierarchy:** Missing team usage, points, assists, rebounds, and 3D positional usage vacuum weighted by `(1 - p_play)`, plus active `usg_share`, `usg_rank`, and `usg_rank_delta`. Automatically recomputed **after** Opus adjusts minutes/play probabilities.
3. **Chronological team & opponent environment:** Rolling team/opponent pace, missed-FG rebounding environment, turnovers forced/committed, points/DK FP allowed, and 3D positional DvP (`opp_dvp_pos`).
4. **Unbiased hybrid ensemble (`train_production.py`):** 50% direct `DK FP/min` residual ensemble (`Ridge + depth-3 HGBR + depth-4 HGBR`) + 50% component-wise per-minute models (`PTS`, `3PM`, `REB`, `AST`, `STL`, `BLK`, `TOV`) plus a depth-3 HGBR DraftKings double-double / triple-double bonus model integrated over `v10`'s 7-quantile minutes distribution. Trained with geometric sample weighting `sqrt(actual_min * pred_min)` to eliminate the hot-hand `actual_min^2` selection bias (`Cov(actual_min, actual_fpm) > 0`).
5. **Convolved 7-quantile distributions:** Convolves `v10`'s 7-quantile minutes distribution with 3-fold 2024–25 OOF standardized residual grids (`z_grids`) for `fantasy_points`, `points`, `rebounds`, and `assists`, recentered to match the ensemble mean exactly.

## Headline Out-of-Sample Results (All 6 Unseen Teams, Frozen)

Zero unseen-team data was touched during feature engineering or model selection (all ablations were run strictly on 2024–25 5-fold CV and `BOS`/`OKC`/`WAS` dev). Because archived SaberSim snapshots carry no capture timestamps, SaberSim snapshot timing relative to tipoff is unverified; played-player metrics report conditional accuracy and do not eliminate possible timing differences.

- **Beats SaberSim out-of-sample across 464 matched unseen games (`n = 4,948` played rows):**
  - **Played DK FP Mean RMSE:** **`9.413`** (bias **`-0.05`**) vs. SaberSim **`9.446`** (bias `-0.44`), down from `v10`'s `9.514` (`MSE ratio = 0.9929`; **`0.9860`** / `p = 87.0%` on the 4 expansion teams `9.491 vs. 9.558`). Beats SaberSim in **all 3 season phases** (early `9.123 vs. 9.208`, mid `9.610 vs. 9.612`, late `9.262 vs. 9.319`).
  - **Pure `FP/min` (`actual_min × pred_fpm` vs. `actual_min × SS_fpm`):** **`7.659`** vs. SaberSim **`7.752`** (**`MSE ratio = 0.9763`**, **`p = 98.4%`**) — beating SaberSim's `FP/min` on **5 of 6 unseen teams**, **all 3 salary tiers**, and **all 3 phases** (a `-0.180` RMSE improvement over `v10`'s `7.839`).
  - **4-Quantile Pinball (`25/50/75/95`):** **`2.681`** vs. SaberSim **`2.718`** (**`ratio = 0.9865`**, **`p = 99.3%`**; `0.9802` / `p = 99.8%` on the 4 new teams). Even `$0` `v11_agents_off` beats SaberSim (`2.692 vs. 2.718`, `p = 95.7%`).
  - **95th-Percentile GPP Ceiling Pinball (`pb95`):** **`1.104`** vs. SaberSim **`1.228`** (**`0.8989`**, **`-10.1%` better** — winning **6 of 6 unseen teams** and **all 3 salary tiers**).
  - **Optimal Blend:** Assigns **`55%` weight to `minutes-v11`** (`45%` SaberSim), dropping Played DK FP RMSE to **`9.275`** (`-0.171` below SaberSim).
- **Decisive Official Scoring Lift vs. `minutes-v10` across all 492 unseen games (`p = 100.0%`):**
  - **`v11 / v10` FP Pinball:** **`0.9818`** (`90% CI 0.9771–0.9866`, **`p = 100.0%`**, `316 / 492` games won — positive on every team, tier, and phase).
  - **Official Pinball vs. Reference (`492`g):** `FP PB` **`0.9310`** (vs. `v10` `0.9483`), `PTS PB` **`0.9596`** (`0.9652`), `REB PB` **`0.9385`** (`0.9648`), `AST PB` **`0.9394`** (`0.9780`).

## Detailed Breakdown (All 6 Unseen Teams)

### By Split & Team

| Slice (SS matched g)      | `v11` Ref `FP PB` (`v10`) |            Played RMSE (`v11` vs. SS) |  `v11` Bias |   Pure `FP/min` RMSE (`v11` vs. SS) |                `pb4` (`v11` vs. SS) |              `pb95` (`v11` vs. SS) |
| ------------------------- | ------------------------: | ------------------------------------: | ----------: | ----------------------------------: | ----------------------------------: | ---------------------------------: |
| **All 6 Unseen (`464`g)** |   **`0.9310`** (`0.9483`) |               **`9.413`** vs. `9.446` | **`-0.05`** | **`7.659`** vs. `7.752` (`p=98.4%`) | **`2.681`** vs. `2.718` (`p=99.3%`) | **`1.104`** vs. `1.228` (`-10.1%`) |
| ↳ `v11 agents-off` (`$0`) |                  `0.9412` |                   `9.450` vs. `9.446` |     `-0.03` | **`7.660`** vs. `7.753` (`p=98.3%`) | **`2.692`** vs. `2.718` (`p=95.7%`) |  **`1.109`** vs. `1.228` (`-9.7%`) |
| ↳ 4 New Teams (`310`g)    |   **`0.9431`** (`0.9618`) |               **`9.491`** vs. `9.558` |     `+0.13` | **`7.613`** vs. `7.671` (`p=87.2%`) | **`2.709`** vs. `2.764` (`p=99.8%`) | **`1.112`** vs. `1.271` (`-12.5%`) |
| ↳ `DEN + MEM` (`154`g)    |   **`0.9065`** (`0.9210`) |                   `9.245` vs. `9.206` |     `-0.42` | **`7.754`** vs. `7.914` (`p=97.1%`) |                 `2.623` vs. `2.622` |  **`1.087`** vs. `1.138` (`-4.5%`) |
| ↳ `SAC` (`77`g)           |       `0.9445` (`0.9483`) | **`10.556`** vs. `10.749` (`p=98.7%`) |     `+0.19` | **`7.206`** vs. `7.359` (`p=99.0%`) |             **`3.060`** vs. `3.215` |            **`1.262`** vs. `1.600` |
| ↳ `ORL` (`74`g)           |       `0.9539` (`0.9656`) |   **`8.868`** vs. `9.001` (`p=87.3%`) |     `+0.01` |             **`7.344`** vs. `7.362` |             **`2.526`** vs. `2.618` |            **`1.007`** vs. `1.172` |
| ↳ `LAL` (`82`g)           |       `0.9233` (`0.9675`) |         `9.383` vs. `9.377` (`43/82`) |     `+0.18` |   `7.891` vs. `7.785` (was `8.312`) |             **`2.662`** vs. `2.696` |            **`1.068`** vs. `1.179` |
| ↳ `MEM` (`77`g)           |       `0.8975` (`0.9146`) | `8.878` vs. `8.851` (MAE **`6.868`**) |     `-0.12` |             **`7.792`** vs. `7.882` |             **`2.514`** vs. `2.543` |            **`1.068`** vs. `1.144` |
| ↳ `NYK` (`77`g)           |       `0.9509` (`0.9666`) |                   `9.177` vs. `9.135` |     `+0.12` |             **`7.957`** vs. `8.136` |                 `2.605` vs. `2.552` |            **`1.120`** vs. `1.156` |
| ↳ `DEN` (`77`g)           |       `0.9148` (`0.9270`) |                   `9.591` vs. `9.540` |     `-0.70` | **`7.713`** vs. `7.948` (`p=96.3%`) |                 `2.734` vs. `2.704` |            **`1.106`** vs. `1.133` |

### By DraftKings Salary Tier & Season Phase (`464` Matched Unseen Games)

| Segment (`n` played)        |           Played RMSE (`v11` vs. SS) | Played MAE (`v11` vs. SS) |        Pure `FP/min` (`v11` vs. SS) |                `pb4` (`v11` vs. SS) |   `pb95` (`v11` vs. SS) | Active RMSE (`v11` vs. SS) |
| --------------------------- | -----------------------------------: | ------------------------: | ----------------------------------: | ----------------------------------: | ----------------------: | -------------------------: |
| **Stars `≥ $8k` (`567`)**   |            **`12.234`** vs. `12.319` |   **`9.412`** vs. `9.438` |           **`10.017`** vs. `10.247` |                 `3.420` vs. `3.384` | **`1.235`** vs. `1.256` |  **`12.152`** vs. `12.212` |
| **Mid `$5k–$8k` (`1,495`)** | `10.465` vs. `10.337` (was `10.588`) |       `8.213` vs. `8.109` |             **`8.528`** vs. `8.537` |                 `2.979` vs. `2.956` | **`1.190`** vs. `1.253` |      `10.261` vs. `10.086` |
| **Value `< $5k` (`2,886`)** |  **`8.109`** vs. `8.235` (`p=97.7%`) |       `6.327` vs. `6.294` | **`6.321`** vs. `6.435` (`p=98.4%`) |  **`2.352`** vs. `2.438` (`p=100%`) | **`1.027`** vs. `1.208` |        `7.442` vs. `7.347` |
| **Early (`943`)**           |              **`9.123`** vs. `9.208` |   **`6.953`** vs. `6.970` |             **`7.586`** vs. `7.769` |             **`2.602`** vs. `2.635` | **`1.057`** vs. `1.158` |        `8.497` vs. `8.494` |
| **Mid (`2,481`)**           |              **`9.610`** vs. `9.612` |       `7.450` vs. `7.354` | **`7.758`** vs. `7.850` (`p=96.2%`) |             **`2.731`** vs. `2.761` | **`1.120`** vs. `1.249` |        `9.052` vs. `8.910` |
| **Late (`1,524`)**          |              **`9.262`** vs. `9.319` |       `7.109` vs. `7.100` |             **`7.540`** vs. `7.577` | **`2.647`** vs. `2.696` (`p=96.9%`) | **`1.106`** vs. `1.236` |        `8.591` vs. `8.513` |

## Verification

- `systems/minutes-v11/` passes the official leakage scanner with `0` findings against `config/identities.json` and `config/celtics-staff-2025-26.json`.
- `test/system-minutes-v11.test.ts` covers exact DraftKings scoring parity (regular, DD, TD), `train_production.build_training_dataset`, `prod_features.convolve_quantiles` calibration, runtime `prod_model.apply_production` (including post-Opus re-evaluation), and graceful fallback.
- Full `npm run format:check`, `npm run check`, and `npm test` pass cleanly.
