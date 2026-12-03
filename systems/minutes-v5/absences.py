"""Works out whose absence or return is new tonight, and lays out what the
team's earlier games show about it, for the absence agent.

This is counting only. Who takes the minutes tonight is the agent's call.
"""

MIN_GAMES = 3  # a player needs this many games played to count as a regular
MIN_AVERAGE = 12.0  # and this many minutes a game
NEW_ABSENCE_GAMES = 5  # an absence this short is not yet in the recent minutes
RETURN_GAMES = 2  # a return after at least this many missed games
SHIFT_ROWS = 8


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


def _regular(row):
    season = row.get("season") or {}
    return (season.get("played") or 0) >= MIN_GAMES and (
        season.get("avg_minutes_when_played") or 0
    ) >= MIN_AVERAGE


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


def _average(values):
    return round(sum(values) / len(values), 1) if values else None


def shifts(log, pid, rows):
    """Each teammate's minutes in the games this player played against the
    games he missed. Only the teammates whose minutes or starts differ."""
    played = [g for g in log if (g["players"].get(pid) or {}).get("played")]
    missed = [g for g in log if pid in g["players"] and not g["players"][pid]["played"]]
    out = []
    if not played or not missed:
        return {"games_he_played": len(played), "games_he_missed": len(missed), "teammates": out}
    for row in rows:
        other = row["playerId"]
        if other == pid:
            continue

        def lines(games):
            found = [g["players"].get(other) for g in games]
            return [x for x in found if x and (x["played"] or not x.get("listed_out"))]

        with_him, without = lines(played), lines(missed)
        if not with_him or not without:
            continue
        a = _average([x["minutes"] for x in with_him])
        b = _average([x["minutes"] for x in without])
        starts_a = sum(1 for x in with_him if x["started"])
        starts_b = sum(1 for x in without if x["started"])
        differs = abs(b - a) >= 3 or abs(
            starts_b / len(without) - starts_a / len(with_him)
        ) >= 0.5
        if differs:
            out.append(
                {
                    "playerId": other,
                    "name": row["name"],
                    "avg_minutes_when_he_played": a,
                    "games": len(with_him),
                    "starts": starts_a,
                    "avg_minutes_when_he_missed": b,
                    "games_missed": len(without),
                    "starts_when_missed": starts_b,
                }
            )
    out.sort(
        key=lambda r: -abs(
            r["avg_minutes_when_he_missed"] - r["avg_minutes_when_he_played"]
        )
    )
    return {
        "games_he_played": len(played),
        "games_he_missed": len(missed),
        "teammates": out[:SHIFT_ROWS],
    }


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
    """The absences and returns that are new tonight, with the evidence.
    `needed` is false when there is nothing new for the agent to work out."""
    log, rows = data.get("game_log") or [], data["players"]
    new, uncertain, returning, continuing = [], [], [], []
    found = {
        str(p.get("playerId")): p for p in (availability or {}).get("players") or []
    }
    for row in rows:
        pid = row["playerId"]
        state = status_tonight(row, availability)
        missed, listed = _missed_in_a_row(log, pid)
        if not _regular(row):
            continue
        item = {
            "playerId": pid,
            "name": row["name"],
            "season": row["season"],
            "games_missed_in_a_row_before_tonight": missed,
            "availability": {
                k: v
                for k, v in (found.get(pid) or {}).items()
                if k in ("call", "p_available", "evidence", "first_game_back")
            }
            or None,
        }
        if state == "out" and missed > NEW_ABSENCE_GAMES:
            continuing.append({"playerId": pid, "name": row["name"], "games_missed_in_a_row": missed})
        elif state == "out":
            new.append({**item, "earlier_games": shifts(log, pid, rows)})
        elif state == "uncertain":
            uncertain.append({**item, "earlier_games": shifts(log, pid, rows)})
        elif missed >= RETURN_GAMES and listed:
            returning.append({**item, "earlier_games": shifts(log, pid, rows)})
    return {
        "needed": bool(new or uncertain or returning),
        "out_tonight": new,
        "uncertain_tonight": uncertain,
        "returning_tonight": returning,
        "long_absences": continuing,
    }
