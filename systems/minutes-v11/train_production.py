"""Pretrained 2024-25 DraftKings fantasy production & box-score rate ensemble.

Built by the evaluation service with only the 2024-25 training export mounted.
Uses the exact same pure-Python feature pipeline in `prod_features.py` as
runtime inference. Excludes late-season tanking weeks (after March 24 of the
season's end year) when a full season is present.

Trains a pure-scikit-learn hybrid production ensemble:
  - Direct DK FP/min residual ensemble (Ridge + depth-3 HGBR + depth-4 HGBR)
    trained with geometric sample weighting `sqrt(actual_min * pred_min)` to
    eliminate hot-hand selection bias while remaining total-FP calibrated.
  - Component-wise per-minute models (PTS, 3PM, REB, AST, STL, BLK, TOV) plus
    a depth-3 HGBR DraftKings double-double / triple-double bonus model.
  - 3-fold game-grouped OOF empirical standardized residual grids (`z_grids`)
    for `fantasy_points`, `points`, `rebounds`, and `assists` convolved with
    the `minutes-v10` 7-quantile minutes distribution at inference time.
"""

import pickle
import sqlite3
import zlib
from collections import defaultdict

import features as MF
import prod_features as PF


def _load_team_game_summary(con):
    tgs = {}
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(team_game_summary)")}
    except Exception:
        return tgs
    if not cols:
        return tgs

    def ce(name, default_sql="0"):
        return name if name in cols else default_sql

    sql = f"""
        SELECT game_id, team_id,
               {ce('opponent_team_id', "''")},
               {ce('official_points', '0')},
               {ce('official_field_goals_made', '0')},
               {ce('official_field_goals_attempted', '0')},
               {ce('official_free_throws_attempted', '0')},
               {ce('official_three_pointers_made', '0')},
               {ce('official_offensive_rebounds', '0')},
               {ce('official_rebounds', '0')},
               {ce('official_assists', '0')},
               {ce('official_steals', '0')},
               {ce('official_blocks', '0')},
               {ce('official_turnovers', '0')}
        FROM team_game_summary
    """
    for r in con.execute(sql):
        gid, tid = str(r[0]), str(r[1])
        pts = float(r[3] or 0.0)
        fgm = float(r[4] or 0.0)
        fga = float(r[5] or 0.0)
        fta = float(r[6] or 0.0)
        tpm = float(r[7] or 0.0)
        orb = float(r[8] or 0.0)
        reb = float(r[9] or 0.0)
        ast = float(r[10] or 0.0)
        stl = float(r[11] or 0.0)
        blk = float(r[12] or 0.0)
        tov = float(r[13] or 0.0)
        poss = max(75.0, fga + 0.44 * fta - orb + tov) if fga > 0.0 else 99.5
        tgs[(gid, tid)] = {
            "opp": str(r[2] or ""),
            "pts": pts if pts > 0.0 else 114.0,
            "missed_fg": max(0.0, fga - fgm) if fga > 0.0 else 47.0,
            "tpm": tpm,
            "poss": poss,
            "reb": reb if reb > 0.0 else 44.0,
            "ast": ast if ast > 0.0 else 26.5,
            "stl": stl,
            "blk": blk,
            "tov": tov if tov > 0.0 else 14.0,
        }
    return tgs


def build_training_dataset(path):
    """Extract chronological production training rows from the training SQLite DB."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tgs = _load_team_game_summary(con)
        pgs_cols = {r[1] for r in con.execute("PRAGMA table_info(player_game_summary)")}

        def ce(name, default_sql="0"):
            return f"g.{name}" if name in pgs_cols else default_sql

        sql = f"""
            SELECT g.game_id, g.team_id, {ce('opponent_team_id', "''")},
                   g.player_id, g.participation_status, g.starter,
                   g.official_minutes_seconds,
                   {ce('official_points', '0')},
                   {ce('official_field_goals_made', '0')},
                   {ce('official_field_goals_attempted', '0')},
                   {ce('official_three_pointers_made', '0')},
                   {ce('official_three_pointers_attempted', '0')},
                   {ce('official_free_throws_made', '0')},
                   {ce('official_free_throws_attempted', '0')},
                   {ce('official_offensive_rebounds', '0')},
                   {ce('official_rebounds', '0')},
                   {ce('official_assists', '0')},
                   {ce('official_steals', '0')},
                   {ce('official_blocks', '0')},
                   {ce('official_turnovers', '0')},
                   s.scheduled_tipoff, s.season, s.home_team_id, s.away_team_id
            FROM player_game_summary g
            JOIN schedule s ON g.game_id = s.game_id
            WHERE g.participation_status IN ('played', 'dnp', 'inactive')
            ORDER BY s.scheduled_tipoff, g.game_id, g.team_id, g.player_id
        """
        rows = con.execute(sql).fetchall()
    finally:
        con.close()

    by_tg = defaultdict(list)
    seasons_seen = set()
    for r in rows:
        gid, tid, opp, pid = str(r[0]), str(r[1]), str(r[2] or ""), str(r[3])
        status = str(r[4] or "")
        tip_str = str(r[20])
        if r[21]:
            seasons_seen.add(str(r[21]))
        home_tid, away_tid = str(r[22] or ""), str(r[23] or "")
        if not opp:
            opp = away_tid if home_tid == tid else home_tid
        mins = float(r[6] or 0.0) / 60.0
        played = (status == "played") and mins > 0.0
        inact = status == "inactive"
        pts = float(r[7] or 0.0) if played else 0.0
        fga = float(r[9] or 0.0) if played else 0.0
        tpm = float(r[10] or 0.0) if played else 0.0
        tpa = float(r[11] or 0.0) if played else 0.0
        fta = float(r[13] or 0.0) if played else 0.0
        orb = float(r[14] or 0.0) if played else 0.0
        reb = float(r[15] or 0.0) if played else 0.0
        ast = float(r[16] or 0.0) if played else 0.0
        stl = float(r[17] or 0.0) if played else 0.0
        blk = float(r[18] or 0.0) if played else 0.0
        tov = float(r[19] or 0.0) if played else 0.0
        dk_tot, dk_base, dk_bonus, is_dd, is_td = (
            PF.dk_score(pts, tpm, reb, ast, stl, blk, tov)
            if played
            else (0.0, 0.0, 0.0, 0, 0)
        )
        by_tg[(tip_str, gid, tid)].append(
            {
                "pid": pid,
                "opp": opp,
                "is_home": 1.0 if home_tid == tid else 0.0,
                "played": played,
                "inactive": inact,
                "starter": bool(r[5]) and played,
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
        )

    cutoff_iso = None
    if len(by_tg) > 400 and seasons_seen:
        end_yr = MF.season_end_year(sorted(seasons_seen)[-1])
        if end_yr is not None:
            cutoff_iso = f"{end_yr}-03-25T00:00:00Z"

    games = defaultdict(list)
    for (tip_str, gid, tid), plist in by_tg.items():
        if cutoff_iso and tip_str >= cutoff_iso:
            continue
        games[(tip_str, gid)].append((tid, plist))

    p_acc = defaultdict(PF.init_acc)
    p_rec = defaultdict(list)
    p_all = defaultdict(list)
    p_last_tip = {}
    t_hist = defaultdict(list)
    t_dvp = defaultdict(list)
    t_tips = defaultdict(list)
    min_team_games = 4 if len(games) > 100 else 0
    train_rows = []

    for tip_str, gid in sorted(games):
        tip_dt = PF.parse_tip(tip_str)
        t_entries = games[(tip_str, gid)]
        for tid, plist in t_entries:
            opp = plist[0]["opp"]
            is_home = plist[0]["is_home"]
            tb2b = (
                1.0
                if (
                    t_tips[tid]
                    and (tip_dt - t_tips[tid][-1]).total_seconds() < 1.5 * 86400.0
                )
                else 0.0
            )
            ob2b = (
                1.0
                if (
                    t_tips[opp]
                    and (tip_dt - t_tips[opp][-1]).total_seconds() < 1.5 * 86400.0
                )
                else 0.0
            )
            roster_entries = []
            for r in plist:
                pid = r["pid"]
                pv = PF.pos_vec_from_acc(p_acc[pid], None)
                rate = PF.player_rate_summary(p_acc[pid], p_rec[pid], None, pv)
                rest = (
                    min(7.0, (tip_dt - p_last_tip[pid]).total_seconds() / 86400.0)
                    if pid in p_last_tip
                    else 4.0
                )
                ra = p_all[pid][-8:]
                p_play = (
                    0.0
                    if r["inactive"]
                    else (
                        0.98
                        if r["starter"]
                        else min(0.95, max(0.15, (sum(ra) + 2.0) / (len(ra) + 4.0)))
                    )
                )
                pred_min = rate["m_cond_ewm"]
                if r["starter"] and pred_min < 22.0:
                    pred_min = 0.5 * pred_min + 0.5 * 26.0
                roster_entries.append(
                    {
                        "pid": pid,
                        "pv": pv,
                        "rate": rate,
                        "is_starter": 1.0 if r["starter"] else 0.0,
                        "p_play": p_play,
                        "pred_min": pred_min,
                        "base_m": rate["m_cond_ewm"],
                        "rest_days": rest,
                        "raw": r,
                    }
                )
            if len(t_tips[tid]) >= min_team_games:
                fdicts = PF.build_team_game_features(
                    roster_entries,
                    lambda pv, th=t_hist[tid], oh=t_hist[opp], od=t_dvp[opp]: PF.team_env_summary(
                        th, oh, od, pv
                    ),
                    tb2b,
                    ob2b,
                    is_home,
                )
                for e, f in zip(roster_entries, fdicts):
                    r = e["raw"]
                    if r["played"] and r["min"] >= 1.0:
                        train_rows.append(
                            {
                                "gid": gid,
                                "f": f,
                                "y_min": r["min"],
                                "pred_min": e["pred_min"],
                                "y_dk": r["dk_tot"],
                                "y_bonus": r["dk_bonus"],
                                "y_pts": r["pts"],
                                "y_tpm": r["tpm"],
                                "y_reb": r["reb"],
                                "y_ast": r["ast"],
                                "y_stl": r["stl"],
                                "y_blk": r["blk"],
                                "y_tov": r["tov"],
                            }
                        )

        by_tid_p = {tid: plist for tid, plist in t_entries}
        for tid, plist in t_entries:
            opp = plist[0]["opp"]
            tg = tgs.get((gid, tid), {})
            og = tgs.get((gid, opp), {})
            opp_pl = by_tid_p.get(opp, [])
            t_hist[tid].append(
                {
                    "poss": tg.get("poss", 99.5),
                    "pts": tg.get("pts", 114.0),
                    "missed_fg": tg.get("missed_fg", 47.0),
                    "own_tov": tg.get("tov", 14.0),
                    "opp_pts": og.get("pts", 114.0),
                    "opp_dk": sum(x["dk_tot"] for x in opp_pl if x["played"])
                    if opp_pl
                    else 232.0,
                    "opp_reb": og.get("reb", 44.0),
                    "opp_ast": og.get("ast", 26.5),
                    "opp_tpm": og.get("tpm", 13.5),
                    "opp_tov": og.get("tov", 14.0),
                    "opp_blk": og.get("blk", 5.0),
                    "opp_stl": og.get("stl", 8.0),
                }
            )
            gd = gm = wd = wm = bd = bm = 0.0
            for x in opp_pl:
                if x["played"] and x["min"] > 0.0:
                    xpv = PF.pos_vec_from_acc(p_acc[x["pid"]], None)
                    gd += xpv[0] * x["dk_tot"]
                    gm += xpv[0] * x["min"]
                    wd += xpv[1] * x["dk_tot"]
                    wm += xpv[1] * x["min"]
                    bd += xpv[2] * x["dk_tot"]
                    bm += xpv[2] * x["min"]
            t_dvp[tid].append((gd, gm, wd, wm, bd, bm))
            t_tips[tid].append(tip_dt)
            for r in plist:
                PF.update_acc(p_acc[r["pid"]], r)
                p_all[r["pid"]].append(1 if r["played"] else 0)
                if r["played"] and r["min"] > 0.0:
                    p_rec[r["pid"]].append(r)
                    p_last_tip[r["pid"]] = tip_dt

    return train_rows


def fit_production_bundle(train_rows):
    """Train the v11 production bundle from chronological training rows."""
    import numpy as np
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler

    feats = list(PF.PROD_FEATS)
    X = np.asarray([[r["f"][k] for k in feats] for r in train_rows], dtype=np.float64)
    y_min = np.asarray([r["y_min"] for r in train_rows], dtype=np.float64)
    p_min = np.asarray([max(2.0, r["pred_min"]) for r in train_rows], dtype=np.float64)
    y_dk = np.asarray([r["y_dk"] for r in train_rows], dtype=np.float64)
    y_bonus = np.asarray([r["y_bonus"] for r in train_rows], dtype=np.float64)
    bp = np.asarray([r["f"]["exp_base_fpm"] for r in train_rows], dtype=np.float64)
    y_res = (y_dk / y_min) - bp

    w_geo = np.sqrt(np.clip(y_min, 1.0, 48.0) * np.clip(p_min, 2.0, 44.0))
    sc = StandardScaler().fit(X)
    Xs = sc.transform(X)

    min_leaf = max(5, min(100, len(train_rows) // 40))
    rg = Ridge(alpha=2500.0).fit(Xs, y_res, sample_weight=w_geo)
    h3 = HistGradientBoostingRegressor(
        max_iter=240,
        learning_rate=0.03,
        max_depth=3,
        min_samples_leaf=min_leaf,
        l2_regularization=12.0,
        random_state=42,
        early_stopping=False,
    ).fit(X, y_res, sample_weight=w_geo)
    h4 = HistGradientBoostingRegressor(
        max_iter=240,
        learning_rate=0.03,
        max_depth=4,
        min_samples_leaf=min_leaf,
        l2_regularization=15.0,
        random_state=43,
        early_stopping=False,
    ).fit(X, y_res, sample_weight=w_geo)

    comp = {}
    for cname, pkey, dk_w in PF.COMP_SPECS:
        yc = np.asarray([r[f"y_{cname}"] for r in train_rows], dtype=np.float64) / y_min
        pc = np.asarray([r["f"][pkey] for r in train_rows], dtype=np.float64)
        rc = yc - pc
        rg_c = Ridge(alpha=3000.0).fit(Xs, rc, sample_weight=w_geo)
        h_c = (
            HistGradientBoostingRegressor(
                max_iter=180,
                learning_rate=0.035,
                max_depth=3,
                min_samples_leaf=min_leaf,
                l2_regularization=12.0,
                random_state=50,
                early_stopping=False,
            ).fit(X, rc, sample_weight=w_geo)
            if cname in ("pts", "reb", "ast")
            else None
        )
        comp[cname] = (pkey, dk_w, rg_c, h_c)

    Xb = np.asarray(
        [PF.bonus_feature_row(r["f"], r["y_min"]) for r in train_rows],
        dtype=np.float64,
    )
    mod_bonus = HistGradientBoostingRegressor(
        max_iter=180,
        learning_rate=0.035,
        max_depth=3,
        min_samples_leaf=max(5, min(120, len(train_rows) // 30)),
        l2_regularization=15.0,
        random_state=51,
        early_stopping=False,
    ).fit(Xb, y_bonus)

    # 3-fold game-grouped OOF standardized residual quantiles
    gids_sorted = sorted(set(r["gid"] for r in train_rows))
    n_folds = min(3, max(1, len(gids_sorted)))
    gid_fold = {g: i % n_folds for i, g in enumerate(gids_sorted)}
    folds = np.asarray([gid_fold[r["gid"]] for r in train_rows])
    oof_fp = np.zeros(len(train_rows), dtype=np.float64)
    oof_stat = {s: np.zeros(len(train_rows), dtype=np.float64) for s in ("pts", "reb", "ast")}

    if n_folds >= 2:
        for fd in range(n_folds):
            tr = folds != fd
            va = folds == fd
            assert {r["gid"] for r, m in zip(train_rows, tr) if m}.isdisjoint(
                {r["gid"] for r, m in zip(train_rows, va) if m}
            )
            sc_f = StandardScaler().fit(X[tr])
            rg_f = Ridge(alpha=2500.0).fit(
                sc_f.transform(X[tr]), y_res[tr], sample_weight=w_geo[tr]
            )
            oof_fp[va] = np.maximum(
                0.5, y_min[va] * (bp[va] + rg_f.predict(sc_f.transform(X[va])))
            )
            for s, pkey in (("pts", "exp_pts_pm"), ("reb", "reb_pm"), ("ast", "ast_pm")):
                yc = np.asarray([r[f"y_{s}"] for r in train_rows], dtype=np.float64) / y_min
                pc = np.asarray([r["f"][pkey] for r in train_rows], dtype=np.float64)
                rg_s = Ridge(alpha=3000.0).fit(
                    sc_f.transform(X[tr]), (yc - pc)[tr], sample_weight=w_geo[tr]
                )
                oof_stat[s][va] = np.maximum(
                    0.1,
                    y_min[va]
                    * np.maximum(0.0, pc[va] + rg_s.predict(sc_f.transform(X[va]))),
                )
    else:
        oof_fp = np.maximum(0.5, y_min * (bp + rg.predict(Xs)))
        for s, pkey in (("pts", "exp_pts_pm"), ("reb", "reb_pm"), ("ast", "ast_pm")):
            pc = np.asarray([r["f"][pkey] for r in train_rows], dtype=np.float64)
            oof_stat[s] = np.maximum(0.1, y_min * np.maximum(0.0, pc))

    z_probs = np.linspace(0.04, 0.96, 11)

    def make_zgrid(y_true, y_hat, floor_v):
        z = (y_true - y_hat) / np.sqrt(np.maximum(floor_v, y_hat))
        all_q = [float(v) for v in np.quantile(z, z_probs)]
        out = {}
        for b, lo, hi in (("b0", 0, 12), ("b1", 12, 22), ("b2", 22, 30), ("b3", 30, 60)):
            mask = (y_min >= lo) & (y_min < hi)
            out[b] = (
                [float(v) for v in np.quantile(z[mask], z_probs)]
                if int(np.sum(mask)) >= 30
                else list(all_q)
            )
        return out

    z_grids = {
        "fp": make_zgrid(y_dk, oof_fp, 6.0),
        "pts": make_zgrid(
            np.asarray([r["y_pts"] for r in train_rows], dtype=np.float64),
            oof_stat["pts"],
            3.0,
        ),
        "reb": make_zgrid(
            np.asarray([r["y_reb"] for r in train_rows], dtype=np.float64),
            oof_stat["reb"],
            1.5,
        ),
        "ast": make_zgrid(
            np.asarray([r["y_ast"] for r in train_rows], dtype=np.float64),
            oof_stat["ast"],
            1.5,
        ),
    }

    return {
        "version": 11,
        "feats": feats,
        "bonus_feats": list(PF.BONUS_FEATS),
        "scaler": sc,
        "direct": {"rg": rg, "h3": h3, "h4": h4},
        "comp": comp,
        "bonus": mod_bonus,
        "z_grids": z_grids,
    }


def train(path):
    """Entry point called by the evaluation service with the 2024-25 training SQLite DB."""
    train_rows = build_training_dataset(path)
    bundle = fit_production_bundle(train_rows)
    return zlib.compress(pickle.dumps(bundle, protocol=4), level=6)
