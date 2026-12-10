"""Two-pass ML minutes core for minutes-v10.

Produces a complete, calibrated pregame forecast before the stateless analyst
runs:
  1. Reads pre-tip `player_reference`, `lineups`, `injury_teams`/`injury_players`,
     `schedule`, and a single per-game shard query over `player_game_summary`
     joined with `team_game_summary` (covering all roster players across both
     the previous and current season, for any team).
  2. Builds clean pre-tanking prior-season summaries blended with rookie draft-
     pick, two-way, and veteran career priors.
  3. Extracts the 81 Pass-1 features (Q1-Q3 vs. garbage-time stints, continuous
     positional competition, active-only missing-teammate workload, role splits)
     and runs Pass-1 -> Pass-2 team-aware stacked predictions.
  4. Blends Pass-1 and Pass-2 (0.25 early / 0.50 established), blends isotonic
     ML play probability with reference (0.85 early / 0.65 established) plus
     announced-starter lock and injury-status caps, and blends minutes quantiles
     with reference (0.0 early / 0.10 established).
  5. Applies the clean starter-only Vegas blowout shift (`|spread| > 7.5`) and
     spread-aware damped joint allocation toward ~241.5 team minutes.
  6. Scales conditional production quantiles proportionally with minutes shifts.
"""

import copy
import glob
import json
import math
import pickle
import sys
import zlib
from collections import defaultdict

import features as F
import prod_model as P

TAUS = F.TAUS
STATS = ("minutes", "points", "rebounds", "assists", "fantasy_points")
TARGET_TEAM_MINUTES = 241.5

# Winning Stage 1 ML core parameters (`c9_p2_5050_sb14_m`)
W_P2_MID = 0.50
W_P2_EARLY = 0.25
EARLY_P2_GAMES = 6
EARLY_PLAY_GAMES = 8
W_ML_PLAY_EARLY = 0.85
W_ML_PLAY_MID = 0.65
W_REF_EARLY = 0.0
W_REF_MID = 0.10
BLOWOUT_SPREAD_THRESH = 7.5
BLOWOUT_STARTER_K = 0.14
ALLOC_DAMP = 0.75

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
            raw = handle.read()
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass
        _MODEL = pickle.loads(raw)
    return _MODEL


def ensure_monotone(vals, lo=0.0, hi=58.0):
    return F.ensure_monotone(vals, lo=lo, hi=hi)


def pinball_minutes(p, q, y):
    return F.pinball_minutes(p, q, y)


def scale_production_player(ref_player, new_player):
    """Scale conditional production quantiles with the minutes median shift."""
    out = dict(new_player)
    old_m = float(ref_player["minutes"][3])
    new_m = float(new_player["minutes"][3])
    ratio = min(1.80, max(0.45, (new_m + 1.0) / (old_m + 1.0)))
    if abs(ratio - 1.0) < 1e-4:
        return out
    for stat in ("points", "rebounds", "assists"):
        out[stat] = ensure_monotone(
            [float(v) * ratio for v in ref_player[stat]], 0.0, 1e6
        )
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


def _isnan(v):
    try:
        return math.isnan(float(v))
    except Exception:
        return False


def _num(v, default=0.0):
    if v is None or _isnan(v):
        return default
    try:
        return float(v)
    except Exception:
        return default


def _to_records(obj):
    if obj is None:
        return []
    if isinstance(obj, list):
        return obj
    if hasattr(obj, "to_dict"):
        return obj.to_dict("records")
    return list(obj)


def _prev_season_label(season):
    if not season:
        return None
    try:
        y = int(str(season)[:4]) - 1
        return f"{y}-{(y + 1) % 100:02d}"
    except Exception:
        return None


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


def _load_profiles(con):
    """Load static pre-season player profiles from player_reference / player_profiles."""
    profiles = {}
    col_map = {
        "name": ("full_name", "player_name", "display_name", "name"),
        "pos": ("listed_position", "position", "pos"),
        "height_cm": ("height_cm",),
        "weight_kg": ("weight_kg",),
        "two_way": ("two_way",),
        "draft_pick": ("draft_overall_pick",),
        "undrafted": ("undrafted",),
        "exp": ("completed_nba_seasons",),
        "age": ("age_at_cutoff",),
        "career_gp": ("career_games_played",),
        "career_gs": ("career_games_started",),
        "career_mpg": ("career_minutes_per_game",),
    }
    for tbl in ("player_reference", "player_profiles"):
        try:
            cols = [r[1] for r in con.execute(f"PRAGMA table_info({tbl})")]
            if not cols:
                continue
            low = {c.lower(): c for c in cols}
            idc = next((low[k] for k in ("player_id", "playerid", "id") if k in low), None)
            if not idc:
                continue
            selected = [idc]
            keys = ["_id"]
            for field, cands in col_map.items():
                found = next((low[c] for c in cands if c in low), None)
                if found:
                    selected.append(found)
                    keys.append(field)
            for row in con.execute(
                "SELECT " + ",".join(selected) + f" FROM {tbl}"
            ).fetchall():
                rec = dict(zip(keys, row))
                pid = str(rec["_id"])
                prof = profiles.setdefault(pid, {})
                for field in keys[1:]:
                    val = rec.get(field)
                    if val is not None and not _isnan(val) and field not in prof:
                        prof[field] = val
        except Exception:
            pass
    return profiles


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


def _current_injuries(con, team_id, game_id, tip):
    """Return ({pid: raw_status}, {pid: 'Status (reason)'}) from the latest pre-tip report."""
    status_only = {}
    full_desc = {}
    try:
        r = con.execute(
            "SELECT available_at, observed_state FROM injury_teams "
            "WHERE game_id=? AND team_id=? AND available_at<? "
            "ORDER BY available_at DESC LIMIT 1",
            (str(game_id), str(team_id), str(tip)),
        ).fetchone()
        if r and r[1] == "players_listed":
            for pid, st, rs in con.execute(
                "SELECT player_id, status, reason FROM injury_players "
                "WHERE game_id=? AND team_id=? AND available_at=?",
                (str(game_id), str(team_id), r[0]),
            ).fetchall():
                if pid is not None:
                    spid = str(pid)
                    s_st = str(st or "")
                    status_only[spid] = s_st
                    full_desc[spid] = s_st + (f" ({str(rs)[:60]})" if rs else "")
    except Exception as exc:
        log("injury_err", repr(exc))
    return status_only, full_desc


def _load_game_history(nba_data, pids, team_id, tips, cur_season, prev_season, tip_cutoff):
    """Single-scan load of player_game_summary + team_game_summary across shards.

    Returns:
      - cur_rows_by_pid: {pid: [chronological pre-tip current-season game dicts]}
      - prev_rows: [pre-tip previous-season game dicts for prior computation]
      - team_tips_cur: sorted list of pre-tip current-season tip timestamps for `team_id`
      - team_margins: {game_id: int_margin} for `team_id`
      - multi_season: {pid: [sorted summary dicts across seasons for briefing]}
    """
    cur_rows_by_pid = defaultdict(list)
    prev_rows = []
    team_tips_set = set()
    team_margins = {}
    multi = defaultdict(list)
    if not pids:
        return cur_rows_by_pid, prev_rows, [], team_margins, multi

    pid_list = sorted(set(str(p) for p in pids))
    pid_set = set(pid_list)
    rows = []
    used_join = False
    try:
        if hasattr(nba_data, "query"):
            marks = ",".join("?" for _ in pid_list)
            params = tuple(pid_list) + (str(team_id),)
            try:
                rows = _to_records(
                    nba_data.query(
                        "SELECT g.game_id, g.season, g.team_id, g.player_id, "
                        "g.participation_status, g.starter, g.official_minutes_seconds, "
                        "g.official_personal_fouls, g.overtime_minutes, "
                        "g.fourth_quarter_minutes, g.minutes_by_period, "
                        "g.first_entry_clock_ms_by_period, "
                        "g.official_points, g.official_rebounds, "
                        "g.official_offensive_rebounds, g.official_assists, "
                        "g.official_blocks, g.official_three_pointers_attempted, "
                        "t.official_final_margin AS team_margin "
                        "FROM player_game_summary g "
                        "LEFT JOIN team_game_summary t "
                        "  ON t.game_id = g.game_id AND t.team_id = g.team_id "
                        f"WHERE g.player_id IN ({marks}) OR g.team_id = ?",
                        params,
                    )
                )
                used_join = True
            except Exception:
                rows = _to_records(
                    nba_data.query(
                        "SELECT game_id, season, team_id, player_id, "
                        "participation_status, starter, official_minutes_seconds, "
                        "official_personal_fouls, overtime_minutes "
                        f"FROM player_game_summary WHERE player_id IN ({marks})",
                        tuple(pid_list),
                    )
                )
        else:
            rows = _to_records(
                nba_data.table(
                    "player_game_summary",
                    "game_id, season, team_id, player_id, participation_status, "
                    "starter, official_minutes_seconds, official_personal_fouls, "
                    "overtime_minutes, fourth_quarter_minutes, minutes_by_period, "
                    "first_entry_clock_ms_by_period, official_points, official_rebounds, "
                    "official_offensive_rebounds, official_assists, official_blocks, "
                    "official_three_pointers_attempted",
                )
            )
    except Exception as exc:
        log("pgs_query_err", repr(exc))
        return cur_rows_by_pid, prev_rows, [], team_margins, multi

    # Fallback margin lookup from team_period_scores if join wasn't available
    fallback_margins = {}
    if not used_join:
        try:
            tps = (
                _to_records(
                    nba_data.query(
                        "SELECT game_id, team_id, points FROM team_period_scores"
                    )
                )
                if hasattr(nba_data, "query")
                else _to_records(
                    nba_data.table("team_period_scores", "game_id, team_id, points")
                )
            )
            by_g = defaultdict(lambda: defaultdict(int))
            for r in tps:
                if r.get("points") is not None:
                    by_g[str(r.get("game_id"))][str(r.get("team_id"))] += int(
                        r["points"]
                    )
            for gid, tots in by_g.items():
                if len(tots) == 2:
                    ts = list(tots.keys())
                    fallback_margins[(gid, ts[0])] = float(tots[ts[0]] - tots[ts[1]])
                    fallback_margins[(gid, ts[1])] = float(tots[ts[1]] - tots[ts[0]])
        except Exception:
            pass

    parsed_cur = []
    for r in rows:
        gid = str(r.get("game_id") or "")
        tid = str(r.get("team_id") or "")
        pid = str(r.get("player_id") or "")
        gtip = tips.get(gid, "")
        if gtip and gtip >= str(tip_cutoff):
            continue
        season = str(r.get("season") or "")
        status = str(r.get("participation_status") or "")

        margin_val = r.get("team_margin")
        if margin_val is None or _isnan(margin_val):
            margin = fallback_margins.get((gid, tid), 0.0)
        else:
            margin = float(margin_val)

        if cur_season and season == cur_season and tid == str(team_id) and gtip:
            team_tips_set.add(gtip)
            team_margins[gid] = int(round(margin))

        if pid not in pid_set:
            continue
        if status not in ("played", "dnp", "inactive"):
            continue

        mins = _num(r.get("official_minutes_seconds"), 0.0) / 60.0
        played = (status == "played") and mins > 0.0
        started = bool(r.get("starter")) and played
        fouls = int(_num(r.get("official_personal_fouls"), 0.0))
        ot_m = _num(r.get("overtime_minutes"), 0.0)
        q123, q4, first_q, q1_s = F.parse_period_fields(
            r.get("minutes_by_period"),
            r.get("first_entry_clock_ms_by_period"),
            r.get("fourth_quarter_minutes"),
            total_min=mins if played else 0.0,
        )

        entry = {
            "gid": gid,
            "tip": gtip,
            "season": season,
            "team_id": tid,
            "pid": pid,
            "status": status,
            "played": played,
            "was_inactive": status == "inactive",
            "started": started,
            "minutes": mins if played else 0.0,
            "ot": ot_m > 0.0,
            "foul_trouble": fouls >= 5,
            "blowout": abs(margin) >= 20.0,
            "q123": q123 if played else 0.0,
            "q4": q4 if played else 0.0,
            "first_q": first_q if played else 0,
            "q1_s": q1_s if played else None,
            "margin": margin,
            "pts": _num(r.get("official_points"), 0.0) if played else 0.0,
            "reb": _num(r.get("official_rebounds"), 0.0) if played else 0.0,
            "orb": _num(r.get("official_offensive_rebounds"), 0.0) if played else 0.0,
            "ast": _num(r.get("official_assists"), 0.0) if played else 0.0,
            "blk": _num(r.get("official_blocks"), 0.0) if played else 0.0,
            "tpa": _num(r.get("official_three_pointers_attempted"), 0.0)
            if played
            else 0.0,
        }

        if cur_season and season == cur_season:
            parsed_cur.append(entry)
        elif prev_season and season == prev_season:
            prev_rows.append(entry)

        multi[pid].append(
            {
                "game_id": gid,
                "team_id": tid,
                "season": season,
                "tip": gtip,
                "status": status,
                "played": played,
                "started": started,
                "minutes": entry["minutes"],
            }
        )

    parsed_cur.sort(key=lambda e: (e["tip"], e["gid"], e["pid"]))
    for e in parsed_cur:
        cur_rows_by_pid[e["pid"]].append(e)
    for pid in multi:
        multi[pid].sort(key=lambda x: (x["tip"], x["game_id"]))

    team_tips_cur = sorted(F.parse_tip(t) for t in team_tips_set)
    return cur_rows_by_pid, prev_rows, team_tips_cur, team_margins, multi


# ---------------------------------------------------------------- model inference


def _pred_ens(qm, X):
    import numpy as np

    qs = {}
    for tau in TAUS:
        models = qm[tau]
        if isinstance(models, (list, tuple)):
            qs[tau] = np.mean([m.predict(X) for m in models], axis=0)
        else:
            qs[tau] = np.asarray(models.predict(X), dtype=np.float64)

    anchor = qm.get("_anchor")
    if anchor is not None:
        h1, h2, et, rg = anchor
        anc = (
            0.38 * np.asarray(h1.predict(X), dtype=np.float64)
            + 0.30 * np.asarray(h2.predict(X), dtype=np.float64)
            + 0.20 * np.asarray(et.predict(X), dtype=np.float64)
            + 0.12 * np.asarray(rg.predict(X), dtype=np.float64)
        )
        shift = 0.70 * (anc - qs[0.50])
        for tau in TAUS:
            qs[tau] = qs[tau] + shift
    return qs


def predict_hybrid_passes(fdicts, bundle):
    """Run Pass-1 -> Pass-2 stacked predictions; falls back gracefully on mock bundles."""
    if not bundle or not fdicts:
        return None, None, None, None
    try:
        try:
            import numpy as np

            X1 = np.asarray(
                [[fd[k] for k in bundle["feats_p1"]] for fd in fdicts],
                dtype=np.float32,
            )
            qs1 = _pred_ens(bundle["qm1"], X1)
            pp1 = np.asarray(bundle["clf1"].predict_proba(X1)[:, 1], dtype=np.float64)
            pp1_st = np.copy(pp1)
            for j, fd in enumerate(fdicts):
                if fd["is_starter"] > 0.5:
                    pp1_st[j] = max(pp1_st[j], 0.99)
            F.add_pass2_features(fdicts, np.clip(qs1[0.50], 0.0, 48.0), pp1_st)
            X2 = np.asarray(
                [[fd[k] for k in bundle["feats_p2"]] for fd in fdicts],
                dtype=np.float32,
            )
            qs2 = _pred_ens(bundle["qm2"], X2)
            pp2 = np.asarray(bundle["clf2"].predict_proba(X2)[:, 1], dtype=np.float64)
            return qs1, pp1, qs2, pp2
        except ImportError:
            # Pure-Python path for lightweight unit tests without numpy
            X1 = [[fd[k] for k in bundle["feats_p1"]] for fd in fdicts]
            qs1 = {tau: [float(v) for v in bundle["qm1"][tau].predict(X1)] for tau in TAUS}
            pp1 = [float(r[1]) for r in bundle["clf1"].predict_proba(X1)]
            pp1_st = [
                max(pp1[j], 0.99) if fdicts[j]["is_starter"] > 0.5 else pp1[j]
                for j in range(len(fdicts))
            ]
            p1_m = [min(48.0, max(0.0, v)) for v in qs1[0.50]]
            F.add_pass2_features(fdicts, p1_m, pp1_st)
            X2 = [[fd[k] for k in bundle["feats_p2"]] for fd in fdicts]
            qs2 = {tau: [float(v) for v in bundle["qm2"][tau].predict(X2)] for tau in TAUS}
            pp2 = [float(r[1]) for r in bundle["clf2"].predict_proba(X2)]
            return qs1, pp1, qs2, pp2
    except Exception as exc:
        log("predict_err", repr(exc))
        return None, None, None, None


# ---------------------------------------------------------------- core forecast


def spread_target_minutes(spread):
    abs_spr = abs(float(spread)) if spread is not None else 5.0
    if abs_spr < 6.0:
        return 242.0
    if abs_spr < 10.0:
        return 241.2
    return 240.4


def joint_allocate_minutes(players_out, inact_map, target_min, damp=ALLOC_DAMP):
    """Spread-aware damped joint allocation of expected team minutes."""
    active_idx = [
        i for i, p in enumerate(players_out) if not inact_map.get(str(p["playerId"]), False)
    ]
    tot_exp = sum(
        float(players_out[i]["p_play"]) * F.dist_mean_min(players_out[i]["minutes"])
        for i in active_idx
    )
    if not (140.0 < tot_exp < 340.0):
        return players_out
    delta_total = float(damp) * (float(target_min) - tot_exp)
    weights = []
    for i in active_idx:
        p = players_out[i]
        pp = float(p["p_play"])
        rng = p["minutes"]
        iqr = max(2.5, float(rng[4]) - float(rng[2]))
        cap_w = 0.85 if float(rng[3]) >= 33.0 else 1.15
        weights.append((pp ** 1.3) * iqr * cap_w)
    ws = sum(weights)
    if ws <= 1e-6:
        return players_out
    for i, w in zip(active_idx, weights):
        p = players_out[i]
        pp = float(p["p_play"])
        if pp >= 0.08:
            sh = max(-4.5, min(4.5, (delta_total * (w / ws)) / max(0.35, pp)))
            p["minutes"] = ensure_monotone([float(v) + sh for v in p["minutes"]], 0.0, 58.0)
    return players_out


def base_forecast(ctx, nba_data_mod=None):
    """Build the v10 two-pass ML base forecast and rich diagnostic context."""
    ref = ctx["reference"]
    roster_ids = [str(r["playerId"]) for r in ctx["roster"]]
    inact_map = {str(r["playerId"]): bool(r.get("inactive")) for r in ctx["roster"]}
    target_min = spread_target_minutes(ctx.get("spread"))
    diag = {
        "starters": set(),
        "missed_streak": {},
        "role_change": {},
        "margins": {},
        "profiles": {},
        "multi_season": {},
        "injury_status": {},
        "injury_full": {},
        "stint_summary": {},
        "model_loaded": False,
        "team_games_count": 0,
        "target_team_min": target_min,
    }
    try:
        if nba_data_mod is None:
            import nba_data as nba_data_mod
        con = nba_data_mod.session()
        team = str(ctx["teamId"])
        game_id = str(ctx["gameId"])
        tip_str = str(ctx["tip"])
        cur_tip = F.parse_tip(tip_str)

        tips, _seasons, cur_season, _team_sched = _schedule_info(con, team, game_id)
        prev_season = _prev_season_label(cur_season)
        profiles = _load_profiles(con)
        diag["profiles"] = profiles

        roster_set = set(roster_ids)
        starters, lineup_at = _announced_starters(con, game_id, team, tip_str, roster_set)
        has_lineup = len(starters) >= 4
        diag["starters"] = starters
        diag["lineup_at"] = lineup_at

        inj_status, inj_full = _current_injuries(con, team, game_id, tip_str)
        diag["injury_status"] = inj_status
        diag["injury_full"] = inj_full

        cur_by_pid, prev_rows, team_tips_cur, team_margins, multi = _load_game_history(
            nba_data_mod, roster_ids, team, tips, cur_season, prev_season, tip_str
        )
        diag["margins"] = team_margins
        diag["multi_season"] = multi

        history = [h for h in (ctx.get("referenceHistory") or []) if h.get("errors")]
        n_team_games = max(len(team_tips_cur), len(history))
        diag["team_games_count"] = n_team_games

        # Build clean pre-tanking prior-season summaries
        prev_cutoff = None
        prev_end_yr = F.season_end_year(prev_season)
        if prev_end_yr is not None:
            prev_cutoff = f"{prev_end_yr}-03-16T00:00:00Z"
        priors_prev = F.clean_prior_from_prev_season(
            prev_rows, profiles=profiles, cutoff_iso=prev_cutoff
        )

        # Team schedule density features
        team_b2b = (
            1.0
            if (
                team_tips_cur
                and (cur_tip - team_tips_cur[-1]).total_seconds() / 86400.0 < 1.5
            )
            else 0.0
        )
        team_g7d = float(
            sum(
                1
                for t0 in team_tips_cur[-6:]
                if (cur_tip - t0).total_seconds() < 7.0 * 86400.0
            )
        )
        tctx = {"team_b2b": team_b2b, "team_g7d": team_g7d}

        ref_players = ref["players"]
        fdicts = []
        for rp in ref_players:
            pid = str(rp["playerId"])
            inact = inact_map.get(pid, False)
            is_st = (
                (1.0 if (pid in starters and not inact) else 0.0)
                if has_lineup
                else (0.0 if inact else float(rp.get("p_start", 0.0)))
            )
            phist = cur_by_pid.get(pid, [])
            lt = F.parse_tip(phist[-1]["tip"]) if (phist and phist[-1].get("tip")) else None
            rest = (cur_tip - lt).total_seconds() / 86400.0 if lt else 3.0
            prof = profiles.get(pid)
            prior = F.rookie_or_profile_prior(
                pid, priors_prev.get(pid), prof, is_starter=is_st
            )
            fd = F.build_player_feat(phist, is_st, rest, inact, prior, prof, tctx)
            fdicts.append(fd)

            diag["missed_streak"][pid] = int(fd["missed_streak"])
            diag["role_change"][pid] = bool(
                abs(fd["role_m_delta"]) >= 4.0
                or fd["is_spot_starter"] >= 0.5
                or fd["is_benched_starter"] >= 0.5
            )
            diag["stint_summary"][pid] = {
                "q123_10": round(float(fd["q123_10"]), 1),
                "fh10": round(float(fd["fh10"]), 2),
                "gt_share": round(float(fd["gt_share"]), 2),
                "dnp_streak": int(fd["dnp_streak"]),
                "two_way": bool((prof or {}).get("two_way")),
                "pos": (prof or {}).get("pos") or "",
            }

        F.add_team_context_v10(fdicts)

        bundle = load_model()
        diag["model_loaded"] = bundle is not None
        qs1, pp1, qs2, pp2 = predict_hybrid_passes(fdicts, bundle)

        wp2 = W_P2_EARLY if n_team_games < EARLY_P2_GAMES else W_P2_MID
        w_ml_play = (
            W_ML_PLAY_EARLY if n_team_games < EARLY_PLAY_GAMES else W_ML_PLAY_MID
        )
        w_ref = W_REF_EARLY if n_team_games < EARLY_PLAY_GAMES else W_REF_MID
        abs_spr = abs(float(ctx["spread"])) if ctx.get("spread") is not None else 5.0
        has_full_lineup = len(starters) >= 5

        players_out = []
        for idx, (rp, fd) in enumerate(zip(ref_players, fdicts)):
            p = copy.deepcopy(rp)
            pid = str(rp["playerId"])
            inact = inact_map.get(pid, False)
            is_starter = pid in starters

            if inact:
                p["p_play"] = 0.0
                p["p_start"] = 0.0
                p["minutes"] = ensure_monotone(rp["minutes"], 0.0, 58.0)
            else:
                ref_p = float(rp["p_play"])
                inj_st = str(inj_status.get(pid) or "").lower()

                if qs1 is not None and pp1 is not None and qs2 is not None and pp2 is not None:
                    ml_p = (1.0 - wp2) * float(pp1[idx]) + wp2 * float(pp2[idx])
                    if has_lineup and is_starter:
                        pp = 0.995
                    elif inj_st.startswith("out"):
                        pp = 0.02
                    else:
                        if ref_p >= 0.94 and fd["fh10"] >= 0.75 and fd["dnp_streak"] == 0:
                            pp = max(ref_p, ml_p)
                        else:
                            pp = w_ml_play * ml_p + (1.0 - w_ml_play) * ref_p
                        if inj_st.startswith("doubtful"):
                            pp = min(pp, 0.18)
                        elif inj_st.startswith("questionable"):
                            pp = min(pp, 0.58)
                        pp = min(0.995, max(0.01, pp))

                    raw_q = []
                    for j, t in enumerate(TAUS):
                        q_ml = (1.0 - wp2) * float(qs1[t][idx]) + wp2 * float(qs2[t][idx])
                        raw_q.append((1.0 - w_ref) * q_ml + w_ref * float(rp["minutes"][j]))
                    rng = ensure_monotone(raw_q, 0.0, 58.0)
                else:
                    pp = 0.995 if (has_lineup and is_starter) else ref_p
                    if inj_st.startswith("out") and not (has_lineup and is_starter):
                        pp = 0.02
                    elif inj_st.startswith("doubtful") and not (has_lineup and is_starter):
                        pp = min(pp, 0.18)
                    elif inj_st.startswith("questionable") and not (has_lineup and is_starter):
                        pp = min(pp, 0.58)
                    rng = ensure_monotone(rp["minutes"], 0.0, 58.0)

                # Clean starter-only Vegas blowout shift
                if abs_spr > BLOWOUT_SPREAD_THRESH:
                    exc = min(10.0, abs_spr - BLOWOUT_SPREAD_THRESH)
                    if fd["is_starter"] > 0.5 or rng[3] >= 27.0:
                        rng = ensure_monotone(
                            [v - BLOWOUT_STARTER_K * exc for v in rng], 0.0, 58.0
                        )

                p["p_play"] = float(min(1.0, max(0.0, pp)))
                if starters:
                    if is_starter:
                        p["p_start"] = float(min(p["p_play"], 0.995))
                    elif has_full_lineup:
                        p["p_start"] = float(min(p["p_play"], 0.002))
                    else:
                        p["p_start"] = float(min(p["p_play"], float(rp["p_start"])))
                else:
                    p["p_start"] = float(min(p["p_play"], float(rp["p_start"])))
                p["minutes"] = rng

            players_out.append(p)

        # Spread-aware damped joint 241.5-min allocation
        if qs1 is not None:
            players_out = joint_allocate_minutes(
                players_out, inact_map, target_min, damp=ALLOC_DAMP
            )

        ref_by_id = {str(p["playerId"]): p for p in ref_players}
        players_out = [
            scale_production_player(ref_by_id[str(p["playerId"])], p)
            for p in players_out
        ]

        fc = {"version": "forecast-v1", "gameId": ctx["gameId"], "players": players_out}
        fc = P.apply_production(fc, ctx, nba_data_mod=nba_data_mod)
        log(
            "base_core model=%s wp2=%.2f w_ref=%.2f starters=%d n_tg=%d spread=%s target=%.1f"
            % (
                diag["model_loaded"],
                wp2,
                w_ref,
                len(starters),
                n_team_games,
                ctx.get("spread"),
                target_min,
            )
        )
        if valid_forecast(fc, roster_ids):
            return fc, diag
        log("base_core_invalid_fallback")
    except Exception as exc:
        log("base_core_error", repr(exc))
    return copy.deepcopy(ref), diag
