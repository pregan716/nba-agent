"""Keeps the note the system holds about a team's coach, and lays out what
the coach agent needs to bring it up to date and apply it to tonight.

This is storage, selection and counting only. What the coach's habits are,
and what they mean for tonight, is the agent's call.
"""

SECTIONS = (
    "rotation_size",
    "starters",
    "when_a_regular_is_out",
    "returns_from_absence",
    "bench_and_young_players",
    "score_and_schedule",
    "what_he_has_said",
    "unsettled",
)
SECTION_CHARS = 700
MIN_AVERAGE = 12.0  # a teammate missing tonight matters if he plays this much
RETURN_GAMES = 2  # a return after at least this many missed games
EVIDENCE = ("strong", "some", "none")
MAX_MINUTES = 48.0


def _number(value):
    try:
        out = float(value)
        return out if out == out else None
    except Exception:
        return None


def stored(ctx):
    """The note written after this team's previous game in this run, or None
    if there is none yet or it is not in the expected form."""
    note = (ctx.get("artifacts") or {}).get("coach_note")
    if not isinstance(note, dict) or not isinstance(note.get("sections"), dict):
        return None
    sections = {
        key: str(note["sections"][key])[:SECTION_CHARS]
        for key in SECTIONS
        if note["sections"].get(key)
    }
    if not sections:
        return None
    return {
        "as_of": str(note.get("as_of") or ""),
        "updates": int(_number(note.get("updates")) or 0),
        "sections": sections,
    }


def clean_note(raw, tip, previous):
    """The agent's note in the form it is stored in, or None if it gave
    nothing usable. Only the known sections are kept, each cut to length."""
    if not isinstance(raw, dict):
        return None
    sections = {}
    for key in SECTIONS:
        text = raw.get(key)
        if isinstance(text, str) and text.strip():
            sections[key] = text.strip()[:SECTION_CHARS]
    if not sections:
        return None
    return {
        "as_of": tip,
        "updates": ((previous or {}).get("updates") or 0) + 1,
        "sections": sections,
    }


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


def games_since(log, note):
    """How many games in the log were played after the note was written."""
    if not note or not note.get("as_of"):
        return None
    return sum(1 for g in log if g["tip"] and g["tip"] >= note["as_of"])


def context(data, availability):
    """The players who may play tonight with the reference's numbers, and
    the regular players who are missing or back."""
    log, rows = data.get("game_log") or [], data["players"]
    players, missing, returning = [], [], []
    for row in rows:
        pid = row["playerId"]
        state = status_tonight(row, availability)
        missed, listed = _missed_in_a_row(log, pid)
        average = (row.get("season") or {}).get("avg_minutes_when_played") or 0
        if state != "available" and average >= MIN_AVERAGE:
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
        if (
            state == "available"
            and missed >= RETURN_GAMES
            and listed
            and average >= MIN_AVERAGE
        ):
            returning.append(
                {
                    "playerId": pid,
                    "name": row["name"],
                    "avg_minutes_when_played": average,
                    "games_missed": missed,
                }
            )
        item = {
            "playerId": pid,
            "name": row["name"],
            "reference_p_play": row["reference"]["p_play"],
            "reference_minutes_p10": row["reference"]["minutes_p10"],
            "reference_minutes_median": row["reference"]["minutes_median"],
            "reference_minutes_p90": row["reference"]["minutes_p90"],
            "season": row.get("season"),
        }
        if state == "uncertain":
            item["availability"] = "uncertain"
        if "in_announced_lineup" in row:
            item["in_announced_lineup"] = row["in_announced_lineup"]
        players.append(item)
    return {
        "players": players,
        "missing_tonight": missing,
        "returning_tonight": returning,
    }


def clean_expectation(entry):
    """Keeps an entry's numbers only when they are in range and the agent
    claimed evidence for them."""
    evidence = str(entry.get("evidence") or "").lower()
    entry["evidence"] = evidence if evidence in EVIDENCE else "none"
    minutes, chance = _number(entry.get("expected_minutes")), _number(entry.get("p_used"))
    usable = entry["evidence"] != "none"
    if usable and minutes is not None and 0 <= minutes <= MAX_MINUTES:
        entry["expected_minutes"] = round(minutes, 1)
    else:
        entry.pop("expected_minutes", None)
    if usable and chance is not None and 0 <= chance <= 1:
        entry["p_used"] = round(chance, 2)
    else:
        entry.pop("p_used", None)
    return entry
