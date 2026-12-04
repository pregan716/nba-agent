"""Analyst tool: return one player's recent game log across seasons, any team."""

import json
import sys


def _ctx(ctx):
    if isinstance(ctx, dict) and ctx.get("teamId"):
        return ctx
    try:
        with open("/data/game.json") as handle:
            return json.load(handle)
    except Exception:
        return ctx or {}


def _to_records(obj):
    if obj is None:
        return []
    if isinstance(obj, list):
        return obj
    if hasattr(obj, "to_dict"):
        return obj.to_dict("records")
    return list(obj)


def run(ctx, arg):
    try:
        import nba_data

        c = _ctx(ctx)
        team = str(c.get("teamId"))
        tip = str(c.get("tip"))
        arg = arg or {}
        pid = str(arg.get("playerId", "")).strip()
        try:
            limit = max(5, min(60, int(arg.get("games", 25))))
        except Exception:
            limit = 25
        if not pid:
            return {"error": "playerId required"}

        con = nba_data.session()
        tips = {
            str(gid): str(gtip)
            for gid, gtip in con.execute(
                "SELECT game_id, scheduled_tipoff FROM schedule"
            ).fetchall()
        }

        if hasattr(nba_data, "query"):
            rows = _to_records(
                nba_data.query(
                    "SELECT game_id, team_id, season, starter, participation_status, "
                    "official_minutes_seconds FROM player_game_summary WHERE player_id=?",
                    (pid,),
                )
            )
        else:
            rows = [
                r
                for r in _to_records(
                    nba_data.table(
                        "player_game_summary",
                        "game_id, team_id, player_id, season, starter, "
                        "participation_status, official_minutes_seconds",
                    )
                )
                if str(r.get("player_id")) == pid
            ]

        filtered = []
        for r in rows:
            gid = str(r.get("game_id"))
            gtip = tips.get(gid, "")
            if not gtip or gtip >= tip:
                continue
            sec = r.get("official_minutes_seconds")
            mins = float(sec) / 60.0 if sec is not None else 0.0
            status = str(r.get("participation_status") or "")
            played = (status == "played") and mins > 0.0
            started = bool(r.get("starter")) and played
            filtered.append(
                (
                    gtip,
                    gid,
                    str(r.get("season") or ""),
                    str(r.get("team_id") or ""),
                    status,
                    played,
                    started,
                    mins,
                )
            )
        filtered.sort()
        if not filtered:
            return {"playerId": pid, "games_oldest_first": [], "note": "no NBA games"}

        out = []
        for gtip, _gid, season, tid, status, played, started, mins in filtered[-limit:]:
            where = "this team" if tid == team else "other team"
            desc = (
                f"{round(mins)} min{', started' if started else ''}"
                if played
                else status
            )
            out.append(f"{gtip[:10]} {season} {where}: {desc}")
        return {"playerId": pid, "games_oldest_first": out}
    except Exception as exc:
        print("tool_log_error", repr(exc), file=sys.stderr)
        return {"error": "lookup failed"}
