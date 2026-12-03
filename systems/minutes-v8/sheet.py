"""Reads the sandbox tables and lays them out for the agents.

Everything here is plain lookup and formatting. Nothing is inferred: the
agents do the reading and the judging.
"""

import datetime as dt
import json

import nba_data

FIRST_WINDOW_DAYS = 1.5
MIN_WINDOW_DAYS = 1.5
MAX_WINDOW_DAYS = 14.0
POST_LIMIT = 200
POST_CHARS = 400
TRANSCRIPT_LIMIT = 4
TRANSCRIPT_CHARS = 12000
RECENT_GAMES = 10
COACH_FIRST_DAYS = 14.0  # sessions read when there is no note yet
COACH_TRANSCRIPT_LIMIT = 5
SURPRISE_MINUTES = 6.0
LOG_GAMES = 30


def when(text):
    """Parses the tables' UTC timestamps, with or without milliseconds."""
    return dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def player_names(con):
    """Player id to name. The table's column names are not documented, so
    this looks for the likely ones and returns nothing if they are absent."""
    try:
        cols = [r[1] for r in con.execute("pragma table_info(player_reference)")]
        ids = next((c for c in ("player_id", "playerId", "id") if c in cols), None)
        name = next(
            (
                c
                for c in ("full_name", "name", "player_name", "display_name")
                if c in cols
            ),
            None,
        )
        if not ids or not name:
            return {}
        return {
            str(r[0]): r[1]
            for r in con.execute("select %s,%s from player_reference" % (ids, name))
            if r[0] is not None and r[1]
        }
    except Exception:
        return {}


def team_schedule(con, team):
    rows = con.execute(
        "select game_id,scheduled_tipoff,home_team_id,away_team_id from schedule "
        "where home_team_id=? or away_team_id=? order by scheduled_tipoff",
        (team, team),
    ).fetchall()
    return [
        {"gameId": str(r[0]), "tip": r[1], "home": str(r[2]) == team} for r in rows
    ]


def rest_context(games, game_id, tip):
    """Where tonight falls in the schedule: days since the last game, whether
    it is either leg of a back-to-back, and how busy the last week was."""
    now = when(tip)
    earlier = [g for g in games if when(g["tip"]) < now and g["gameId"] != game_id]
    later = [g for g in games if when(g["tip"]) > now and g["gameId"] != game_id]
    tonight = next((g for g in games if g["gameId"] == game_id), None)
    out = {
        "home_tonight": tonight["home"] if tonight else None,
        "days_since_last_game": None,
        "played_yesterday": False,
        "plays_tomorrow": False,
        "games_in_last_7_days": 0,
        "days_until_next_game": None,
    }
    if earlier:
        gap = (now - when(earlier[-1]["tip"])).total_seconds() / 86400
        out["days_since_last_game"] = round(gap, 1)
        out["played_yesterday"] = gap < 1.5
        out["games_in_last_7_days"] = sum(
            1 for g in earlier if (now - when(g["tip"])).total_seconds() < 7 * 86400
        )
    if later:
        gap = (when(later[0]["tip"]) - now).total_seconds() / 86400
        out["days_until_next_game"] = round(gap, 1)
        out["plays_tomorrow"] = gap < 1.5
    return out


def current_injuries(con, ctx):
    """The team's current official list, by the rule the reference uses: the
    latest report for this game counts only if it lists the team's players."""
    team, game = str(ctx["teamId"]), str(ctx["gameId"])
    row = con.execute(
        "select available_at,observed_state from injury_teams where game_id=? "
        "and team_id=? and available_at<? order by available_at desc limit 1",
        (game, team, ctx["tip"]),
    ).fetchone()
    if not row:
        return {"state": "no report yet", "as_of": None, "players": {}}
    if row[1] != "players_listed":
        return {"state": str(row[1]), "as_of": row[0], "players": {}}
    rows = con.execute(
        "select player_id,player_name,status,reason from injury_players where "
        "game_id=? and team_id=? and available_at=?",
        (game, team, row[0]),
    ).fetchall()
    players, unmatched = {}, []
    for pid, name, status, reason in rows:
        entry = {"status": status, "reason": reason}
        if pid is None:
            unmatched.append({"name": name, **entry})
        else:
            players[str(pid)] = entry
    return {
        "state": "players_listed",
        "as_of": row[0],
        "players": players,
        "unmatched": unmatched,
    }


def injury_history(con, ctx, start):
    """Each player's official statuses since `start`, one line per change."""
    rows = con.execute(
        "select player_id,player_name,available_at,game_id,status,reason from "
        "injury_players where team_id=? and available_at>=? and available_at<? "
        "order by available_at",
        (str(ctx["teamId"]), start, ctx["tip"]),
    ).fetchall()
    history, last = {}, {}
    for pid, name, at, game, status, reason in rows:
        key = str(pid) if pid is not None else "name:" + str(name)
        seen = (str(game), status, reason)
        if last.get(key) == seen:
            continue
        last[key] = seen
        history.setdefault(key, []).append(
            {"at": at, "gameId": str(game), "status": status, "reason": reason}
        )
    return {k: v[-8:] for k, v in history.items()}


def confirmed_lineup(con, ctx):
    row = con.execute(
        "select available_at,source,startingLineup,starterIds from lineups where "
        "game_id=? and team_id=? and available_at<? order by available_at desc "
        "limit 1",
        (str(ctx["gameId"]), str(ctx["teamId"]), ctx["tip"]),
    ).fetchone()
    if not row:
        return None

    def read(value):
        try:
            return json.loads(value) or []
        except Exception:
            return []

    return {
        "announced_at": row[0],
        "source": row[1],
        "names": read(row[2]),
        "ids": [str(x) for x in read(row[3]) if x is not None],
    }


def recent_minutes(ctx, games):
    """Each player's last games for this team, oldest first, from the released
    record: date, minutes, and whether he started or did not play."""
    dates = {g["gameId"]: g["tip"][:10] for g in games}
    recent, season = {}, {}
    for game in ctx.get("referenceHistory") or []:
        date = dates.get(str(game.get("gameId")), "")
        for row in game.get("errors") or []:
            pid = str(row.get("playerId"))
            minutes = float((row.get("actual") or {}).get("minutes") or 0)
            played = bool(row.get("played"))
            line = (
                "%s %.0f%s" % (date[5:], minutes, " S" if row.get("started") else "")
                if played
                else "%s DNP" % date[5:]
            )
            recent.setdefault(pid, []).append(line)
            totals = season.setdefault(
                pid, {"team_games": 0, "played": 0, "starts": 0, "minutes": 0.0}
            )
            totals["team_games"] += 1
            if played:
                totals["played"] += 1
                totals["minutes"] += minutes
                totals["starts"] += 1 if row.get("started") else 0
    summary = {}
    for pid, totals in season.items():
        summary[pid] = {
            "team_games_listed": totals["team_games"],
            "played": totals["played"],
            "starts": totals["starts"],
            "avg_minutes_when_played": (
                round(totals["minutes"] / totals["played"], 1)
                if totals["played"]
                else None
            ),
        }
    return {k: v[-RECENT_GAMES:] for k, v in recent.items()}, summary


def _historical_listed_out(con, team, ctx_tip, dates, game_ids):
    """For each earlier game, players listed Out on the latest team injury
    report published before that game's own tip (and before tonight's cutoff)."""
    listed_out = set()
    if not game_ids:
        return listed_out
    try:
        now = when(ctx_tip)
    except Exception:
        return listed_out

    cutoffs = {}
    for gid in game_ids:
        tip = dates.get(gid)
        if tip:
            try:
                gt = when(tip)
                cutoffs[gid] = gt if gt < now else now
                continue
            except Exception:
                pass
        cutoffs[gid] = now

    latest_team = {}
    try:
        for game, at, state in con.execute(
            "select game_id,available_at,observed_state from injury_teams "
            "where team_id=? and available_at is not null",
            (team,),
        ):
            gid = str(game)
            cutoff = cutoffs.get(gid)
            if cutoff is None:
                continue
            try:
                moment = when(at)
            except Exception:
                continue
            if moment >= cutoff:
                continue
            prev = latest_team.get(gid)
            if prev is None or moment > prev[0]:
                latest_team[gid] = (moment, str(state or ""))
    except Exception:
        latest_team = {}

    player_rows = {}
    try:
        for game, at, pid, status in con.execute(
            "select game_id,available_at,player_id,status from injury_players "
            "where team_id=? and available_at is not null and player_id is not null",
            (team,),
        ):
            gid = str(game)
            cutoff = cutoffs.get(gid)
            if cutoff is None:
                continue
            try:
                moment = when(at)
            except Exception:
                continue
            if moment >= cutoff:
                continue
            player_rows.setdefault(gid, []).append(
                (moment, str(pid), str(status or ""))
            )
    except Exception:
        return listed_out

    for gid in game_ids:
        rows = player_rows.get(gid) or []
        snap = latest_team.get(gid)
        if snap is not None:
            latest_at, state = snap
            if state != "players_listed":
                continue
            for moment, pid, status in rows:
                if moment == latest_at and status.lower().startswith("out"):
                    listed_out.add((gid, pid))
        elif rows:
            latest_at = max(moment for moment, _, _ in rows)
            for moment, pid, status in rows:
                if moment == latest_at and status.lower().startswith("out"):
                    listed_out.add((gid, pid))
    return listed_out


def game_log(con, ctx, games):
    """The team's last games, oldest first, from the released record: for
    each player on that night's roster, his minutes, whether he started, and
    whether he was listed Out on the final pregame report for that game."""
    team = str(ctx["teamId"])
    dates = {g["gameId"]: g["tip"] for g in games}
    history = ctx.get("referenceHistory") or []
    game_ids = {str(game.get("gameId")) for game in history}
    listed_out = _historical_listed_out(con, team, ctx["tip"], dates, game_ids)
    log = []
    for game in history:
        gid = str(game.get("gameId"))
        players = {}
        for row in game.get("errors") or []:
            pid = str(row.get("playerId"))
            played = bool(row.get("played"))
            players[pid] = {
                "played": played,
                "started": bool(row.get("started")) and played,
                "minutes": (
                    round(float((row.get("actual") or {}).get("minutes") or 0), 1)
                    if played
                    else 0.0
                ),
                "listed_out": (gid, pid) in listed_out and not played,
            }
        log.append({"gameId": gid, "tip": dates.get(gid, ""), "players": players})
    log.sort(key=lambda g: g["tip"])
    log = log[-LOG_GAMES:]
    results = game_results(team, {g["gameId"] for g in log})
    tips = sorted(g["tip"] for g in games)
    for game in log:
        game["result"] = results.get(game["gameId"])
        game["second_night"] = _second_night(game["tip"], tips)
    return log


def _second_night(tip, tips):
    """Whether the team had also played the day before this game."""
    try:
        earlier = [t for t in tips if t < tip]
        if not tip or not earlier:
            return False if tip else None
        return (when(tip) - when(earlier[-1])).total_seconds() / 86400 < 1.5
    except Exception:
        return None


def game_results(team, wanted):
    """The team's margin in each wanted game, at the end and after three
    quarters, from the period scores of the released games. Empty if the
    scores cannot be read."""
    try:
        frame = nba_data.table("team_period_scores", "game_id, team_id, period, points")
        rows = frame.to_dict("records") if hasattr(frame, "to_dict") else list(frame)
    except Exception:
        return {}
    totals = {}
    for row in rows:
        gid = str(row.get("game_id"))
        if gid not in wanted:
            continue
        try:
            period, points = int(row["period"]), float(row["points"])
        except Exception:
            continue
        if points != points:
            continue
        side = "us" if str(row.get("team_id")) == team else "them"
        game = totals.setdefault(gid, {"us": {}, "them": {}})
        game[side][period] = game[side].get(period, 0.0) + points
    out = {}
    for gid, game in totals.items():
        us, them = game["us"], game["them"]
        if not us or not them or set(us) != set(them) or not {1, 2, 3, 4} <= set(us):
            continue
        out[gid] = {
            "final": int(round(sum(us.values()) - sum(them.values()))),
            "after_three_quarters": int(
                round(sum(us[p] - them[p] for p in (1, 2, 3)))
            ),
            "overtime": max(us) > 4,
        }
    return out


def window_start(ctx, games, previous):
    """The period of posts and transcripts read for availability: the last
    day and a half. `previous` is always None here."""
    now = when(ctx["tip"])
    days = FIRST_WINDOW_DAYS
    try:
        if previous and previous.get("as_of"):
            gap = (now - when(previous["as_of"])).total_seconds() / 86400
            days = min(MAX_WINDOW_DAYS, max(MIN_WINDOW_DAYS, gap + 0.25))
    except Exception:
        days = FIRST_WINDOW_DAYS
    return stamp(now - dt.timedelta(days=days))


def coach_window_start(ctx, note):
    """The period of the coach's sessions read for the coach note: since the
    note was last written, or the last two weeks when there is no note."""
    now = when(ctx["tip"])
    days = COACH_FIRST_DAYS
    try:
        if note and note.get("as_of"):
            gap = (now - when(note["as_of"])).total_seconds() / 86400
            days = min(MAX_WINDOW_DAYS, max(MIN_WINDOW_DAYS, gap + 0.25))
    except Exception:
        days = COACH_FIRST_DAYS
    return stamp(now - dt.timedelta(days=days))


def last_game(ctx, log, names):
    """Where the reference missed in the team's previous game: players it
    expected to play who did not, players it did not expect who did, and
    players whose minutes were far from its median."""
    if not log:
        return None
    game = log[-1]
    entry = next(
        (
            h
            for h in ctx.get("referenceHistory") or []
            if h and str(h.get("gameId")) == game["gameId"]
        ),
        None,
    )
    if not entry:
        return None
    forecast = {
        str(p.get("playerId")): p
        for p in (entry.get("forecast") or {}).get("players") or []
    }
    misses = []
    for pid, line in game["players"].items():
        ref = forecast.get(pid)
        if not ref:
            continue
        chance, median = _round(ref.get("p_play"), 2), None
        try:
            median = round(float(ref["minutes"][3]), 1)
        except Exception:
            pass
        if chance is None or median is None:
            continue
        if line["played"]:
            surprise = chance < 0.4 or abs(line["minutes"] - median) >= SURPRISE_MINUTES
        else:
            surprise = chance > 0.6 and not line["listed_out"]
        if surprise:
            misses.append(
                {
                    "playerId": pid,
                    "name": names.get(pid),
                    "reference_p_play": chance,
                    "reference_minutes_median": median,
                    "played": line["played"],
                    "minutes": line["minutes"] if line["played"] else None,
                    "started": line["started"],
                }
            )
    return {
        "date": game["tip"][5:10],
        "result": game.get("result"),
        "reference_misses": misses,
    }


def _is_reply(text):
    return text.startswith("@")


def posts(con, team, start, cutoff, limit=POST_LIMIT, search=None):
    sql = (
        "select available_at,text from posts where team_id=? and available_at>=? "
        "and available_at<?"
    )
    args = [team, start, cutoff]
    if search:
        sql += " and text like ?"
        args.append("%" + search.replace("%", "") + "%")
    rows = con.execute(sql + " order by available_at desc", args).fetchall()
    seen, kept = set(), []
    for at, text in rows:
        text = (text or "").strip()
        key = text[:120]
        if not text or key in seen:
            continue
        seen.add(key)
        kept.append({"at": at, "text": text[:POST_CHARS]})
    total = len(kept)
    if total > limit:
        # Replies to other accounts are the least likely to carry news, so
        # they are the first to go when there is too much to pass on.
        first = [p for p in kept if not _is_reply(p["text"])]
        kept = (first + [p for p in kept if _is_reply(p["text"])])[:limit]
        kept.sort(key=lambda p: p["at"], reverse=True)
    return {"found": total, "shown": len(kept), "items": kept[::-1]}


def transcripts(con, team, start, cutoff, limit=TRANSCRIPT_LIMIT):
    rows = con.execute(
        "select available_at,title,readable,text from transcripts where team_id=? "
        "and available_at>=? and available_at<? order by available_at desc",
        (team, start, cutoff),
    ).fetchall()
    items = []
    for at, title, readable, text in rows[:limit]:
        body = readable or text or ""
        items.append(
            {
                "at": at,
                "title": title,
                "text": body[:TRANSCRIPT_CHARS],
                "cut": len(body) > TRANSCRIPT_CHARS,
            }
        )
    return {"found": len(rows), "shown": len(items), "items": items[::-1]}


def roster_rows(ctx, names, injuries, recent, season, lineup=None):
    reference = {str(p["playerId"]): p for p in ctx["reference"]["players"]}
    starters = set(lineup["ids"]) if lineup else set()
    rows = []
    for item in ctx["roster"]:
        pid = str(item["playerId"])
        ref = reference.get(pid) or {}
        minutes = ref.get("minutes") or [None] * 7
        row = {
            "playerId": pid,
            "name": names.get(pid),
            "inactive": bool(item.get("inactive")),
            "injury_report": injuries["players"].get(pid),
            "recent_games": recent.get(pid, []),
            "season": season.get(pid),
            "reference": {
                "p_play": _round(ref.get("p_play"), 3),
                "p_start": _round(ref.get("p_start"), 3),
                "minutes_p10": _round(minutes[1], 1),
                "minutes_median": _round(minutes[3], 1),
                "minutes_p90": _round(minutes[5], 1),
            },
        }
        if lineup:
            row["in_announced_lineup"] = pid in starters
        rows.append(row)
    rows.sort(
        key=lambda r: -(
            (r["reference"]["p_play"] or 0) * (r["reference"]["minutes_median"] or 0)
        )
    )
    return rows


def _round(value, places):
    try:
        return round(float(value), places)
    except Exception:
        return None


def gather(ctx, previous):
    """Everything the agents' tasks are built from. `previous` is the coach
    note stored after the team's last game in this run, or None."""
    con = nba_data.session()
    team = str(ctx["teamId"])
    games = team_schedule(con, team)
    start = window_start(ctx, games, None)
    injuries = current_injuries(con, ctx)
    lineup = confirmed_lineup(con, ctx)
    recent, season = recent_minutes(ctx, games)
    names = player_names(con)
    history_start = stamp(when(start) - dt.timedelta(days=7))
    log = game_log(con, ctx, games)
    return {
        "window_start": start,
        "schedule": rest_context(games, str(ctx["gameId"]), ctx["tip"]),
        "injuries": injuries,
        "injury_history": injury_history(con, ctx, history_start),
        "lineup": lineup,
        "players": roster_rows(ctx, names, injuries, recent, season, lineup),
        "posts": posts(con, team, start, ctx["tip"]),
        "transcripts": transcripts(con, team, start, ctx["tip"]),
        "game_log": log,
        "last_game": last_game(ctx, log, names),
        "coach_transcripts": transcripts(
            con,
            team,
            coach_window_start(ctx, previous),
            ctx["tip"],
            COACH_TRANSCRIPT_LIMIT,
        ),
    }
