"""Runtime DraftKings fantasy production & box-score engine for minutes-v11.

Loads the pretrained 2024-25 production bundle (`train_production.py.binary`),
extracts strictly pre-tip player, team, and opponent box-score histories, and
generates calibrated 7-quantile `fantasy_points`, `points`, `rebounds`, and
`assists` distributions on top of the final (pre- or post-Opus) minutes and
play probabilities.
"""

import glob
import json
import math
import pickle
import sys
import zlib
from collections import defaultdict

import features as MF
import prod_features as PF

_PROD_MODEL = None


def log(*parts):
    print(*parts, file=sys.stderr)


def set_model_for_test(bundle):
    """Allow unit tests or offline evaluators to inject a model bundle directly."""
    global _PROD_MODEL
    _PROD_MODEL = bundle


def load_prod_model():
    global _PROD_MODEL
    if _PROD_MODEL is None:
        paths = sorted(glob.glob("/data/models/train_production*.binary"))
        if not paths:
            return None
        with open(paths[0], "rb") as handle:
            raw = handle.read()
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass
        _PROD_MODEL = pickle.loads(raw)
    return _PROD_MODEL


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


def _load_schedule(con, game_id, team_id):
    tips = {}
    seasons = {}
    opp_id = ""
    is_home = 0.0
    team_tips = defaultdict(list)
    try:
        for gid, season, tip, home, away in con.execute(
            "SELECT game_id, season, scheduled_tipoff, home_team_id, away_team_id FROM schedule"
        ).fetchall():
            g = str(gid)
            t_str = str(tip)
            h_id, a_id = str(home), str(away)
            tips[g] = t_str
            seasons[g] = str(season) if season is not None else None
            if g == str(game_id):
                if h_id == str(team_id):
                    opp_id = a_id
                    is_home = 1.0
                elif a_id == str(team_id):
                    opp_id = h_id
                    is_home = 0.0
            team_tips[h_id].append((t_str, g, a_id))
            team_tips[a_id].append((t_str, g, h_id))
    except Exception as exc:
        log("prod_schedule_err", repr(exc))
    cur_season = seasons.get(str(game_id))
    return tips, seasons, cur_season, opp_id, is_home, team_tips


def _load_profiles_full(con):
    profiles = {}
    col_map = {
        "pos": ("listed_position", "position", "pos"),
        "career_minutes": ("career_minutes",),
        "career_points_per_36": ("career_points_per_36",),
        "career_rebounds_per_36": ("career_rebounds_per_36",),
        "career_assists_per_36": ("career_assists_per_36",),
        "career_steals_per_36": ("career_steals_per_36",),
        "career_blocks_per_36": ("career_blocks_per_36",),
        "career_turnovers_per_36": ("career_turnovers_per_36",),
        "career_three_pointers_made_per_36": ("career_three_pointers_made_per_36",),
        "career_field_goals_attempted_per_36": ("career_field_goals_attempted_per_36",),
        "career_free_throws_attempted_per_36": ("career_free_throws_attempted_per_36",),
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
            for row in con.execute("SELECT " + ",".join(selected) + f" FROM {tbl}").fetchall():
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


def _load_announced_starters(con, game_id, team_id, tip, roster_set):
    try:
        row = con.execute(
            "SELECT starterIds FROM lineups "
            "WHERE game_id=? AND team_id=? AND available_at<? "
            "ORDER BY available_at DESC LIMIT 1",
            (str(game_id), str(team_id), str(tip)),
        ).fetchone()
    except Exception:
        return set()
    if not row or not row[0]:
        return set()
    try:
        return {str(x) for x in json.loads(row[0]) if x is not None and str(x) in roster_set}
    except Exception:
        return set()


def _parse_pgs_row(r, tips):
    gid = str(r.get("game_id") or "")
    tip = tips.get(gid)
    if not tip:
        return None
    status = str(r.get("participation_status") or "")
    if status not in ("played", "dnp", "inactive"):
        return None
    mins = _num(r.get("official_minutes_seconds")) / 60.0
    played = (status == "played") and mins > 0.0
    pts = _num(r.get("official_points")) if played else 0.0
    fga = _num(r.get("official_field_goals_attempted")) if played else 0.0
    tpm = _num(r.get("official_three_pointers_made")) if played else 0.0
    tpa = _num(r.get("official_three_pointers_attempted")) if played else 0.0
    fta = _num(r.get("official_free_throws_attempted")) if played else 0.0
    orb = _num(r.get("official_offensive_rebounds")) if played else 0.0
    reb = _num(r.get("official_rebounds")) if played else 0.0
    ast = _num(r.get("official_assists")) if played else 0.0
    stl = _num(r.get("official_steals")) if played else 0.0
    blk = _num(r.get("official_blocks")) if played else 0.0
    tov = _num(r.get("official_turnovers")) if played else 0.0
    dk_tot, dk_base, dk_bonus, is_dd, is_td = (
        PF.dk_score(pts, tpm, reb, ast, stl, blk, tov)
        if played
        else (0.0, 0.0, 0.0, 0, 0)
    )
    return {
        "gid": gid,
        "tip": tip,
        "season": str(r.get("season") or ""),
        "tid": str(r.get("team_id") or ""),
        "opp": str(r.get("opponent_team_id") or ""),
        "pid": str(r.get("player_id") or ""),
        "played": played,
        "inactive": status == "inactive",
        "starter": bool(r.get("starter")) and played,
        "min": mins if played else 0.0,
        "pts": pts,
        "fga": fga,
        "tpm": tpm,
        "tpa": tpa,
        "fta": fta,
        "orb": orb,
        "reb": reb,
        "ast": ast,
        "stl": stl,
        "blk": blk,
        "tov": tov,
        "dk_tot": dk_tot,
        "dk_base": dk_base,
        "dk_bonus": dk_bonus,
        "is_dd": is_dd,
        "is_td": is_td,
    }


def _load_prod_histories(nba_data, pids, team_id, opp_id, tips, cur_season, prev_season, tip_cutoff, profiles):
    """Query strictly pre-tip player, team, and opponent box-score histories."""
    p_acc = defaultdict(PF.init_acc)
    p_rec = defaultdict(list)
    p_last_tip = {}
    prior_acc = defaultdict(lambda: defaultdict(float))
    t_hist = defaultdict(list)
    t_dvp = defaultdict(list)

    pid_list = sorted(set(str(p) for p in pids))
    if not pid_list or not hasattr(nba_data, "query"):
        return p_acc, p_rec, p_last_tip, {}, t_hist, t_dvp

    # 1. Roster players' history (current + prior season) AND opponent's defensive games (current season)
    marks = ",".join("?" for _ in pid_list)
    pgs_cols = (
        "game_id, season, team_id, opponent_team_id, player_id, "
        "participation_status, starter, official_minutes_seconds, "
        "official_points, official_field_goals_attempted, "
        "official_three_pointers_made, official_three_pointers_attempted, "
        "official_free_throws_attempted, official_offensive_rebounds, "
        "official_rebounds, official_assists, official_steals, "
        "official_blocks, official_turnovers"
    )
    try:
        if opp_id:
            raw_pgs = _to_records(
                nba_data.query(
                    f"SELECT {pgs_cols} FROM player_game_summary "
                    f"WHERE player_id IN ({marks}) OR opponent_team_id = ?",
                    tuple(pid_list) + (str(opp_id),),
                )
            )
        else:
            raw_pgs = _to_records(
                nba_data.query(
                    f"SELECT {pgs_cols} FROM player_game_summary "
                    f"WHERE player_id IN ({marks})",
                    tuple(pid_list),
                )
            )
    except Exception as exc:
        log("prod_pgs_err", repr(exc))
        raw_pgs = []

    prev_cutoff = None
    if prev_season:
        end_yr = MF.season_end_year(prev_season)
        if end_yr is not None:
            prev_cutoff = f"{end_yr}-03-15T00:00:00Z"

    pid_set = set(pid_list)
    cur_by_pid_gp = defaultdict(dict)
    prior_by_pid_gp = defaultdict(dict)
    opp_allowed_by_gid_p = defaultdict(dict)
    for row in raw_pgs:
        rec = _parse_pgs_row(row, tips)
        if rec is None or rec["tip"] >= tip_cutoff:
            continue
        if rec["pid"] in pid_set:
            if not cur_season or rec["season"] == cur_season:
                cur_by_pid_gp[rec["pid"]][rec["gid"]] = rec
            elif prev_season and rec["season"] == prev_season:
                if prev_cutoff is None or rec["tip"] < prev_cutoff:
                    prior_by_pid_gp[rec["pid"]][rec["gid"]] = rec
        if opp_id and rec["opp"] == str(opp_id) and (not cur_season or rec["season"] == cur_season):
            opp_allowed_by_gid_p[rec["gid"]][rec["pid"]] = rec

    opp_allowed_by_gid = {gid: list(pmap.values()) for gid, pmap in opp_allowed_by_gid_p.items()}

    for pid, gmap in prior_by_pid_gp.items():
        for rec in gmap.values():
            if rec["played"] and rec["min"] > 0.0:
                a = prior_acc[pid]
                a["min"] += rec["min"]
                a["g"] += 1.0
                for k in PF.STAT_KEYS:
                    a[k] += rec[k]
                a["is_dd"] += rec["is_dd"]
                a["is_td"] += rec["is_td"]

    for pid, gmap in cur_by_pid_gp.items():
        rows_p = sorted(gmap.values(), key=lambda x: (x["tip"], x["gid"]))
        for rec in rows_p:
            PF.update_acc(p_acc[pid], rec)
            if rec["played"] and rec["min"] > 0.0:
                p_rec[pid].append(rec)
                p_last_tip[pid] = PF.parse_tip(rec["tip"])

    # Build chronological current-season histories for all players who previously faced
    # tonight's opponent so opp_dvp_pos matches training accumulators and is invariant
    # to tonight's forecast roster.
    dvp_rows_by_gp = {}
    if opp_id and opp_allowed_by_gid:
        opp_contrib_pids = sorted(
            {rec["pid"] for rows in opp_allowed_by_gid.values() for rec in rows}
        )
        opp_contrib_set = set(opp_contrib_pids)
        for rows in opp_allowed_by_gid.values():
            for rec in rows:
                dvp_rows_by_gp[(rec["gid"], rec["pid"])] = rec
        for pid in opp_contrib_pids:
            if pid in cur_by_pid_gp:
                for gid_r, rec in cur_by_pid_gp[pid].items():
                    dvp_rows_by_gp[(gid_r, pid)] = rec
        extra_pids = [p for p in opp_contrib_pids if p not in pid_set]
        for i in range(0, len(extra_pids), 400):
            chunk = extra_pids[i : i + 400]
            c_marks = ",".join("?" for _ in chunk)
            try:
                if cur_season:
                    extra_raw = _to_records(
                        nba_data.query(
                            f"SELECT {pgs_cols} FROM player_game_summary "
                            f"WHERE season = ? AND player_id IN ({c_marks})",
                            (cur_season,) + tuple(chunk),
                        )
                    )
                else:
                    extra_raw = _to_records(
                        nba_data.query(
                            f"SELECT {pgs_cols} FROM player_game_summary "
                            f"WHERE player_id IN ({c_marks})",
                            tuple(chunk),
                        )
                    )
            except Exception as exc:
                log("prod_pgs_opp_hist_err", repr(exc))
                extra_raw = []
            for row in extra_raw:
                rec = _parse_pgs_row(row, tips)
                if rec is None or rec["tip"] >= tip_cutoff:
                    continue
                if cur_season and rec["season"] != cur_season:
                    continue
                if rec["pid"] in opp_contrib_set:
                    dvp_rows_by_gp[(rec["gid"], rec["pid"])] = rec

    prior_map = {}
    for pid, a in prior_acc.items():
        m = a["min"]
        if m >= 30.0:
            prior_map[pid] = {
                "min": m,
                "g": a["g"],
                **{k: a[k] / m for k in PF.STAT_KEYS},
                "dd_rate": a["is_dd"] / a["g"],
                "td_rate": a["is_td"] / a["g"],
            }
    for pid in pid_list:
        if pid not in prior_map:
            fb = PF.prior_from_profile(profiles.get(pid))
            if fb is not None:
                prior_map[pid] = fb

    # 2. Team & opponent team_game_summary (current season strictly < tip_cutoff)
    tids_needed = [str(team_id)] + ([str(opp_id)] if opp_id else [])
    try:
        t_marks = ",".join("?" for _ in tids_needed)
        raw_tgs = _to_records(
            nba_data.query(
                "SELECT game_id, season, team_id, opponent_team_id, "
                "official_points, official_field_goals_made, official_field_goals_attempted, "
                "official_free_throws_attempted, official_three_pointers_made, "
                "official_offensive_rebounds, official_rebounds, official_assists, "
                "official_steals, official_blocks, official_turnovers "
                "FROM team_game_summary "
                f"WHERE team_id IN ({t_marks}) OR opponent_team_id IN ({t_marks})",
                tuple(tids_needed) + tuple(tids_needed),
            )
        )
    except Exception as exc:
        log("prod_tgs_err", repr(exc))
        raw_tgs = []

    tgs_by_gt = {}
    for r in raw_tgs:
        gid = str(r.get("game_id") or "")
        tip = tips.get(gid)
        if not tip or tip >= tip_cutoff:
            continue
        if cur_season and str(r.get("season") or "") != cur_season:
            continue
        tid = str(r.get("team_id") or "")
        pts = _num(r.get("official_points"), 114.0)
        fgm = _num(r.get("official_field_goals_made"), 41.0)
        fga = _num(r.get("official_field_goals_attempted"), 88.0)
        fta = _num(r.get("official_free_throws_attempted"), 22.0)
        tpm = _num(r.get("official_three_pointers_made"), 13.5)
        orb = _num(r.get("official_offensive_rebounds"), 10.5)
        reb = _num(r.get("official_rebounds"), 44.0)
        ast = _num(r.get("official_assists"), 26.5)
        stl = _num(r.get("official_steals"), 8.0)
        blk = _num(r.get("official_blocks"), 5.0)
        tov = _num(r.get("official_turnovers"), 14.0)
        poss = max(75.0, fga + 0.44 * fta - orb + tov) if fga > 0.0 else 99.5
        tgs_by_gt[(gid, tid)] = {
            "tip": tip,
            "opp": str(r.get("opponent_team_id") or ""),
            "pts": pts,
            "missed_fg": max(0.0, fga - fgm),
            "tpm": tpm,
            "poss": poss,
            "reb": reb,
            "ast": ast,
            "stl": stl,
            "blk": blk,
            "tov": tov,
        }

    for tid in tids_needed:
        games_t = sorted(
            [(v["tip"], gid, v) for (gid, t), v in tgs_by_gt.items() if t == tid],
            key=lambda x: (x[0], x[1]),
        )
        for tip_g, gid, tg in games_t:
            og = tgs_by_gt.get((gid, tg["opp"]), {})
            opp_pl = opp_allowed_by_gid.get(gid, []) if tid == str(opp_id) else []
            opp_dk = (
                sum(x["dk_tot"] for x in opp_pl if x["played"])
                if opp_pl
                else (
                    og.get("pts", 114.0)
                    + 0.5 * og.get("tpm", 13.5)
                    + 1.25 * og.get("reb", 44.0)
                    + 1.5 * og.get("ast", 26.5)
                    + 2.0 * (og.get("stl", 8.0) + og.get("blk", 5.0))
                    - 0.5 * og.get("tov", 14.0)
                    + 2.5
                )
            )
            t_hist[tid].append(
                {
                    "poss": tg.get("poss", 99.5),
                    "pts": tg.get("pts", 114.0),
                    "missed_fg": tg.get("missed_fg", 47.0),
                    "own_tov": tg.get("tov", 14.0),
                    "opp_pts": og.get("pts", 114.0),
                    "opp_dk": opp_dk,
                    "opp_reb": og.get("reb", 44.0),
                    "opp_ast": og.get("ast", 26.5),
                    "opp_tpm": og.get("tpm", 13.5),
                    "opp_tov": og.get("tov", 14.0),
                    "opp_blk": og.get("blk", 5.0),
                    "opp_stl": og.get("stl", 8.0),
                }
            )
        if tid == str(opp_id) and dvp_rows_by_gp:
            opp_game_order = [gid for _, gid, _ in games_t] if games_t else None
            t_dvp[tid] = PF.build_opp_dvp_history(
                opp_id, dvp_rows_by_gp.values(), game_order=opp_game_order
            )

    return p_acc, p_rec, p_last_tip, prior_map, t_hist, t_dvp


def predict_with_bundle(bundle, fdicts, players_out):
    """Apply pretrained production bundle to feature dicts and return updated player list."""
    feats = bundle["feats"]
    sc = bundle["scaler"]
    direct = bundle["direct"]
    comp = bundle["comp"]
    mod_bonus = bundle["bonus"]
    z_grids = bundle["z_grids"]

    n = len(players_out)
    if n == 0:
        return players_out

    try:
        import numpy as np

        X = np.asarray([[fd[k] for k in feats] for fd in fdicts], dtype=np.float64)
        Xs = sc.transform(X)
        bp = np.asarray([fd["exp_base_fpm"] for fd in fdicts], dtype=np.float64)
        m_mean = np.asarray(
            [PF.dist_mean(p["minutes"], False) for p in players_out], dtype=np.float64
        )
        fpm_dir = (
            bp
            + 0.50 * direct["rg"].predict(Xs)
            + 0.30 * direct["h3"].predict(X)
            + 0.20 * direct["h4"].predict(X)
        )
        fp_dir = np.maximum(0.0, m_mean * fpm_dir)

        comp_fpm = np.zeros(n, dtype=np.float64)
        stat_means = {}
        for cname, (pkey, dk_w, rg_c, h_c) in comp.items():
            pc = np.asarray([fd[pkey] for fd in fdicts], dtype=np.float64)
            pr = rg_c.predict(Xs)
            if h_c is not None:
                c_hat = np.maximum(0.0, pc + 0.55 * pr + 0.45 * h_c.predict(X))
            else:
                c_hat = np.maximum(0.0, pc + pr)
            comp_fpm += dk_w * c_hat
            if cname in ("pts", "reb", "ast"):
                stat_means[cname] = np.maximum(0.0, m_mean * c_hat)

        Xb_rows = []
        for fd, p in zip(fdicts, players_out):
            for mv in p["minutes"]:
                Xb_rows.append(PF.bonus_feature_row(fd, max(0.5, float(mv))))
        Xb = np.asarray(Xb_rows, dtype=np.float64)
        bon_mat = np.maximum(0.0, mod_bonus.predict(Xb)).reshape(n, 7)
        exp_bon = bon_mat @ np.asarray(PF.Q7_WEIGHTS, dtype=np.float64)
        fp_comp = np.maximum(0.0, m_mean * comp_fpm + exp_bon)

        fp_hat = 0.50 * fp_dir + 0.50 * fp_comp
        fp_list = [float(v) for v in fp_hat]
        pts_list = [float(v) for v in stat_means["pts"]]
        reb_list = [float(v) for v in stat_means["reb"]]
        ast_list = [float(v) for v in stat_means["ast"]]
        m_list = [float(v) for v in m_mean]
    except ImportError:
        # Pure-Python fallback for lightweight unit tests with mock bundles
        X = [[fd[k] for k in feats] for fd in fdicts]
        Xs = sc.transform(X)
        bp = [float(fd["exp_base_fpm"]) for fd in fdicts]
        m_list = [PF.dist_mean(p["minutes"], False) for p in players_out]
        p_rg = [float(v) for v in direct["rg"].predict(Xs)]
        p_h3 = [float(v) for v in direct["h3"].predict(X)]
        p_h4 = [float(v) for v in direct["h4"].predict(X)]
        fp_dir = [
            max(0.0, m_list[i] * (bp[i] + 0.50 * p_rg[i] + 0.30 * p_h3[i] + 0.20 * p_h4[i]))
            for i in range(n)
        ]
        comp_fpm = [0.0] * n
        stat_lists = {}
        for cname, (pkey, dk_w, rg_c, h_c) in comp.items():
            pc = [float(fd[pkey]) for fd in fdicts]
            pr = [float(v) for v in rg_c.predict(Xs)]
            ph = [float(v) for v in h_c.predict(X)] if h_c is not None else None
            c_hat = [
                max(0.0, pc[i] + (0.55 * pr[i] + 0.45 * ph[i] if ph is not None else pr[i]))
                for i in range(n)
            ]
            for i in range(n):
                comp_fpm[i] += dk_w * c_hat[i]
            if cname in ("pts", "reb", "ast"):
                stat_lists[cname] = [max(0.0, m_list[i] * c_hat[i]) for i in range(n)]
        Xb_rows = [
            PF.bonus_feature_row(fd, max(0.5, float(mv)))
            for fd, p in zip(fdicts, players_out)
            for mv in p["minutes"]
        ]
        bon_flat = [max(0.0, float(v)) for v in mod_bonus.predict(Xb_rows)]
        fp_list = []
        for i in range(n):
            eb = sum(PF.Q7_WEIGHTS[j] * bon_flat[i * 7 + j] for j in range(7))
            fp_comp_i = max(0.0, m_list[i] * comp_fpm[i] + eb)
            fp_list.append(0.50 * fp_dir[i] + 0.50 * fp_comp_i)
        pts_list = stat_lists["pts"]
        reb_list = stat_lists["reb"]
        ast_list = stat_lists["ast"]

    updated = []
    for i, p in enumerate(players_out):
        np_out = dict(p)
        mq = p["minutes"]
        cm = m_list[i]
        np_out["fantasy_points"] = PF.convolve_quantiles(mq, fp_list[i], cm, z_grids["fp"], 6.0, True)
        np_out["points"] = PF.convolve_quantiles(mq, pts_list[i], cm, z_grids["pts"], 3.0, False)
        np_out["rebounds"] = PF.convolve_quantiles(mq, reb_list[i], cm, z_grids["reb"], 1.5, False)
        np_out["assists"] = PF.convolve_quantiles(mq, ast_list[i], cm, z_grids["ast"], 1.5, False)
        updated.append(np_out)
    return updated


def apply_production(fc, ctx, nba_data_mod=None):
    """Replace production quantiles in `fc` using the pretrained v11 production bundle."""
    bundle = load_prod_model()
    if bundle is None:
        return fc
    try:
        if nba_data_mod is None:
            import nba_data as nba_data_mod  # type: ignore
        con = nba_data_mod.session()
        team_id = str(ctx["teamId"])
        game_id = str(ctx["gameId"])
        tip_cutoff = str(ctx["tip"])
        tip_dt = PF.parse_tip(tip_cutoff)

        tips, seasons, cur_season, opp_id, is_home, team_tips = _load_schedule(
            con, game_id, team_id
        )
        prev_season = _prev_season_label(cur_season)
        profiles = _load_profiles_full(con)
        players_in = fc.get("players") or []
        pids = [str(p["playerId"]) for p in players_in]
        starters_set = _load_announced_starters(con, game_id, team_id, tip_cutoff, set(pids))

        p_acc, p_rec, p_last_tip, prior_map, t_hist, t_dvp = _load_prod_histories(
            nba_data_mod, pids, team_id, opp_id, tips, cur_season, prev_season, tip_cutoff, profiles
        )

        def is_b2b(tid_key):
            if not tid_key:
                return 0.0
            prev_ts = [
                PF.parse_tip(t_s)
                for t_s, g_id, _ in team_tips.get(str(tid_key), [])
                if t_s < tip_cutoff and (not cur_season or seasons.get(g_id) == cur_season)
            ]
            if not prev_ts:
                return 0.0
            return 1.0 if (tip_dt - max(prev_ts)).total_seconds() < 1.5 * 86400.0 else 0.0

        tb2b = is_b2b(team_id)
        ob2b = is_b2b(opp_id)

        roster_entries = []
        for p in players_in:
            pid = str(p["playerId"])
            pv = PF.pos_vec_from_acc(p_acc[pid], profiles.get(pid))
            rate = PF.player_rate_summary(p_acc[pid], p_rec[pid], prior_map.get(pid), pv)
            rest = (
                min(7.0, (tip_dt - p_last_tip[pid]).total_seconds() / 86400.0)
                if pid in p_last_tip
                else 4.0
            )
            c_min_mean = PF.dist_mean(p["minutes"], False)
            pr_p = prior_map.get(pid)
            pr_mpg = (pr_p["min"] / max(1.0, pr_p["g"])) if pr_p else 0.0
            base_m = max(rate["m_cond_ewm"], pr_mpg if p_acc[pid]["n_pl"] < 5.0 else 0.0)
            if base_m <= 1.0:
                base_m = c_min_mean
            roster_entries.append(
                {
                    "pid": pid,
                    "pv": pv,
                    "rate": rate,
                    "is_starter": 1.0
                    if (pid in starters_set or float(p.get("p_start", 0.0)) >= 0.5)
                    else 0.0,
                    "p_play": float(p.get("p_play", 0.0)),
                    "pred_min": c_min_mean,
                    "base_m": base_m,
                    "rest_days": rest,
                }
            )

        fdicts = PF.build_team_game_features(
            roster_entries,
            lambda pv, th=t_hist[team_id], oh=t_hist[opp_id], od=t_dvp[opp_id]: PF.team_env_summary(
                th, oh, od, pv
            ),
            tb2b,
            ob2b,
            is_home,
        )
        updated_players = predict_with_bundle(bundle, fdicts, players_in)
        out = dict(fc)
        out["players"] = updated_players
        return out
    except Exception as exc:
        log("prod_apply_err", repr(exc))
        return fc
