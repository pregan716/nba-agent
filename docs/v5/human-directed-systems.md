# v5 human-directed systems and final evaluation (`hand-x1`)

Dec 3, 2026 · Summary of the nine human-directed systems (`minutes-v1` through `minutes-v9`) evaluated in pool `.cache/hand-x1`, closing with the 164-game Denver and Memphis final evaluation of `minutes-v9` (`20a2804a`).

Everything below is reported as **human-directed**, apart from the autonomous architect runs (brief v5, "Human-directed systems"). Development results are tuning results; only the 164-game Denver and Memphis final evaluation tests unseen teams.

## Headline findings

- **LLM-as-projector architectures (`v1`–`v8`) hit a ceiling around 0.96–1.00 on mid-season development.** Eight systems starting from the raw reference projection and asking an Opus projection agent to output final quantiles landed between `0.960` and `1.004`, gaining nothing on core regulars (`p_play > 0.90`, 68% of reference loss) and losing to the reference on low-probability active players (`0 < p_play <= 0.50`: `1.04` to `1.14`).
- **Flipping to a pretrained ML core + gated residual analyst (`minutes-v9`) broke the ceiling across all three development windows:** `0.8279` opening (`0.787–0.871`), `0.9461` mid-season (`0.923–0.970`, beating every prior system in the repo), and `0.8720` on the reserved late stretch (`0.840–0.902`), with zero guardrail flags and zero agent failures.
- **On 164 unseen Denver and Memphis team-games, `minutes-v9` beat the reference by 16.6% (`nominated`: `0.8342`, 90% CI `0.7867–0.8758`) and 17.0% stateless (`clear-artifacts`: `0.8300`, `0.7773–0.8757`).** Both guardrails improved cleanly (`fantasy_points`: `0.9687`; `playBrier`: `0.8470` / `0.8275` stateless).
- **The 2024–25 pretrained quantile ML core alone (`agents-off`, `$0`) beat Round 1's code-only nominee on unseen teams:** `0.8680` (`0.8446–0.8913`) against `0.8886` (paired `0.9768`, `0.9639–0.9896`, better in 107 of 164 team-games) and doubled Round 1's fantasy-point gain (`0.9682` vs. `0.9838`, paired `0.9841`).
- **Agents added statistically clear value even on top of that stronger ML core:** `nominated` beat `agents-off` at `0.9611` (`0.9246–0.9892`) on minutes and `0.9441` (`0.8920–0.9884`) on play Brier, with the largest lift on late-season Mar 23+ games (`0.8508 → 0.7372`).
- **Accumulated game-to-game agent memory hurt in every form tested.** Both `minutes-v8`'s prose coach note (`1.000` vs. `v4`'s `0.979` mid-season) and `minutes-v9`'s structured `agent_log` artifact (`nominated` vs. `clear-artifacts`: `1.0051` minutes, `1.0236` play Brier, guardrail flagged, `+$6.68` spend) lost to running the agent statelessly on fresh pre-tip news plus the ML core's box-score history.
- **Against Round 2's autonomous architect nominee (`0.8247`), `minutes-v9` finished statistically level** (`nominated`: paired `1.0115`, `0.9970–1.0260`, 85 of 164 better; stateless `clear-artifacts`: `1.0064`, `0.9923–1.0203`, 84 of 164 better, play Brier `0.9942`). Together, Round 2 and `minutes-v9` indicate that `~0.82–0.83` full-season is near the practical ceiling of pre-tip public data under the v5 setup.

## Development progression (`minutes-v1` through `minutes-v9`)

All nine systems were evaluated on the same 43 mid-season development team-games (Jan 5 to Feb 1, 2026; Boston 15, Oklahoma City 14, Washington 14). Ratios are system loss divided by reference loss; below 1 is better.

| System           | Run ID         | Design                                                       |       Minutes ratio (90% CI) |     FP ratio |   Play Brier |      Wins |      Spend |
| ---------------- | -------------- | ------------------------------------------------------------ | ---------------------------: | -----------: | -----------: | --------: | ---------: |
| `minutes-v1`     | `7eacc157`     | `restriction_tracker` (artifact) + `projector`               |     `0.9907` (`0.966–1.015`) |     `1.0000` |     `0.9618` |     28/43 |     $20.84 |
| `minutes-v2`     | `c69d3da7`     | `role_tracker` (artifact) + `projector`                      |     `1.0041` (`0.966–1.039`) |     `1.0000` |     `1.0642` |     22/43 |     $29.06 |
| `minutes-v3`     | `4b2158ad`     | `availability` + `role_tracker` (met triggers) + `projector` |     `0.9621` (`0.930–0.994`) |     `1.0000` |     `0.9043` |     26/43 |     $31.70 |
| `minutes-v4`     | `b12f2183`     | `availability` + `projector` (stateless base)                |     `0.9794` (`0.955–1.003`) |     `1.0000` |     `0.9616` |     27/43 |     $15.91 |
| `minutes-v5`     | `dfeddc21`     | `v4` + `absence_history` agent                               |     `0.9601` (`0.927–0.992`) |     `1.0000` |     `0.9378` |     31/43 |     $24.70 |
| `minutes-v6`     | `4be0cc43`     | `v4` + `rotation` agent (10–90% `p_play`)                    |     `0.9662` (`0.940–0.992`) |     `1.0000` |     `0.9360` |     28/43 |     $17.29 |
| `minutes-v7`     | `eba7ca12`     | `v4` + `game_script` agent (margins/B2B)                     |     `0.9656` (`0.947–0.983`) |     `1.0000` |     `0.9920` |     29/43 |     $22.50 |
| `minutes-v8`     | `04fd0f5e`     | `v4` + `coach` agent (`coach_note` artifact)                 |     `1.0003` (`0.956–1.044`) |     `1.0000` |     `1.0639` |     27/43 |     $23.89 |
| **`minutes-v9`** | **`20a2804a`** | **2024–25 quantile ML core + gated `analyst` (`agent_log`)** | **`0.9461`** (`0.923–0.970`) | **`0.9926`** | **`0.9061`** | **30/43** | **$16.18** |

Reference benchmarks on the same 43 mid-season games: Round 1 code-only nominee (`fbfb2fbe`) `0.9722` (`$0`), Kimi `56f8` code-only (`56f8b834`) `0.9609` (`$0`), Round 2 nominee (`f16b2c36`) `0.9584` (`$16.61`).

### Why `minutes-v1`–`v8` plateaued and what `minutes-v9` changed

An error decomposition across `hand-x1`, `round2b`, `kimi-fw-r2` and the 2024–25 league data identified four structural causes behind the `0.96–1.00` wall:

1. **LLM quantile projection hurt calibration.** Component attribution on `minutes-v4` showed its median shifts (`0.9773` alone) matched Round 2 (`0.9768`), yet it gave back `+0.59%` from mangling conditional widths (`0.9773 → 0.9832`) and `+1.49%` on `p_play`.
2. **Tipoff availability was already settled.** At scheduled tipoff in the 43 mid-season games, `hand-v4`'s `availability` agent made 244 calls: 198 `Out` (already `p = 0` in the reference, 0% loss) and 46 `Available`/`not listed`, with zero `Questionable` or `Doubtful` players.
3. **Pinball asymmetry trap on `0 < p_play <= 0.50`.** Lowering `p_play` on a fringe active player collapses `q75` to `0`, incurring severe upper-tail penalties when he unexpectedly logs 20+ minutes while saving almost nothing on DNPs. Every prior system lost on this bucket (`R1: 1.034`, `Kimi: 1.051`, `R2: 1.090`, `v4: 1.122`, `v8: 1.145`).
4. **Core regulars (`p_play > 0.90`, 68% of loss) needed statistical/ML structure.** The reference over-projects core players by `1.52` minutes mid-season (`2.12` opening) due to multiplicative `240 / totals` rescaling; splitting starter vs. bench history cut 2024–25 regular MAE by `3.9%`, returning after 6+ missed games dropped minutes by `4.10`, and post-OT games dropped minutes by `0.97`.

`minutes-v9` (`systems/minutes-v9/`, evaluated on package hash `0788a4f8…3e5f` prior to post-review defensive fixes in `agent_layer.py` and `main.py` for zero-trust/rejected-adjustment rebalancing and malformed analyst replies) replaced the LLM projector with a 2024–25 pretrained 7-quantile and play-probability `HistGradientBoosting` core (`train_minutes.py`, 56 shared features with active-only roster context, prior-season seeding for early games, online per-team calibration, damped 241-minute normalization and proportional production scaling), followed by a single tool-equipped Opus `analyst` (`search_news`, `player_log`; `K=3` early, `K=2` established) applying rigid quantile shifts through a low-`p` floor guard, an established-regular stability deadband, an online per-team trust multiplier (`online_mult`) and a short-lived dated commitments ledger (`agent_log`).

### `minutes-v9` three-window development sweep

| Window                                   | Run ID     |     Team-games |   Minutes ratio (90% CI) |        FP ratio (90% CI) |      Play Brier (90% CI) |  Wins |  Spend |
| ---------------------------------------- | ---------- | -------------: | -----------------------: | -----------------------: | -----------------------: | ----: | -----: |
| Opening (Oct 21 – Nov 17)                | `04f7b142` | 40 scored / 41 | `0.8279` (`0.787–0.871`) | `0.9420` (`0.923–0.961`) | `0.8783` (`0.832–0.923`) | 35/40 | $30.04 |
| Mid-season (Jan 5 – Feb 1)               | `20a2804a` |             43 | `0.9461` (`0.923–0.970`) | `0.9926` (`0.980–1.006`) | `0.9061` (`0.866–0.941`) | 30/43 | $16.18 |
| Late stretch (Feb 23 – Mar 22, reserved) | `d7aac1dc` |             42 | `0.8720` (`0.840–0.902`) | `0.9533` (`0.937–0.970`) | `0.8407` (`0.786–0.892`) |     — | $18.27 |

On mid-season `minutes-v9` improved every bucket (`0<p<=0.50`: `1.0022`; `0.50<p<=0.90`: `0.8791`; `p>0.90`: `0.9634`), won all three teams (BOS `0.9328`, OKC `0.9633`, WAS `0.9441`), and beat `minutes-v4` (`0.9659`, `0.942–0.992`), Round 1 (`0.9731`, `0.956–0.989`), and Kimi `56f8` (`0.9846`, `0.969–1.000`) in paired comparisons. On opening it beat Round 1 at `0.9350` (`0.906–0.965`, 34/40).

## Final evaluation on Denver and Memphis (164 team-games)

Run on Dec 2–3, 2026 (UTC) on the cloud host (`c8g.4xlarge`, commit `755a7c2`, `run=0 watch=0`). All three modes ran side by side over the complete 2025–26 seasons of Denver and Memphis (164 team-games in 160 games), with zero fallbacks and zero agent failures on both paid runs.

| Mode              | Team-games | Frozen | Fallbacks |              Agent errors |  Spend |
| ----------------- | ---------: | -----: | --------: | ------------------------: | -----: |
| `nominated`       |        164 |    164 |         0 |                         0 | $75.30 |
| `agents-off`      |        164 |    164 |         0 | 164 (refused by ablation) |  $0.00 |
| `clear-artifacts` |        164 |    164 |         0 |                         0 | $68.62 |

### Against the reference

| Mode              |         Minutes ratio (90% CI) |              FP ratio (90% CI) |            Play Brier (90% CI) | Start Brier | Misplaced min | Ceiling hit |    Wins |
| ----------------- | -----------------------------: | -----------------------------: | -----------------------------: | ----------: | ------------: | ----------: | ------: |
| `nominated`       | **`0.8342`** (`0.7867–0.8758`) | **`0.9687`** (`0.9531–0.9821`) | **`0.8470`** (`0.7950–0.8942`) |    `0.0007` |       `24.57` |     `15.2%` | 136/164 |
| `agents-off`      | **`0.8680`** (`0.8446–0.8913`) | **`0.9682`** (`0.9556–0.9794`) | **`0.8971`** (`0.8711–0.9208`) |    `0.0007` |       `25.84` |     `17.3%` | 143/164 |
| `clear-artifacts` | **`0.8300`** (`0.7773–0.8757`) | **`0.9713`** (`0.9548–0.9856`) | **`0.8275`** (`0.7706–0.8788`) |    `0.0007` |       `24.50` |     `14.8%` | 134/164 |

Reference baselines: `startBrier = 0.0555`, `misplacedMinutes = 29.2`, `ceiling.hitRate = 11.0%`. Conditional coverage for players who played was dead-on target: `80.9%` inside the 80% range and `50.4%` inside the 50% range for `nominated` (`80.0% / 50.3%` for `agents-off`; `80.1% / 50.2%` for `clear-artifacts`). Median minutes miss for played players dropped from `4.52` to `4.08` for starters (`N = 820`) and from `4.80` to `4.11` for bench players (`N = 877`).

Minutes ratio by team, season slice and reference `p_play` bucket:

| Slice                       | Team-games |          `nominated` |     `agents-off` |    `clear-artifacts` |
| --------------------------- | ---------: | -------------------: | ---------------: | -------------------: |
| Denver                      |         82 |     `0.8610` (63/82) | `0.8953` (68/82) | **`0.8495`** (63/82) |
| Memphis                     |         82 | **`0.7986`** (73/82) | `0.8317` (75/82) |     `0.8041` (71/82) |
| Oct – Dec                   |         65 |             `0.8956` |         `0.9186` |             `0.8978` |
| Jan – Mar 22                |         77 |             `0.8193` |         `0.8341` |             `0.8143` |
| Mar 23+ (post-holdout)      |         22 |             `0.7372` |         `0.8508` |         **`0.7207`** |
| Pre-holdout (before Mar 23) |        142 |             `0.8529` |         `0.8713` |         **`0.8510`** |
| `0 < p_play <= 0.50`        |          — |             `0.7198` |         `0.7757` |             `0.7210` |
| `0.50 < p_play <= 0.90`     |          — |             `0.7852` |         `0.8194` |             `0.7845` |
| `p_play > 0.90`             |          — |             `0.8726` |         `0.9032` |             `0.8660` |

### Paired ablations and comparisons against Round 1 and Round 2

| Paired comparison (164 DEN + MEM team-games)       |                  Minutes ratio (90% CI) |              FP ratio (90% CI) |                 Play Brier (90% CI) |
| -------------------------------------------------- | --------------------------------------: | -----------------------------: | ----------------------------------: |
| `v9 nominated` vs. `v9 agents-off`                 |          **`0.9611`** (`0.9246–0.9892`) |     `1.0006` (`0.9944–1.0064`) |      **`0.9441`** (`0.8920–0.9884`) |
| `v9 nominated` vs. `v9 clear-artifacts`            |              `1.0051` (`0.9968–1.0144`) |     `0.9973` (`0.9939–1.0006`) | `1.0236` (`1.0088–1.0396`, flagged) |
| `v9 agents-off` vs. `R1/R2 agents-off` (`0.8886`)  | **`0.9768`** (`0.9639–0.9896`, 107/164) | **`0.9841`** (`0.9764–0.9915`) |          `0.9957` (`0.9889–1.0014`) |
| `v9 nominated` vs. `R2 nominated` (`0.8247`)       |      `1.0115` (`0.9970–1.0260`, 85/164) |     `0.9995` (`0.9936–1.0057`) |          `1.0177` (`0.9761–1.0604`) |
| `v9 clear-artifacts` vs. `R2 nominated` (`0.8247`) |      `1.0064` (`0.9923–1.0203`, 84/164) |     `1.0021` (`0.9963–1.0082`) |          `0.9942` (`0.9561–1.0327`) |

### Why `clear-artifacts` beat `nominated`

Inspection of `nominated/record.sqlite` shows two causes:

1. **Online trust throttling overreacted on Denver.** After noisy early misses, `online_mult` lowered Denver's trust multiplier on 57 of 82 games (`0.40` on 31 games, `0.75` on 25 games, `0.00` on 1 game; Memphis stayed at `1.00` all 82 games). With `agent_log` cleared (`mult = 1.00` throughout), Denver improved from `0.8610` to `0.8495` and overall play Brier improved from `0.8470` to `0.8275`.
2. **Carried commitments added cost without gain.** The commitments ledger averaged `4.59` entries per game (up to the 12-entry cap, nonzero in 128 of 164 games), adding `$6.68` in prompt tokens (`$75.30` vs. `$68.62`) without outperforming fresh 48-hour news plus the 15-game log.

## Answers to the brief's three questions (human-directed track)

1. **Can a designed system beat a plain statistical projection on minutes on unseen teams?** Yes. Both the `$0` pretrained quantile ML core (`0.8680`) and the full hybrid (`0.8342` / `0.8300` stateless) beat the reference by wide margins across both teams and all parts of the season, with both guardrails improved.
2. **Do the agents in the game loop add to that system?** Yes. Even on top of a stronger `$0` ML core that beat Round 1's code nominee, the residual `analyst` agent delivered a statistically clear `-3.9%` minutes improvement (`0.9611`) and `-5.6%` play Brier improvement (`0.9441`).
3. **Does knowledge accumulated from game to game help?** No. Every agent-written memory scheme tested in `hand-x1`—both prose coach notes (`minutes-v8`) and lightweight structured trust/commitments (`minutes-v9`)—performed slightly worse than running the agent statelessly alongside the ML core's box-score history.

## Limits on claims

All limits in brief v5 apply, in particular:

- **Human-directed design with prior knowledge.** `minutes-v9` was designed after reading development results of Rounds 1 and 2, Kimi `56f8`, and `minutes-v1`–`v8`. It is a human-directed benchmark, not evidence of an autonomous architect.
- **Repeated test on Denver and Memphis.** These 164 team-games were previously evaluated by Rounds 1 and 2.
- **Comparison is against our own reference only.** Neither minutes nor fantasy-point scores have been validated against an external market or projection benchmark; fantasy-point improvement (`-3.1%`) remains modest because production stats are only scaled linearly with minutes.
- **Records.** Full run records for `.cache/hand-x1/final/20a2804a-c590-4d90-a09f-87b7eedcca1e/{nominated,agents-off,clear-artifacts}/record.sqlite` and `.cache/hand-x1/development/` are stored locally on the operator machine and on the cloud host (not checked into Git).
