"""Shared pure-Python feature engineering for training (2024-25) and inference.

Keeping a single pure-Python implementation guarantees identical feature
definitions at training and inference time, and lets offline unit tests
exercise every feature path without third-party dependencies.
"""

import math
from datetime import datetime

TAUS = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)

BASE_FEATURES = (
    "n_hist",
    "n_played",
    "lag1_min",
    "all3",
    "all8",
    "all20",
    "cond3",
    "cond8",
    "cond20",
    "med8",
    "med20",
    "std8",
    "std20",
    "play3",
    "play8",
    "play20",
    "start3",
    "start8",
    "start20",
    "rest",
    "b2b",
    "starter",
)

ROLE_FEATURES = (
    "same3",
    "same8",
    "same20",
    "samed8",
    "other8",
    "n_same",
    "n_other",
    "last_start",
    "role_change",
)

PHYSICS_FEATURES = (
    "missed_streak",
    "returning_long",
    "prev_ot",
    "prev_foul",
    "prev_blowout",
    "inactive",
)

TEAM_CONTEXT_BASES = ("cond8", "all8", "cond20", "start8")

TEAM_FEATURES = tuple(
    [f"act_{c}_{sfx}" for c in TEAM_CONTEXT_BASES for sfx in ("sum", "rank", "share")]
    + [
        "team_missing_min",
        "team_missing_starters",
        "n_active",
        "starter_recent_sum",
        "top8_starting",
        "starter_x_same",
        "starter_x_cond",
    ]
)

FEATURES = BASE_FEATURES + ROLE_FEATURES + PHYSICS_FEATURES + TEAM_FEATURES
FEAT_INDEX = {name: i for i, name in enumerate(FEATURES)}
PLAY_FEATURES = tuple(
    f for f in FEATURES if f not in ("starter", "starter_x_same", "starter_x_cond")
)
PLAY_INDICES = tuple(FEAT_INDEX[f] for f in PLAY_FEATURES)


def parse_tip(text):
    if isinstance(text, datetime):
        return text
    return datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def _mean(xs, window=None):
    sub = xs[-window:] if window is not None else xs
    return float(sum(sub) / len(sub)) if sub else 0.0


def _median(xs, window=None):
    sub = sorted(xs[-window:] if window is not None else xs)
    n = len(sub)
    if n == 0:
        return 0.0
    return float(sub[n // 2]) if n % 2 else 0.5 * float(sub[n // 2 - 1] + sub[n // 2])


def _std(xs, window=None):
    sub = xs[-window:] if window is not None else xs
    n = len(sub)
    if n <= 1:
        return 0.0
    m = sum(sub) / n
    return math.sqrt(sum((x - m) ** 2 for x in sub) / n)


def compute_missed_streak(history):
    """Number of consecutive team games missed immediately before tonight."""
    streak = 0
    for entry in reversed(history):
        if entry["played"]:
            break
        streak += 1
    return streak


def extract_player_features(history, starter, rest_days, inactive=False, prior=None):
    """Build BASE + ROLE + PHYSICS features for one player before tonight's game.

    Each element of `history` is a dict with keys:
      minutes (float), played (bool), started (bool),
      ot (bool), foul_trouble (bool), blowout (bool)

    `prior`, when provided for early-season players with few current-season
    appearances, is a dict with keys:
      avg_min (float), start_rate (float), play_rate (float), n_games (int),
      std_min (float, optional)
    """
    all_min = [float(h["minutes"]) if h["played"] else 0.0 for h in history]
    cond_min = [float(h["minutes"]) for h in history if h["played"]]
    plays = [1.0 if h["played"] else 0.0 for h in history]
    starts = [1.0 if (h["played"] and h["started"]) else 0.0 for h in history]

    role = 1.0 if float(starter) >= 0.5 else 0.0
    same = [
        float(h["minutes"])
        for h in history
        if h["played"] and (1.0 if h["started"] else 0.0) == role
    ]
    other = [
        float(h["minutes"])
        for h in history
        if h["played"] and (1.0 if h["started"] else 0.0) != role
    ]

    n_hist = len(history)
    n_played = len(cond_min)

    # Smoothly blend previous-season stats when current-season sample is small (<3 games)
    use_prior = prior is not None and prior.get("n_games", 0) >= 5 and n_played < 3
    if use_prior:
        p_avg = float(prior["avg_min"])
        p_sr = float(prior.get("start_rate", 0.0))
        p_pr = float(prior.get("play_rate", min(1.0, prior["n_games"] / 70.0)))
        p_std = float(prior.get("std_min", 5.5))
        # Weight of current season grows from 0 at n_played=0 to 2/3 at n_played=2
        w_cur = n_played / 3.0
        w_pre = 1.0 - w_cur

        def blend(cur_val, pre_val):
            return w_cur * cur_val + w_pre * pre_val if n_played > 0 else pre_val

        all3 = blend(_mean(all_min, 3), p_avg * p_pr)
        all8 = blend(_mean(all_min, 8), p_avg * p_pr)
        all20 = blend(_mean(all_min, 20), p_avg * p_pr)
        cond3 = blend(_mean(cond_min, 3), p_avg)
        cond8 = blend(_mean(cond_min, 8), p_avg)
        cond20 = blend(_mean(cond_min, 20), p_avg)
        med8 = blend(_median(cond_min, 8), p_avg)
        med20 = blend(_median(cond_min, 20), p_avg)
        std8 = blend(_std(cond_min, 8), p_std) if n_played >= 2 else p_std
        std20 = blend(_std(cond_min, 20), p_std) if n_played >= 2 else p_std
        play3 = blend(_mean(plays, 3), p_pr)
        play8 = blend(_mean(plays, 8), p_pr)
        play20 = blend(_mean(plays, 20), p_pr)
        start3 = blend(_mean(starts, 3), p_sr)
        start8 = blend(_mean(starts, 8), p_sr)
        start20 = blend(_mean(starts, 20), p_sr)
        lag1 = all_min[-1] if all_min else p_avg * p_pr
        same_prior = p_avg if ((role >= 0.5) == (p_sr >= 0.5)) else (
            min(38.0, p_avg + 5.0) if role >= 0.5 else max(6.0, p_avg - 5.0)
        )
        same3 = _mean(same, 3) if same else same_prior
        same8 = _mean(same, 8) if same else same_prior
        same20 = _mean(same, 20) if same else same_prior
        samed8 = _median(same, 8) if same else same_prior
        other8 = _mean(other, 8) if other else p_avg
        eff_n_hist = max(n_hist, min(10, int(prior["n_games"] // 5)))
        eff_n_played = max(n_played, min(10, int(prior["n_games"] // 5)))
        last_start = float(starts[-1]) if starts else (1.0 if p_sr >= 0.5 else 0.0)
    else:
        all3 = _mean(all_min, 3)
        all8 = _mean(all_min, 8)
        all20 = _mean(all_min, 20)
        cond3 = _mean(cond_min, 3)
        cond8 = _mean(cond_min, 8)
        cond20 = _mean(cond_min, 20)
        med8 = _median(cond_min, 8)
        med20 = _median(cond_min, 20)
        std8 = _std(cond_min, 8)
        std20 = _std(cond_min, 20)
        play3 = _mean(plays, 3)
        play8 = _mean(plays, 8)
        play20 = _mean(plays, 20)
        start3 = _mean(starts, 3)
        start8 = _mean(starts, 8)
        start20 = _mean(starts, 20)
        lag1 = all_min[-1] if all_min else 0.0
        same3 = _mean(same, 3)
        same8 = _mean(same, 8)
        same20 = _mean(same, 20)
        samed8 = _median(same, 8)
        other8 = _mean(other, 8)
        eff_n_hist = n_hist
        eff_n_played = n_played
        last_start = float(starts[-1]) if starts else 0.0

    # Find last played game's situational flags
    last_played = None
    for h in reversed(history):
        if h["played"]:
            last_played = h
            break
    prev_ot = 1.0 if (last_played and last_played.get("ot")) else 0.0
    prev_foul = 1.0 if (last_played and last_played.get("foul_trouble")) else 0.0
    prev_blowout = 1.0 if (history and history[-1].get("blowout")) else 0.0

    missed = compute_missed_streak(history) if n_played > 0 else 0
    returning_long = 1.0 if (missed >= 3 and not inactive) else 0.0
    role_change = 1.0 if (eff_n_played > 0 and last_start != role) else 0.0
    rest_clamped = min(10.0, max(0.0, float(rest_days)))
    b2b = 1.0 if rest_clamped < 1.5 else 0.0

    return [
        # BASE_FEATURES (22)
        float(min(eff_n_hist, 30)),
        float(min(eff_n_played, 30)),
        float(lag1),
        float(all3),
        float(all8),
        float(all20),
        float(cond3),
        float(cond8),
        float(cond20),
        float(med8),
        float(med20),
        float(std8),
        float(std20),
        float(play3),
        float(play8),
        float(play20),
        float(start3),
        float(start8),
        float(start20),
        float(rest_clamped),
        float(b2b),
        float(starter),
        # ROLE_FEATURES (9)
        float(same3),
        float(same8),
        float(same20),
        float(samed8),
        float(other8),
        float(min(len(same), 30)),
        float(min(len(other), 30)),
        float(last_start),
        float(role_change),
        # PHYSICS_FEATURES (6)
        float(min(missed, 20)),
        float(returning_long),
        float(prev_ot),
        float(prev_foul),
        float(prev_blowout),
        1.0 if inactive else 0.0,
    ]


def _average_ranks_desc(values):
    out = []
    for v in values:
        greater = sum(1 for x in values if x > v)
        equal = sum(1 for x in values if x == v)
        out.append(1.0 + greater + 0.5 * (equal - 1.0))
    return out


def add_team_context(rows):
    """Append ACTIVE-ONLY team-context features to a list of player feature vectors.

    Unlike naive roster sums that include inactive stars in team totals/ranks,
    inactive players are masked to 0 when computing active team sums, ranks and
    shares, and their absent workload is explicitly captured in
    `team_missing_min` and `team_missing_starters`.
    """
    if not rows:
        return []
    n = len(rows)
    idx_inact = FEAT_INDEX["inactive"]
    idx_starter = FEAT_INDEX["starter"]
    idx_cond8 = FEAT_INDEX["cond8"]
    idx_all8 = FEAT_INDEX["all8"]
    idx_start8 = FEAT_INDEX["start8"]
    idx_same8 = FEAT_INDEX["same8"]

    active_mask = [0.0 if r[idx_inact] >= 0.5 else 1.0 for r in rows]
    n_active = sum(active_mask)
    team_missing_min = sum(
        r[idx_all8] for r, act in zip(rows, active_mask) if act < 0.5
    )
    team_missing_starters = sum(
        1.0
        for r, act in zip(rows, active_mask)
        if act < 0.5 and r[idx_start8] >= 0.5
    )

    per_base = {}
    for col in TEAM_CONTEXT_BASES:
        ci = FEAT_INDEX[col]
        vals = [r[ci] * act for r, act in zip(rows, active_mask)]
        tot = sum(vals)
        ranks = _average_ranks_desc(vals)
        shares = [v / tot if tot > 0 else 0.0 for v in vals]
        per_base[col] = (tot, ranks, shares)

    cond8_ranks = per_base["cond8"][1]
    starter_recent_sum = sum(
        r[idx_cond8] * r[idx_starter] * act for r, act in zip(rows, active_mask)
    )
    top8_starting = sum(
        r[idx_starter] * act
        for r, act, rk in zip(rows, active_mask, cond8_ranks)
        if rk <= 8.0
    )

    out = []
    for i, r in enumerate(rows):
        extra = []
        for col in TEAM_CONTEXT_BASES:
            tot, ranks, shares = per_base[col]
            extra.extend([tot, ranks[i], shares[i]])
        st = r[idx_starter]
        extra.extend(
            [
                team_missing_min,
                team_missing_starters,
                n_active,
                starter_recent_sum,
                top8_starting,
                st * r[idx_same8],
                st * r[idx_cond8],
            ]
        )
        out.append(list(r) + extra)
    return out
