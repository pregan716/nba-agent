"""Entry point for minutes-v9: calibrated 2024-25 ML core + gated residual analyst.

Per team-game:
  1. `model.base_forecast` produces a calibrated statistical/ML forecast using
     the 2024-25 pretrained direct-quantile & play-probability models, active-only
     roster context, announced lineups, online per-team calibration, and damped
     team-total normalization.
  2. `analyst` runs K independent calls (3 early season, 2 once established)
     with `search_news` and `player_log` tools to propose bounded residual
     adjustments and extract dated coach commitments.
  3. Ensemble adjustments are applied through pinball-asymmetry and core-stability
     guards, scaled by an online per-team trust multiplier stored in `agent_log`.
  4. Any agent refusal or failure gracefully finishes on the calibrated ML core
     forecast (or reference fallback if the core itself fails).
"""

import copy
import json
import sys

import agent_layer as A
import model as M

AGENT_NAME = "analyst"
K_EARLY = 3
K_MID = 2


def log(*parts):
    print(*parts, file=sys.stderr)


def valid(forecast, roster):
    roster_ids = [
        str(r["playerId"]) if isinstance(r, dict) else str(r) for r in roster
    ]
    return M.valid_forecast(forecast, roster_ids)


def _finish(fc, ctx, writes=None):
    roster_ids = [str(r["playerId"]) for r in ctx["roster"]]
    if not M.valid_forecast(fc, roster_ids):
        log("final_invalid_fallback_to_reference")
        fc = copy.deepcopy(ctx["reference"])
    out = {"type": "finish", "forecast": fc}
    if writes:
        out["writes"] = writes
    return out


def _build_artifact_write(art, gid, rec, mult, new_commits, tip_str, roster_ids):
    games = list((art or {}).get("games") or [])
    games.append({"gid": str(gid), "adj": rec, "mult": mult})
    games = games[-40:]
    commitments = A.merge_commitments(
        (art or {}).get("commitments") or [],
        new_commits,
        tip_str,
        set(str(x) for x in roster_ids),
    )
    return {A.ART: {"games": games, "commitments": commitments}}


def run(ctx, arg):
    base_fc = None
    try:
        if arg is None:
            fc, diag = M.base_forecast(ctx)
            base_fc = fc
            try:
                mult, mdiag, art = A.online_mult(ctx)
                task, info = A.build_task(ctx, fc, diag, art)
                serialized = json.dumps(task)
                if len(serialized) > 120000:
                    task["recent_posts"] = task["recent_posts"][-20:]
                    task["recent_coach_media"] = [
                        x[:2500] for x in task["recent_coach_media"]
                    ]
                k_calls = K_EARLY if info.get("early") else K_MID
                log(
                    "analyst_start phase=%s K=%d mult=%.2f posts=%d trans=%d commits=%d"
                    % (
                        "EARLY" if info.get("early") else "EST",
                        k_calls,
                        mult,
                        info.get("n_posts", 0),
                        info.get("n_trans", 0),
                        info.get("n_commits", 0),
                    )
                )
                state = {
                    "fc": fc,
                    "diag": {
                        "starters": sorted(diag.get("starters") or set()),
                        "missed_streak": diag.get("missed_streak") or {},
                        "role_change": diag.get("role_change") or {},
                    },
                    "early": bool(info.get("early")),
                    "mult": mult,
                    "mdiag": mdiag,
                    "task": task,
                    "K": k_calls,
                    "calls": 1,
                    "replies": [],
                }
                return {"type": "agent", "name": AGENT_NAME, "input": task, "state": state}
            except Exception as exc:
                log("analyst_prep_err", repr(exc))
                return _finish(fc, ctx)

        st = arg.get("state") or {}
        fc = st.get("fc")
        if isinstance(fc, dict):
            base_fc = fc
        else:
            fc = copy.deepcopy(ctx["reference"])
        mult = float(st.get("mult", A.DEFAULT_MULT))
        early = bool(st.get("early", False))
        reply = arg.get("reply") or {}
        art = (ctx.get("artifacts") or {}).get(A.ART)
        if not isinstance(art, dict):
            art = {}

        replies = list(st.get("replies") or [])
        if reply.get("ok"):
            val = reply.get("value")
            if isinstance(val, (dict, list)):
                replies.append(val)
            else:
                replies.append(str(val)[-20000:])
        else:
            log("analyst_call_failed", st.get("calls"), str(reply.get("error"))[:300])

        calls = int(st.get("calls", 1))
        k_target = int(st.get("K", 1))
        # If the first call was refused/failed, stop early rather than retrying refused calls
        if calls == 1 and not reply.get("ok"):
            return _finish(fc, ctx)

        if calls < k_target and st.get("task") is not None:
            st2 = dict(st)
            st2["replies"] = replies
            st2["calls"] = calls + 1
            return {
                "type": "agent",
                "name": AGENT_NAME,
                "input": st["task"],
                "state": st2,
            }

        if replies:
            try:
                raw_diag = st.get("diag") or {}
                diag = {
                    "starters": set(raw_diag.get("starters") or []),
                    "missed_streak": raw_diag.get("missed_streak") or {},
                    "role_change": raw_diag.get("role_change") or {},
                }
                adjs, new_commits = A.ensemble_replies(fc, replies)
                fc2, rec, changed = A.apply_adjs(ctx, fc, adjs, mult, diag, early=early)
                log(
                    "analyst_applied replies=%d mult=%.2f changed=%s"
                    % (len(replies), mult, json.dumps(changed)[:1200])
                )
                roster_ids = [str(r["playerId"]) for r in ctx["roster"]]
                writes = _build_artifact_write(
                    art, ctx["gameId"], rec, mult, new_commits, str(ctx["tip"]), roster_ids
                )
                if M.valid_forecast(fc2, roster_ids):
                    return _finish(fc2, ctx, writes)
                log("analyst_invalid_using_base")
            except Exception as exc:
                log("analyst_apply_err", repr(exc))
        return _finish(fc, ctx)
    except Exception as exc:
        log("fatal_fallback", repr(exc))
        return _finish(
            base_fc if base_fc is not None else copy.deepcopy(ctx["reference"]), ctx
        )
