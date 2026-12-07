"""Entry point for minutes-v10: two-pass ML core + stateless residual analyst.

Per team-game:
  1. `model.base_forecast` builds the v10 two-pass stacked ML forecast with
     Q1-Q3/garbage-time stints, positional missing-teammate competition, clean
     pre-tanking prior-season and rookie/two-way/career priors, injury-status
     caps, starter-only Vegas blowout shift, and spread-aware joint 241.5-min
     allocation.
  2. `analyst` runs K independent stateless calls (3 early season `< 8` games,
     2 once established) with `search_news` and `player_log` tools to propose
     bounded residual adjustments from pre-tip beat posts and coach transcripts.
  3. Ensemble adjustments are applied through pinball-asymmetry and core-
     stability guards with rigid quantile shifts and soft team rebalancing.
  4. Any agent refusal, timeout, or malformed reply preserves the calibrated
     v10 ML core forecast intact.
"""

import copy
import json
import sys

import agent_layer as A
import model as M
import prod_model as P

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


def _finish(fc, ctx):
    roster_ids = [str(r["playerId"]) for r in ctx["roster"]]
    if not M.valid_forecast(fc, roster_ids):
        log("final_invalid_fallback_to_reference")
        fc = copy.deepcopy(ctx["reference"])
    return {"type": "finish", "forecast": fc}


def run(ctx, arg):
    base_fc = None
    try:
        if arg is None:
            fc, diag = M.base_forecast(ctx)
            base_fc = fc
            try:
                task, info = A.build_task(ctx, fc, diag)
                serialized = json.dumps(task)
                if len(serialized) > 120000:
                    task["recent_posts"] = task["recent_posts"][-20:]
                    task["recent_coach_media"] = [
                        x[:2500] for x in task["recent_coach_media"]
                    ]
                k_calls = K_EARLY if info.get("early") else K_MID
                log(
                    "analyst_start phase=%s K=%d posts=%d trans=%d"
                    % (
                        "EARLY" if info.get("early") else "EST",
                        k_calls,
                        info.get("n_posts", 0),
                        info.get("n_trans", 0),
                    )
                )
                state = {
                    "fc": fc,
                    "diag": {
                        "starters": sorted(diag.get("starters") or set()),
                        "missed_streak": diag.get("missed_streak") or {},
                        "role_change": diag.get("role_change") or {},
                        "target_team_min": float(
                            diag.get("target_team_min", M.TARGET_TEAM_MINUTES)
                        ),
                    },
                    "early": bool(info.get("early")),
                    "task": task,
                    "K": k_calls,
                    "calls": 1,
                    "replies": [],
                }
                return {
                    "type": "agent",
                    "name": AGENT_NAME,
                    "input": task,
                    "state": state,
                }
            except Exception as exc:
                log("analyst_prep_err", repr(exc))
                return _finish(fc, ctx)

        st = arg.get("state") or {}
        fc = st.get("fc")
        if isinstance(fc, dict):
            base_fc = fc
        else:
            fc = copy.deepcopy(ctx["reference"])
        early = bool(st.get("early", False))
        reply = arg.get("reply") or {}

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
                    "target_team_min": float(
                        raw_diag.get("target_team_min", M.TARGET_TEAM_MINUTES)
                    ),
                }
                adjs = A.ensemble_replies(fc, replies)
                fc2, changed = A.apply_adjs(ctx, fc, adjs, diag, early=early)
                if changed:
                    fc2 = P.apply_production(fc2, ctx)
                log(
                    "analyst_applied replies=%d changed=%s"
                    % (len(replies), json.dumps(changed)[:1200])
                )
                roster_ids = [str(r["playerId"]) for r in ctx["roster"]]
                if M.valid_forecast(fc2, roster_ids):
                    return _finish(fc2, ctx)
                log("analyst_invalid_using_base")
            except Exception as exc:
                log("analyst_apply_err", repr(exc))
        return _finish(fc, ctx)
    except Exception as exc:
        log("fatal_fallback", repr(exc))
        return _finish(
            base_fc if base_fc is not None else copy.deepcopy(ctx["reference"]), ctx
        )
