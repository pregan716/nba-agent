import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { systemPackage } from "../scripts/system-request.js";

const dir = resolve("systems/minutes-v4");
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
import main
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
def play(projection, availability="good"):
    """Runs one team-game with scripted replies; None means the call failed."""
    c = ctx()
    first = main.run(c, None)
    reply = lambda v: {"ok": False, "error": "refused"} if v is None else {"ok": True, "value": v}
    second = main.run(c, {"state": first["state"], "reply": reply(good_availability if availability == "good" else availability)})
    third = main.run(c, {"state": second["state"], "reply": reply(projection)})
    return {"first": first, "second": second, "third": third, "valid": main.valid(third["forecast"], c["roster"])}
good_availability = json.dumps({"players": [
    {"playerId": 1, "name": "Al Able", "official_status": "Questionable", "call": "likely", "p_available": 0.8, "junk": "x"},
    {"playerId": "2", "name": "Bo Baker", "call": "out", "p_available": 7}], "note": "Report is in."})
good_projection = "Here it is: " + json.dumps({"players": [
    {"playerId": "1", "p_play": 0.8, "p_start": 0.9, "minutes": 20, "minutes_low": 17, "minutes_high": 22},
    {"playerId": "2", "minutes": 35},
    {"playerId": "3", "p_play": 2, "minutes": 99},
    {"playerId": "9", "minutes": 10}]})
print(json.dumps({
    "both": play(good_projection),
    "projection_failed": play(None),
    "projection_unreadable": play("sorry"),
    "availability_failed": play(good_projection, None),
    "availability_unreadable": play(good_projection, "nothing"),
    "reference": reference,
}))
`;

test("the minutes-v4 system assembles into a valid package", () => {
  const { pkg } = systemPackage(dir);
  assert.deepEqual(Object.keys(pkg.agents), ["availability", "projector"]);
  for (const agent of Object.values(pkg.agents)) {
    assert.equal(agent.model, "claude-opus-4-6");
    assert.ok(agent.prompt.length > 1000 && !agent.prompt.startsWith("@"));
  }
  assert.deepEqual(Object.keys(pkg.files), ["main.py", "sheet.py"]);
  assert.deepEqual(pkg.artifacts, {});
});

test(
  "the minutes-v4 entry point calls both agents and always finishes on a valid forecast",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v4-"));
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
    const first = out.both.first;
    assert.equal(first.name, "availability");
    assert.deepEqual(
      first.input.posts.items.map((p: any) => p.text),
      ["Able will be on a minutes limit tonight", "@fan no idea"],
    );
    assert.equal(first.input.coach_transcripts.items[0].title, "Pregame");
    const able = first.input.players.find((p: any) => p.playerId === "1");
    assert.deepEqual(able.injury_report_now, {
      status: "Questionable",
      reason: "Knee",
    });
    assert.deepEqual(able.recent_games, ["01-01 31 S", "01-03 DNP"]);

    // Then the projection agent, with that finding and the sheet.
    const second = out.both.second;
    assert.equal(second.name, "projector");
    assert.deepEqual(second.input.availability, {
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
    });
    assert.equal(second.input.role_changes, undefined);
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
    assert.equal(out.both.third.writes, undefined);

    // A failed or unreadable projection: the reference.
    for (const r of [out.projection_failed, out.projection_unreadable])
      assert.deepEqual(r.third.forecast, out.reference);

    // A failed or unreadable availability finding: the projection still runs.
    for (const r of [out.availability_failed, out.availability_unreadable]) {
      assert.equal(r.second.name, "projector");
      assert.deepEqual(r.second.input.availability, {
        available_tonight: false,
        players: [],
        note: "",
      });
      assert.equal(minutes(r, "1").minutes[3], 20);
      assert.equal(r.valid, true);
    }
  },
);
