"""Entry point: two synthesis agents, then the projection agent.

Per team-game:
  1. availability reads the official report, the latest posts and the coach's
     latest sessions, and returns who may not be available tonight.
  2. role_tracker reads what is new, plus that availability finding, and
     returns the updated list of players whose roles may be changing, with the
     triggers to watch. The list is kept as a team artifact and handed back at
     the team's next game.
  3. projector reads a sheet prepared here, the availability finding, and the
     role entries that have a trigger met tonight, and returns play
     probability, start probability and minutes for each player.
  4. The reply is checked and turned into the forecast.

Whatever fails, the team-game still finishes on a valid forecast: the
reference, for the whole game or for the one player whose numbers were unusable.
Points, rebounds, assists and fantasy points are left at the reference.
"""

import json
import math
import re
import sys

import sheet

ARTIFACT = "role_changes"
SCRATCH = "/scratch/sheet.json"
ENTRY_KEYS = (
    "playerId",
    "name",
    "direction",
    "status",
    "current_role",
    "possible_role",
    "evidence",
    "triggers_for_more_minutes",
    "triggers_for_fewer_minutes",
    "triggers_met_tonight",
    "possible_minutes_low",
    "possible_minutes_high",
    "source",
    "source_date",
    "first_listed",
    "review_after",
    "confidence",
)
AVAILABILITY_KEYS = (
    "playerId",
    "name",
    "official_status",
    "call",
    "p_available",
    "evidence",
    "source",
    "source_time",
    "newer_than_report",
    "first_game_back",
)
AVAILABILITY_HOURS = 36.0


def log(*parts):
    print(*parts, file=sys.stderr)


def number(value):
    try:
        out = float(value)
        return out if math.isfinite(out) else None
    except Exception:
        return None


def read_json(value):
    """The agent's reply as a dict, or None. Tolerates text around the JSON."""
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    for candidate in (text, _between_braces(text)):
        if not candidate:
            continue
        try:
            out = json.loads(candidate)
            if isinstance(out, dict):
                return out
        except Exception:
            pass
    return None


def _between_braces(text):
    match = re.search(r"\{.*\}", text, re.S)
    return match.group(0) if match else None


def clean_entries(raw, keys=ENTRY_KEYS):
    """Keeps well-formed list entries, with only the known fields."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        entry = {}
        for key in keys:
            value = item.get(key)
            if value is None:
                continue
            if isinstance(value, str):
                value = value[:700]
            elif isinstance(value, list):
                value = [str(v)[:300] for v in value if v is not None][:6]
            elif not isinstance(value, (int, float, bool)):
                value = json.dumps(value)[:500]
            entry[key] = value
        if entry.get("playerId") is not None:
            entry["playerId"] = str(entry["playerId"])
        if entry.get("playerId") or entry.get("name"):
            out.append(entry)
    return out[:30]


def load_sheet(ctx, previous):
    try:
        with open(SCRATCH) as handle:
            return json.load(handle)
    except Exception:
        data = sheet.gather(ctx, previous)
        try:
            with open(SCRATCH, "w") as handle:
                json.dump(data, handle)
        except Exception as exc:
            log("scratch_write_failed", repr(exc))
        return data


def _recent(block, tip, hours):
    """The items of a posts or transcripts block from the last `hours`."""
    start = sheet.stamp(sheet.when(tip) - sheet.dt.timedelta(hours=hours))
    items = [i for i in block["items"] if str(i.get("at") or "") >= start]
    return {"since": start, "shown": len(items), "items": items}


def availability_task(ctx, data):
    lineup = data["lineup"]
    players = []
    for row in data["players"]:
        pid = row["playerId"]
        players.append(
            {
                "playerId": pid,
                "name": row["name"],
                "inactive": row["inactive"],
                "injury_report_now": row["injury_report"],
                "injury_report_history": data["injury_history"].get(pid, []),
                "recent_games": row["recent_games"],
            }
        )
        if lineup:
            players[-1]["in_announced_lineup"] = row.get("in_announced_lineup")
    return {
        "tonight": {
            "gameId": ctx["gameId"],
            "scheduled_start": ctx["tip"],
            "schedule": data["schedule"],
        },
        "injury_report": {
            "state": data["injuries"]["state"],
            "as_of": data["injuries"]["as_of"],
            "unmatched_names": data["injuries"].get("unmatched", []),
        },
        "announced_starting_lineup": (
            {"announced_at": lineup["announced_at"], "names": lineup["names"]}
            if lineup
            else None
        ),
        "players": players,
        "posts": _recent(data["posts"], ctx["tip"], AVAILABILITY_HOURS),
        "coach_transcripts": _recent(
            data["transcripts"], ctx["tip"], AVAILABILITY_HOURS
        ),
    }


def read_availability(reply):
    """The availability agent's finding, or one that says it is missing."""
    parsed = read_json(reply.get("value")) if reply.get("ok") else None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("players"), list):
        log("availability_unusable", str(reply.get("error"))[:300])
        return {"available_tonight": False, "players": [], "note": ""}
    players = []
    for entry in clean_entries(parsed.get("players"), AVAILABILITY_KEYS):
        chance = number(entry.get("p_available"))
        if chance is None or not 0 <= chance <= 1:
            entry.pop("p_available", None)
        players.append(entry)
    return {
        "available_tonight": True,
        "players": players,
        "note": str(parsed.get("note") or "")[:1000],
    }


def triggered(entries):
    """The role entries the projection agent sees: a trigger met tonight, and
    not low confidence."""
    return [
        e
        for e in entries
        if e.get("triggers_met_tonight")
        and str(e.get("confidence") or "").lower() != "low"
    ]


def role_task(ctx, data, previous, availability):
    lineup = data["lineup"]
    players = []
    for row in data["players"]:
        pid = row["playerId"]
        players.append(
            {
                "playerId": pid,
                "name": row["name"],
                "inactive": row["inactive"],
                "injury_report_now": row["injury_report"],
                "injury_report_history": data["injury_history"].get(pid, []),
                "recent_games": row["recent_games"],
                "season": row["season"],
            }
        )
        if lineup:
            players[-1]["in_announced_lineup"] = row.get("in_announced_lineup")
    return {
        "tonight": {
            "gameId": ctx["gameId"],
            "scheduled_start": ctx["tip"],
            "schedule": data["schedule"],
        },
        "current_list": {
            "last_updated": (previous or {}).get("as_of"),
            "entries": (previous or {}).get("entries", []),
        },
        "new_since": data["window_start"],
        "injury_report": {
            "state": data["injuries"]["state"],
            "as_of": data["injuries"]["as_of"],
            "unmatched_names": data["injuries"].get("unmatched", []),
        },
        "announced_starting_lineup": (
            {"announced_at": lineup["announced_at"], "names": lineup["names"]}
            if lineup
            else None
        ),
        "availability": availability,
        "players": players,
        "posts": data["posts"],
        "coach_transcripts": data["transcripts"],
    }


def projection_task(ctx, data, entries, note, updated, availability):
    lineup = data["lineup"]
    return {
        "tonight": {
            "gameId": ctx["gameId"],
            "scheduled_start": ctx["tip"],
            "point_spread": ctx.get("spread"),
            "game_total": ctx.get("total"),
            "schedule": data["schedule"],
        },
        "injury_report": {
            "state": data["injuries"]["state"],
            "as_of": data["injuries"]["as_of"],
            "unmatched_names": data["injuries"].get("unmatched", []),
        },
        "announced_starting_lineup": (
            {"announced_at": lineup["announced_at"], "names": lineup["names"]}
            if lineup
            else None
        ),
        "players": data["players"],
        "availability": availability,
        "role_changes": {
            "updated_for_tonight": updated,
            "entries": entries,
            "note": note,
        },
    }


def reshape(reference, median, low, high):
    """Seven minutes percentiles (5, 10, 25, 50, 75, 90, 95) around a new
    median, keeping the reference's shape. `low` and `high` are the new 10th
    and 90th percentiles; where one is missing that side is simply shifted."""
    q = [float(x) for x in reference]
    below, above = q[3] - q[1], q[5] - q[3]
    down = (median - low) / below if low is not None and below > 0.05 else 1.0
    up = (high - median) / above if high is not None and above > 0.05 else 1.0
    down, up = min(4.0, max(0.2, down)), min(4.0, max(0.2, up))
    out = []
    for i, value in enumerate(q):
        scale = down if i < 3 else up
        out.append(min(58.0, max(0.0, median + (value - q[3]) * scale)))
    for i in range(1, 7):
        out[i] = max(out[i], out[i - 1])
    return out


def valid(forecast, roster):
    try:
        ids = [str(p["playerId"]) for p in forecast["players"]]
        wanted = [str(p["playerId"]) for p in roster]
        if len(ids) != len(wanted) or set(ids) != set(wanted):
            return False
        for p in forecast["players"]:
            play, start = float(p["p_play"]), float(p["p_start"])
            if not (0 <= play <= 1 and 0 <= start <= play):
                return False
            for key in ("minutes", "points", "rebounds", "assists", "fantasy_points"):
                values = [float(v) for v in p[key]]
                if len(values) != 7 or any(not math.isfinite(v) for v in values):
                    return False
                if any(values[i] > values[i + 1] for i in range(6)):
                    return False
                if key == "minutes" and (values[0] < 0 or values[-1] > 58):
                    return False
                if key in ("points", "rebounds", "assists") and values[0] < 0:
                    return False
                if key == "fantasy_points" and values[0] < -10:
                    return False
        return True
    except Exception:
        return False


def build_forecast(ctx, reply):
    """The reference with the projection agent's numbers applied player by
    player. A player whose numbers are missing or unusable keeps the
    reference's."""
    forecast = json.loads(json.dumps(ctx["reference"]))
    players = {str(p["playerId"]): p for p in forecast["players"]}
    changed, skipped = 0, 0
    rows = reply.get("players") if isinstance(reply, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or str(row.get("playerId")) not in players:
            skipped += 1
            continue
        p = players[str(row["playerId"])]
        play, start = number(row.get("p_play")), number(row.get("p_start"))
        median = number(row.get("minutes"))
        low, high = number(row.get("minutes_low")), number(row.get("minutes_high"))
        if play is not None and not 0 <= play <= 1:
            play = None
        if start is not None and not 0 <= start <= 1:
            start = None
        if median is not None and not 0 <= median <= 58:
            median = None
        if low is not None and (median is None or not 0 <= low <= median):
            low = None
        if high is not None and (median is None or not median <= high <= 58):
            high = None
        if play is None and start is None and median is None:
            skipped += 1
            continue
        if play is not None:
            p["p_play"] = play
        if start is not None:
            p["p_start"] = start
        p["p_start"] = min(float(p["p_start"]), float(p["p_play"]))
        if median is not None:
            p["minutes"] = reshape(p["minutes"], median, low, high)
        changed += 1
    log("projection_applied changed=%d skipped=%d" % (changed, skipped))
    return forecast


def finish(ctx, forecast, listing):
    action = {"type": "finish", "forecast": forecast}
    if listing is not None:
        action["writes"] = {ARTIFACT: listing}
    return action


def run(ctx, arg):
    listing = None
    try:
        state = (arg or {}).get("state") or {}
        reply = (arg or {}).get("reply") or {}
        if state.get("stage") == "projection":
            listing = state.get("listing")
        previous = (ctx.get("artifacts") or {}).get(ARTIFACT)
        if not isinstance(previous, dict):
            previous = None
        if arg is None:
            data = load_sheet(ctx, previous)
            return {
                "type": "agent",
                "name": "availability",
                "input": availability_task(ctx, data),
                "state": {"stage": "availability"},
            }
        if state.get("stage") == "availability":
            data = load_sheet(ctx, previous)
            availability = read_availability(reply)
            return {
                "type": "agent",
                "name": "role_tracker",
                "input": role_task(ctx, data, previous, availability),
                "state": {"stage": "roles", "availability": availability},
            }
        if state.get("stage") == "roles":
            data = load_sheet(ctx, previous)
            availability = state.get("availability")
            parsed = read_json(reply.get("value")) if reply.get("ok") else None
            updated = isinstance(parsed, dict) and isinstance(
                parsed.get("entries"), list
            )
            entries, note = [], ""
            if updated:
                listing = {
                    "as_of": ctx["tip"],
                    "gameId": ctx["gameId"],
                    "entries": clean_entries(parsed.get("entries")),
                    "removed": clean_entries(parsed.get("removed"))[:10],
                    "note": str(parsed.get("note") or "")[:1500],
                }
                # An older list's triggers were checked against another night,
                # so only tonight's list is passed on.
                entries, note = triggered(listing["entries"]), listing["note"]
            else:
                log("role_list_not_updated", str(reply.get("error"))[:300])
            return {
                "type": "agent",
                "name": "projector",
                "input": projection_task(
                    ctx, data, entries, note, updated, availability
                ),
                "state": {"stage": "projection", "listing": listing},
            }
        parsed = read_json(reply.get("value")) if reply.get("ok") else None
        if parsed is None:
            log("projection_unusable", str(reply.get("error"))[:300])
            return finish(ctx, ctx["reference"], listing)
        forecast = build_forecast(ctx, parsed)
        if not valid(forecast, ctx["roster"]):
            log("projection_invalid")
            forecast = ctx["reference"]
        return finish(ctx, forecast, listing)
    except Exception as exc:
        log("fallback", repr(exc))
        return finish(ctx, ctx["reference"], listing)
