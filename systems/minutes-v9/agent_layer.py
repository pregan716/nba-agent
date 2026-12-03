"""Residual analyst agent layer with surgical pinball guards and online trust.

Builds a dense per-team briefing on top of the calibrated statistical/ML base
forecast, ensembles K independent analyst calls, applies evidence-gated residual
adjustments with rigid quantile shifts, learns an online per-team trust
multiplier (`agent_log` artifact), and maintains a short-lived ledger of dated
coach/reporter commitments.
"""

import copy
import json
import math
import re
import sys
from datetime import datetime, timedelta

import features as F
import model as M

CONF_W = {"high": 0.85, "medium": 0.60, "low": 0.30, "ens": 1.0}
CONF_RANK = {"low": 1, "medium": 2, "high": 3}
MULTS = (0.0, 0.40, 0.75, 1.0, 1.35)
DEFAULT_MULT = 1.0
ART = "agent_log"
EARLY_N = 15  # team games before which early-season wide news window & K=3 apply
MAX_COMMITMENTS = 12


def log(*parts):
    print(*parts, file=sys.stderr)


# ---------------------------------------------------------------- data helpers


def _player_names(con, pids, team, multi_season=None):
    names = {}
    missing = set(str(p) for p in pids)
    for tbl in ("player_reference", "player_profiles"):
        if not missing:
            break
        try:
            cols = [r[1] for r in con.execute(f"PRAGMA table_info({tbl})")]
            idc = next(
                (c for c in cols if c.lower() in ("player_id", "playerid", "id")), None
            )
            nmc = next(
                (
                    c
                    for c in cols
                    if c.lower() in ("full_name", "player_name", "display_name", "name")
                ),
                None,
            )
            fc = next((c for c in cols if c.lower() in ("first_name", "firstname")), None)
            lc = next((c for c in cols if c.lower() in ("last_name", "lastname")), None)
            if not idc:
                continue
            if nmc:
                for pid, nm in con.execute(f"SELECT {idc}, {nmc} FROM {tbl}").fetchall():
                    s = str(pid)
                    if s in missing and nm:
                        names[s] = str(nm)
                        missing.discard(s)
            elif fc and lc:
                for pid, fn, ln in con.execute(
                    f"SELECT {idc}, {fc}, {lc} FROM {tbl}"
                ).fetchall():
                    s = str(pid)
                    full = f"{fn or ''} {ln or ''}".strip()
                    if s in missing and full:
                        names[s] = full
                        missing.discard(s)
        except Exception:
            pass
    if missing:
        try:
            for nm, pid in con.execute(
                "SELECT player_name, player_id FROM injury_players "
                "WHERE team_id=? AND player_id IS NOT NULL",
                (str(team),),
            ).fetchall():
                s = str(pid)
                if s in missing and nm:
                    parts = [x.strip() for x in str(nm).split(",")]
                    names[s] = f"{parts[1]} {parts[0]}" if len(parts) == 2 else str(nm)
                    missing.discard(s)
        except Exception:
            pass
    return names


def _current_injuries(con, team, gid, tip):
    out = {}
    try:
        r = con.execute(
            "SELECT available_at, observed_state FROM injury_teams "
            "WHERE game_id=? AND team_id=? AND available_at<? "
            "ORDER BY available_at DESC LIMIT 1",
            (str(gid), str(team), str(tip)),
        ).fetchone()
        if r and r[1] == "players_listed":
            for pid, st, rs in con.execute(
                "SELECT player_id, status, reason FROM injury_players "
                "WHERE game_id=? AND team_id=? AND available_at=?",
                (str(gid), str(team), r[0]),
            ).fetchall():
                if pid is not None:
                    out[str(pid)] = (st or "") + (f" ({str(rs)[:60]})" if rs else "")
    except Exception as exc:
        log("injury_err", repr(exc))
    return out


def _recent_news(
    con, team, tip, names, hours=48, max_posts=45, max_chars=14000, n_trans=2, trans_chars=5000
):
    try:
        t = datetime.strptime(str(tip)[:19], "%Y-%m-%dT%H:%M:%S")
        t0 = (t - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")
    except Exception:
        t0 = "0000"
    keys = set()
    for nm in names.values():
        for part in str(nm).split():
            if len(part) >= 4:
                keys.add(part.lower())
    kw = re.compile(
        r"(out|start|lineup|minute|restrict|limit|return|available|questionable|doubtful|probable|"
        r"injur|rest|rotation|bench|debut|sign|trade|waive|assign|g league|illness|sore|strain|sprain|"
        r"ankle|knee|hamstring|back|will play|won't|not play|game-time|upgrade|downgrade|ramp)",
        re.I,
    )
    posts = []
    seen = set()
    try:
        rows = con.execute(
            "SELECT available_at, text FROM posts "
            "WHERE team_id=? AND available_at<? AND available_at>=? "
            "ORDER BY available_at DESC",
            (str(team), str(tip), t0),
        ).fetchall()
        for at, tx in rows:
            if not tx:
                continue
            cleaned = re.sub(r"https?://\S+", "", str(tx)).strip()
            if not cleaned or cleaned.startswith("@"):
                continue
            dedup = cleaned[:100].lower()
            if dedup in seen:
                continue
            low = cleaned.lower()
            if not any(k in low for k in keys) and not kw.search(cleaned):
                continue
            seen.add(dedup)
            posts.append((str(at)[:16], cleaned[:420].replace("\n", " ")))
            if len(posts) >= max_posts:
                break
    except Exception as exc:
        log("posts_err", repr(exc))
    posts.reverse()

    trans = []
    try:
        rows = con.execute(
            "SELECT available_at, readable, text FROM transcripts "
            "WHERE team_id=? AND available_at<? AND available_at>=? "
            "ORDER BY available_at DESC LIMIT ?",
            (str(team), str(tip), t0, int(n_trans)),
        ).fetchall()
        for at, readable, tx in rows:
            body = str(readable or tx or "").strip()
            if body:
                trans.append((str(at)[:16], body[:trans_chars].replace("\n", " ")))
    except Exception as exc:
        log("trans_err", repr(exc))
    trans.reverse()

    plines, total_c = [], 0
    for at, tx in posts:
        line = f"[{at}] {tx}"
        if total_c + len(line) > max_chars:
            break
        plines.append(line)
        total_c += len(line)
    tlines = [f"[{at}] {tx}" for at, tx in trans]
    return plines, tlines


def _schedule_context(con, team, game_id, tip):
    out = {"days_since_last": None, "played_yesterday": False, "plays_tomorrow": False}
    try:
        now = F.parse_tip(tip)
        rows = con.execute(
            "SELECT game_id, scheduled_tipoff FROM schedule "
            "WHERE home_team_id=? OR away_team_id=? ORDER BY scheduled_tipoff",
            (str(team), str(team)),
        ).fetchall()
        earlier = [F.parse_tip(t) for g, t in rows if str(g) != str(game_id) and F.parse_tip(t) < now]
        later = [F.parse_tip(t) for g, t in rows if str(g) != str(game_id) and F.parse_tip(t) > now]
        if earlier:
            gap = (now - earlier[-1]).total_seconds() / 86400.0
            out["days_since_last"] = round(gap, 1)
            out["played_yesterday"] = gap < 1.5
        if later:
            gap = (later[0] - now).total_seconds() / 86400.0
            out["plays_tomorrow"] = gap < 1.5
    except Exception:
        pass
    return out


def _season_lines(con, pids, team, gid, diag):
    out = {}
    multi = diag.get("multi_season") or {}
    cur_season = None
    try:
        r = con.execute("SELECT season FROM schedule WHERE game_id=?", (str(gid),)).fetchone()
        if r:
            cur_season = str(r[0])
    except Exception:
        pass
    prev_season = M._prev_season_label(cur_season)

    def summarize(entries):
        pl = [e for e in entries if e["played"]]
        nd = sum(1 for e in entries if e["status"] == "dnp")
        ni = sum(1 for e in entries if e["status"] == "inactive")
        s = f"{len(pl)} gp"
        if pl:
            gs = sum(1 for e in pl if e["started"])
            mpg = sum(e["minutes"] for e in pl) / len(pl)
            s += f" ({gs} gs) {mpg:.1f} mpg"
        if nd or ni:
            s += f", {nd} dnp, {ni} inact"
        return s

    for pid in pids:
        entries = multi.get(pid, [])
        parts = []
        if cur_season:
            c_here = [e for e in entries if e["season"] == cur_season and e["team_id"] == str(team)]
            c_else = [e for e in entries if e["season"] == cur_season and e["team_id"] != str(team)]
            parts.append("this season here: " + (summarize(c_here) if c_here else "no games"))
            if c_else:
                parts.append("this season elsewhere: " + summarize(c_else))
        if prev_season:
            p_pl = [e for e in entries if e["season"] == prev_season and e["played"]]
            if p_pl:
                teams_prev = {e["team_id"] for e in p_pl}
                where = (
                    "same team"
                    if teams_prev == {str(team)}
                    else ("partly here" if str(team) in teams_prev else "other team")
                )
                gs = sum(1 for e in p_pl if e["started"])
                mpg = sum(e["minutes"] for e in p_pl) / len(p_pl)
                parts.append(f"last season ({where}): {len(p_pl)} gp ({gs} gs) {mpg:.1f} mpg")
            else:
                parts.append("last season: no NBA games")
        out[pid] = "; ".join(parts)

    # Enrich with player_reference draft/experience/age when available
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(player_reference)")]
        idc = next((c for c in cols if c.lower() in ("player_id", "playerid", "id")), None)
        if idc:
            want = [c for c in (idc, "completed_nba_seasons", "undrafted", "draft_overall_pick", "age_at_cutoff") if c in cols]
            if len(want) > 1:
                for row in con.execute("SELECT " + ",".join(want) + " FROM player_reference").fetchall():
                    rec = dict(zip(want, row))
                    pid = str(rec[idc])
                    if pid not in out:
                        continue
                    bits = []
                    if rec.get("completed_nba_seasons") is not None:
                        bits.append(f"{int(rec['completed_nba_seasons'])} NBA yrs")
                    if str(rec.get("undrafted")).lower() in ("1", "true"):
                        bits.append("undrafted")
                    elif rec.get("draft_overall_pick") is not None:
                        bits.append(f"pick #{int(rec['draft_overall_pick'])}")
                    if rec.get("age_at_cutoff") is not None:
                        bits.append(f"age {float(rec['age_at_cutoff']):.0f}")
                    if bits:
                        out[pid] = (out[pid] + "; " + ", ".join(bits)).strip("; ")
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- commitments


def active_commitments(art, tip_str):
    """Filter stored coach commitments to those still unexpired at `tip_str`."""
    raw = (art or {}).get("commitments") or []
    try:
        now = F.parse_tip(tip_str)
    except Exception:
        return []
    kept = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        fact = str(item.get("fact") or "").strip()
        if not fact:
            continue
        expires = str(item.get("expires_at") or "")
        if expires:
            try:
                if F.parse_tip(expires) < now:
                    continue
            except Exception:
                continue
        kept.append(
            {
                "playerId": str(item.get("playerId") or ""),
                "name": str(item.get("name") or ""),
                "date": str(item.get("date") or "")[:10],
                "fact": fact[:220],
                "expires_at": expires,
            }
        )
    return kept[-MAX_COMMITMENTS:]


def merge_commitments(existing, new_items, tip_str, valid_pids):
    """Merge newly extracted dated commitments with active existing ones."""
    kept = active_commitments({"commitments": existing}, tip_str)
    seen = {(c["playerId"], c["fact"].lower()[:80]) for c in kept}
    try:
        now = F.parse_tip(tip_str)
    except Exception:
        return kept
    for item in new_items or []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("playerId") or "").strip()
        fact = str(item.get("fact") or "").strip()[:220]
        if not fact or (pid and pid not in valid_pids):
            continue
        key = (pid, fact.lower()[:80])
        if key in seen:
            continue
        seen.add(key)
        try:
            exp_days = max(1, min(14, int(item.get("expires_days", 7))))
        except Exception:
            exp_days = 7
        expires_at = (now + timedelta(days=exp_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        kept.append(
            {
                "playerId": pid,
                "name": str(item.get("name") or "")[:80],
                "date": str(item.get("date") or str(tip_str)[:10])[:10],
                "fact": fact,
                "expires_at": expires_at,
            }
        )
    return kept[-MAX_COMMITMENTS:]


# ---------------------------------------------------------------- briefing


def build_task(ctx, fc, diag, art, nba_data_mod=None):
    if nba_data_mod is None:
        import nba_data as nba_data_mod
    con = nba_data_mod.session()
    team = str(ctx["teamId"])
    gid = str(ctx["gameId"])
    tip = str(ctx["tip"])
    roster = [str(r["playerId"]) for r in ctx["roster"]]
    inact = {str(r["playerId"]): bool(r.get("inactive")) for r in ctx["roster"]}

    hist_all = [h for h in (ctx.get("referenceHistory") or []) if h.get("errors")]
    hist = hist_all[-15:]
    early = len(hist_all) < EARLY_N
    starters = diag.get("starters") or set()
    margins = diag.get("margins") or {}
    missed_map = diag.get("missed_streak") or {}
    role_chg_map = diag.get("role_change") or {}

    names = _player_names(con, roster, team, diag.get("multi_season"))
    inj = _current_injuries(con, team, gid, tip)
    sched = _schedule_context(con, team, gid, tip)
    seas = _season_lines(con, roster, team, gid, diag)

    if early:
        posts, trans = _recent_news(
            con, team, tip, names, hours=168, max_posts=75, max_chars=24000, n_trans=3, trans_chars=4000
        )
    else:
        posts, trans = _recent_news(con, team, tip, names)

    hdr = []
    for i, h in enumerate(hist):
        m = margins.get(str(h["gameId"]))
        hdr.append(f"G{i + 1}({'?' if m is None else f'{m:+d}'})")

    byp = {}
    for i, h in enumerate(hist):
        refp = {str(p["playerId"]): p for p in h["forecast"]["players"]}
        for e in h["errors"]:
            pid = str(e["playerId"])
            if e.get("played"):
                s = f"{round(float(e['actual']['minutes']))}{'s' if e.get('started') else ''}"
            else:
                rp = refp.get(pid)
                s = "out" if (rp is not None and float(rp.get("p_play", 1.0)) <= 0.0) else "dnp"
            byp.setdefault(pid, {})[i] = s

    fpl = {str(p["playerId"]): p for p in fc["players"]}
    rows = []
    for pid in roster:
        p = fpl.get(pid)
        if p is None:
            continue
        mq = p["minutes"]
        hist_s = " ".join(byp.get(pid, {}).get(i, "--") for i in range(len(hist)))
        tags = []
        if inact.get(pid):
            tags.append("INACTIVE")
        if pid in starters:
            tags.append("ANNOUNCED_STARTER")
        if not inact.get(pid) and missed_map.get(pid, 0) >= 3:
            tags.append(f"RETURNING_AFTER_{missed_map[pid]}_MISSED")
        if not inact.get(pid) and role_chg_map.get(pid):
            tags.append("ROLE_CHANGED")
        if pid in inj:
            tags.append("injury_report=" + inj[pid])
        rows.append(
            "%s | %s | %s | p_play=%.2f p_start=%.2f min[q10,q50,q90]=[%.0f,%.0f,%.0f] | %s | %s"
            % (
                pid,
                names.get(pid, "?"),
                ",".join(tags) or "-",
                p["p_play"],
                p["p_start"],
                mq[1],
                mq[3],
                mq[5],
                hist_s or "(no games yet)",
                seas.get(pid, ""),
            )
        )

    commits = active_commitments(art, tip)
    task = {
        "tonight": {
            "tip_utc": tip,
            "spread_for_team": ctx.get("spread"),
            "game_total": ctx.get("total"),
            "schedule": sched,
            "starting_lineup_announced": bool(starters),
            "injury_report_available": bool(inj),
            "team_games_played_this_season": len(hist_all),
            "season_phase": "EARLY" if early else "ESTABLISHED",
        },
        "coach_commitments": [
            {"playerId": c["playerId"], "name": c["name"], "date": c["date"], "fact": c["fact"]}
            for c in commits
        ],
        "history_columns": "oldest->newest: "
        + (" ".join(hdr) or "(none)")
        + " (num=min, s=started, dnp=active DNP, out=listed out, --=not listed)",
        "players": "playerId | name | flags | baseline | last games | season record\n"
        + "\n".join(rows),
        "recent_posts": posts,
        "recent_coach_media": trans,
    }
    info = {
        "early": early,
        "n_posts": len(posts),
        "n_trans": len(trans),
        "n_hist": len(hist),
        "n_commits": len(commits),
    }
    return task, info


# ---------------------------------------------------------------- parsing & ensembling


def _parse_reply_checked(val):
    """Parse one analyst reply into `(ok, adjustments, commitments)`.

    Returns `(False, [], [])` for malformed containers or non-list
    `adjustments` so a bad reply never raises or dilutes usable ensemble
    responses.
    """
    if isinstance(val, dict):
        obj = val
    elif isinstance(val, str):
        s = val
        obj = None
        starts = [m.start() for m in re.finditer(r'\{\s*"adjustments"', s)]
        end = s.rfind("}")
        for st in reversed(starts):
            try:
                cand = json.loads(s[st : end + 1])
                if isinstance(cand, dict):
                    obj = cand
                    break
            except Exception:
                obj = None
        if obj is None:
            m = re.search(r"\{.*\}", s, re.S)
            if not m:
                return False, [], []
            try:
                cand = json.loads(m.group(0))
                if isinstance(cand, dict):
                    obj = cand
            except Exception:
                return False, [], []
        if not isinstance(obj, dict):
            return False, [], []
    else:
        return False, [], []

    raw_adjs = obj.get("adjustments")
    if not isinstance(raw_adjs, list):
        return False, [], []

    adjs = []
    for a in raw_adjs:
        if not isinstance(a, dict):
            continue
        try:
            pid = str(a.get("playerId", "")).strip()
            if not pid:
                continue
            conf = str(a.get("confidence", "low")).lower()
            if conf not in CONF_RANK:
                conf = "low"
            pp = a.get("p_play")
            md = a.get("median_minutes")
            if isinstance(pp, bool):
                pp = None
            if isinstance(md, bool):
                md = None
            pp = None if pp is None else min(1.0, max(0.0, float(pp)))
            md = None if md is None else min(48.0, max(0.0, float(md)))
            if pp is not None and not math.isfinite(pp):
                pp = None
            if md is not None and not math.isfinite(md):
                md = None
            if pp is None and md is None:
                continue
            adjs.append(
                {
                    "pid": pid,
                    "p": pp,
                    "med": md,
                    "conf": conf,
                    "why": str(a.get("reason") or "")[:160],
                }
            )
        except Exception:
            continue

    raw_commits = obj.get("commitments")
    commits = (
        [c for c in raw_commits if isinstance(c, dict)]
        if isinstance(raw_commits, list)
        else []
    )
    return True, adjs, commits


def parse_reply(val):
    try:
        _, adjs, commits = _parse_reply_checked(val)
        return adjs, commits
    except Exception:
        return [], []


def ensemble_replies(fc, replies):
    """Average K independent analyst replies into gated ensemble adjustments.

    A valid call that leaves a player untouched counts as a zero correction,
    damping one-off hallucinations. Malformed replies are ignored so they do
    not raise or discard usable ensemble responses. Tracks `max_conf` and vote
    count for downstream guards.
    """
    base = {str(p["playerId"]): p for p in fc["players"]}
    parsed = []
    for r in replies or []:
        try:
            ok, adjs, commits = _parse_reply_checked(r)
        except Exception:
            continue
        if ok:
            parsed.append((adjs, commits))
    n = len(parsed)
    if n == 0:
        return [], []
    acc = {}
    all_commits = []
    for adjs, commits in parsed:
        all_commits.extend(commits)
        seen = set()
        for a in adjs:
            pid = a["pid"]
            if pid not in base or pid in seen:
                continue
            seen.add(pid)
            w = CONF_W.get(a["conf"], 0.30)
            p0 = float(base[pid]["p_play"])
            m0 = float(base[pid]["minutes"][3])
            d = acc.setdefault(
                pid,
                {
                    "dp": 0.0,
                    "dm": 0.0,
                    "hp": False,
                    "hm": False,
                    "max_conf": "low",
                    "votes": 0,
                    "why": [],
                },
            )
            d["votes"] += 1
            if CONF_RANK[a["conf"]] > CONF_RANK[d["max_conf"]]:
                d["max_conf"] = a["conf"]
            if a["p"] is not None:
                d["dp"] += w * (a["p"] - p0)
                d["hp"] = True
            if a["med"] is not None:
                d["dm"] += w * (a["med"] - m0)
                d["hm"] = True
            d["why"].append(f"{a['conf'][0]}:{a['why'][:70]}")

    out = []
    for pid, d in acc.items():
        p0 = float(base[pid]["p_play"])
        m0 = float(base[pid]["minutes"][3])
        out.append(
            {
                "pid": pid,
                "p": min(1.0, max(0.0, p0 + d["dp"] / n)) if d["hp"] else None,
                "med": min(48.0, max(0.0, m0 + d["dm"] / n)) if d["hm"] else None,
                "conf": "ens",
                "max_conf": d["max_conf"],
                "votes": d["votes"],
                "n_calls": n,
                "why": f"{d['votes']}/{n} " + " | ".join(d["why"])[:150],
            }
        )
    return out, all_commits


# ---------------------------------------------------------------- guarded apply


def adjust_player(
    p,
    adj,
    mult,
    *,
    is_starter=False,
    early=False,
    returning=False,
    role_changed=False,
):
    """Apply one gated residual adjustment to a base player dict.

    Enforces:
      - Rigid quantile shifts ONLY (never alters conditional spread/shape).
      - Pinball asymmetry guard on 0 < base_p <= 0.50 (no downward collapse
        unless backed by high-confidence confirmation of unavailability).
      - Core-regular stability guard (base_p > 0.90 in ESTABLISHED phase,
        not returning, no role change): ignore low-only nudges & < 1.2 min jitter.
      - Announced-starter lock (do not drop starter p_play without high-conf scratch).
    """
    w = min(
        1.0 if adj["conf"] == "ens" else 0.95,
        CONF_W.get(adj["conf"], 0.30) * float(mult),
    )
    if w <= 0.0:
        return copy.deepcopy(p)

    max_conf = adj.get("max_conf", adj.get("conf", "low"))
    if max_conf not in CONF_RANK:
        max_conf = "medium"

    base_p = float(p["p_play"])
    old_m = float(p["minutes"][3])
    is_settled_core = (
        (not early) and base_p > 0.90 and (not returning) and (not role_changed)
    )

    q = copy.deepcopy(p)

    # 1. Play probability update with asymmetric guards
    if adj.get("p") is not None:
        target_p = float(adj["p"])
        cand_p = base_p + w * (target_p - base_p)

        if is_starter and cand_p < base_p:
            # Announced starter: ignore downward drop unless explicit high-conf late scratch
            if not (max_conf == "high" and target_p <= 0.15):
                cand_p = base_p
        elif 0.001 < base_p <= 0.50 and cand_p < base_p:
            # Pinball asymmetry trap guard on low-p active players!
            if max_conf == "high" and target_p <= 0.10:
                pass  # explicit confirmation player is out / assigned away
            elif max_conf == "low":
                cand_p = base_p
            else:
                floor_p = max(base_p - 0.08, 0.80 * base_p)
                cand_p = max(cand_p, floor_p)
        elif is_settled_core and max_conf == "low":
            cand_p = base_p

        if abs(cand_p - base_p) > 1e-12:
            q["p_play"] = float(min(1.0, max(0.0, cand_p)))
            q["p_start"] = float(min(float(q["p_start"]), q["p_play"]))

    # 2. Rigid conditional median shift with core-regular deadband
    if adj.get("med") is not None:
        delta = w * (float(adj["med"]) - old_m)
        if is_settled_core and (max_conf == "low" or abs(delta) < 1.2):
            delta = 0.0
        if abs(delta) >= 0.15:
            q["minutes"] = M.ensure_monotone(
                [float(v) + delta for v in p["minutes"]], 0.0, 58.0
            )
            q = M.scale_production_player(p, q)

    return q


def _soft_rebalance(players, touched_ids):
    """If analyst shifts push team expected minutes > 3 min from 241, absorb 50%
    of the excess across untouched active rotation players (p_play > 0.50)."""
    total = sum(float(p["p_play"]) * float(p["minutes"][3]) for p in players)
    excess = total - M.TARGET_TEAM_MINUTES
    if abs(excess) <= 3.0:
        return players
    pool_idx = [
        i
        for i, p in enumerate(players)
        if str(p["playerId"]) not in touched_ids and float(p["p_play"]) > 0.50
    ]
    pool_mass = sum(float(players[i]["p_play"]) * float(players[i]["minutes"][3]) for i in pool_idx)
    if pool_mass < 30.0:
        return players
    adjust_total = -0.50 * excess
    out = list(players)
    for i in pool_idx:
        p = out[i]
        share = (float(p["p_play"]) * float(p["minutes"][3])) / pool_mass
        shift = max(-2.0, min(2.0, adjust_total * share / max(0.5, float(p["p_play"]))))
        if abs(shift) >= 0.15:
            np_dict = copy.deepcopy(p)
            np_dict["minutes"] = M.ensure_monotone(
                [float(v) + shift for v in p["minutes"]], 0.0, 58.0
            )
            out[i] = M.scale_production_player(p, np_dict)
    return out


def _player_changed(base_p, new_p):
    if abs(float(new_p["p_play"]) - float(base_p["p_play"])) > 1e-12:
        return True
    if abs(float(new_p["p_start"]) - float(base_p["p_start"])) > 1e-12:
        return True
    return any(
        abs(float(a) - float(b)) > 1e-12
        for a, b in zip(new_p["minutes"], base_p["minutes"])
    )


def apply_adjs(ctx, fc, adjs, mult, diag, early=False):
    roster_inact = {str(r["playerId"]): bool(r.get("inactive")) for r in ctx["roster"]}
    starters = diag.get("starters") or set()
    missed_map = diag.get("missed_streak") or {}
    role_chg_map = diag.get("role_change") or {}

    fpl = {str(p["playerId"]): i for i, p in enumerate(fc["players"])}
    fc_out = copy.deepcopy(fc)
    rec = []
    changed = []
    touched = set()
    mult_val = float(mult)

    for a in adjs:
        pid = a["pid"]
        idx = fpl.get(pid)
        if idx is None or roster_inact.get(pid, False):
            continue
        base_p = fc_out["players"][idx]
        is_st = pid in starters
        is_ret = missed_map.get(pid, 0) >= 3
        is_rc = bool(role_chg_map.get(pid, False))
        rec.append(
            {
                "pid": pid,
                "bp": round(float(base_p["p_play"]), 4),
                "bq": [round(float(x), 2) for x in base_p["minutes"]],
                "ap": a["p"],
                "am": a["med"],
                "c": a["conf"],
                "mc": a.get("max_conf", "medium"),
                "st": is_st,
                "er": early,
                "rt": is_ret,
                "rc": is_rc,
            }
        )
        if mult_val <= 0.0:
            continue
        new_p = adjust_player(
            base_p,
            a,
            mult_val,
            is_starter=is_st,
            early=early,
            returning=is_ret,
            role_changed=is_rc,
        )
        if _player_changed(base_p, new_p):
            fc_out["players"][idx] = new_p
            touched.add(pid)
            changed.append(
                (
                    pid,
                    round(float(base_p["p_play"]), 2),
                    round(float(new_p["p_play"]), 2),
                    round(float(base_p["minutes"][3]), 1),
                    round(float(new_p["minutes"][3]), 1),
                    a.get("max_conf", a["conf"]),
                    a.get("why", "")[:80],
                )
            )

    if mult_val > 0.0 and touched:
        fc_out["players"] = _soft_rebalance(fc_out["players"], touched)
    return fc_out, rec, changed


# ---------------------------------------------------------------- online trust


def online_mult(ctx):
    """Evaluate stored past adjustments against realised minutes to pick trust mult."""
    art = (ctx.get("artifacts") or {}).get(ART)
    if not isinstance(art, dict):
        art = {}
    games = art.get("games") or []
    actual = {}
    for h in ctx.get("referenceHistory") or []:
        if h.get("errors"):
            actual[str(h["gameId"])] = {
                str(e["playerId"]): (
                    float((e.get("actual") or {}).get("minutes") or 0.0)
                    if e.get("played")
                    else 0.0
                )
                for e in h["errors"]
            }

    tot = {m: 0.0 for m in MULTS}
    n_games = 0
    for g in games:
        act = actual.get(str(g.get("gid")))
        if not act:
            continue
        n_games += 1
        for r in g.get("adj") or []:
            pid = str(r.get("pid", ""))
            if pid not in act:
                continue
            base = {
                "playerId": pid,
                "p_play": float(r["bp"]),
                "p_start": 0.0,
                "minutes": [float(x) for x in r["bq"]],
                "points": [0.0] * 7,
                "rebounds": [0.0] * 7,
                "assists": [0.0] * 7,
                "fantasy_points": [0.0] * 7,
            }
            adj = {
                "p": r.get("ap"),
                "med": r.get("am"),
                "conf": r.get("c", "ens"),
                "max_conf": r.get("mc", "medium"),
            }
            for m in MULTS:
                cand = adjust_player(
                    base,
                    adj,
                    m,
                    is_starter=bool(r.get("st", False)),
                    early=bool(r.get("er", False)),
                    returning=bool(r.get("rt", False)),
                    role_changed=bool(r.get("rc", False)),
                )
                tot[m] += M.pinball_minutes(cand["p_play"], cand["minutes"], act[pid])

    mult = DEFAULT_MULT
    if n_games >= 4:
        best = min(MULTS, key=lambda m: tot[m])
        if tot[best] < tot[DEFAULT_MULT] - 0.4:
            mult = best
    diag = {
        "n_games": n_games,
        "loss_by_mult": {str(k): round(v, 2) for k, v in tot.items()},
    }
    return mult, diag, art
