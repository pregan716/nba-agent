"""Shared pure-Python production feature engineering for minutes-v11.

Imported identically by `train_production.py` (2024-25 pretraining) and
`prod_model.py` (runtime inference) so train and serve features are guaranteed
bit-identical.

Key upgrades over Reference's naive 60-min shrunk rate scaling:
  - Empirical-Bayes shrunk decomposed per-minute box-score rates (FGA, FTA,
    shrunk TS% expected PTS, 3PM, REB, AST, STL, BLK, TOV, usage, role splits)
    anchored to clean pre-tanking prior-season and career priors.
  - Teammate-absence usage, playmaking, rebounding, and positional vacuum plus
    active usage hierarchy (`usg_share`, `usg_rank`, `usg_rank_delta`).
  - Chronological team/opponent pace, missed-FG rebounding environment,
    turnovers forced/committed, and 3D positional DvP (`opp_dvp_pos`).
  - Analytical convolution of minutes uncertainty (`v10` 7-quantile minutes)
    with 2024-25 OOF standardized production residuals for mean-calibrated
    7-quantile `fantasy_points`, `points`, `rebounds`, and `assists`.
"""

import math
from collections import defaultdict
from datetime import datetime, timezone

TAUS = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
LEVELS = (0.0, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 1.0)
M_GRID_PROBS = (
    0.04,
    0.132,
    0.224,
    0.316,
    0.408,
    0.50,
    0.592,
    0.684,
    0.776,
    0.868,
    0.96,
)
Q7_WEIGHTS = (0.075, 0.10, 0.20, 0.25, 0.20, 0.10, 0.075)

STAT_KEYS = (
    "pts",
    "fga",
    "fta",
    "tpm",
    "tpa",
    "reb",
    "orb",
    "ast",
    "stl",
    "blk",
    "tov",
    "dk_base",
    "dk_tot",
    "dk_bonus",
)

POS_PRIOR = {
    # (pts, tpm, reb, ast, stl, blk, tov, fga, fta, dk_base, dk_tot)
    "G": (0.45, 0.058, 0.112, 0.142, 0.031, 0.010, 0.060, 0.360, 0.090, 0.875, 0.895),
    "W": (0.42, 0.053, 0.162, 0.080, 0.029, 0.017, 0.044, 0.335, 0.082, 0.840, 0.860),
    "B": (0.43, 0.021, 0.280, 0.068, 0.023, 0.041, 0.051, 0.320, 0.102, 0.995, 1.040),
}

PROD_FEATS = (
    "abs_spread",
    "act_usg_sum",
    "ast_pm",
    "blk_pm",
    "dd_rate",
    "dk_base_pm",
    "dk_tot_pm",
    "exp_ast",
    "exp_base_fp",
    "exp_base_fpm",
    "exp_dd_prob",
    "exp_game_total",
    "exp_pace",
    "exp_pts",
    "exp_pts_pm",
    "exp_reb",
    "exp_td_prob",
    "exp_team_pts",
    "fga_pm",
    "fp_share",
    "fpm10",
    "fpm5",
    "fpm_ewm_fast",
    "fpm_ewm_slow",
    "fpm_luck_gap",
    "fpm_std",
    "fta_pm",
    "is_home",
    "is_starter",
    "miss_ast",
    "miss_ast_x_g",
    "miss_fp",
    "miss_pos_usg",
    "miss_pts",
    "miss_reb",
    "miss_reb_x_b",
    "miss_top1",
    "miss_top2",
    "miss_usg",
    "miss_usg_x_share",
    "n_pl",
    "opp_ast_alw",
    "opp_b2b",
    "opp_blk_alw",
    "opp_dk_alw",
    "opp_dvp_pos",
    "opp_mfg",
    "opp_own_tov",
    "opp_pace",
    "opp_pts_alw",
    "opp_reb_alw",
    "opp_stl_alw",
    "opp_tov_frc",
    "opp_tpm_alw",
    "pos_b",
    "pos_g",
    "pos_w",
    "pred_min",
    "pred_min_delta",
    "pts_pm",
    "reb_pm",
    "rest_days",
    "role_fpm",
    "role_fpm_delta",
    "stl_pm",
    "td_rate",
    "team_b2b",
    "team_mfg",
    "team_pace",
    "team_pts_for",
    "tot_m",
    "tot_mfg_env",
    "tov_pm",
    "tpm_pm",
    "ts_shrunk",
    "usg5",
    "usg_ewm_fast",
    "usg_pm",
    "usg_rank",
    "usg_rank_delta",
    "usg_share",
    "usg_trend",
)

BONUS_FEATS = (
    "pts_pm",
    "exp_pts_pm",
    "reb_pm",
    "ast_pm",
    "stl_pm",
    "blk_pm",
    "dd_rate",
    "td_rate",
    "pos_g",
    "pos_w",
    "pos_b",
    "usg_pm",
    "miss_usg",
    "exp_team_pts",
)

COMP_SPECS = (
    ("pts", "exp_pts_pm", 1.0),
    ("tpm", "tpm_pm", 0.5),
    ("reb", "reb_pm", 1.25),
    ("ast", "ast_pm", 1.5),
    ("stl", "stl_pm", 2.0),
    ("blk", "blk_pm", 2.0),
    ("tov", "tov_pm", -0.5),
)


def parse_tip(tip_str):
    s = str(tip_str or "")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return datetime(2025, 1, 1, tzinfo=timezone.utc)


def sigmoid(x):
    if x >= 20.0:
        return 1.0
    if x <= -20.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


def dk_score(pts, tpm, reb, ast, stl, blk, tov):
    """Exact DraftKings NBA fantasy scoring matching src/projection/input.ts."""
    base = (
        pts
        + 0.5 * tpm
        + 1.25 * reb
        + 1.5 * ast
        + 2.0 * (stl + blk)
        - 0.5 * tov
    )
    dbl = (
        int(pts >= 10.0)
        + int(reb >= 10.0)
        + int(ast >= 10.0)
        + int(stl >= 10.0)
        + int(blk >= 10.0)
    )
    bonus = (1.5 if dbl >= 2 else 0.0) + (3.0 if dbl >= 3 else 0.0)
    return base + bonus, base, bonus, int(dbl >= 2), int(dbl >= 3)


def dist_values(rng, is_fp):
    r = [float(x) for x in rng]
    lo = (r[0] - (r[1] - r[0])) if is_fp else 0.0
    hi = r[6] + max(0.0, r[6] - r[5])
    return [lo] + r + [hi]


def dist_mean(rng, is_fp):
    vals = dist_values(rng, is_fp)
    return sum(
        0.5 * (vals[i] + vals[i + 1]) * (LEVELS[i + 1] - LEVELS[i])
        for i in range(len(LEVELS) - 1)
    )


def dist_quantile(rng, p, is_fp):
    vals = dist_values(rng, is_fp)
    for j, lvl in enumerate(LEVELS):
        if lvl >= p:
            if lvl == p or j == 0:
                return vals[j]
            return vals[j - 1] + (vals[j] - vals[j - 1]) * (
                (p - LEVELS[j - 1]) / (lvl - LEVELS[j - 1])
            )
    return vals[-1]


def ensure_monotone(vals, lo=0.0, hi=1e6):
    out = [min(hi, max(lo, float(v))) for v in vals]
    for i in range(1, len(out)):
        if out[i] < out[i - 1]:
            out[i] = out[i - 1]
    return out


def pos_prior_dict(pv):
    pg, pw, pb = pv
    keys = (
        "pts",
        "tpm",
        "reb",
        "ast",
        "stl",
        "blk",
        "tov",
        "fga",
        "fta",
        "dk_base",
        "dk_tot",
    )
    return {
        k: pg * POS_PRIOR["G"][i] + pw * POS_PRIOR["W"][i] + pb * POS_PRIOR["B"][i]
        for i, k in enumerate(keys)
    }


def init_acc():
    out = {
        "n_pl": 0.0,
        "min": 0.0,
        "st_m": 0.0,
        "st_dk": 0.0,
        "bn_m": 0.0,
        "bn_dk": 0.0,
        "dd": 0.0,
        "td": 0.0,
    }
    for k in STAT_KEYS:
        out[k] = 0.0
    return out


def update_acc(acc, r):
    if r["played"] and r["min"] > 0.0:
        acc["n_pl"] += 1.0
        acc["min"] += r["min"]
        for k in STAT_KEYS:
            acc[k] += r[k]
        if r["starter"]:
            acc["st_m"] += r["min"]
            acc["st_dk"] += r["dk_base"]
        else:
            acc["bn_m"] += r["min"]
            acc["bn_dk"] += r["dk_base"]
        acc["dd"] += r["is_dd"]
        acc["td"] += r["is_td"]


def pos_vec_from_acc(acc, prof=None):
    tot_m = acc["min"]
    if tot_m >= 40.0:
        reb36 = 36.0 * acc["reb"] / tot_m
        orb36 = 36.0 * acc["orb"] / tot_m
        ast36 = 36.0 * acc["ast"] / tot_m
        blk36 = 36.0 * acc["blk"] / tot_m
        tpa36 = 36.0 * acc["tpa"] / tot_m
        g_raw = max(0.05, ast36 * 1.15 + tpa36 * 0.25 - reb36 * 0.22 - blk36 * 0.8)
        b_raw = max(0.05, reb36 * 0.65 + orb36 * 1.1 + blk36 * 1.6 - ast36 * 0.35)
        w_raw = max(0.15, 3.8 - 0.25 * abs(reb36 - 5.5) - 0.25 * abs(ast36 - 2.8))
        s = g_raw + w_raw + b_raw
        return (g_raw / s, w_raw / s, b_raw / s)
    lp = str((prof or {}).get("pos") or (prof or {}).get("listed_position") or "").upper()
    if "PG" in lp or lp == "G":
        return (0.75, 0.20, 0.05)
    if "SG" in lp or "G-F" in lp or "F-G" in lp:
        return (0.45, 0.48, 0.07)
    if "C" in lp and "F" not in lp:
        return (0.04, 0.16, 0.80)
    if "PF" in lp or "F-C" in lp or "C-F" in lp:
        return (0.08, 0.37, 0.55)
    return (0.25, 0.50, 0.25)


def prior_from_profile(prf):
    """Build a career-rate fallback prior when clean prior-season PGS is absent."""
    if not prf:
        return None
    cmin = float(prf.get("career_minutes") or 0.0)
    if cmin < 200.0:
        return None

    def c36(k, default_pm):
        v = prf.get(k)
        return (float(v) / 36.0) if v is not None else default_pm

    pts = c36("career_points_per_36", 0.44)
    tpm = c36("career_three_pointers_made_per_36", 0.045)
    reb = c36("career_rebounds_per_36", 0.17)
    ast = c36("career_assists_per_36", 0.10)
    stl = c36("career_steals_per_36", 0.028)
    blk = c36("career_blocks_per_36", 0.018)
    tov = c36("career_turnovers_per_36", 0.05)
    fga = c36("career_field_goals_attempted_per_36", 0.34)
    fta = c36("career_free_throws_attempted_per_36", 0.09)
    dk_b = pts + 0.5 * tpm + 1.25 * reb + 1.5 * ast + 2.0 * (stl + blk) - 0.5 * tov
    return {
        "min": min(600.0, cmin * 0.25),
        "g": 20.0,
        "pts": pts,
        "fga": fga,
        "fta": fta,
        "tpm": tpm,
        "tpa": tpm * 2.8,
        "reb": reb,
        "orb": reb * 0.22,
        "ast": ast,
        "stl": stl,
        "blk": blk,
        "tov": tov,
        "dk_base": dk_b,
        "dk_tot": dk_b * 1.03,
        "dk_bonus": dk_b * 0.03,
        "dd_rate": 0.05,
        "td_rate": 0.004,
    }


def player_rate_summary(acc, recent_pl, prior_p, pv):
    base_pr = pos_prior_dict(pv)
    if prior_p is not None and prior_p.get("min", 0.0) >= 30.0:
        pm = prior_p["min"]
        pw_eff = pm / (pm + 180.0)
        pr = {k: pw_eff * prior_p[k] + (1.0 - pw_eff) * base_pr[k] for k in base_pr}
        pr_min_w = min(240.0, 0.35 * pm + 65.0)
        pr_dd = (pm / (pm + 400.0)) * prior_p.get("dd_rate", 0.0)
        pr_td = (pm / (pm + 600.0)) * prior_p.get("td_rate", 0.0)
    else:
        pr = dict(base_pr)
        pr_min_w = 120.0
        pr_dd = 0.03
        pr_td = 0.002

    n_pl = acc["n_pl"]
    tot_m = acc["min"]

    def shrunk(k, ks=1.0):
        w0 = pr_min_w * ks
        return (acc[k] + w0 * pr[k]) / (tot_m + w0)

    pts_pm = shrunk("pts", 1.0)
    fga_pm = shrunk("fga", 0.75)
    fta_pm = shrunk("fta", 0.85)
    tpm_pm = shrunk("tpm", 1.30)
    reb_pm = shrunk("reb", 0.75)
    ast_pm = shrunk("ast", 0.75)
    stl_pm = shrunk("stl", 1.60)
    blk_pm = shrunk("blk", 1.40)
    tov_pm = shrunk("tov", 0.90)
    dk_base_pm = shrunk("dk_base", 1.0)
    dk_tot_pm = shrunk("dk_tot", 1.0)

    tsa_sum = acc["fga"] + 0.44 * acc["fta"]
    pts_sum = acc["pts"]
    pr_ts = min(0.68, max(0.46, pr["pts"] / max(0.05, 2.0 * (pr["fga"] + 0.44 * pr["fta"]))))
    ts_shrunk = (pts_sum + 180.0 * 2.0 * pr_ts + 50.0 * 2.0 * 0.572) / (2.0 * (tsa_sum + 230.0))
    exp_pts_pm = 2.0 * (fga_pm + 0.44 * fta_pm) * ts_shrunk
    exp_base_fpm = (
        exp_pts_pm
        + 0.5 * tpm_pm
        + 1.25 * reb_pm
        + 1.5 * ast_pm
        + 2.0 * (stl_pm + blk_pm)
        - 0.5 * tov_pm
    )

    f_num = f_den = s_num = s_den = u_num = u_den = 0.0
    w_f = w_s = w_m = 1.0
    m_ewm = m_wsum = 0.0
    m5 = dk5 = u5 = m10 = dk10 = 0.0
    fpms_std = []
    for idx, h in enumerate(reversed(recent_pl[-20:])):
        hm = h["min"]
        hdk = h["dk_base"]
        hu = h["fga"] + 0.44 * h["fta"] + h["tov"]
        f_num += w_f * hdk
        f_den += w_f * hm
        u_num += w_f * hu
        u_den += w_f * hm
        s_num += w_s * hdk
        s_den += w_s * hm
        if idx < 12:
            m_ewm += w_m * hm
            m_wsum += w_m
            w_m *= 0.82
        if idx < 5:
            m5 += hm
            dk5 += hdk
            u5 += hu
        if idx < 10:
            m10 += hm
            dk10 += hdk
        if idx < 15 and hm >= 8.0:
            fpms_std.append(hdk / hm)
        w_f *= 0.85
        w_s *= 0.94

    usg_pm = fga_pm + 0.44 * fta_pm + tov_pm
    pr_usg = pr["fga"] + 0.44 * pr["fta"] + pr["tov"]
    fpm_ewm_fast = (f_num + 90.0 * pr["dk_base"]) / (f_den + 90.0)
    fpm_ewm_slow = (s_num + 100.0 * pr["dk_base"]) / (s_den + 100.0)
    usg_ewm_fast = (u_num + 70.0 * pr_usg) / (u_den + 70.0)
    if len(fpms_std) >= 4:
        mu = sum(fpms_std) / len(fpms_std)
        fpm_std = math.sqrt(sum((x - mu) ** 2 for x in fpms_std) / len(fpms_std))
    else:
        fpm_std = 0.28

    return {
        "n_pl": float(n_pl),
        "tot_m": tot_m,
        "m_cond_ewm": (m_ewm / m_wsum) if m_wsum > 0 else 12.0,
        "pts_pm": pts_pm,
        "fga_pm": fga_pm,
        "fta_pm": fta_pm,
        "tpm_pm": tpm_pm,
        "reb_pm": reb_pm,
        "ast_pm": ast_pm,
        "stl_pm": stl_pm,
        "blk_pm": blk_pm,
        "tov_pm": tov_pm,
        "usg_pm": usg_pm,
        "usg_ewm_fast": usg_ewm_fast,
        "usg5": (u5 + 60.0 * pr_usg) / (m5 + 60.0),
        "ts_shrunk": ts_shrunk,
        "exp_pts_pm": exp_pts_pm,
        "exp_base_fpm": exp_base_fpm,
        "dk_base_pm": dk_base_pm,
        "dk_tot_pm": dk_tot_pm,
        "fpm_ewm_fast": fpm_ewm_fast,
        "fpm_ewm_slow": fpm_ewm_slow,
        "fpm5": (dk5 + 80.0 * dk_base_pm) / (m5 + 80.0),
        "fpm10": (dk10 + 90.0 * dk_base_pm) / (m10 + 90.0),
        "fpm_luck_gap": fpm_ewm_fast - exp_base_fpm,
        "usg_trend": usg_ewm_fast - usg_pm,
        "st_fpm": (acc["st_dk"] + 130.0 * exp_base_fpm) / (acc["st_m"] + 130.0),
        "bn_fpm": (acc["bn_dk"] + 130.0 * exp_base_fpm) / (acc["bn_m"] + 130.0),
        "fpm_std": fpm_std,
        "dd_rate": (acc["dd"] + 15.0 * pr_dd) / (n_pl + 15.0),
        "td_rate": (acc["td"] + 25.0 * pr_td) / (n_pl + 25.0),
    }


def team_env_summary(t_hist, opp_hist, opp_dvp_hist, pv):
    k_shrink = 8.0

    def avg(rows, key, lg):
        return (sum(r[key] for r in rows) + k_shrink * lg) / (len(rows) + k_shrink)

    t20 = t_hist[-20:]
    o20 = opp_hist[-20:]
    t_pace = avg(t20, "poss", 99.5)
    t_pts_for = avg(t20, "pts", 114.0)
    t_pts_alw = avg(t20, "opp_pts", 114.0)
    t_mfg = avg(t20, "missed_fg", 47.0)

    o_pace = avg(o20, "poss", 99.5)
    o_pts_for = avg(o20, "pts", 114.0)
    o_pts_alw = avg(o20, "opp_pts", 114.0)
    o_dk_alw = avg(o20, "opp_dk", 232.0)
    o_reb_alw = avg(o20, "opp_reb", 44.0)
    o_ast_alw = avg(o20, "opp_ast", 26.5)
    o_tpm_alw = avg(o20, "opp_tpm", 13.5)
    o_tov_frc = avg(o20, "opp_tov", 14.0)
    o_own_tov = avg(o20, "own_tov", 14.0)
    o_mfg = avg(o20, "missed_fg", 47.0)
    o_blk_alw = avg(o20, "opp_blk", 5.0)
    o_stl_alw = avg(o20, "opp_stl", 8.0)

    dvp25 = opp_dvp_hist[-25:]
    g_dk = sum(x[0] for x in dvp25)
    g_m = sum(x[1] for x in dvp25)
    w_dk = sum(x[2] for x in dvp25)
    w_m = sum(x[3] for x in dvp25)
    b_dk = sum(x[4] for x in dvp25)
    b_m = sum(x[5] for x in dvp25)
    opp_dvp_pos = (
        pv[0] * ((g_dk + 1200.0 * 0.895) / (g_m + 1200.0) - 0.895)
        + pv[1] * ((w_dk + 1200.0 * 0.860) / (w_m + 1200.0) - 0.860)
        + pv[2] * ((b_dk + 1200.0 * 1.040) / (b_m + 1200.0) - 1.040)
    )
    exp_team_pts = 0.5 * (t_pts_for + o_pts_alw)
    exp_opp_pts = 0.5 * (o_pts_for + t_pts_alw)
    return {
        "team_pace": t_pace,
        "team_pts_for": t_pts_for,
        "team_mfg": t_mfg,
        "opp_pace": o_pace,
        "opp_pts_alw": o_pts_alw,
        "opp_dk_alw": o_dk_alw,
        "opp_reb_alw": o_reb_alw,
        "opp_ast_alw": o_ast_alw,
        "opp_tpm_alw": o_tpm_alw,
        "opp_tov_frc": o_tov_frc,
        "opp_own_tov": o_own_tov,
        "opp_mfg": o_mfg,
        "opp_blk_alw": o_blk_alw,
        "opp_stl_alw": o_stl_alw,
        "opp_dvp_pos": opp_dvp_pos,
        "exp_pace": 0.5 * (t_pace + o_pace),
        "exp_team_pts": exp_team_pts,
        "exp_game_total": exp_team_pts + exp_opp_pts,
        "abs_spread": abs(exp_opp_pts - exp_team_pts),
        "tot_mfg_env": t_mfg + o_mfg,
    }


def build_team_game_features(roster_entries, env_fn, team_b2b, opp_b2b, is_home):
    """Build production feature dicts for every player on a team-game roster."""
    full_usgs = sorted(
        [(e["pid"], e["base_m"] * e["rate"]["usg_pm"]) for e in roster_entries],
        key=lambda x: -x[1],
    )
    act_usgs = sorted(
        [
            (e["pid"], e["p_play"] * e["pred_min"] * e["rate"]["usg_pm"])
            for e in roster_entries
        ],
        key=lambda x: -x[1],
    )
    full_rank = {pid: i + 1 for i, (pid, _) in enumerate(full_usgs)}
    act_rank = {pid: i + 1 for i, (pid, _) in enumerate(act_usgs)}
    p_map = {e["pid"]: e["p_play"] for e in roster_entries}
    miss_top1 = 1.0 - p_map.get(full_usgs[0][0], 1.0) if full_usgs else 0.0
    miss_top2 = 1.0 - p_map.get(full_usgs[1][0], 1.0) if len(full_usgs) > 1 else 0.0

    miss_usg = sum(
        (1.0 - e["p_play"]) * e["base_m"] * e["rate"]["usg_pm"]
        for e in roster_entries
    )
    miss_fp = sum(
        (1.0 - e["p_play"]) * e["base_m"] * e["rate"]["exp_base_fpm"]
        for e in roster_entries
    )
    miss_pts = sum(
        (1.0 - e["p_play"]) * e["base_m"] * e["rate"]["pts_pm"]
        for e in roster_entries
    )
    miss_ast = sum(
        (1.0 - e["p_play"]) * e["base_m"] * e["rate"]["ast_pm"]
        for e in roster_entries
    )
    miss_reb = sum(
        (1.0 - e["p_play"]) * e["base_m"] * e["rate"]["reb_pm"]
        for e in roster_entries
    )
    act_usg_sum = max(
        15.0,
        sum(
            e["p_play"] * e["pred_min"] * e["rate"]["usg_pm"]
            for e in roster_entries
        ),
    )
    act_fp_sum = max(
        40.0,
        sum(
            e["p_play"] * e["pred_min"] * e["rate"]["exp_base_fpm"]
            for e in roster_entries
        ),
    )

    out = []
    for e in roster_entries:
        r = e["rate"]
        pv = e["pv"]
        pm = e["pred_min"]
        env = env_fn(pv)
        miss_pos_usg = 0.0
        for o in roster_entries:
            if o["pid"] == e["pid"]:
                continue
            dot = pv[0] * o["pv"][0] + pv[1] * o["pv"][1] + pv[2] * o["pv"][2]
            miss_pos_usg += dot * (1.0 - o["p_play"]) * o["base_m"] * o["rate"]["usg_pm"]

        usg_share = (pm * r["usg_pm"]) / act_usg_sum
        fp_share = (pm * r["exp_base_fpm"]) / act_fp_sum
        role_fpm = r["st_fpm"] if e["is_starter"] > 0.5 else r["bn_fpm"]
        ep = pm * r["exp_pts_pm"]
        er = pm * r["reb_pm"]
        ea = pm * r["ast_pm"]
        p10 = sigmoid((ep - 10.0) / 3.5)
        r10 = sigmoid((er - 10.0) / 2.3)
        a10 = sigmoid((ea - 10.0) / 2.2)

        f = {
            "exp_base_fpm": r["exp_base_fpm"],
            "dk_base_pm": r["dk_base_pm"],
            "dk_tot_pm": r["dk_tot_pm"],
            "fpm_ewm_fast": r["fpm_ewm_fast"],
            "fpm_ewm_slow": r["fpm_ewm_slow"],
            "fpm5": r["fpm5"],
            "fpm10": r["fpm10"],
            "fpm_luck_gap": r["fpm_luck_gap"],
            "pts_pm": r["pts_pm"],
            "exp_pts_pm": r["exp_pts_pm"],
            "fga_pm": r["fga_pm"],
            "fta_pm": r["fta_pm"],
            "tpm_pm": r["tpm_pm"],
            "reb_pm": r["reb_pm"],
            "ast_pm": r["ast_pm"],
            "stl_pm": r["stl_pm"],
            "blk_pm": r["blk_pm"],
            "tov_pm": r["tov_pm"],
            "usg_pm": r["usg_pm"],
            "usg_ewm_fast": r["usg_ewm_fast"],
            "usg5": r["usg5"],
            "usg_trend": r["usg_trend"],
            "ts_shrunk": r["ts_shrunk"],
            "role_fpm": role_fpm,
            "role_fpm_delta": role_fpm - r["exp_base_fpm"],
            "fpm_std": r["fpm_std"],
            "dd_rate": r["dd_rate"],
            "td_rate": r["td_rate"],
            "n_pl": r["n_pl"],
            "tot_m": min(2500.0, r["tot_m"]),
            "pos_g": pv[0],
            "pos_w": pv[1],
            "pos_b": pv[2],
            "is_starter": e["is_starter"],
            "pred_min": pm,
            "pred_min_delta": pm - r["m_cond_ewm"],
            "exp_base_fp": pm * r["exp_base_fpm"],
            "exp_pts": ep,
            "exp_reb": er,
            "exp_ast": ea,
            "exp_dd_prob": p10 * r10 + p10 * a10 + r10 * a10 - 2.0 * p10 * r10 * a10,
            "exp_td_prob": p10 * r10 * a10,
            "miss_usg": miss_usg,
            "miss_fp": miss_fp,
            "miss_pts": miss_pts,
            "miss_ast": miss_ast,
            "miss_reb": miss_reb,
            "miss_pos_usg": miss_pos_usg,
            "miss_top1": miss_top1,
            "miss_top2": miss_top2,
            "act_usg_sum": act_usg_sum,
            "usg_share": usg_share,
            "fp_share": fp_share,
            "usg_rank": float(act_rank.get(e["pid"], 10)),
            "usg_rank_delta": float(full_rank.get(e["pid"], 10) - act_rank.get(e["pid"], 10)),
            "miss_usg_x_share": miss_usg * usg_share,
            "miss_ast_x_g": miss_ast * pv[0],
            "miss_reb_x_b": miss_reb * pv[2],
            "is_home": is_home,
            "team_b2b": team_b2b,
            "opp_b2b": opp_b2b,
            "rest_days": e["rest_days"],
        }
        f.update(env)
        out.append(f)
    return out


def bonus_feature_row(f, minutes_val):
    ep = minutes_val * f["exp_pts_pm"]
    er = minutes_val * f["reb_pm"]
    ea = minutes_val * f["ast_pm"]
    p10 = sigmoid((ep - 10.0) / 3.5)
    r10 = sigmoid((er - 10.0) / 2.3)
    a10 = sigmoid((ea - 10.0) / 2.2)
    ddp = p10 * r10 + p10 * a10 + r10 * a10 - 2.0 * p10 * r10 * a10
    tdp = p10 * r10 * a10
    return [f[k] for k in BONUS_FEATS] + [minutes_val, ep, er, ea, ddp, tdp]


def _pure_quantile(sorted_vals, tau):
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    pos = tau * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def dvp_game_bucket(opp_players, p_acc, profiles=None):
    """Compute positional DK-points and minutes allowed for one game from pre-game accumulators."""
    gd = gm = wd = wm = bd = bm = 0.0
    for x in opp_players:
        if x["played"] and x["min"] > 0.0:
            prof = profiles.get(x["pid"]) if profiles else None
            xpv = pos_vec_from_acc(p_acc[x["pid"]], prof)
            gd += xpv[0] * x["dk_tot"]
            gm += xpv[0] * x["min"]
            wd += xpv[1] * x["dk_tot"]
            wm += xpv[1] * x["min"]
            bd += xpv[2] * x["dk_tot"]
            bm += xpv[2] * x["min"]
    return (gd, gm, wd, wm, bd, bm)


def build_opp_dvp_history(opp_id, current_season_rows, game_order=None):
    """Build chronological opponent DvP history using strictly pre-game player accumulators.

    Shared between training and runtime so `opp_dvp_pos` uses identical pre-game
    positional weights and is invariant to the forecast team's active roster.
    """
    opp_id = str(opp_id)
    by_game = defaultdict(list)
    for rec in current_season_rows:
        by_game[(rec["tip"], rec["gid"])].append(rec)

    dvp_acc = defaultdict(init_acc)
    dvp_by_gid = {}
    for tip_g, gid in sorted(by_game):
        g_rows = by_game[(tip_g, gid)]
        opp_pl = [r for r in g_rows if str(r["opp"]) == opp_id]
        if opp_pl:
            dvp_by_gid[gid] = dvp_game_bucket(opp_pl, dvp_acc, None)
        for r in g_rows:
            update_acc(dvp_acc[r["pid"]], r)

    if game_order is not None:
        return [dvp_by_gid[gid] for gid in game_order if gid in dvp_by_gid]
    return [dvp_by_gid[gid] for _, gid in sorted(by_game) if gid in dvp_by_gid]


def convolve_quantiles(mq, mu, c_min_mean, zg_map, floor_v, is_fp):
    """Convolve minutes distribution with empirical standardized production residuals.

    Recentering is solved after lower/upper quantile bounds so the final bounded
    7-quantile distribution preserves `mu` (including low-count and zero means).
    """
    lo_clip = -10.0 if is_fp else 0.0
    hi_clip = 1e6
    target = min(hi_clip, max(lo_clip, float(mu)))
    if (not is_fp and target <= 0.0) or target <= lo_clip:
        return [lo_clip] * len(TAUS)
    if target >= hi_clip:
        return [hi_clip] * len(TAUS)

    m_pts = [max(0.0, dist_quantile(mq, p, False)) for p in M_GRID_PROBS]
    m_avg = max(0.5, sum(m_pts) / len(m_pts))
    scale_r = target / m_avg
    bname = (
        "b0"
        if c_min_mean < 12.0
        else ("b1" if c_min_mean < 22.0 else ("b2" if c_min_mean < 30.0 else "b3"))
    )
    zg = zg_map[bname]
    vals = []
    for mv in m_pts:
        sm = mv * scale_r
        sd = math.sqrt(max(floor_v, sm))
        for zv in zg:
            vals.append(sm + sd * zv)
    vals.sort()
    qs = [_pure_quantile(vals, t) for t in TAUS]

    def bounded(shift):
        return ensure_monotone([q + shift for q in qs], lo=lo_clip, hi=hi_clip)

    # Every quantile carries a strictly positive weight in dist_mean for both
    # is_fp=True and is_fp=False, so dist_mean(bounded(shift), is_fp) is
    # continuous and monotonically non-decreasing in shift.
    s_lo = lo_clip - qs[-1]
    base_hi = (target / 0.975 if not is_fp else target) - qs[0]
    s_hi = max(s_lo + 1.0, base_hi + 1.0)
    while dist_mean(bounded(s_hi), is_fp) < target and s_hi < hi_clip - qs[0]:
        s_hi = min(hi_clip - qs[0], s_lo + 2.0 * (s_hi - s_lo))

    for _ in range(48):
        s_mid = 0.5 * (s_lo + s_hi)
        if dist_mean(bounded(s_mid), is_fp) < target:
            s_lo = s_mid
        else:
            s_hi = s_mid
    return bounded(0.5 * (s_lo + s_hi))
