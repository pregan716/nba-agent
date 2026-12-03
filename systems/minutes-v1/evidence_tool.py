"""The restriction agent's one tool: look further back than its task shows.

It returns matching posts, and the passages of coach transcripts around each
match, from before tonight's scheduled start.
"""

import datetime as dt

import nba_data
import sheet

MAX_DAYS = 60.0
PASSAGE = 700


def _passages(body, term, limit=3):
    low, found, at = body.lower(), [], 0
    while len(found) < limit:
        i = low.find(term.lower(), at)
        if i < 0:
            break
        found.append(body[max(0, i - PASSAGE) : i + PASSAGE])
        at = i + PASSAGE
    return found


def run(ctx, arg):
    try:
        term = str((arg or {}).get("query", "")).strip()
        if len(term) < 3:
            return {"error": "Pass a query of at least three characters"}
        days = min(MAX_DAYS, max(1.0, float((arg or {}).get("days_back", 21))))
        start = sheet.stamp(sheet.when(ctx["tip"]) - dt.timedelta(days=days))
        con = nba_data.session()
        team = str(ctx["teamId"])
        found = sheet.posts(con, team, start, ctx["tip"], limit=40, search=term)
        rows = con.execute(
            "select available_at,title,readable,text from transcripts where "
            "team_id=? and available_at>=? and available_at<? order by "
            "available_at desc",
            (team, start, ctx["tip"]),
        ).fetchall()
        sessions = []
        for at, title, readable, text in rows:
            passages = _passages(readable or text or "", term)
            if passages:
                sessions.append({"at": at, "title": title, "passages": passages})
            if len(sessions) >= 6:
                break
        return {
            "query": term,
            "from": start,
            "until": ctx["tip"],
            "posts": found,
            "transcripts": sessions[::-1],
        }
    except Exception as exc:
        return {"error": repr(exc)}
