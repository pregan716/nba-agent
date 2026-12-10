"""Pretrained 2024-25 two-pass stacked minutes and active-play ensemble.

Built by the evaluation service with only the 2024-25 training export mounted.
Uses the exact same pure-Python feature pipeline in `features.py` as runtime
inference. Excludes late-season tanking weeks (after March 24 of the season's
end year) so learned rotation patterns reflect competitive regular-season games.
"""

import pickle
import sqlite3
import zlib
from collections import defaultdict

import features as F


def _game_margins(con):
    """Map (game_id, team_id) -> final margin from team_game_summary or period scores."""
    out = {}
    try:
        for gid, tid, margin in con.execute(
            "SELECT game_id, team_id, official_final_margin FROM team_game_summary"
        ):
            if gid is not None and tid is not None and margin is not None:
                out[(str(gid), str(tid))] = float(margin)
    except Exception:
        pass
    if out:
        return out
    by_game = defaultdict(lambda: defaultdict(int))
    for gid, tid, pts in con.execute(
        "SELECT game_id, team_id, points FROM team_period_scores"
    ):
        if gid is not None and tid is not None and pts is not None:
            by_game[str(gid)][str(tid)] += int(pts)
    for gid, totals in by_game.items():
        if len(totals) != 2:
            continue
        teams = list(totals.keys())
        out[(gid, teams[0])] = float(totals[teams[0]] - totals[teams[1]])
        out[(gid, teams[1])] = float(totals[teams[1]] - totals[teams[0]])
    return out


def build_training_dataset(path):
    """Extract chronological team-game feature groups from the training SQLite DB."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        margins = _game_margins(con)
        pgs_cols = {r[1] for r in con.execute("PRAGMA table_info(player_game_summary)")}

        def col_expr(name, default_sql="NULL"):
            return f"g.{name}" if name in pgs_cols else default_sql

        sql = f"""
            SELECT g.game_id, g.team_id, g.player_id, g.participation_status,
                   g.starter, g.official_minutes_seconds,
                   {col_expr('official_personal_fouls', '0')},
                   {col_expr('overtime_minutes', '0')},
                   {col_expr('fourth_quarter_minutes', 'NULL')},
                   {col_expr('minutes_by_period', 'NULL')},
                   {col_expr('first_entry_clock_ms_by_period', 'NULL')},
                   {col_expr('official_points', '0')},
                   {col_expr('official_rebounds', '0')},
                   {col_expr('official_offensive_rebounds', '0')},
                   {col_expr('official_assists', '0')},
                   {col_expr('official_blocks', '0')},
                   {col_expr('official_three_pointers_attempted', '0')},
                   s.scheduled_tipoff, s.season
            FROM player_game_summary g
            JOIN schedule s ON g.game_id = s.game_id
            WHERE g.participation_status IN ('played', 'dnp', 'inactive')
            ORDER BY s.scheduled_tipoff, g.game_id, g.team_id, g.player_id
        """
        rows = con.execute(sql).fetchall()
    finally:
        con.close()

    by_tg = defaultdict(list)
    order = []
    seen = set()
    seasons_seen = set()
    for r in rows:
        gid, tid, pid, status, starter, msec = (
            str(r[0]),
            str(r[1]),
            str(r[2]),
            str(r[3]),
            r[4],
            r[5],
        )
        tip_str = str(r[17])
        if r[18]:
            seasons_seen.add(str(r[18]))
        key = (tip_str, gid, tid)
        if key not in seen:
            seen.add(key)
            order.append(key)
        mins = float(msec or 0.0) / 60.0
        played = (status == "played") and mins > 0.0
        inact = status == "inactive"
        q123, q4, first_q, q1_s = F.parse_period_fields(
            r[9], r[10], r[8], total_min=mins if played else 0.0
        )
        by_tg[key].append(
            {
                "pid": pid,
                "played": played,
                "inactive": inact,
                "starter": bool(starter) and played,
                "minutes": mins if played else 0.0,
                "fouls": int(r[6] or 0),
                "ot": float(r[7] or 0.0) > 0.0,
                "q123": q123 if played else 0.0,
                "q4": q4 if played else 0.0,
                "first_q": first_q if played else 0,
                "q1_s": q1_s if played else None,
                "pts": float(r[11] or 0.0) if played else 0.0,
                "reb": float(r[12] or 0.0) if played else 0.0,
                "orb": float(r[13] or 0.0) if played else 0.0,
                "ast": float(r[14] or 0.0) if played else 0.0,
                "blk": float(r[15] or 0.0) if played else 0.0,
                "tpa": float(r[16] or 0.0) if played else 0.0,
            }
        )

    order.sort()
    # Exclude late-season tanking games (March 25+ of the training season's end year)
    # when a full season is present (> 400 team-games).
    cutoff_iso = None
    if len(order) > 400 and seasons_seen:
        end_yr = F.season_end_year(sorted(seasons_seen)[-1])
        if end_yr is not None:
            cutoff_iso = f"{end_yr}-03-25T00:00:00Z"

    player_hist = defaultdict(list)
    player_last_tip = {}
    team_tips = defaultdict(list)
    team_games = []

    for tip_str, gid, tid in order:
        if cutoff_iso and tip_str >= cutoff_iso:
            continue
        tip = F.parse_tip(tip_str)
        plist = by_tg[(tip_str, gid, tid)]
        margin = margins.get((gid, tid), 0.0)
        tt = team_tips[tid]
        team_b2b = (
            1.0 if (tt and (tip - tt[-1]).total_seconds() / 86400.0 < 1.5) else 0.0
        )
        team_g7d = float(
            sum(1 for t0 in tt[-6:] if (tip - t0).total_seconds() < 7.0 * 86400.0)
        )
        tctx = {"team_b2b": team_b2b, "team_g7d": team_g7d}

        fdicts = []
        meta = []
        for r in plist:
            pid = r["pid"]
            hist = player_hist[pid]
            lt = player_last_tip.get(pid)
            rest = (tip - lt).total_seconds() / 86400.0 if lt else 3.0
            st_val = 1.0 if r["starter"] else 0.0
            fdicts.append(
                F.build_player_feat(
                    hist, st_val, rest, r["inactive"], None, None, tctx
                )
            )
            meta.append((len(hist), pid, r["played"], r["inactive"], r["minutes"]))

        F.add_team_context_v10(fdicts)
        team_games.append(
            {
                "tip": tip_str,
                "gid": gid,
                "tid": tid,
                "margin": margin,
                "fdicts": fdicts,
                "meta": meta,
            }
        )

        # Update histories strictly AFTER generating pregame features for this game
        is_blow = abs(margin) >= 20.0
        for r in plist:
            pid = r["pid"]
            player_hist[pid].append(
                {
                    "minutes": r["minutes"],
                    "played": r["played"],
                    "was_inactive": r["inactive"],
                    "started": r["starter"],
                    "ot": r["ot"],
                    "foul_trouble": r["fouls"] >= 5,
                    "blowout": is_blow,
                    "q123": r["q123"],
                    "q4": r["q4"],
                    "first_q": r["first_q"],
                    "q1_s": r["q1_s"],
                    "margin": margin,
                    "pts": r["pts"],
                    "reb": r["reb"],
                    "orb": r["orb"],
                    "ast": r["ast"],
                    "blk": r["blk"],
                    "tpa": r["tpa"],
                }
            )
            player_last_tip[pid] = tip
        team_tips[tid].append(tip)

    return team_games


def _extract_xy(team_games, feat_names):
    import numpy as np

    xm, ym, xp, yp = [], [], [], []
    for tg in team_games:
        for fd, (nh, _pid, played, inact, y_min) in zip(tg["fdicts"], tg["meta"]):
            if nh < 1:
                continue
            row = [fd[k] for k in feat_names]
            if played:
                xm.append(row)
                ym.append(y_min)
            if not inact:
                xp.append(row)
                yp.append(1 if played else 0)
    return (
        np.asarray(xm, dtype=np.float32),
        np.asarray(ym, dtype=np.float32),
        np.asarray(xp, dtype=np.float32),
        np.asarray(yp, dtype=np.int32),
    )


def _fit_ensemble(X_m, y_m, X_p, y_p):
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.ensemble import (
        ExtraTreesRegressor,
        HistGradientBoostingClassifier,
        HistGradientBoostingRegressor,
    )
    from sklearn.linear_model import Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    h1 = HistGradientBoostingRegressor(
        loss="absolute_error",
        max_iter=300,
        max_leaf_nodes=15,
        l2_regularization=6.0,
        learning_rate=0.045,
        min_samples_leaf=45,
        random_state=1,
    ).fit(X_m, y_m)
    h2 = HistGradientBoostingRegressor(
        loss="absolute_error",
        max_iter=240,
        max_leaf_nodes=25,
        l2_regularization=12.0,
        learning_rate=0.04,
        min_samples_leaf=60,
        random_state=7,
    ).fit(X_m, y_m)
    et = ExtraTreesRegressor(
        n_estimators=80,
        max_depth=12,
        max_leaf_nodes=160,
        min_samples_leaf=20,
        max_features=0.60,
        n_jobs=1,
        random_state=1,
    ).fit(X_m, y_m)
    rg = make_pipeline(StandardScaler(), Ridge(alpha=600.0)).fit(X_m, y_m)
    qm = {"_anchor": (h1, h2, et, rg)}

    for tau in F.TAUS:
        m1 = HistGradientBoostingRegressor(
            loss="quantile",
            quantile=tau,
            max_iter=260,
            max_leaf_nodes=15,
            l2_regularization=6.0,
            learning_rate=0.045,
            min_samples_leaf=45,
            random_state=1,
        ).fit(X_m, y_m)
        m2 = HistGradientBoostingRegressor(
            loss="quantile",
            quantile=tau,
            max_iter=220,
            max_leaf_nodes=25,
            l2_regularization=12.0,
            learning_rate=0.04,
            min_samples_leaf=60,
            random_state=7,
        ).fit(X_m, y_m)
        qm[tau] = (m1, m2)

    cbase = HistGradientBoostingClassifier(
        max_iter=220,
        max_leaf_nodes=15,
        l2_regularization=6.0,
        learning_rate=0.045,
        min_samples_leaf=45,
        random_state=1,
    )
    clf = CalibratedClassifierCV(cbase, method="isotonic", cv=3).fit(X_p, y_p)
    return qm, clf


def assign_game_folds(team_games, n_folds=3):
    """Assign each team-game entry to a fold by unique game_id so both sides stay together."""
    gid_fold = {}
    for tg in team_games:
        gid = str(tg["gid"])
        if gid not in gid_fold:
            gid_fold[gid] = len(gid_fold) % n_folds
    folds = [gid_fold[str(tg["gid"])] for tg in team_games]
    for fold in range(n_folds):
        tr_gids = {str(tg["gid"]) for tg, f in zip(team_games, folds) if f != fold}
        va_gids = {str(tg["gid"]) for tg, f in zip(team_games, folds) if f == fold}
        assert tr_gids.isdisjoint(va_gids), f"Game-ID fold overlap in fold {fold}"
    return folds


def train(path):
    """Entry point called by the evaluation service with the 2024-25 SQLite path."""
    import numpy as np
    from sklearn.ensemble import (
        HistGradientBoostingClassifier,
        HistGradientBoostingRegressor,
    )

    team_games = build_training_dataset(path)

    # 1. Fit full Pass-1 ensemble
    Xm1, ym1, Xp1, yp1 = _extract_xy(team_games, F.FEATS_P1)
    qm1, clf1 = _fit_ensemble(Xm1, ym1, Xp1, yp1)

    # 2. 3-fold game-grouped OOF Pass-1 predictions -> Pass-2 team features
    n_folds = 3
    folds = assign_game_folds(team_games, n_folds=n_folds)
    oof_m, oof_pp = {}, {}
    for fold in range(n_folds):
        tr_sub = [tg for tg, f in zip(team_games, folds) if f != fold]
        va_sub = [
            (i, tg) for i, (tg, f) in enumerate(zip(team_games, folds)) if f == fold
        ]
        assert {str(tg["gid"]) for tg in tr_sub}.isdisjoint(
            {str(tg["gid"]) for _, tg in va_sub}
        )
        xmf, ymf, xpf, ypf = _extract_xy(tr_sub, F.FEATS_P1)
        m1 = HistGradientBoostingRegressor(
            loss="absolute_error",
            max_iter=220,
            max_leaf_nodes=15,
            l2_regularization=6.0,
            learning_rate=0.05,
            min_samples_leaf=45,
            random_state=fold + 1,
        ).fit(xmf, ymf)
        c1 = HistGradientBoostingClassifier(
            max_iter=180,
            max_leaf_nodes=15,
            l2_regularization=6.0,
            learning_rate=0.05,
            min_samples_leaf=45,
            random_state=fold + 1,
        ).fit(xpf, ypf)
        for idx, tg in va_sub:
            Xg = np.asarray(
                [[fd[k] for k in F.FEATS_P1] for fd in tg["fdicts"]],
                dtype=np.float32,
            )
            pm = np.clip(m1.predict(Xg), 0.0, 48.0)
            pp = c1.predict_proba(Xg)[:, 1]
            for j, fd in enumerate(tg["fdicts"]):
                if fd["is_starter"] > 0.5:
                    pp[j] = max(pp[j], 0.99)
            oof_m[idx] = pm
            oof_pp[idx] = pp

    for idx, tg in enumerate(team_games):
        F.add_pass2_features(tg["fdicts"], oof_m[idx], oof_pp[idx])

    # 3. Fit full Pass-2 ensemble
    Xm2, ym2, Xp2, yp2 = _extract_xy(team_games, F.FEATS_P2)
    qm2, clf2 = _fit_ensemble(Xm2, ym2, Xp2, yp2)

    bundle = {
        "version": 10,
        "feats_p1": list(F.FEATS_P1),
        "feats_p2": list(F.FEATS_P2),
        "qm1": qm1,
        "clf1": clf1,
        "qm2": qm2,
        "clf2": clf2,
    }
    return zlib.compress(pickle.dumps(bundle, protocol=4), level=6)
