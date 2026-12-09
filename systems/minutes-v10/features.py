"""Shared pure-Python feature engineering for minutes-v10.

Imported identically by `train_minutes.py` (2024-25 pretraining) and `model.py`
(runtime inference) so train and serve features are guaranteed bit-identical.

Key upgrades over minutes-v9:
  - Q1-Q3 real rotation minutes, first-half entry rate, Q1 entry clock ordinal,
    close-game Q4 minutes, and Q4 garbage-time share.
  - Continuous 3D positional vector (guard / wing / big) from box-score profile
    with player_reference fallback, driving positional missing-teammate workload
    and positional active competition.
  - Clean pre-tanking prior-season summaries (excluding post-March-15 tanking
    weeks) blended with static rookie draft-pick, two-way, and veteran career
    priors.
  - Two-pass team-context features (`FEATS_P2_EXTRA`) feeding Pass-1 predicted
    expected minutes and positional competition into Pass-2.
"""

import json
import math
from collections import defaultdict
from datetime import datetime, timezone

TAUS = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
LEVELS = (0.0, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 1.0)

FEATS_P1 = (
    "is_starter",
    "cond3",
    "cond5",
    "cond8",
    "cond15",
    "cond_all",
    "c_ewm",
    "c_ewm_fast",
    "clean_m",
    "c_std",
    "c_max8",
    "c_min8",
    "c_last",
    "c_trend",
    "st_m",
    "bn_m",
    "role_m",
    "role_m_delta",
    "pr5",
    "pr10",
    "pr15",
    "act_pr5",
    "act_pr10",
    "st_rate5",
    "st_rate10",
    "uncond5",
    "uncond10",
    "missed_streak",
    "played_streak",
    "dnp_streak",
    "prev_healthy_dnp",
    "prev_inactive",
    "returning_3p",
    "returning_6p",
    "last_played",
    "last_started",
    "last_ot",
    "last_ft",
    "last_blow",
    "last_min",
    "is_b2b",
    "rest",
    "n_hist",
    "n_pl",
    "q123_5",
    "q123_10",
    "q123_ewm",
    "uncond_q123_5",
    "uncond_q123_10",
    "fh5",
    "fh10",
    "fh_when_played",
    "q4_close",
    "gt_share",
    "q4_only_rate",
    "q1_ord",
    "real_m10",
    "is_spot_starter",
    "is_benched_starter",
    "pos_g",
    "pos_w",
    "pos_b",
    "team_b2b",
    "team_g7d",
    "act_cond8_sum",
    "act_role_sum",
    "act_q123_sum",
    "n_active",
    "n_active_rot",
    "miss_min",
    "miss_starters",
    "role_share",
    "scaled_role_241",
    "team_surplus",
    "rot_rank",
    "miss_pos_min",
    "miss_pos_st",
    "act_pos_min",
    "pos_share",
    "spot_starter_boost",
    "miss_pos_x_fh",
)

FEATS_P2_EXTRA = (
    "p1_m",
    "p1_pp",
    "p1_exp",
    "p1_team_sum",
    "p1_alloc_241",
    "p1_pos_comp",
    "p1_rank",
    "p1_top8_sum",
    "p1_team_surplus",
)

FEATS_P2 = FEATS_P1 + FEATS_P2_EXTRA


def parse_tip(tip_str):
    s = str(tip_str or "")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return datetime(2025, 1, 1, tzinfo=timezone.utc)


def ensure_monotone(vals, lo=0.0, hi=58.0):
    out = [min(hi, max(lo, float(v))) for v in vals]
    for i in range(1, len(out)):
        if out[i] < out[i - 1]:
            out[i] = out[i - 1]
    return out


def dist_mean_min(rng):
    """Mean of the piecewise-linear conditional minutes distribution."""
    vals = (
        [0.0]
        + [float(x) for x in rng]
        + [float(rng[6]) + max(0.0, float(rng[6]) - float(rng[5]))]
    )
    return sum(
        0.5 * (vals[i] + vals[i + 1]) * (LEVELS[i + 1] - LEVELS[i])
        for i in range(len(LEVELS) - 1)
    )


def dist_q_min(rng, p):
    vals = (
        [0.0]
        + [float(x) for x in rng]
        + [float(rng[6]) + max(0.0, float(rng[6]) - float(rng[5]))]
    )
    for j, lvl in enumerate(LEVELS):
        if lvl >= p:
            if lvl == p or j == 0:
                return vals[j]
            return vals[j - 1] + (vals[j] - vals[j - 1]) * (
                (p - LEVELS[j - 1]) / (lvl - LEVELS[j - 1])
            )
    return vals[-1]


def uncond_q_min(p_play, rng, tau):
    p_play = float(p_play)
    if p_play <= 1e-9 or tau <= 1.0 - p_play:
        return 0.0
    return dist_q_min(rng, min(1.0, (tau - (1.0 - p_play)) / p_play))


def pinball_minutes(p_play, rng, actual):
    y = float(actual)
    tot = 0.0
    for tau in TAUS:
        q = uncond_q_min(p_play, rng, tau)
        tot += tau * (y - q) if y >= q else (1.0 - tau) * (q - y)
    return tot / len(TAUS)


def parse_period_fields(minutes_by_period, first_entry_clock_ms_by_period, fourth_quarter_minutes, total_min=0.0):
    """Parse period-level stint fields from player_game_summary columns."""
    q1 = q2 = q3 = q4 = 0.0
    parsed_mbp = False
    if minutes_by_period:
        try:
            mbp = (
                minutes_by_period
                if isinstance(minutes_by_period, dict)
                else json.loads(str(minutes_by_period))
            )
            if isinstance(mbp, dict):
                q1 = float(mbp.get("1") or 0.0)
                q2 = float(mbp.get("2") or 0.0)
                q3 = float(mbp.get("3") or 0.0)
                q4 = float(mbp.get("4") or 0.0)
                parsed_mbp = True
        except Exception:
            pass

    q4_val = 0.0
    if fourth_quarter_minutes is not None:
        try:
            fv = float(fourth_quarter_minutes)
            if math.isfinite(fv):
                q4_val = fv
        except Exception:
            pass
    if q4_val <= 0.0 and q4 > 0.0:
        q4_val = q4

    if parsed_mbp:
        q123 = q1 + q2 + q3
    else:
        q123 = max(0.0, float(total_min) - q4_val)

    first_q = 0
    q1_entry_s = None
    if first_entry_clock_ms_by_period:
        try:
            fec = (
                first_entry_clock_ms_by_period
                if isinstance(first_entry_clock_ms_by_period, dict)
                else json.loads(str(first_entry_clock_ms_by_period))
            )
            if isinstance(fec, dict):
                for qk in ("1", "2", "3", "4"):
                    if fec.get(qk) is not None:
                        first_q = int(qk)
                        if qk == "1":
                            q1_entry_s = round(float(fec[qk]) / 1000.0, 1)
                        break
        except Exception:
            pass
    elif parsed_mbp:
        for qk, qv in ((1, q1), (2, q2), (3, q3), (4, q4_val)):
            if qv > 0.0:
                first_q = qk
                break

    return round(q123, 2), round(q4_val, 2), first_q, q1_entry_s


def compute_pos_vec(pts_s, reb_s, orb_s, ast_s, blk_s, tpa_s, min_s, prof=None):
    """Continuous (guard, wing, big) archetype vector summing to 1.0."""
    if min_s >= 30.0:
        scale = 36.0 / min_s
        reb36 = reb_s * scale
        orb36 = orb_s * scale
        ast36 = ast_s * scale
        blk36 = blk_s * scale
        tpa36 = tpa_s * scale
        g = max(0.0, min(1.0, (ast36 - 1.5) / 5.5 + 0.15 * max(0.0, 5.5 - reb36) / 3.0))
        b = max(
            0.0,
            min(
                1.0,
                (reb36 - 4.5) / 6.5
                + 0.35 * (blk36 / 1.8)
                + 0.25 * (orb36 / 2.5)
                - 0.15 * (tpa36 / 6.0),
            ),
        )
        w = max(0.0, 1.0 - 0.55 * g - 0.55 * b)
        tot = g + w + b
        if tot > 1e-6:
            return (g / tot, w / tot, b / tot)
    if prof:
        pos = str(prof.get("pos") or "").upper()
        if pos == "G":
            return (0.85, 0.15, 0.0)
        if pos in ("G-F", "F-G"):
            return (0.45, 0.50, 0.05)
        if pos == "F":
            return (0.10, 0.70, 0.20)
        if pos in ("F-C", "C-F"):
            return (0.0, 0.30, 0.70)
        if pos == "C":
            return (0.0, 0.05, 0.95)
        h = prof.get("height_cm")
        if h is not None:
            try:
                hf = float(h)
                if hf <= 195.0:
                    return (0.8, 0.2, 0.0)
                if hf >= 209.0:
                    return (0.0, 0.15, 0.85)
            except Exception:
                pass
    return (0.33, 0.34, 0.33)


def pos_sim(v1, v2):
    dot = v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]
    n1 = math.sqrt(v1[0] ** 2 + v1[1] ** 2 + v1[2] ** 2)
    n2 = math.sqrt(v2[0] ** 2 + v2[1] ** 2 + v2[2] ** 2)
    return dot / (n1 * n2) if n1 > 1e-6 and n2 > 1e-6 else 0.33


def season_end_year(season_label):
    if not season_label:
        return None
    try:
        return int(str(season_label)[:4]) + 1
    except Exception:
        return None


def clean_prior_from_prev_season(prev_rows, profiles=None, cutoff_iso=None):
    """Build clean prior-season summaries excluding late-season tanking weeks.

    Each item in `prev_rows` is a dict with keys:
      pid, tip, status, played, started, minutes, q123, first_q,
      pts, reb, orb, ast, blk, tpa.
    """
    profiles = profiles or {}
    by_pid = defaultdict(list)
    for r in prev_rows:
        if cutoff_iso and r.get("tip") and str(r["tip"]) >= cutoff_iso:
            continue
        by_pid[str(r["pid"])].append(r)

    priors = {}
    for pid, rows in by_pid.items():
        pl = [r for r in rows if r["played"] and r["minutes"] > 0.0]
        act = [r for r in rows if r["status"] != "inactive"]
        n_pl = len(pl)
        n_act = len(act)
        if n_pl == 0:
            continue
        mins = [float(r["minutes"]) for r in pl]
        mean_m = sum(mins) / n_pl
        q123_m = sum(float(r["q123"]) for r in pl) / n_pl
        fh_rate = sum(1 for r in act if r.get("first_q") in (1, 2)) / max(1, n_act)
        st_rate = sum(1.0 for r in pl if r["started"]) / n_pl
        play_rate = n_pl / max(1, n_act)
        pts_s = sum(float(r["pts"]) for r in pl)
        reb_s = sum(float(r["reb"]) for r in pl)
        orb_s = sum(float(r["orb"]) for r in pl)
        ast_s = sum(float(r["ast"]) for r in pl)
        blk_s = sum(float(r["blk"]) for r in pl)
        tpa_s = sum(float(r["tpa"]) for r in pl)
        min_s = sum(mins)
        st_mins = [float(r["minutes"]) for r in pl if r["started"]]
        bn_mins = [float(r["minutes"]) for r in pl if not r["started"]]
        priors[pid] = {
            "n_pl": n_pl,
            "n_act": n_act,
            "mean": mean_m,
            "q123": q123_m,
            "fh_rate": fh_rate,
            "st_rate": st_rate,
            "play_rate": play_rate,
            "st_mean": sum(st_mins) / len(st_mins) if st_mins else mean_m + 5.0,
            "bn_mean": sum(bn_mins) / len(bn_mins) if bn_mins else max(4.0, mean_m - 6.0),
            "pos_vec": compute_pos_vec(
                pts_s, reb_s, orb_s, ast_s, blk_s, tpa_s, min_s, profiles.get(pid)
            ),
            "box_totals": [pts_s, reb_s, orb_s, ast_s, blk_s, tpa_s, min_s],
        }
    return priors


def rookie_or_profile_prior(pid, prior_prev, prof, is_starter=0.0):
    """Combine clean prior-season stats with static player_reference priors."""
    if not prof:
        return prior_prev
    two_way = int(prof.get("two_way") or 0)
    pick = prof.get("draft_pick")
    undrafted = int(prof.get("undrafted") or 0)
    c_gp = float(prof.get("career_gp") or 0.0)
    c_mpg = prof.get("career_mpg")

    if prior_prev is not None:
        p = dict(prior_prev)
        if (
            p["n_pl"] < 20
            and c_gp >= 100.0
            and c_mpg is not None
            and float(c_mpg) > 15.0
        ):
            w_prev = p["n_pl"] / (p["n_pl"] + 12.0)
            cm = float(c_mpg) * 0.90
            p["mean"] = w_prev * p["mean"] + (1.0 - w_prev) * cm
            p["st_mean"] = max(p["st_mean"], p["mean"] + 2.0)
            p["q123"] = p["mean"] * 0.74
        if two_way and p["n_pl"] < 25 and is_starter < 0.5:
            p["mean"] = min(p["mean"], 9.5)
            p["bn_mean"] = min(p["bn_mean"], 9.0)
            p["play_rate"] = min(p["play_rate"], 0.35)
            p["fh_rate"] = min(p["fh_rate"], 0.22)
        return p

    if c_gp >= 80.0 and c_mpg is not None and float(c_mpg) > 12.0:
        cm = float(c_mpg) * 0.85
        return {
            "n_pl": 12,
            "n_act": 15,
            "mean": cm,
            "q123": cm * 0.74,
            "fh_rate": 0.75 if cm >= 18.0 else 0.45,
            "st_rate": 0.65 if cm >= 24.0 else 0.15,
            "play_rate": 0.85 if cm >= 18.0 else 0.60,
            "st_mean": max(24.0, cm + 3.0),
            "bn_mean": min(22.0, max(8.0, cm - 4.0)),
            "pos_vec": compute_pos_vec(0, 0, 0, 0, 0, 0, 0, prof),
            "box_totals": [0.0] * 7,
        }
    if two_way:
        return {
            "n_pl": 8,
            "n_act": 20,
            "mean": 5.0,
            "q123": 2.2,
            "fh_rate": 0.08,
            "st_rate": 0.01,
            "play_rate": 0.20,
            "st_mean": 18.0,
            "bn_mean": 4.8,
            "pos_vec": compute_pos_vec(0, 0, 0, 0, 0, 0, 0, prof),
            "box_totals": [0.0] * 7,
        }
    if pick is not None and not undrafted:
        pk = float(pick)
        if pk <= 10.0:
            m = max(19.0, 28.0 - 0.85 * (pk - 1.0))
            pr, fh = 0.90, 0.82
        elif pk <= 20.0:
            m = max(11.0, 18.0 - 0.6 * (pk - 10.0))
            pr, fh = 0.65, 0.50
        elif pk <= 30.0:
            m = max(7.5, 11.5 - 0.35 * (pk - 20.0))
            pr, fh = 0.45, 0.28
        else:
            m, pr, fh = 5.5, 0.22, 0.12
        return {
            "n_pl": 8,
            "n_act": 14,
            "mean": m,
            "q123": m * 0.72,
            "fh_rate": fh,
            "st_rate": 0.35 if pk <= 5.0 else 0.05,
            "play_rate": pr,
            "st_mean": max(23.0, m + 5.0),
            "bn_mean": m,
            "pos_vec": compute_pos_vec(0, 0, 0, 0, 0, 0, 0, prof),
            "box_totals": [0.0] * 7,
        }
    return {
        "n_pl": 6,
        "n_act": 16,
        "mean": 5.5,
        "q123": 2.5,
        "fh_rate": 0.10,
        "st_rate": 0.01,
        "play_rate": 0.22,
        "st_mean": 18.0,
        "bn_mean": 5.0,
        "pos_vec": compute_pos_vec(0, 0, 0, 0, 0, 0, 0, prof),
        "box_totals": [0.0] * 7,
    }


def ewm(vals, alpha=0.32):
    if not vals:
        return None
    v = float(vals[0])
    for x in vals[1:]:
        v = alpha * float(x) + (1.0 - alpha) * v
    return v


def build_player_feat(hist, is_starter, rest_days, inactive, prior, prof, team_ctx):
    """Build the per-player feature dictionary prior to team-context aggregation."""
    n_h = len(hist)
    played = [h for h in hist if h["played"]]
    n_pl = len(played)
    pmins = [float(h["minutes"]) for h in played]

    if pmins:
        cond3 = sum(pmins[-3:]) / len(pmins[-3:])
        cond5 = sum(pmins[-5:]) / len(pmins[-5:])
        cond8 = sum(pmins[-8:]) / len(pmins[-8:])
        cond15 = sum(pmins[-15:]) / len(pmins[-15:])
        cond_all = sum(pmins) / len(pmins)
        c_ewm = ewm(pmins[-15:], 0.30)
        c_ewm_fast = ewm(pmins[-10:], 0.48)
        c_std = (
            math.sqrt(
                sum((x - cond15) ** 2 for x in pmins[-15:])
                / max(1, len(pmins[-15:]))
            )
            if len(pmins) >= 2
            else 5.0
        )
        c_max8 = max(pmins[-8:])
        c_min8 = min(pmins[-8:])
        c_last = pmins[-1]
        c_trend = cond3 - cond15
        clean = [
            float(h["minutes"])
            for h in played[-12:]
            if (not h["ot"]) and (not h["foul_trouble"]) and (not h["blowout"])
        ]
        clean_m = sum(clean) / len(clean) if clean else cond8
    else:
        pm = prior["mean"] if prior else 9.0
        cond3 = cond5 = cond8 = cond15 = cond_all = c_ewm = c_ewm_fast = clean_m = pm
        c_std = 6.0
        c_max8 = pm + 6.0
        c_min8 = max(0.0, pm - 6.0)
        c_last = pm
        c_trend = 0.0

    if prior is not None and n_pl < 6:
        w = n_pl / (n_pl + 3.0)
        pm = prior["mean"]
        cond3 = w * cond3 + (1.0 - w) * pm
        cond5 = w * cond5 + (1.0 - w) * pm
        cond8 = w * cond8 + (1.0 - w) * pm
        cond15 = w * cond15 + (1.0 - w) * pm
        c_ewm = w * c_ewm + (1.0 - w) * pm
        c_ewm_fast = w * c_ewm_fast + (1.0 - w) * pm
        clean_m = w * clean_m + (1.0 - w) * pm

    st_hist = [float(h["minutes"]) for h in played if h["started"]]
    bn_hist = [float(h["minutes"]) for h in played if not h["started"]]
    if st_hist:
        st_m = sum(st_hist[-10:]) / len(st_hist[-10:])
        if prior and len(st_hist) < 3:
            w = len(st_hist) / (len(st_hist) + 2.0)
            st_m = w * st_m + (1.0 - w) * prior["st_mean"]
    else:
        st_m = prior["st_mean"] if prior else min(34.0, cond8 + 6.5)

    if bn_hist:
        bn_m = sum(bn_hist[-10:]) / len(bn_hist[-10:])
        if prior and len(bn_hist) < 3:
            w = len(bn_hist) / (len(bn_hist) + 2.0)
            bn_m = w * bn_m + (1.0 - w) * prior["bn_mean"]
    else:
        bn_m = prior["bn_mean"] if prior else max(4.0, cond8 - 6.5)

    is_starter = float(is_starter)
    role_m = is_starter * st_m + (1.0 - is_starter) * bn_m
    role_m_delta = role_m - cond8

    act_hist = [h for h in hist if not h.get("was_inactive", False)]
    rec5, rec10, rec15 = hist[-5:], hist[-10:], hist[-15:]
    act5, act10 = act_hist[-5:], act_hist[-10:]
    pr5 = (
        sum(1 for h in rec5 if h["played"]) / len(rec5)
        if rec5
        else (prior["play_rate"] if prior else 0.5)
    )
    pr10 = (
        sum(1 for h in rec10 if h["played"]) / len(rec10)
        if rec10
        else (prior["play_rate"] if prior else 0.5)
    )
    pr15 = (
        sum(1 for h in rec15 if h["played"]) / len(rec15)
        if rec15
        else (prior["play_rate"] if prior else 0.5)
    )
    act_pr5 = sum(1 for h in act5 if h["played"]) / len(act5) if act5 else pr5
    act_pr10 = sum(1 for h in act10 if h["played"]) / len(act10) if act10 else pr10
    if prior and n_h < 6:
        w = n_h / (n_h + 3.0)
        pr5 = w * pr5 + (1.0 - w) * prior["play_rate"]
        pr10 = w * pr10 + (1.0 - w) * prior["play_rate"]
        pr15 = w * pr15 + (1.0 - w) * prior["play_rate"]
        act_pr5 = w * act_pr5 + (1.0 - w) * prior["play_rate"]
        act_pr10 = w * act_pr10 + (1.0 - w) * prior["play_rate"]

    st_rate5 = (
        sum(1 for h in rec5 if h["started"]) / len(rec5)
        if rec5
        else (prior["st_rate"] if prior else 0.15)
    )
    st_rate10 = (
        sum(1 for h in rec10 if h["started"]) / len(rec10)
        if rec10
        else (prior["st_rate"] if prior else 0.15)
    )
    uncond5 = sum(float(h["minutes"]) for h in rec5) / len(rec5) if rec5 else pr5 * cond5
    uncond10 = sum(float(h["minutes"]) for h in rec10) / len(rec10) if rec10 else pr10 * cond8

    missed_streak = 0
    for h in reversed(hist):
        if not h["played"]:
            missed_streak += 1
        else:
            break
    played_streak = 0
    for h in reversed(hist):
        if h["played"]:
            played_streak += 1
        else:
            break
    dnp_streak = 0
    for h in reversed(act_hist):
        if not h["played"]:
            dnp_streak += 1
        else:
            break
    prev_healthy_dnp = (
        1.0
        if (hist and (not hist[-1]["played"]) and (not hist[-1].get("was_inactive", False)))
        else 0.0
    )
    prev_inactive = 1.0 if (hist and hist[-1].get("was_inactive", False)) else 0.0

    last_h = hist[-1] if hist else None
    last_played = 1.0 if (last_h and last_h["played"]) else 0.0
    last_started = 1.0 if (last_h and last_h["started"]) else 0.0
    last_ot = 1.0 if (last_h and last_h["ot"]) else 0.0
    last_ft = 1.0 if (last_h and last_h["foul_trouble"]) else 0.0
    last_blow = 1.0 if (last_h and last_h["blowout"]) else 0.0
    last_min = float(last_h["minutes"]) if last_h else 0.0
    is_b2b = 1.0 if float(rest_days) < 1.5 else 0.0
    rest_clamped = min(10.0, max(0.0, float(rest_days)))

    if played:
        q123_5 = sum(float(h["q123"]) for h in played[-5:]) / len(played[-5:])
        q123_10 = sum(float(h["q123"]) for h in played[-10:]) / len(played[-10:])
        q123_ewm = ewm([float(h["q123"]) for h in played[-12:]], 0.35)
        fh5 = sum(1 for h in act5 if h["first_q"] in (1, 2)) / len(act5) if act5 else 0.5
        fh10 = sum(1 for h in act10 if h["first_q"] in (1, 2)) / len(act10) if act10 else 0.5
        fh_when_played = (
            sum(1 for h in played[-10:] if h["first_q"] in (1, 2)) / len(played[-10:])
        )
        close_pl = [float(h["q4"]) for h in played[-12:] if abs(float(h["margin"])) < 15.0]
        q4_close = (
            sum(close_pl) / len(close_pl)
            if close_pl
            else (sum(float(h["q4"]) for h in played[-8:]) / len(played[-8:]))
        )
        gt_min = sum(
            float(h["q4"])
            for h in played[-10:]
            if abs(float(h["margin"])) >= 18.0 and h["first_q"] == 4
        )
        tot_min10 = sum(float(h["minutes"]) for h in played[-10:])
        gt_share = gt_min / max(1.0, tot_min10)
        q4_only_rate = sum(1 for h in played[-10:] if h["first_q"] == 4) / len(played[-10:])
        q1_ord = (
            sum(
                (float(h["q1_s"]) / 720.0) if h.get("q1_s") is not None else 0.0
                for h in played[-8:]
            )
            / len(played[-8:])
        )
        real_pl = [float(h["minutes"]) for h in played[-10:] if abs(float(h["margin"])) < 18.0]
        real_m10 = sum(real_pl) / len(real_pl) if real_pl else cond8
        uncond_q123_5 = (
            sum(float(h["q123"]) for h in act5) / len(act5) if act5 else q123_5
        )
        uncond_q123_10 = (
            sum(float(h["q123"]) for h in act10) / len(act10) if act10 else q123_10
        )
    else:
        pq123 = prior["q123"] if prior else 6.0
        pfh = prior["fh_rate"] if prior else 0.30
        q123_5 = q123_10 = q123_ewm = pq123
        fh5 = fh10 = fh_when_played = pfh
        q4_close = pq123 * 0.30
        gt_share = 0.0 if pfh > 0.4 else 0.45
        q4_only_rate = 0.0 if pfh > 0.4 else 0.40
        q1_ord = 0.65 if is_starter > 0.5 else (0.35 if pfh > 0.6 else 0.05)
        real_m10 = cond8
        uncond_q123_5 = uncond_q123_10 = pfh * pq123

    if prior and n_pl < 6:
        w = n_pl / (n_pl + 3.0)
        q123_5 = w * q123_5 + (1.0 - w) * prior["q123"]
        q123_10 = w * q123_10 + (1.0 - w) * prior["q123"]
        q123_ewm = w * q123_ewm + (1.0 - w) * prior["q123"]
        fh5 = w * fh5 + (1.0 - w) * prior["fh_rate"]
        fh10 = w * fh10 + (1.0 - w) * prior["fh_rate"]
        uncond_q123_5 = w * uncond_q123_5 + (1.0 - w) * (prior["fh_rate"] * prior["q123"])
        uncond_q123_10 = w * uncond_q123_10 + (1.0 - w) * (prior["fh_rate"] * prior["q123"])

    bt = prior["box_totals"] if prior else (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    pts_s = sum(float(h["pts"]) for h in played) + bt[0]
    reb_s = sum(float(h["reb"]) for h in played) + bt[1]
    orb_s = sum(float(h["orb"]) for h in played) + bt[2]
    ast_s = sum(float(h["ast"]) for h in played) + bt[3]
    blk_s = sum(float(h["blk"]) for h in played) + bt[4]
    tpa_s = sum(float(h["tpa"]) for h in played) + bt[5]
    min_s = sum(float(h["minutes"]) for h in played) + bt[6]
    pvec = compute_pos_vec(pts_s, reb_s, orb_s, ast_s, blk_s, tpa_s, min_s, prof)

    is_spot_starter = is_starter * max(0.0, 1.0 - st_rate10)
    is_benched_starter = (1.0 - is_starter) * st_rate10

    return {
        "is_starter": is_starter,
        "cond3": cond3,
        "cond5": cond5,
        "cond8": cond8,
        "cond15": cond15,
        "cond_all": cond_all,
        "c_ewm": c_ewm,
        "c_ewm_fast": c_ewm_fast,
        "clean_m": clean_m,
        "c_std": c_std,
        "c_max8": c_max8,
        "c_min8": c_min8,
        "c_last": c_last,
        "c_trend": c_trend,
        "st_m": st_m,
        "bn_m": bn_m,
        "role_m": role_m,
        "role_m_delta": role_m_delta,
        "pr5": pr5,
        "pr10": pr10,
        "pr15": pr15,
        "act_pr5": act_pr5,
        "act_pr10": act_pr10,
        "st_rate5": st_rate5,
        "st_rate10": st_rate10,
        "uncond5": uncond5,
        "uncond10": uncond10,
        "missed_streak": min(15.0, float(missed_streak)),
        "played_streak": min(15.0, float(played_streak)),
        "dnp_streak": min(15.0, float(dnp_streak)),
        "prev_healthy_dnp": prev_healthy_dnp,
        "prev_inactive": prev_inactive,
        "returning_3p": 1.0 if missed_streak >= 3 else 0.0,
        "returning_6p": 1.0 if missed_streak >= 6 else 0.0,
        "last_played": last_played,
        "last_started": last_started,
        "last_ot": last_ot,
        "last_ft": last_ft,
        "last_blow": last_blow,
        "last_min": last_min,
        "is_b2b": is_b2b,
        "rest": rest_clamped,
        "n_hist": min(40.0, float(n_h)),
        "n_pl": min(40.0, float(n_pl)),
        "q123_5": q123_5,
        "q123_10": q123_10,
        "q123_ewm": q123_ewm,
        "uncond_q123_5": uncond_q123_5,
        "uncond_q123_10": uncond_q123_10,
        "fh5": fh5,
        "fh10": fh10,
        "fh_when_played": fh_when_played,
        "q4_close": q4_close,
        "gt_share": gt_share,
        "q4_only_rate": q4_only_rate,
        "q1_ord": q1_ord,
        "real_m10": real_m10,
        "is_spot_starter": is_spot_starter,
        "is_benched_starter": is_benched_starter,
        "pos_g": pvec[0],
        "pos_w": pvec[1],
        "pos_b": pvec[2],
        "team_b2b": float(team_ctx.get("team_b2b", 0.0)),
        "team_g7d": float(team_ctx.get("team_g7d", 3.0)),
        "_inactive": bool(inactive),
        "_pvec": pvec,
    }


def add_team_context_v10(fdicts):
    """Populate active-only team and positional competition features in-place."""
    active = [f for f in fdicts if not f["_inactive"]]
    inact = [f for f in fdicts if f["_inactive"]]
    act_cond8_sum = sum(f["cond8"] * max(0.15, f["act_pr10"]) for f in active)
    act_role_sum = sum(f["role_m"] * max(0.15, f["act_pr10"]) for f in active)
    act_q123_sum = sum(f["q123_10"] * max(0.10, f["fh10"]) for f in active)
    n_active = float(len(active))
    n_active_rot = float(
        sum(1 for f in active if f["fh10"] >= 0.45 or f["is_starter"] > 0.5)
    )
    miss_min = sum(
        f["cond8"] for f in inact if f["pr15"] > 0.35 or f["cond8"] >= 14.0
    )
    miss_starters = sum(1.0 for f in inact if f["st_rate10"] >= 0.45)

    order = sorted(
        range(len(fdicts)),
        key=lambda i: -1.0
        if fdicts[i]["_inactive"]
        else (fdicts[i]["role_m"] * max(0.15, fdicts[i]["act_pr10"])),
        reverse=True,
    )
    ranks = {idx: float(rk + 1) for rk, idx in enumerate(order)}

    for idx, f in enumerate(fdicts):
        pv = f["_pvec"]
        miss_pos_min = 0.0
        miss_pos_st = 0.0
        for j in inact:
            if j["pr15"] > 0.35 or j["cond8"] >= 14.0:
                sim = pos_sim(pv, j["_pvec"])
                miss_pos_min += sim * j["cond8"]
                if j["st_rate10"] >= 0.45:
                    miss_pos_st += sim
        act_pos_min = 0.0
        for j_idx, j in enumerate(fdicts):
            if j["_inactive"] or j_idx == idx:
                continue
            act_pos_min += (
                pos_sim(pv, j["_pvec"]) * j["role_m"] * max(0.15, j["act_pr10"])
            )

        my_mass = f["role_m"] * max(0.15, f["act_pr10"])
        f["act_cond8_sum"] = act_cond8_sum
        f["act_role_sum"] = act_role_sum
        f["act_q123_sum"] = act_q123_sum
        f["n_active"] = n_active
        f["n_active_rot"] = n_active_rot
        f["miss_min"] = miss_min
        f["miss_starters"] = miss_starters
        f["role_share"] = my_mass / max(1.0, act_role_sum)
        f["scaled_role_241"] = 241.0 * f["role_share"]
        f["team_surplus"] = act_role_sum - 241.0
        f["rot_rank"] = ranks[idx]
        f["miss_pos_min"] = miss_pos_min
        f["miss_pos_st"] = miss_pos_st
        f["act_pos_min"] = act_pos_min
        f["pos_share"] = my_mass / max(1.0, my_mass + act_pos_min)
        f["spot_starter_boost"] = f["is_spot_starter"] * (10.0 + miss_pos_min)
        f["miss_pos_x_fh"] = miss_pos_min * f["fh10"]


def add_pass2_features(fdicts, p1_m, p1_pp):
    """Populate Pass-2 team-aware stacked features from Pass-1 predictions."""
    active_idx = [i for i, f in enumerate(fdicts) if not f["_inactive"]]
    exps = [
        0.0 if fdicts[i]["_inactive"] else float(p1_pp[i]) * float(p1_m[i])
        for i in range(len(fdicts))
    ]
    team_sum = sum(exps[i] for i in active_idx)
    top8_sum = sum(sorted((exps[i] for i in active_idx), reverse=True)[:8])
    order = sorted(
        range(len(fdicts)),
        key=lambda i: -1.0 if fdicts[i]["_inactive"] else exps[i],
        reverse=True,
    )
    ranks = {idx: float(rk + 1) for rk, idx in enumerate(order)}
    for i, f in enumerate(fdicts):
        pv = f["_pvec"]
        pos_comp = sum(
            pos_sim(pv, fdicts[j]["_pvec"]) * exps[j] for j in active_idx if j != i
        )
        f["p1_m"] = float(p1_m[i])
        f["p1_pp"] = float(p1_pp[i])
        f["p1_exp"] = exps[i]
        f["p1_team_sum"] = team_sum
        f["p1_alloc_241"] = 241.5 * (exps[i] / max(1.0, team_sum))
        f["p1_pos_comp"] = pos_comp
        f["p1_rank"] = ranks[i]
        f["p1_top8_sum"] = top8_sum
        f["p1_team_surplus"] = team_sum - 241.5
