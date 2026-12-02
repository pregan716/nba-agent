"""Pretrained 2024-25 direct-quantile minutes and active-play model.

Built by the evaluation service with only the 2024-25 training export mounted.
Uses the exact same pure-Python feature functions in `features.py` as runtime
inference to eliminate train/serve skew.
"""

import pickle
import sqlite3
from collections import defaultdict

import features as F


def _game_margins(con):
    """Map (game_id, team_id) -> final score margin from team_period_scores."""
    by_game = defaultdict(lambda: defaultdict(int))
    for gid, tid, pts in con.execute(
        "SELECT game_id, team_id, points FROM team_period_scores"
    ):
        if gid is not None and tid is not None and pts is not None:
            by_game[str(gid)][str(tid)] += int(pts)
    out = {}
    for gid, totals in by_game.items():
        if len(totals) != 2:
            continue
        teams = list(totals.keys())
        out[(gid, teams[0])] = totals[teams[0]] - totals[teams[1]]
        out[(gid, teams[1])] = totals[teams[1]] - totals[teams[0]]
    return out


def build_training_dataset(path):
    """Extract chronological feature matrices and targets from the 2024-25 DB."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        margins = _game_margins(con)
        rows = con.execute(
            """
            SELECT g.game_id, g.team_id, g.player_id, g.participation_status,
                   g.starter, g.official_minutes_seconds,
                   g.official_personal_fouls, g.overtime_minutes,
                   s.scheduled_tipoff
            FROM player_game_summary g
            JOIN schedule s ON g.game_id = s.game_id
            WHERE g.participation_status IN ('played', 'dnp', 'inactive')
            ORDER BY s.scheduled_tipoff, g.game_id, g.team_id, g.player_id
            """
        ).fetchall()
    finally:
        con.close()

    by_team_game = defaultdict(list)
    order = []
    seen = set()
    for gid, tid, pid, status, starter, msec, fouls, ot_min, tip in rows:
        key = (str(tip), str(gid), str(tid))
        if key not in seen:
            seen.add(key)
            order.append(key)
        mins = float(msec or 0.0) / 60.0
        played = (status == "played") and mins > 0.0
        inact = status == "inactive"
        by_team_game[key].append(
            {
                "pid": str(pid),
                "played": played,
                "inactive": inact,
                "starter": bool(starter) and played,
                "minutes": mins if played else 0.0,
                "fouls": int(fouls or 0),
                "ot": float(ot_min or 0.0) > 0.0,
            }
        )

    order.sort()
    player_hist = defaultdict(list)
    player_last_tip = {}

    x_min, y_min = [], []
    x_play, y_play = [], []

    for tip_str, gid, tid in order:
        tip = F.parse_tip(tip_str)
        plist = by_team_game[(tip_str, gid, tid)]
        margin = margins.get((gid, tid), 0)
        is_blowout = abs(margin) >= 20

        raw_feats = []
        meta = []
        for r in plist:
            pid = r["pid"]
            hist = player_hist[pid]
            last_tip = player_last_tip.get(pid)
            rest = (tip - last_tip).total_seconds() / 86400.0 if last_tip else 3.0
            st_val = 1.0 if r["starter"] else 0.0
            fv = F.extract_player_features(
                hist, st_val, rest, inactive=r["inactive"], prior=None
            )
            raw_feats.append(fv)
            meta.append((len(hist), r))

        full_feats = F.add_team_context(raw_feats)

        for fv, (n_hist, r) in zip(full_feats, meta):
            if n_hist >= 1:
                if r["played"]:
                    x_min.append(fv)
                    y_min.append(r["minutes"])
                if (not r["inactive"]) and (not r["starter"]):
                    x_play.append([fv[i] for i in F.PLAY_INDICES])
                    y_play.append(1 if r["played"] else 0)

        # Update histories AFTER generating pregame features for this game
        for r in plist:
            pid = r["pid"]
            player_hist[pid].append(
                {
                    "minutes": r["minutes"],
                    "played": r["played"],
                    "started": r["starter"],
                    "ot": r["ot"],
                    "foul_trouble": r["fouls"] >= 5,
                    "blowout": is_blowout,
                }
            )
            player_last_tip[pid] = tip

    return x_min, y_min, x_play, y_play


def train(path):
    """Entry point called by the evaluation service with the 2024-25 SQLite path."""
    import numpy as np
    from sklearn.ensemble import (
        HistGradientBoostingClassifier,
        HistGradientBoostingRegressor,
    )

    x_min, y_min, x_play, y_play = build_training_dataset(path)
    X_m = np.asarray(x_min, dtype=np.float32)
    y_m = np.asarray(y_min, dtype=np.float32)
    X_p = np.asarray(x_play, dtype=np.float32)
    y_p = np.asarray(y_play, dtype=np.int32)

    quantiles = {}
    for tau in F.TAUS:
        reg = HistGradientBoostingRegressor(
            loss="quantile",
            quantile=tau,
            max_iter=200,
            max_leaf_nodes=15,
            l2_regularization=5.0,
            learning_rate=0.055,
            min_samples_leaf=40,
            random_state=1,
        )
        reg.fit(X_m, y_m)
        quantiles[tau] = reg

    play_model = HistGradientBoostingClassifier(
        max_iter=160,
        max_leaf_nodes=15,
        l2_regularization=5.0,
        learning_rate=0.055,
        min_samples_leaf=40,
        random_state=1,
    )
    play_model.fit(X_p, y_p)

    bundle = {
        "version": 1,
        "features": list(F.FEATURES),
        "play_indices": list(F.PLAY_INDICES),
        "quantiles": quantiles,
        "play_model": play_model,
    }
    return pickle.dumps(bundle, protocol=4)
