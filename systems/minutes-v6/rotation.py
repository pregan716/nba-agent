"""Picks out the players whose place in tonight's rotation is in doubt, and
lays out what the rotation agent needs to judge each one.

This is selection and counting only. Whether the coach uses a player tonight
is the agent's call.
"""

LOW, HIGH = 0.1, 0.9  # the reference's chance of playing that counts as in doubt
MIN_AVERAGE = 12.0  # a teammate missing tonight matters if he plays this much
RETURN_GAMES = 2  # a return after at least this many missed games


def _number(value):
    try:
        return float(value)
    except Exception:
        return None


def status_tonight(row, availability):
    """ "out", "uncertain" or "available" for one roster row, from the
    availability finding, or from the official report where it is silent."""
    found = {
        str(p.get("playerId")): p for p in (availability or {}).get("players") or []
    }
    entry = found.get(row["playerId"])
    if row.get("inactive"):
        return "out"
    if entry:
        chance = _number(entry.get("p_available"))
        call = str(entry.get("call") or "").lower()
        if call in ("out", "unlikely") or (chance is not None and chance <= 0.25):
            return "out"
        if call == "uncertain" or (chance is not None and chance < 0.85):
            return "uncertain"
        return "available"
    official = str((row.get("injury_report") or {}).get("status") or "").lower()
    if official.startswith(("out", "doubtful")):
        return "out"
    if official.startswith("questionable"):
        return "uncertain"
    return "available"


def _missed_in_a_row(log, pid):
    """How many of the latest games he was on the roster for and missed, and
    whether the official report listed him Out for any of them."""
    count, listed = 0, False
    for game in reversed(log):
        line = game["players"].get(pid)
        if line is None:
            continue
        if line["played"]:
            break
        count += 1
        listed = listed or line["listed_out"]
    return count, listed


def _usage(log, pid):
    """How often he played in his latest games, leaving out the games the
    official report listed him Out for."""
    lines = [g["players"].get(pid) for g in log]
    lines = [x for x in lines if x and not x["listed_out"]]
    out = {}
    for games in (5, 10):
        last = lines[-games:]
        out["played_of_last_%d_when_not_listed_out" % games] = "%d of %d" % (
            sum(1 for x in last if x["played"]),
            len(last),
        )
    minutes = [x["minutes"] for x in lines[-10:] if x["played"]]
    out["avg_minutes_when_played_last_10"] = (
        round(sum(minutes) / len(minutes), 1) if minutes else None
    )
    return out


def _cell(line):
    if line is None:
        return ""
    if line["played"]:
        return "%.0f%s" % (line["minutes"], " S" if line["started"] else "")
    return "OUT" if line["listed_out"] else "DNP"


def table(log, rows):
    """The game log as one row per player, aligned to the list of dates."""
    return {
        "dates": [g["tip"][5:10] for g in log],
        "players": [
            {
                "playerId": row["playerId"],
                "name": row["name"],
                "games": [_cell(g["players"].get(row["playerId"])) for g in log],
            }
            for row in rows
        ],
    }


def context(data, availability):
    """The players in doubt tonight, and who around them is missing or back.
    `needed` is false when no player's place is in doubt."""
    log, rows = data.get("game_log") or [], data["players"]
    found = {
        str(p.get("playerId")): p for p in (availability or {}).get("players") or []
    }
    candidates, missing, returning = [], [], []
    for row in rows:
        pid = row["playerId"]
        state = status_tonight(row, availability)
        missed, listed = _missed_in_a_row(log, pid)
        average = (row.get("season") or {}).get("avg_minutes_when_played") or 0
        chance = (row.get("reference") or {}).get("p_play")
        if state != "available":
            if average >= MIN_AVERAGE:
                missing.append(
                    {
                        "playerId": pid,
                        "name": row["name"],
                        "status": state,
                        "avg_minutes_when_played": average,
                        "games_missed_in_a_row_before_tonight": missed,
                    }
                )
            if state == "out":
                continue
        elif missed >= RETURN_GAMES and listed and average >= MIN_AVERAGE:
            returning.append(
                {
                    "playerId": pid,
                    "name": row["name"],
                    "avg_minutes_when_played": average,
                    "games_missed": missed,
                }
            )
        if chance is None or not LOW <= chance <= HIGH:
            continue
        item = {
            "playerId": pid,
            "name": row["name"],
            "reference_p_play": chance,
            "reference_minutes_median": row["reference"]["minutes_median"],
            "season": row.get("season"),
            **_usage(log, pid),
        }
        named = {
            k: v
            for k, v in (found.get(pid) or {}).items()
            if k in ("call", "p_available", "evidence", "first_game_back")
        }
        if named:
            item["availability"] = named
        if "in_announced_lineup" in row:
            item["in_announced_lineup"] = row["in_announced_lineup"]
        candidates.append(item)
    return {
        "needed": bool(candidates),
        "players_in_doubt": candidates,
        "missing_tonight": missing,
        "returning_tonight": returning,
    }
