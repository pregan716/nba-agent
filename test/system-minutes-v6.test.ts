import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { systemPackage } from "../scripts/system-request.js";

const dir = resolve("systems/minutes-v6");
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
    {"playerId": "2", "played": True, "started": g == "g2", "actual": {"minutes": 26 if g == "g1" else 33}},
    {"playerId": "3", "played": g == "g2", "started": False, "actual": {"minutes": 9 if g == "g2" else 0}}]} for g in ("g1", "g2")]
def ctx():
    return {"teamId": "T", "gameId": "g3", "tip": "2030-01-04T00:00:00.000Z", "spread": -4.5, "total": 220,
            "roster": [{"playerId": p, "inactive": False} for p in "123"], "reference": reference,
            "referenceHistory": history, "scores": [], "artifacts": {}}
def play(replies):
    """Runs one team-game. Each agent is answered from replies; None means the call failed."""
    c = ctx()
    steps, action = {}, main.run(c, None)
    while action["type"] == "agent":
        steps[action["name"]] = action
        v = replies.get(action["name"])
        reply = {"ok": False, "error": "refused"} if v is None else {"ok": True, "value": v}
        action = main.run(c, {"state": action["state"], "reply": reply})
    return {"steps": steps, "order": list(steps), "finish": action, "valid": main.valid(action["forecast"], c["roster"])}
doubt = json.dumps({"players": [
    {"playerId": 1, "name": "Al Able", "official_status": "Questionable", "call": "out", "p_available": 0.0, "junk": "x"}],
    "note": "Report is in."})
all_out = json.dumps({"players": [
    {"playerId": "1", "name": "Al Able", "call": "out", "p_available": 0},
    {"playerId": "3", "name": "Cy Cole", "call": "out", "p_available": 0}], "note": ""})
rotation_reply = "Finding: " + json.dumps({"players": [
    {"playerId": 3, "name": "Cy Cole", "p_used": 0.85, "evidence": "specific", "basis": "Played 9 on 01-03, the game Able missed.", "junk": 1},
    {"playerId": "2", "name": "Bo Baker", "p_used": 0.2, "evidence": "specific", "basis": "Not asked about."}], "note": "Eight-man rotation."})
no_evidence = json.dumps({"players": [
    {"playerId": "3", "name": "Cy Cole", "p_used": 0.1, "evidence": "none", "basis": "Nothing."}], "note": ""})
projection = "Here it is: " + json.dumps({"players": [
    {"playerId": "1", "p_play": 0.0, "p_start": 0.0},
    {"playerId": "2", "minutes": 35},
    {"playerId": "3", "p_play": 0.85, "minutes": 14, "minutes_low": 8, "minutes_high": 20},
    {"playerId": "9", "minutes": 10}]})
print(json.dumps({
    "all": play({"availability": doubt, "rotation": rotation_reply, "projector": projection}),
    "no_evidence": play({"availability": doubt, "rotation": no_evidence, "projector": projection}),
    "nobody_in_doubt": play({"availability": all_out, "rotation": rotation_reply, "projector": projection}),
    "rotation_failed": play({"availability": doubt, "rotation": None, "projector": projection}),
    "rotation_unreadable": play({"availability": doubt, "rotation": "no", "projector": projection}),
    "availability_failed": play({"availability": None, "rotation": rotation_reply, "projector": projection}),
    "projection_failed": play({"availability": doubt, "rotation": rotation_reply, "projector": None}),
    "projection_unreadable": play({"availability": doubt, "rotation": rotation_reply, "projector": "sorry"}),
    "reference": reference,
}))
`;

const revisionDriver = `
import json, sqlite3, sys
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import sheet, rotation

con = sqlite3.connect(":memory:")
con.executescript("""
create table injury_teams(game_id, team_id, observed_state, available_at);
create table injury_players(game_id, team_id, player_name, status, reason, observed_state, available_at, player_id);
insert into injury_teams values
  ('g1','T','players_listed','2030-01-01T10:00:00Z'),
  ('g1','T','players_listed','2030-01-01T20:00:00Z'),
  ('g1','T','players_listed','2030-01-02T01:00:00Z'),
  ('g2','T','players_listed','2030-01-02T10:00:00Z'),
  ('g2','T','players_listed','2030-01-02T20:00:00Z'),
  ('g3','T','players_listed','2030-01-03T10:00:00Z'),
  ('g3','T','no_injuries','2030-01-03T20:00:00Z'),
  ('g4','T','players_listed','2030-01-04T10:00:00Z'),
  ('g4','T','players_listed','2030-01-04T20:00:00Z');
insert into injury_players values
  ('g1','T','Able, Al','Out','Knee','players_listed','2030-01-01T10:00:00Z','1'),
  ('g1','T','Able, Al','Available','Knee','players_listed','2030-01-01T20:00:00Z','1'),
  ('g1','T','Able, Al','Out','Knee','players_listed','2030-01-02T01:00:00Z','1'),
  ('g2','T','Able, Al','Out','Knee','players_listed','2030-01-02T10:00:00Z','1'),
  ('g2','T','Baker, Bo','Questionable','Ankle','players_listed','2030-01-02T20:00:00Z','2'),
  ('g3','T','Able, Al','Out','Knee','players_listed','2030-01-03T10:00:00Z','1'),
  ('g4','T','Able, Al','Questionable','Knee','players_listed','2030-01-04T10:00:00Z','1'),
  ('g4','T','Able, Al','Out','Knee','players_listed','2030-01-04T20:00:00Z','1');
""")
games = [
    {"gameId": "g1", "tip": "2030-01-02T00:00:00.000Z"},
    {"gameId": "g2", "tip": "2030-01-03T00:00:00.000Z"},
    {"gameId": "g3", "tip": "2030-01-04T00:00:00.000Z"},
    {"gameId": "g4", "tip": "2030-01-05T00:00:00.000Z"},
]
ctx = {
    "teamId": "T",
    "gameId": "g5",
    "tip": "2030-01-06T00:00:00.000Z",
    "referenceHistory": [
        {"gameId": g["gameId"], "errors": [{"playerId": "1", "played": False, "started": False, "actual": {"minutes": 0}}]}
        for g in games
    ],
}
log = sheet.game_log(con, ctx, games)
listed = {g["gameId"]: g["players"]["1"]["listed_out"] for g in log}
usage = rotation._usage(log, "1")
print(json.dumps({"listed": listed, "usage": usage}))
`;

test("the minutes-v6 system assembles into a valid package", () => {
  const { pkg } = systemPackage(dir);
  assert.deepEqual(Object.keys(pkg.agents), [
    "availability",
    "rotation",
    "projector",
  ]);
  for (const agent of Object.values(pkg.agents)) {
    assert.equal(agent.model, "claude-opus-4-6");
    assert.ok(agent.prompt.length > 1000 && !agent.prompt.startsWith("@"));
  }
  assert.deepEqual(Object.keys(pkg.files), [
    "main.py",
    "rotation.py",
    "sheet.py",
  ]);
  assert.deepEqual(pkg.artifacts, {});
});

test(
  "the minutes-v6 entry point asks the rotation agent about players in doubt and always finishes on a valid forecast",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v6-"));
    writeFileSync(join(work, "nba_data.py"), fakeData);
    writeFileSync(join(work, "driver.py"), driver);
    const ran = spawnSync("python3", [join(work, "driver.py"), dir, work], {
      encoding: "utf8",
    });
    assert.equal(ran.status, 0, ran.stderr);
    const out = JSON.parse(ran.stdout);
    const forecast = (r: any, id: string) =>
      r.finish.forecast.players.find((p: any) => p.playerId === id);

    // Able is out, so Cole (reference chance 0.6) is the one player in
    // doubt: availability, then the rotation agent, then the projection.
    assert.deepEqual(out.all.order, ["availability", "rotation", "projector"]);
    const asked = out.all.steps.rotation.input;
    assert.deepEqual(asked.players_in_doubt, [
      {
        playerId: "3",
        name: "Cy Cole",
        reference_p_play: 0.6,
        reference_minutes_median: 12,
        season: {
          team_games_listed: 2,
          played: 1,
          starts: 0,
          avg_minutes_when_played: 9,
        },
        played_of_last_5_when_not_listed_out: "1 of 2",
        played_of_last_10_when_not_listed_out: "1 of 2",
        avg_minutes_when_played_last_10: 9,
        in_announced_lineup: false,
      },
    ]);
    assert.deepEqual(asked.missing_tonight, [
      {
        playerId: "1",
        name: "Al Able",
        status: "out",
        avg_minutes_when_played: 31,
        games_missed_in_a_row_before_tonight: 1,
      },
    ]);
    assert.deepEqual(asked.returning_tonight, []);
    assert.deepEqual(asked.game_log.dates, ["01-01", "01-03"]);
    assert.deepEqual(
      asked.game_log.players.map((p: any) => [p.name, p.games]),
      [
        ["Bo Baker", ["26", "33 S"]],
        ["Al Able", ["31 S", "OUT"]],
        ["Cy Cole", ["DNP", "9"]],
      ],
    );
    assert.equal(asked.posts.items.length, 2);
    assert.equal(asked.tonight.point_spread, -4.5);

    // The projection agent gets both findings. Only the players asked
    // about are kept, with only the known fields.
    const task = out.all.steps.projector.input;
    assert.equal(task.availability.players.length, 1);
    assert.deepEqual(task.rotation, {
      asked: true,
      worked_out: true,
      players: [
        {
          playerId: "3",
          name: "Cy Cole",
          p_used: 0.85,
          evidence: "specific",
          basis: "Played 9 on 01-03, the game Able missed.",
        },
      ],
      note: "Eight-man rotation.",
    });

    // Its numbers are applied player by player; unusable ones are ignored.
    assert.equal(out.all.valid, true);
    assert.equal(forecast(out.all, "1").p_play, 0);
    assert.equal(forecast(out.all, "1").p_start, 0);
    assert.equal(forecast(out.all, "3").p_play, 0.85);
    assert.equal(forecast(out.all, "3").minutes[3], 14);
    assert.deepEqual(
      forecast(out.all, "2").minutes,
      [29, 30.5, 32, 35, 38, 39.5, 41],
    );
    assert.equal(out.all.finish.writes, undefined);

    // No evidence: the number is not passed on.
    assert.deepEqual(out.no_evidence.steps.projector.input.rotation.players, [
      { playerId: "3", name: "Cy Cole", evidence: "none", basis: "Nothing." },
    ]);

    // Nobody in doubt: the rotation agent is not asked.
    assert.deepEqual(out.nobody_in_doubt.order, ["availability", "projector"]);
    assert.deepEqual(out.nobody_in_doubt.steps.projector.input.rotation, {
      asked: false,
      players: [],
      note: "",
    });

    // A failed or unreadable rotation finding: the projection agent is
    // told who was in doubt and that nothing was worked out.
    for (const r of [out.rotation_failed, out.rotation_unreadable]) {
      assert.deepEqual(r.steps.projector.input.rotation, {
        asked: true,
        worked_out: false,
        players_in_doubt: [{ playerId: "3", name: "Cy Cole" }],
      });
      assert.equal(forecast(r, "3").p_play, 0.85);
      assert.equal(r.valid, true);
    }

    // A failed availability finding: the official report decides who is
    // available, and the rest still runs. Able is Questionable, so he is
    // uncertain and, at a reference chance of 0.9, in doubt himself.
    const blind = out.availability_failed;
    assert.deepEqual(blind.order, ["availability", "rotation", "projector"]);
    assert.equal(
      blind.steps.projector.input.availability.available_tonight,
      false,
    );
    assert.deepEqual(
      blind.steps.rotation.input.players_in_doubt.map((p: any) => p.name),
      ["Al Able", "Cy Cole"],
    );
    assert.equal(
      blind.steps.rotation.input.missing_tonight[0].status,
      "uncertain",
    );
    assert.equal(blind.valid, true);

    // A failed or unreadable projection: the reference.
    for (const r of [out.projection_failed, out.projection_unreadable])
      assert.deepEqual(r.finish.forecast, out.reference);
  },
);

test(
  "minutes-v6 resolves final pregame injury snapshots so revised Out reports stay in usage denominators",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v6-rev-"));
    writeFileSync(join(work, "nba_data.py"), fakeData);
    writeFileSync(join(work, "rev.py"), revisionDriver);
    const ran = spawnSync("python3", [join(work, "rev.py"), dir, work], {
      encoding: "utf8",
    });
    assert.equal(ran.status, 0, ran.stderr);
    const out = JSON.parse(ran.stdout);
    assert.deepEqual(out.listed, {
      g1: false,
      g2: false,
      g3: false,
      g4: true,
    });
    assert.equal(out.usage.played_of_last_5_when_not_listed_out, "0 of 3");
    assert.equal(out.usage.played_of_last_10_when_not_listed_out, "0 of 3");
  },
);
