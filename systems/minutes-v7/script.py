"""Lays out how the team's earlier games went, and how each player's
minutes differed with the kind of game, for the game-script agent.

This is counting only. What kind of game tonight will be, and what that
does to minutes, is the agent's call.
"""

DECIDED = 15  # a lead this large after three quarters counts as decided
MIN_SPLIT_GAMES = 2  # a split is shown only with at least this many games
EVIDENCE = ("strong", "some", "none")
SHIFT_LIMITS = {"median_shift": (-6.0, 4.0), "low_shift": (-10.0, 3.0)}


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


def kind(game):
    """ "decided, won", "decided, lost" or "close", by the margin after
    three quarters; None when the score is not known."""
    margin = (game.get("result") or {}).get("after_three_quarters")
    if margin is None:
        return None
    if margin >= DECIDED:
        return "decided_won"
    if margin <= -DECIDED:
        return "decided_lost"
    return "close"


def _summary(lines):
    played = [x["minutes"] for x in lines if x["played"]]
    return {
        "games": len(lines),
        "played": len(played),
        "avg_minutes_when_played": (
            round(sum(played) / len(played), 1) if played else None
        ),
    }


def splits(log, pid):
    """His minutes by kind of game and by rest, over the games he was not
    listed Out for. A split with too few games is left out."""
    groups = {}
    for game in log:
        line = game["players"].get(pid)
        if line is None or line["listed_out"]:
            continue
        labels = [kind(game)]
        if game.get("second_night") is not None:
            labels.append("second_night" if game["second_night"] else "rested")
        for label in labels:
            if label:
                groups.setdefault(label, []).append(line)
    return {
        label: _summary(lines)
        for label, lines in groups.items()
        if len(lines) >= MIN_SPLIT_GAMES
    }


def _cell(line):
    if line is None:
        return ""
    if line["played"]:
        return "%.0f%s" % (line["minutes"], " S" if line["started"] else "")
    return "OUT" if line["listed_out"] else "DNP"


def _result(game):
    result = game.get("result")
    if not result:
        return ""
    text = "%+d" % result["final"]
    if result.get("after_three_quarters") is not None:
        text += " (%+d after 3)" % result["after_three_quarters"]
    return text + (" OT" if result.get("overtime") else "")


def table(log, rows):
    """The game log as one row per player, aligned to the list of dates,
    with each game's result and whether it was a second night."""
    return {
        "dates": [g["tip"][5:10] for g in log],
        "results": [_result(g) for g in log],
        "second_night": [g.get("second_night") for g in log],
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
    """The players expected to be available tonight, each with how his
    minutes have differed by kind of game, and a count of each kind."""
    log, rows = data.get("game_log") or [], data["players"]
    players = []
    for row in rows:
        state = status_tonight(row, availability)
        if state == "out":
            continue
        item = {
            "playerId": row["playerId"],
            "name": row["name"],
            "reference_p_play": row["reference"]["p_play"],
            "reference_minutes_median": row["reference"]["minutes_median"],
            "reference_minutes_p10": row["reference"]["minutes_p10"],
            "splits": splits(log, row["playerId"]),
        }
        if state == "uncertain":
            item["availability"] = "uncertain"
        players.append(item)
    kinds = [kind(g) for g in log]
    return {
        "players": players,
        "out_tonight": [
            {"playerId": r["playerId"], "name": r["name"]}
            for r in rows
            if status_tonight(r, availability) == "out"
            and ((r.get("season") or {}).get("avg_minutes_when_played") or 0) >= 12
        ],
        "earlier_games": {
            "in_log": len(log),
            "close": kinds.count("close"),
            "decided_won": kinds.count("decided_won"),
            "decided_lost": kinds.count("decided_lost"),
            "second_night": sum(1 for g in log if g.get("second_night")),
        },
    }


def clean_shifts(entry):
    """Keeps an entry's shifts only when they are numbers within limits and
    the agent claimed evidence for them."""
    evidence = str(entry.get("evidence") or "").lower()
    entry["evidence"] = evidence if evidence in EVIDENCE else "none"
    for key, (low, high) in SHIFT_LIMITS.items():
        value = _number(entry.get(key))
        if value is None or entry["evidence"] == "none":
            entry.pop(key, None)
        else:
            entry[key] = round(min(high, max(low, value)), 1)
    return entry
