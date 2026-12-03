"""Analyst tool: search this team's beat-reporter posts and coach media before tipoff."""

import json
import re
import sys
from datetime import datetime, timedelta


def _ctx(ctx):
    if isinstance(ctx, dict) and ctx.get("teamId"):
        return ctx
    try:
        with open("/data/game.json") as handle:
            return json.load(handle)
    except Exception:
        return ctx or {}


def run(ctx, arg):
    try:
        import nba_data

        c = _ctx(ctx)
        team = str(c.get("teamId"))
        tip = str(c.get("tip"))
        arg = arg or {}
        query = str(arg.get("query", "")).strip()
        try:
            days = max(1, min(30, int(arg.get("days", 14))))
        except Exception:
            days = 14
        terms = [t.lower() for t in re.split(r"[,\s]+", query) if len(t) >= 3][:8]
        if not terms:
            return {"error": "Provide one or more keywords (3+ characters)."}
        t_now = datetime.strptime(tip[:19], "%Y-%m-%dT%H:%M:%S")
        t_start = (t_now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
        con = nba_data.session()

        posts = []
        for at, tx in con.execute(
            "SELECT available_at, text FROM posts "
            "WHERE team_id=? AND available_at<? AND available_at>=? "
            "ORDER BY available_at DESC",
            (team, tip, t_start),
        ).fetchall():
            if not tx:
                continue
            low = tx.lower()
            if any(k in low for k in terms):
                clean = re.sub(r"https?://\S+", "", tx).strip()[:400].replace("\n", " ")
                posts.append(f"[{str(at)[:16]}] {clean}")
            if len(posts) >= 25:
                break

        media = []
        for at, readable, tx in con.execute(
            "SELECT available_at, readable, text FROM transcripts "
            "WHERE team_id=? AND available_at<? AND available_at>=? "
            "ORDER BY available_at DESC",
            (team, tip, t_start),
        ).fetchall():
            body = readable or tx or ""
            if not body:
                continue
            low = body.lower()
            snips = []
            for k in terms:
                for m in re.finditer(re.escape(k), low):
                    a = max(0, m.start() - 450)
                    b = min(len(body), m.end() + 450)
                    snips.append((a, b))
                    if len(snips) >= 3:
                        break
            if snips:
                snips.sort()
                joined = " ... ".join(body[a:b].replace("\n", " ") for a, b in snips[:3])
                media.append(f"[{str(at)[:16]}] {joined}")
            if len(media) >= 4:
                break

        return {
            "posts_newest_first": posts,
            "coach_media_snippets": media,
            "searched_days": days,
            "terms": terms,
        }
    except Exception as exc:
        print("tool_news_error", repr(exc), file=sys.stderr)
        return {"error": "search failed"}
