# `minutes-v10` Four-Team Out-of-Sample Expansion (`LAL`, `NYK`, `ORL`, `SAC`)

Dec 6, 2026 · Complete 328-game out-of-sample evaluation of `minutes-v10` (`systems/minutes-v10/`, model hash `52bad547a412`, zero retraining or parameter changes) across four brand-new 2025–26 teams — **Los Angeles Lakers (`LAL`)**, **New York Knicks (`NYK`)**, **Orlando Magic (`ORL`)**, and **Sacramento Kings (`SAC`)** — evaluated against our Reference projection and head-to-head against historical 2025–26 **SaberSim** projections (`sports-nba-dfs/data/analysis/nba_dfs.duckdb`).

## Headline findings

- **Clean generalization across 328 completely unseen team-games (`0` sandbox errors, `0` agent errors, `0` fallbacks):**
  - **`minutes-v10` (`nominated`, `$140.59` / `$0.43`/game):** **`0.8711`** minutes pinball (`90% CI 0.8549–0.8864`, `withoutFive 0.8836`), **`0.8693`** play Brier (`0.8448–0.8936`), and **`0.9763`** fantasy-points pinball (`0.9690–0.9833`). Beats Reference cleanly on all 4 teams across all 3 metrics.
  - **`minutes-v10` (`agents-off`, `$0` ML core):** **`0.8914`** minutes pinball (`0.8763–0.9059`), **`0.9017`** play Brier, **`0.9804`** fantasy-points pinball.
  - **Stateless Opus analyst lift (`nominated` vs. `agents-off`):** **`0.9771`** minutes pinball (`90% CI 0.9718–0.9821`), **`0.9641`** play Brier (`0.9530–0.9748`), **`0.9958`** fantasy-points pinball — positive on every single team (including Orlando with only 2 verified-cutoff transcripts, where beat posts alone lifted minutes from `0.9128` to `0.8989`).
- **Statistically significantly beats SaberSim on conditional played minutes (`p = 99.3%` on the 4 new teams; `p = 99.4%` across all 6 unseen teams; SaberSim snapshot timing unverified):**
  - **Four new teams (`310` matched games, `n = 3,356` played):** **`4.399` MAE / `5.688` RMSE** vs. SaberSim **`4.508` MAE / `5.879` RMSE** (MAE ratio **`0.9758`**, `90% CI 0.9605–0.9920`, `p = 99.3%`, `172/310` wins; RMSE ratio **`0.9675`** / MSE ratio **`0.9360`**). Beats SaberSim on **all 4 teams individually** and in **all 3 season phases** (early, mid, late). Even the `$0` deterministic ML core (`agents-off`) beats SaberSim (`4.465` vs. `4.508` MAE, `5.773` vs. `5.879` RMSE).
  - **All-active minutes (`n = 4,049`, SaberSim `NULL → 0`):** Statistically dead even (**`4.138`** vs. **`4.120`**, ratio `1.0044`, `90% CI 0.9895–1.0196`, `155/310` wins). Because archived SaberSim snapshots have no capture timestamps, snapshot availability relative to tipoff is unverified; one hypothesis is that the snapshots reflect later scratch resolution (`0` of `211` `O`/`Q`/`D`/`P` nulled active rows played across the 6 unseen teams), and note that any such timing difference could also affect conditional played-player minutes. `minutes-v10` beats SaberSim outright on all-active MAE on **ORL** (`4.284` vs. `4.319`), **SAC** (`4.648` vs. `4.678`), and **early season** (`3.923` vs. `4.007`).
  - **Pooled across all 6 unseen teams (`DEN + MEM + LAL + NYK + ORL + SAC`, `464` matched games, `n = 4,948` played / `5,975` active):** **`4.280` MAE / `5.595` RMSE** vs. SaberSim **`4.370` MAE / `5.760` RMSE** (**`0.9793`**, `90% CI 0.9660–0.9927`, **`p = 99.4%`**, `246/464` wins; RMSE ratio **`0.9714`** / MSE ratio **`0.9435`**). Across all **9 teams** evaluated (`BOS`, `OKC`, `WAS`, `DEN`, `MEM`, `LAL`, `NYK`, `ORL`, `SAC`), `minutes-v10` beats SaberSim on conditional played minutes on **9 of 9 teams**.
  - **Optimal blend assigns >50% weight to `minutes-v10`:** Blending `60% v10 + 40% SaberSim` on the 4 new teams drops played MAE from `4.508` to **`4.300`** (`-0.208` min), and `50/50` drops all-active MAE from `4.120` to **`4.045`**.

## Data pinning and roster verification

Evidence pins (`config/five-team/{LAL,NYK,ORL,SAC}.json`) and official movement extracts + curated rosters (`docs/evidence/five-team/moves-*.json`, `config/five-team/roster-*.json`) were built from R2 (`pm-data-platform`, `sports-text` rev `69a31e36`, `sports-transcription` rev `0fe13463`) and `stats.nba.com` `NBA_Player_Movement.json`. Roster membership was verified via `scripts/roster-crosscheck.py` at two scopes:

- **Pre-holdout (`< 2026-03-23T00:00:00Z`, `283` games):** default holdout-gated reports committed in `docs/evidence/roster/crosscheck-{LAL,NYK,ORL,SAC}.json` (`71` LAL, `71` NYK, `70` ORL, `71` SAC).
- **Full season (`328/328` evaluated games):** expansion-scoped `--full-season` reports committed in `docs/evidence/roster/crosscheck-{LAL,NYK,ORL,SAC}-full-season.json` (`82` games per team; `--full-season` is restricted to `LAL`, `NYK`, `ORL`, `SAC` so the original five-team development holdout gate remains intact).

| Team  | Evaluated games | Pre-holdout / full-season verified | Spreads / Totals | Beat posts |                      Eligible transcripts | Lineup rows | Roster disagreements (pre-holdout & full-season)     |
| ----- | --------------: | ---------------------------------: | ---------------: | ---------: | ----------------------------------------: | ----------: | ---------------------------------------------------- |
| `LAL` |              82 |                            71 / 82 |          82 / 82 |      3,029 |                                       104 |         215 | 0                                                    |
| `NYK` |              82 |                            71 / 82 |          82 / 82 |      2,876 |                                        77 |         184 | 0 unexplained (1 documented 0-sec G-League ID quirk) |
| `ORL` |              82 |                            70 / 82 |          82 / 82 |      3,774 | 2 (244 excluded `cutoff_requires_review`) |         352 | 0                                                    |
| `SAC` |              82 |                            71 / 82 |          82 / 82 |      5,146 |                                       167 |         254 | 0                                                    |

## Official results vs. Reference (328 team-games)

| Slice           |   Games |  `nominated` Min PB (90% CI) |            `nominated` Brier |            `nominated` FP PB |      `agents-off` Min PB | `agents-off` Brier |       Spend |
| --------------- | ------: | ---------------------------: | ---------------------------: | ---------------------------: | -----------------------: | -----------------: | ----------: |
| **All 4 teams** | **328** | **`0.8711`** (`0.855–0.886`) | **`0.8693`** (`0.845–0.894`) | **`0.9763`** (`0.969–0.983`) | `0.8914` (`0.876–0.906`) |           `0.9017` | **$140.59** |
| `LAL`           |      82 | **`0.8332`** (`0.797–0.868`) |                     `0.8673` |                     `0.9825` |                 `0.8659` |           `0.9223` |      $39.12 |
| `NYK`           |      82 | **`0.8624`** (`0.832–0.891`) |                     `0.8393` |                     `0.9845` |                 `0.8814` |           `0.8678` |      $32.67 |
| `SAC`           |      82 | **`0.8898`** (`0.861–0.918`) |                     `0.8721` |                     `0.9651` |                 `0.9056` |           `0.9021` |      $39.49 |
| `ORL`           |      82 | **`0.8989`** (`0.868–0.927`) |                     `0.9077` |                     `0.9748` |                 `0.9128` |           `0.9183` |      $29.30 |

## Head-to-head vs. SaberSim (`LAL`, `NYK`, `ORL`, `SAC` and all 6 unseen teams)

| Split (matched games)     | Played MAE (`v10` vs. SS) | Played RMSE (`v10` vs. SS) |         Played ratio (90% CI, `p_better`) | All-Active MAE (`v10` vs. SS, `NULL → 0`) |               Active ratio (90% CI) |                  Optimal Blend (Pl / Act MAE) |
| ------------------------- | ------------------------: | -------------------------: | ----------------------------------------: | ----------------------------------------: | ----------------------------------: | --------------------------------------------: |
| **4 New Teams (`310`g)**  |   **`4.399`** vs. `4.508` |    **`5.688`** vs. `5.879` | **`0.9758`** (`0.961–0.992`, `p = 99.3%`) |                       `4.138` vs. `4.120` | `1.0044` (`0.990–1.020`, `155/310`) | **`4.300`** (`60% v10`) / **`4.045`** (`50%`) |
| ↳ `v10 agents-off` (`$0`) |   **`4.465`** vs. `4.508` |    **`5.773`** vs. `5.879` | **`0.9904`** (`0.974–1.008`, `p = 82.8%`) |                       `4.253` vs. `4.120` |            `1.0324` (`1.016–1.049`) |                             `4.328` / `4.075` |
| ↳ `LAL` (`82`g)           |   **`4.207`** vs. `4.224` |    **`5.455`** vs. `5.571` |                        `0.9959` (`42/82`) |                       `3.990` vs. `3.891` |                  `1.0254` (`35/82`) |                             `4.053` / `3.845` |
| ↳ `NYK` (`77`g)           |   **`3.942`** vs. `3.983` |    **`5.292`** vs. `5.329` |                        `0.9896` (`38/77`) |                       `3.669` vs. `3.639` |                  `1.0081` (`40/77`) |                             `3.762` / `3.539` |
| ↳ `ORL` (`74`g)           |   **`4.177`** vs. `4.457` |    **`5.310`** vs. `5.748` |  **`0.9373`** (`0.913–0.962`, `p = 100%`) |                   **`4.284`** vs. `4.319` |              **`0.9919`** (`40/74`) |                             `4.157` / `4.249` |
| ↳ `SAC` (`77`g)           |   **`5.388`** vs. `5.499` |    **`6.698`** vs. `6.886` | **`0.9798`** (`0.958–1.002`, `p = 93.1%`) |                   **`4.648`** vs. `4.678` |              **`0.9936`** (`40/77`) |                             `5.330` / `4.584` |
| ↳ Early (`58`g)           |   **`4.236`** vs. `4.368` |    **`5.524`** vs. `5.676` |       **`0.9698`** (`p = 90.1%`, `33/58`) |                   **`3.923`** vs. `4.007` |              **`0.9790`** (`30/58`) |                             `4.156` / `3.887` |
| ↳ Mid (`154`g)            |   **`4.441`** vs. `4.525` |    **`5.762`** vs. `5.995` |      **`0.9815`** (`p = 90.8%`, `82/154`) |                       `4.222` vs. `4.201` |                 `1.0051` (`79/154`) |                             `4.318` / `4.122` |
| ↳ Late (`98`g)            |   **`4.429`** vs. `4.565` |    **`5.665`** vs. `5.810` |       **`0.9703`** (`p = 97.0%`, `57/98`) |                       `4.135` vs. `4.062` |                  `1.0179` (`46/98`) |                             `4.356` / `4.012` |
| **All 6 Unseen (`464`g)** |   **`4.280`** vs. `4.370` |    **`5.595`** vs. `5.760` | **`0.9793`** (`0.966–0.993`, `p = 99.4%`) |                       `4.012` vs. `3.974` | `1.0094` (`0.996–1.023`, `229/464`) | **`4.169`** (`55% v10`) / **`3.903`** (`45%`) |
| ↳ 6 Unseen `agents-off`   |   **`4.341`** vs. `4.370` |    **`5.677`** vs. `5.760` |     **`0.9933`** (`p = 78.3%`, `233/464`) |                       `4.127` vs. `3.974` |                            `1.0383` |                             `4.195` / `3.935` |
| ↳ 6 Unseen Reference      |       `4.749` vs. `4.370` |        `6.183` vs. `5.760` |                     `1.0865` (`p = 0.0%`) |                       `4.587` vs. `3.974` |                            `1.1541` |                             `4.229` / `3.947` |
