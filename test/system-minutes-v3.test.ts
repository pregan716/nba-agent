import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { systemPackage } from "../scripts/system-request.js";

const dir = resolve("systems/minutes-v3");
const python = spawnSync("python3", ["--version"]).status === 0;

// A stand-in for the sandbox's nba_data: the session tables the package
// reads, with one team, three players and a little evidence.
const fakeData = `
import sqlite3
def session():
    con = sqlite3.connect(":memory:")
    con.executescript("""
    create table player_reference(player_id, full_name);
    insert into player_reference values ('1','Al Able'),('2','Bo Baker'),('3','Cy Cole');
    create table schedule(game_id, season, home_team_id, away_team_id, scheduled_tipoff);
    insert into schedule values
      ('g1','s','T','X','2030-01-01T00:00:00.000Z'),
      ('g2','s','Y','T','2030-01-03T00:00:00.000Z'),
      ('g3','s','T','Z','2030-01-04T00:00:00.000Z'),
      ('g4','s','T','W','2030-01-05T01:00:00.000Z');
    create table injury_teams(game_id, team_id, player_name, status, reason, observed_state, available_at);
    insert into injury_teams values ('g3','T',null,null,null,'players_listed','2030-01-03T20:00:00Z');
    create table injury_players(game_id, team_id, player_name, status, reason, observed_state, available_at, player_id);
    insert into injury_players values
      ('g2','T','Able, Al','Out','Knee','players_listed','2030-01-02T20:00:00Z','1'),
      ('g3','T','Able, Al','Questionable','Knee','players_listed','2030-01-03T20:00:00Z','1'),
      ('g3','T','Doe, Dan','Out','Ankle','players_listed','2030-01-03T20:00:00Z',null);
    create table lineups(id, available_at, team_id, game_id, text, scheduled_tipoff, source, startingLineup, starterIds, url);
    insert into lineups values ('l','2030-01-03T23:30:00Z','T','g3','','','x','["Bo Baker"]','["2"]','');
    create table posts(id, available_at, team_id, game_id, text, title, url, accountId);
    insert into posts values
      ('p1','2030-01-03T18:00:00Z','T',null,'Able will be on a minutes limit tonight',null,'','a'),
      ('p2','2030-01-03T18:05:00Z','T',null,'@fan no idea',null,'','a'),
      ('p3','2029-12-20T18:00:00Z','T',null,'Able hurt his knee',null,'','a');
    create table transcripts(id, available_at, team_id, game_id, text, title, readable, url);
    insert into transcripts values ('t1','2030-01-03T22:00:00Z','T',null,'raw','Pregame','Coach: we will be careful with Able.','');
    """)
    return con
`;

const driver = `
import json, sys
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import main, evidence_tool
q = lambda m, w: [m - 2 * w, m - 1.5 * w, m - w, m, m + w, m + 1.5 * w, m + 2 * w]
def player(pid, play, start, minutes):
    return {"playerId": pid, "p_play": play, "p_start": start, "minutes": q(minutes, 3),
            "points": q(10, 2), "rebounds": q(5, 1), "assists": q(3, 1), "fantasy_points": q(20, 4)}
reference = {"version": "forecast-v1", "gameId": "g3",
             "players": [player("1", 0.9, 0.8, 30), player("2", 0.95, 0.9, 32), player("3", 0.6, 0.0, 12)]}
history = [{"gameId": g, "forecast": reference, "errors": [
    {"playerId": "1", "played": g == "g1", "started": g == "g1", "actual": {"minutes": 31 if g == "g1" else 0}},
    {"playerId": "2", "played": True, "started": True, "actual": {"minutes": 33}}]} for g in ("g1", "g2")]
def ctx(artifacts=None):
    return {"teamId": "T", "gameId": "g3", "tip": "2030-01-04T00:00:00.000Z", "spread": -4.5, "total": 220,
            "roster": [{"playerId": p, "inactive": False} for p in "123"], "reference": reference,
            "referenceHistory": history, "scores": [], "artifacts": artifacts or {}}
def play(listing, projection, artifacts=None, availability="good"):
    """Runs one team-game with scripted replies; None means the call failed."""
    c = ctx(artifacts)
    zero = main.run(c, None)
    reply = lambda v: {"ok": False, "error": "refused"} if v is None else {"ok": True, "value": v}
    first = main.run(c, {"state": zero["state"], "reply": reply(good_availability if availability == "good" else availability)})
    second = main.run(c, {"state": first["state"], "reply": reply(listing)})
    third = main.run(c, {"state": second["state"], "reply": reply(projection)})
    return {"zero": zero, "first": first, "second": second, "third": third, "valid": main.valid(third["forecast"], c["roster"])}
good_availability = json.dumps({"players": [
    {"playerId": 1, "name": "Al Able", "official_status": "Questionable", "call": "likely", "p_available": 0.8, "junk": "x"},
    {"playerId": "2", "name": "Bo Baker", "call": "out", "p_available": 7}], "note": "Report is in."})
entry = {"playerId": 1, "name": "Al Able", "direction": "fewer", "status": "possible",
         "possible_role": "sixth man", "possible_minutes_low": 18, "possible_minutes_high": 22,
         "triggers_for_more_minutes": ["Baker is ruled out", None, 7], "triggers_met_tonight": ["Baker is ruled out"],
         "confidence": "medium", "junk": "x"}
waiting = dict(entry, playerId="2", name="Bo Baker", triggers_met_tonight=[])
unsure = dict(entry, playerId="3", name="Cy Cole", confidence="low")
good_list = json.dumps({"entries": [entry, waiting, unsure], "removed": [], "note": "Rotation is nine deep."})
good_projection = "Here it is: " + json.dumps({"players": [
    {"playerId": "1", "p_play": 0.8, "p_start": 0.9, "minutes": 20, "minutes_low": 17, "minutes_high": 22},
    {"playerId": "2", "minutes": 35},
    {"playerId": "3", "p_play": 2, "minutes": 99},
    {"playerId": "9", "minutes": 10}]})
old = {"role_changes": {"as_of": "2030-01-03T00:00:00.000Z", "note": "Old note.", "entries": [dict(entry, name="Old")]}}
print(json.dumps({
    "both": play(good_list, good_projection),
    "list_failed": play(None, good_projection, old),
    "list_unreadable": play("no json here", good_projection, old),
    "projection_failed": play(good_list, None),
    "availability_failed": play(good_list, good_projection, None, None),
    "availability_unreadable": play(good_list, good_projection, None, "nothing"),
    "projection_unreadable": play(good_list, "sorry"),
    "reference": reference,
    "search": evidence_tool.run(ctx(), {"query": "knee", "days_back": 30}),
    "search_short": evidence_tool.run(ctx(), {"query": "k"}),
}))
`;

test("the minutes-v3 system assembles into a valid package", () => {
  const { pkg } = systemPackage(dir);
  assert.deepEqual(Object.keys(pkg.agents), [
    "availability",
    "role_tracker",
    "projector",
  ]);
  for (const agent of Object.values(pkg.agents)) {
    assert.equal(agent.model, "claude-opus-4-6");
    assert.ok(agent.prompt.length > 1000 && !agent.prompt.startsWith("@"));
  }
  assert.deepEqual(Object.keys(pkg.files), [
    "evidence_tool.py",
    "main.py",
    "sheet.py",
  ]);
  assert.deepEqual(pkg.artifacts, { role_changes: "team" });
});

test(
  "the minutes-v3 entry point calls the three agents and always finishes on a valid forecast",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v3-"));
    writeFileSync(join(work, "nba_data.py"), fakeData);
    writeFileSync(join(work, "driver.py"), driver);
    const ran = spawnSync("python3", [join(work, "driver.py"), dir, work], {
      encoding: "utf8",
    });
    assert.equal(ran.status, 0, ran.stderr);
    const out = JSON.parse(ran.stdout);
    const minutes = (r: any, id: string) =>
      r.third.forecast.players.find((p: any) => p.playerId === id);

    // The availability agent is asked first, with the latest evidence.
    const zero = out.both.zero;
    assert.equal(zero.name, "availability");
    assert.deepEqual(
      zero.input.posts.items.map((p: any) => p.text),
      ["Able will be on a minutes limit tonight", "@fan no idea"],
    );
    assert.equal(zero.input.coach_transcripts.items[0].title, "Pregame");
    const found = {
      available_tonight: true,
      players: [
        {
          playerId: "1",
          name: "Al Able",
          official_status: "Questionable",
          call: "likely",
          p_available: 0.8,
        },
        { playerId: "2", name: "Bo Baker", call: "out" },
      ],
      note: "Report is in.",
    };

    // Then the role agent, with that finding and the evidence laid out.
    const first = out.both.first;
    assert.deepEqual(first.input.availability, found);
    assert.equal(first.name, "role_tracker");
    assert.deepEqual(first.input.announced_starting_lineup.names, ["Bo Baker"]);
    const able = first.input.players.find((p: any) => p.playerId === "1");
    assert.equal(able.name, "Al Able");
    assert.equal(able.in_announced_lineup, false);
    assert.deepEqual(able.injury_report_now, {
      status: "Questionable",
      reason: "Knee",
    });
    assert.deepEqual(
      able.injury_report_history.map((h: any) => h.status),
      ["Out", "Questionable"],
    );
    assert.deepEqual(able.recent_games, ["01-01 31 S", "01-03 DNP"]);
    assert.deepEqual(
      first.input.posts.items.map((p: any) => p.text),
      ["Able will be on a minutes limit tonight", "@fan no idea"],
    );
    assert.equal(first.input.coach_transcripts.items[0].title, "Pregame");
    assert.deepEqual(first.input.injury_report.unmatched_names, [
      { name: "Doe, Dan", status: "Out", reason: "Ankle" },
    ]);
    assert.equal(first.input.tonight.schedule.played_yesterday, true);
    assert.equal(first.input.tonight.schedule.plays_tomorrow, true);
    assert.deepEqual(first.input.current_list.entries, []);

    // Then the projection agent, with the finding, the sheet, and only the
    // role entries that have a trigger met tonight.
    assert.deepEqual(out.both.second.input.availability, found);
    assert.equal(out.both.second.input.role_changes.entries.length, 1);
    assert.equal(out.both.third.writes.role_changes.entries.length, 3);
    const second = out.both.second;
    assert.equal(second.name, "projector");
    assert.equal(second.input.role_changes.updated_for_tonight, true);
    assert.equal(second.input.role_changes.note, "Rotation is nine deep.");
    assert.deepEqual(second.input.role_changes.entries[0], {
      playerId: "1",
      name: "Al Able",
      direction: "fewer",
      status: "possible",
      possible_role: "sixth man",
      triggers_for_more_minutes: ["Baker is ruled out", "7"],
      triggers_met_tonight: ["Baker is ruled out"],
      possible_minutes_low: 18,
      possible_minutes_high: 22,
      confidence: "medium",
    });
    assert.deepEqual(second.input.announced_starting_lineup.names, [
      "Bo Baker",
    ]);
    const sheetRow = second.input.players.find((p: any) => p.playerId === "2");
    assert.equal(sheetRow.in_announced_lineup, true);
    assert.equal(sheetRow.reference.minutes_median, 32);

    // Its numbers are applied player by player; unusable ones are ignored.
    assert.equal(out.both.valid, true);
    const a = minutes(out.both, "1");
    assert.equal(a.p_play, 0.8);
    assert.equal(a.p_start, 0.8);
    assert.equal(a.minutes[3], 20);
    assert.equal(a.minutes[1], 17);
    assert.equal(a.minutes[5], 22);
    assert.deepEqual(
      minutes(out.both, "2").minutes,
      [29, 30.5, 32, 35, 38, 39.5, 41],
    );
    assert.deepEqual(minutes(out.both, "3"), out.reference.players[2]);
    assert.deepEqual(a.points, out.reference.players[0].points);
    assert.equal(out.both.third.writes.role_changes.entries[0].name, "Al Able");

    // A failed or unreadable list: no entries are passed on, and the earlier
    // list is kept.
    for (const r of [out.list_failed, out.list_unreadable]) {
      assert.equal(r.second.input.role_changes.updated_for_tonight, false);
      assert.deepEqual(r.second.input.role_changes.entries, []);
      assert.equal(r.first.input.current_list.entries[0].name, "Old");
      assert.equal(r.third.writes, undefined);
      assert.equal(minutes(r, "1").minutes[3], 20);
      assert.equal(r.valid, true);
    }

    // A failed or unreadable projection: the reference, and the new list kept.
    for (const r of [out.projection_failed, out.projection_unreadable]) {
      assert.deepEqual(r.third.forecast, out.reference);
      assert.equal(r.third.writes.role_changes.entries.length, 3);
    }

    // A failed or unreadable availability finding: the others still run.
    for (const r of [out.availability_failed, out.availability_unreadable]) {
      assert.equal(r.first.name, "role_tracker");
      assert.deepEqual(r.first.input.availability, {
        available_tonight: false,
        players: [],
        note: "",
      });
      assert.equal(r.second.input.availability.available_tonight, false);
      assert.equal(minutes(r, "1").minutes[3], 20);
      assert.equal(r.valid, true);
    }

    // The search tool looks further back than the task.
    assert.deepEqual(
      out.search.posts.items.map((p: any) => p.text),
      ["Able hurt his knee"],
    );
    assert.ok(out.search_short.error);
  },
);
