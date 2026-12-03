"""Calibrated statistical/ML minutes core using the 2024-25 pretrained model.

Produces a complete, calibrated forecast before the analyst agent runs:
  1. Applies inactive flags and announced starting lineups (strictly < tip).
  2. Runs the 2024-25 pretrained 7-quantile and play-probability models using
     shared features (active-only team context, role splits, return-from-absence,
     prior-game context, and prior-season seeding for early-season games).
  3. Selects the ML blend weight online from this team's earlier released games.
  4. Applies regularized online per-team quantile residual calibration.
  5. Enforces the low-p pinball asymmetry floor (never crushes 0 < ref_p <= 0.50).
  6. Applies damped team-total normalization toward 241.0 minutes.
  7. Scales production quantiles proportionally with minutes changes.
"""

import copy
import glob
import json
import math
import pickle
import sys
from collections import defaultdict

import features as F

TAUS = F.TAUS
STATS = ("minutes", "points", "rebounds", "assists", "fantasy_points")
W_CHOICES = (0.0, 0.25, 0.50, 0.65)
DEFAULT_W_ML = 0.50
PLAY_ML_WEIGHT = 0.20
EARLY_PLAY_ML_GAMES = 8
QCAL_K = 150.0
TARGET_TEAM_MINUTES = 241.0

_MODEL = None


def log(*parts):
    print(*parts, file=sys.stderr)


def set_model_for_test(bundle):
    """Allow unit tests to inject a mock model bundle without pickle files."""
    global _MODEL
    _MODEL = bundle


def load_model():
    global _MODEL
    if _MODEL is None:
        paths = sorted(glob.glob("/data/models/train_minutes*.binary"))
        if not paths:
            return None
        with open(paths[0], "rb") as handle:
            _MODEL = pickle.load(handle)
    return _MODEL


# ---------------------------------------------------------------- scoring utils


def cond_quantile(q, u):
    """Inverse of the environment's piecewise-linear conditional minutes CDF."""
    q = [float(x) for x in q]
    if u <= TAUS[0]:
        return q[0] * (u / TAUS[0])
    if u >= TAUS[-1]:
        gap = q[6] - q[5]
        return q[6] + gap * ((u - TAUS[-1]) / (1.0 - TAUS[-1])) if gap > 0 else q[6]
    for i in range(6):
        if TAUS[i] <= u <= TAUS[i + 1]:
            frac = (u - TAUS[i]) / (TAUS[i + 1] - TAUS[i])
            return q[i] + frac * (q[i + 1] - q[i])
    return q[3]


def pinball_minutes(p, q, y):
    tot = 0.0
    p = float(p)
    y = float(y)
    for t in TAUS:
        if p <= 1e-9 or t <= 1.0 - p:
            x = 0.0
        else:
            x = cond_quantile(q, min(1.0, (t - (1.0 - p)) / p))
        tot += t * (y - x) if y >= x else (1.0 - t) * (x - y)
    return tot / len(TAUS)


def ensure_monotone(vals, lo=0.0, hi=58.0):
    out = [min(hi, max(lo, float(v))) for v in vals]
    for i in range(1, len(out)):
        if out[i] < out[i - 1]:
            out[i] = out[i - 1]
    return out


def scale_production_player(ref_player, new_player):
    """Scale conditional production quantiles with the minutes median shift."""
    out = dict(new_player)
    old_m = float(ref_player["minutes"][3])
    new_m = float(new_player["minutes"][3])
    ratio = min(1.80, max(0.45, (new_m + 1.0) / (old_m + 1.0)))
    if abs(ratio - 1.0) < 1e-4:
        return out
    for stat in ("points", "rebounds", "assists"):
        out[stat] = ensure_monotone([float(v) * ratio for v in ref_player[stat]], 0.0, 1e6)
    out["fantasy_points"] = ensure_monotone(
        [float(v) * ratio for v in ref_player["fantasy_points"]], -10.0, 1e6
    )
    return out


def valid_forecast(forecast, roster_ids):
    try:
        wanted = [str(x) for x in roster_ids]
        players = forecast.get("players") or []
        ids = [str(p["playerId"]) for p in players]
        if len(ids) != len(wanted) or set(ids) != set(wanted):
            return False
        for p in players:
            play, start = float(p["p_play"]), float(p["p_start"])
            if not (math.isfinite(play) and math.isfinite(start)):
                return False
            if not (0.0 <= play <= 1.0 and 0.0 <= start <= play + 1e-9):
                return False
            for key in STATS:
                vals = [float(v) for v in p[key]]
                if len(vals) != 7 or any(not math.isfinite(v) for v in vals):
                    return False
                if any(vals[i] > vals[i + 1] + 1e-9 for i in range(6)):
                    return False
                if key == "minutes" and (vals[0] < 0.0 or vals[-1] > 58.0):
                    return False
                if key in ("points", "rebounds", "assists") and vals[0] < 0.0:
                    return False
                if key == "fantasy_points" and vals[0] < -10.0:
                    return False
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- data helpers


def _to_records(obj):
    if obj is None:
        return []
    if isinstance(obj, list):
        return obj
    if hasattr(obj, "to_dict"):
        return obj.to_dict("records")
    return list(obj)


def _announced_starters(con, game_id, team_id, tip, roster_set):
    try:
        row = con.execute(
            "SELECT starterIds, available_at, startingLineup FROM lineups "
            "WHERE game_id=? AND team_id=? AND available_at<? "
            "ORDER BY available_at DESC LIMIT 1",
            (str(game_id), str(team_id), str(tip)),
        ).fetchone()
    except Exception as exc:
        log("lineup_query_err", repr(exc))
        return set(), None
    if not row or not row[0]:
        return set(), None
    try:
        raw_ids = json.loads(row[0])
        matched = {str(x) for x in raw_ids if x is not None and str(x) in roster_set}
        return matched, row[1]
    except Exception:
        return set(), None


def _schedule_info(con, team_id, game_id):
    tips = {}
    seasons = {}
    team_games = []
    try:
        for gid, season, tip, home, away in con.execute(
            "SELECT game_id, season, scheduled_tipoff, home_team_id, away_team_id FROM schedule"
        ).fetchall():
            g = str(gid)
            tips[g] = str(tip)
            seasons[g] = str(season) if season is not None else None
            if str(home) == str(team_id) or str(away) == str(team_id):
                team_games.append((str(tip), g, str(home) == str(team_id)))
    except Exception as exc:
        log("schedule_err", repr(exc))
    team_games.sort()
    cur_season = seasons.get(str(game_id))
    return tips, seasons, cur_season, team_games


def _prev_season_label(season):
    if not season:
        return None
    try:
        y = int(str(season)[:4]) - 1
        return f"{y}-{(y + 1) % 100:02d}"
    except Exception:
        return None


def _load_margins(nba_data, game_ids, team_id):
    """Map game_id -> team's final margin from team_period_scores."""
    if not game_ids:
        return {}
    by_game = defaultdict(lambda: defaultdict(int))
    try:
        if hasattr(nba_data, "query"):
            marks = ",".join("?" for _ in game_ids)
            rows = _to_records(
                nba_data.query(
                    f"SELECT game_id, team_id, points FROM team_period_scores "
                    f"WHERE game_id IN ({marks})",
                    tuple(game_ids),
                )
            )
        else:
            rows = _to_records(
                nba_data.table("team_period_scores", "game_id, team_id, period, points")
            )
        wanted = set(game_ids)
        for r in rows:
            g = str(r.get("game_id"))
            if g not in wanted:
                continue
            pts = r.get("points")
            if pts is not None:
                by_game[g][str(r.get("team_id"))] += int(pts)
    except Exception as exc:
        log("margins_err", repr(exc))
        return {}
    out = {}
    t = str(team_id)
    for gid, totals in by_game.items():
        if t in totals and len(totals) >= 2:
            opp = [v for k, v in totals.items() if k != t]
            if opp:
                out[gid] = totals[t] - opp[0]
    return out


def _load_player_summaries(nba_data, pids, tips, cur_season, prev_season, tip_cutoff):
    """Load targeted player_game_summary rows for roster/history players.

    Returns:
      - cur_flags: {(game_id, player_id): (ot_bool, foul_trouble_bool)}
      - prior_stats: {player_id: {avg_min, start_rate, play_rate, n_games, std_min}}
      - multi_season_rows: {player_id: [sorted game dicts across seasons]}
    """
    cur_flags = {}
    prior_raw = defaultdict(list)
    multi = defaultdict(list)
    if not pids:
        return cur_flags, {}, multi
    pid_list = sorted(set(str(p) for p in pids))
    try:
        if hasattr(nba_data, "query"):
            marks = ",".join("?" for _ in pid_list)
            rows = _to_records(
                nba_data.query(
                    "SELECT game_id, team_id, player_id, season, starter, "
                    "participation_status, official_minutes_seconds, "
                    "official_personal_fouls, overtime_minutes "
                    f"FROM player_game_summary WHERE player_id IN ({marks})",
                    tuple(pid_list),
                )
            )
        else:
            rows = _to_records(
                nba_data.table(
                    "player_game_summary",
                    "game_id, team_id, player_id, season, starter, "
                    "participation_status, official_minutes_seconds, "
                    "official_personal_fouls, overtime_minutes",
                )
            )
    except Exception as exc:
        log("pgs_query_err", repr(exc))
        return cur_flags, {}, multi

    pid_set = set(pid_list)
    for r in rows:
        pid = str(r.get("player_id"))
        if pid not in pid_set:
            continue
        gid = str(r.get("game_id"))
        gtip = tips.get(gid, "")
        if gtip and gtip >= str(tip_cutoff):
            continue
        sec = r.get("official_minutes_seconds")
        mins = float(sec) / 60.0 if sec is not None and not _isnan(sec) else 0.0
        status = str(r.get("participation_status") or "")
        played = (status == "played") and mins > 0.0
        started = bool(r.get("starter")) and played
        fouls = int(r.get("official_personal_fouls") or 0) if not _isnan(r.get("official_personal_fouls")) else 0
        ot_m = float(r.get("overtime_minutes") or 0.0) if not _isnan(r.get("overtime_minutes")) else 0.0
        season = str(r.get("season") or "")

        if cur_season and season == cur_season:
            cur_flags[(gid, pid)] = (ot_m > 0.0, fouls >= 5)
        if prev_season and season == prev_season:
            prior_raw[pid].append((played, started, mins))
        multi[pid].append(
            {
                "game_id": gid,
                "team_id": str(r.get("team_id") or ""),
                "season": season,
                "tip": gtip,
                "status": status,
                "played": played,
                "started": started,
                "minutes": mins,
            }
        )

    prior_stats = {}
    for pid, entries in prior_raw.items():
        played_mins = [m for pl, _, m in entries if pl]
        if not played_mins:
            continue
        n_pl = len(played_mins)
        avg = sum(played_mins) / n_pl
        sr = sum(1.0 for pl, st, _ in entries if pl and st) / n_pl
        pr = min(1.0, n_pl / max(1.0, float(len(entries))))
        std = (
            math.sqrt(sum((m - avg) ** 2 for m in played_mins) / n_pl)
            if n_pl > 1
            else 5.5
        )
        prior_stats[pid] = {
            "avg_min": avg,
            "start_rate": sr,
            "play_rate": pr,
            "n_games": n_pl,
            "std_min": std,
        }
    for pid in multi:
        multi[pid].sort(key=lambda x: (x["tip"], x["game_id"]))
    return cur_flags, prior_stats, multi


def _isnan(v):
    try:
        return math.isnan(float(v))
    except Exception:
        return False


def _predict_bundle(bundle, full_rows):
    """Run pretrained quantile + play models on a list of feature vectors."""
    if not bundle or not full_rows:
        return None, None
    try:
        try:
            import numpy as np

            X = np.asarray(full_rows, dtype=np.float32)
            Xp = X[:, bundle["play_indices"]]
        except ImportError:
            X = full_rows
            Xp = [[r[i] for i in bundle["play_indices"]] for r in full_rows]

        q_cols = [bundle["quantiles"][t].predict(X) for t in TAUS]
        n = len(full_rows)
        q_preds = []
        for i in range(n):
            row_q = [float(q_cols[j][i]) for j in range(7)]
            q_preds.append(ensure_monotone(row_q, 0.0, 58.0))

        pm = bundle.get("play_model")
        p_preds = None
        if pm is not None:
            proba = pm.predict_proba(Xp)
            p_preds = [float(proba[i][1]) for i in range(n)]
        return q_preds, p_preds
    except Exception as exc:
        log("predict_err", repr(exc))
        return None, None


# ---------------------------------------------------------------- core forecast


def _apply_blend(
    ref_players,
    q_preds,
    p_preds,
    starters,
    inact_map,
    w_ml,
    q_offsets,
    use_play_ml=False,
):
    """Produce blended player forecasts for one game from reference + ML preds."""
    out = []
    has_full_lineup = len(starters) >= 5
    for idx, rp in enumerate(ref_players):
        p = copy.deepcopy(rp)
        pid = str(p["playerId"])
        ref_p = float(rp["p_play"])
        is_inact = bool(inact_map.get(pid, False))
        is_starter = pid in starters

        if is_inact:
            p["p_play"] = 0.0
            p["p_start"] = 0.0
        else:
            new_p = ref_p
            if use_play_ml and p_preds is not None and not is_starter and ref_p < 0.92:
                ml_p = max(0.0, min(1.0, float(p_preds[idx])))
                cand_p = (1.0 - PLAY_ML_WEIGHT) * ref_p + PLAY_ML_WEIGHT * ml_p
                # Pinball asymmetry floor: never aggressively push low-p active players down
                if 0.001 < ref_p <= 0.50:
                    cand_p = max(cand_p, 0.92 * ref_p)
                new_p = cand_p
            if is_starter:
                new_p = max(new_p, 0.995)
            p["p_play"] = max(0.0, min(1.0, new_p))
            if starters:
                if is_starter:
                    p["p_start"] = min(p["p_play"], 0.995)
                elif has_full_lineup:
                    p["p_start"] = min(p["p_play"], 0.002)
                else:
                    p["p_start"] = min(p["p_play"], float(p["p_start"]))
            else:
                p["p_start"] = min(p["p_play"], float(p["p_start"]))

        if q_preds is not None and w_ml > 0.0:
            blended = [
                (1.0 - w_ml) * float(rp["minutes"][j]) + w_ml * float(q_preds[idx][j])
                for j in range(7)
            ]
        else:
            blended = [float(x) for x in rp["minutes"]]

        if q_offsets is not None:
            blended = [blended[j] + q_offsets[j] for j in range(7)]
        p["minutes"] = ensure_monotone(blended, 0.0, 58.0)
        out.append(p)

    # Damped team-total normalization toward 241.0 minutes
    expected = sum(float(p["p_play"]) * float(p["minutes"][3]) for p in out)
    if expected > 10.0:
        factor = max(0.85, min(1.18, (TARGET_TEAM_MINUTES / expected) ** 0.5))
        for p in out:
            p["minutes"] = ensure_monotone(
                [float(v) * factor for v in p["minutes"]], 0.0, 58.0
            )
    return out


def _online_select_weight(hist_eval):
    """Choose w_ml in W_CHOICES minimizing unconditional pinball loss on prior games."""
    if len(hist_eval) < 6:
        return DEFAULT_W_ML, {}
    totals = {w: 0.0 for w in W_CHOICES}
    for rec in hist_eval:
        for w in W_CHOICES:
            cand = _apply_blend(
                rec["ref_players"],
                rec["q_preds"],
                rec["p_preds"],
                rec["starters"],
                rec["inact_map"],
                w,
                None,
            )
            game_loss = 0.0
            for p in cand:
                y = rec["actuals"].get(str(p["playerId"]), 0.0)
                game_loss += pinball_minutes(p["p_play"], p["minutes"], y)
            totals[w] += game_loss / max(1, len(cand))
    best = min(W_CHOICES, key=lambda w: totals[w])
    # Require a small margin to move away from default 0.50
    if totals[best] >= totals[DEFAULT_W_ML] - 0.02:
        best = DEFAULT_W_ML
    return best, {str(k): round(v / len(hist_eval), 4) for k, v in totals.items()}


def _online_quantile_offsets(hist_eval, w_ml):
    """Regularized per-team conditional quantile residual offsets from prior games."""
    if len(hist_eval) < 5:
        return [0.0] * 7
    res_by_q = [[] for _ in range(7)]
    for rec in hist_eval:
        cand = _apply_blend(
            rec["ref_players"],
            rec["q_preds"],
            rec["p_preds"],
            rec["starters"],
            rec["inact_map"],
            w_ml,
            None,
        )
        for p in cand:
            pid = str(p["playerId"])
            if not rec["played_map"].get(pid, False):
                continue
            y = rec["actuals"].get(pid, 0.0)
            for j in range(7):
                res_by_q[j].append(y - float(p["minutes"][j]))
    n_obs = len(res_by_q[0])
    if n_obs < 20:
        return [0.0] * 7
    offsets = []
    shrink = n_obs / (n_obs + QCAL_K)
    for j, tau in enumerate(TAUS):
        vals = sorted(res_by_q[j])
        pos = tau * (len(vals) - 1)
        lo = int(math.floor(pos))
        hi = min(len(vals) - 1, lo + 1)
        q_err = vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)
        offsets.append(max(-2.5, min(2.5, shrink * q_err)))
    return offsets


def base_forecast(ctx, nba_data_mod=None):
    """Build the calibrated statistical/ML forecast and diagnostic context."""
    ref = ctx["reference"]
    roster_ids = [str(r["playerId"]) for r in ctx["roster"]]
    inact_map = {str(r["playerId"]): bool(r.get("inactive")) for r in ctx["roster"]}
    diag = {
        "starters": set(),
        "missed_streak": {},
        "role_change": {},
        "margins": {},
        "prior_stats": {},
        "multi_season": {},
        "w_ml": DEFAULT_W_ML,
        "q_offsets": [0.0] * 7,
        "model_loaded": False,
        "team_games_count": 0,
    }
    try:
        if nba_data_mod is None:
            import nba_data as nba_data_mod
        con = nba_data_mod.session()
        team = str(ctx["teamId"])
        game_id = str(ctx["gameId"])
        tip_str = str(ctx["tip"])
        cur_tip = F.parse_tip(tip_str)

        tips, seasons, cur_season, team_sched = _schedule_info(con, team, game_id)
        prev_season = _prev_season_label(cur_season)

        history = [h for h in (ctx.get("referenceHistory") or []) if h.get("errors")]
        diag["team_games_count"] = len(history)
        hist_gids = [str(h["gameId"]) for h in history]

        all_pids = set(roster_ids)
        for h in history:
            for p in h.get("forecast", {}).get("players", []):
                all_pids.add(str(p["playerId"]))

        margins = _load_margins(nba_data_mod, hist_gids, team)
        diag["margins"] = margins
        cur_flags, prior_stats, multi = _load_player_summaries(
            nba_data_mod, all_pids, tips, cur_season, prev_season, tip_str
        )
        diag["prior_stats"] = prior_stats
        diag["multi_season"] = multi

        bundle = load_model()
        diag["model_loaded"] = bundle is not None

        # Walk through referenceHistory chronologically to build player histories
        # AND out-of-sample predictions for online blend selection / calibration.
        player_hist = defaultdict(list)
        player_last_tip = {}
        hist_eval = []

        for h in history:
            hgid = str(h["gameId"])
            htip_str = tips.get(hgid, tip_str)
            htip = F.parse_tip(htip_str)
            h_ref_players = h["forecast"]["players"]
            h_roster_set = {str(p["playerId"]) for p in h_ref_players}
            h_starters, _ = _announced_starters(con, hgid, team, htip_str, h_roster_set)
            h_inact = {
                str(p["playerId"]): (float(p.get("p_play", 1.0)) <= 0.001)
                for p in h_ref_players
            }

            raw_f = []
            for p in h_ref_players:
                pid = str(p["playerId"])
                lt = player_last_tip.get(pid)
                rest = (htip - lt).total_seconds() / 86400.0 if lt else 3.0
                st_val = (
                    (1.0 if pid in h_starters else 0.0)
                    if len(h_starters) >= 5
                    else float(p.get("p_start", 0.0))
                )
                raw_f.append(
                    F.extract_player_features(
                        player_hist[pid],
                        st_val,
                        rest,
                        inactive=h_inact[pid],
                        prior=prior_stats.get(pid),
                    )
                )
            full_f = F.add_team_context(raw_f)
            hq, hp = _predict_bundle(bundle, full_f)

            actuals = {}
            played_map = {}
            margin = margins.get(hgid, 0)
            is_blowout = abs(margin) >= 20
            for e in h.get("errors") or []:
                pid = str(e["playerId"])
                pl = bool(e.get("played"))
                mins = float((e.get("actual") or {}).get("minutes") or 0.0) if pl else 0.0
                st = bool(e.get("started")) and pl
                actuals[pid] = mins
                played_map[pid] = pl
                ot_flag, foul_flag = cur_flags.get((hgid, pid), (False, False))
                player_hist[pid].append(
                    {
                        "minutes": mins,
                        "played": pl,
                        "started": st,
                        "ot": ot_flag,
                        "foul_trouble": foul_flag,
                        "blowout": is_blowout,
                    }
                )
                player_last_tip[pid] = htip

            hist_eval.append(
                {
                    "ref_players": h_ref_players,
                    "q_preds": hq,
                    "p_preds": hp,
                    "starters": h_starters,
                    "inact_map": h_inact,
                    "actuals": actuals,
                    "played_map": played_map,
                }
            )

        # Online selection of ML blend weight and team quantile residual calibration
        w_ml, w_diag = _online_select_weight(hist_eval)
        q_offsets = _online_quantile_offsets(hist_eval, w_ml)
        diag["w_ml"] = w_ml
        diag["w_diag"] = w_diag
        diag["q_offsets"] = [round(x, 3) for x in q_offsets]

        # Tonight's forecast
        roster_set = set(roster_ids)
        starters, lineup_at = _announced_starters(con, game_id, team, tip_str, roster_set)
        diag["starters"] = starters
        diag["lineup_at"] = lineup_at

        tonight_raw = []
        ref_players = ref["players"]
        for rp in ref_players:
            pid = str(rp["playerId"])
            hist = player_hist[pid]
            lt = player_last_tip.get(pid)
            rest = (cur_tip - lt).total_seconds() / 86400.0 if lt else 3.0
            st_val = (
                (1.0 if pid in starters else 0.0)
                if len(starters) >= 5
                else (1.0 if pid in starters else float(rp.get("p_start", 0.0)))
            )
            fv = F.extract_player_features(
                hist,
                st_val,
                rest,
                inactive=inact_map.get(pid, False),
                prior=prior_stats.get(pid),
            )
            tonight_raw.append(fv)
            diag["missed_streak"][pid] = int(fv[F.FEAT_INDEX["missed_streak"]])
            diag["role_change"][pid] = bool(fv[F.FEAT_INDEX["role_change"]] >= 0.5)

        tonight_full = F.add_team_context(tonight_raw)
        tq, tp = _predict_bundle(bundle, tonight_full)
        players_out = _apply_blend(
            ref_players,
            tq,
            tp,
            starters,
            inact_map,
            w_ml,
            q_offsets,
            use_play_ml=(len(history) < EARLY_PLAY_ML_GAMES),
        )
        ref_by_id = {str(p["playerId"]): p for p in ref_players}
        players_out = [
            scale_production_player(ref_by_id[str(p["playerId"])], p)
            for p in players_out
        ]

        fc = {"version": "forecast-v1", "gameId": ctx["gameId"], "players": players_out}
        log(
            "base_core model=%s w_ml=%.2f starters=%d hist=%d offsets=%s"
            % (diag["model_loaded"], w_ml, len(starters), len(history), diag["q_offsets"])
        )
        if valid_forecast(fc, roster_ids):
            return fc, diag
        log("base_core_invalid_fallback")
    except Exception as exc:
        log("base_core_error", repr(exc))
    return copy.deepcopy(ref), diag
