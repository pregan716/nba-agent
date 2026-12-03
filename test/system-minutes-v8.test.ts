import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { systemPackage } from "../scripts/system-request.js";

const dir = resolve("systems/minutes-v8");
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
def table(name, columns):
    assert name == "team_period_scores" and columns == "game_id, team_id, period, points"
    score = lambda g, t, pts: [{"game_id": g, "team_id": t, "period": i + 1, "points": p} for i, p in enumerate(pts)]
    return (score("g1", "T", [30, 30, 30, 20]) + score("g1", "X", [20, 25, 25, 30])
            + score("g2", "T", [25, 25, 25, 25, 10]) + score("g2", "Y", [25, 26, 24, 25, 8])
            + score("zz", "T", [1, 1, 1, 1]) + score("g9", "T", [1, 1, 1]))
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
    {"playerId": "2", "played": True, "started": g == "g2", "actual": {"minutes": 26 if g == "g1" else 38}},
    {"playerId": "3", "played": g == "g1", "started": False, "actual": {"minutes": 14 if g == "g1" else 0}}]} for g in ("g1", "g2")]
def ctx(artifacts):
    return {"teamId": "T", "gameId": "g3", "tip": "2030-01-04T00:00:00.000Z", "spread": -12.5, "total": 220,
            "roster": [{"playerId": p, "inactive": False} for p in "123"], "reference": reference,
            "referenceHistory": history, "scores": [], "artifacts": artifacts}
def play(replies, artifacts=None):
    """Runs one team-game. Each agent is answered from replies; None means the call failed."""
    c = ctx(artifacts or {})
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
coach_reply = "Finding: " + json.dumps({
    "coach_note": {"rotation_size": "Nine in close games (2 games).", "starters": "x" * 900, "junk": "dropped", "unsettled": ""},
    "tonight": [
    {"playerId": 2, "name": "Bo Baker", "expected_minutes": 37, "p_used": 3, "evidence": "strong", "basis": "38 when Able sat.", "junk": 1},
    {"playerId": "3", "name": "Cy Cole", "expected_minutes": 20, "p_used": 0.3, "evidence": "none", "basis": "Coaches generally."},
    {"playerId": "3", "name": "Cy Cole", "p_used": 0.25, "evidence": "some", "basis": "Sat when Able sat."},
    {"playerId": "1", "name": "Al Able", "expected_minutes": 20, "evidence": "strong", "basis": "He is out."}], "note": "Able out."})
projection = "Here it is: " + json.dumps({"players": [
    {"playerId": "1", "p_play": 0.0, "p_start": 0.0},
    {"playerId": "2", "minutes": 33, "minutes_low": 22, "minutes_high": 38},
    {"playerId": "3", "p_play": 2, "minutes": 99},
    {"playerId": "9", "minutes": 10}]})
first = play({"availability": doubt, "coach": coach_reply, "projector": projection})
kept = first["finish"]["writes"]
print(json.dumps({
    "all": first,
    "second": play({"availability": doubt, "coach": coach_reply, "projector": projection}, kept),
    "bad_stored": play({"availability": doubt, "coach": coach_reply, "projector": projection}, {"coach_note": "text"}),
    "coach_failed": play({"availability": doubt, "coach": None, "projector": projection}, kept),
    "coach_no_note": play({"availability": doubt, "coach": json.dumps({"tonight": [], "note": ""}), "projector": projection}, kept),
    "availability_failed": play({"availability": None, "coach": coach_reply, "projector": projection}),
    "projection_failed": play({"availability": doubt, "coach": coach_reply, "projector": None}),
    "projection_unreadable": play({"availability": doubt, "coach": coach_reply, "projector": "sorry"}),
    "reference": reference,
}))
`;

const revisionDriver = `
import json, sqlite3, sys
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import sheet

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
ref = {"players": [{"playerId": "1", "p_play": 0.9, "minutes": [24, 26, 28, 30, 32, 34, 36]}]}
ctx = {
    "teamId": "T",
    "gameId": "g5",
    "tip": "2030-01-06T00:00:00.000Z",
    "referenceHistory": [
        {"gameId": g["gameId"], "forecast": ref, "errors": [{"playerId": "1", "played": False, "started": False, "actual": {"minutes": 0}}]}
        for g in games
    ],
}
log = sheet.game_log(con, ctx, games)
listed = {g["gameId"]: g["players"]["1"]["listed_out"] for g in log}
# On g1 (upgraded Out->Available) a DNP IS reported as an unexpected miss; on g4 (Out) it is suppressed.
last_g1 = sheet.last_game(ctx, log[:1], {"1": "Al Able"})
last_g4 = sheet.last_game(ctx, log, {"1": "Al Able"})
print(json.dumps({"listed": listed, "last_g1": last_g1, "last_g4": last_g4}))
`;

test("the minutes-v8 system assembles into a valid package", () => {
  const { pkg } = systemPackage(dir);
  assert.deepEqual(Object.keys(pkg.agents), [
    "availability",
    "coach",
    "projector",
  ]);
  for (const agent of Object.values(pkg.agents)) {
    assert.equal(agent.model, "claude-opus-4-6");
    assert.ok(agent.prompt.length > 1000 && !agent.prompt.startsWith("@"));
  }
  assert.deepEqual(Object.keys(pkg.files), ["coach.py", "main.py", "sheet.py"]);
  assert.deepEqual(pkg.artifacts, { coach_note: "team" });
});

test(
  "the minutes-v8 entry point keeps a coach note between games and always finishes on a valid forecast",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v8-"));
    writeFileSync(join(work, "nba_data.py"), fakeData);
    writeFileSync(join(work, "driver.py"), driver);
    const ran = spawnSync("python3", [join(work, "driver.py"), dir, work], {
      encoding: "utf8",
    });
    assert.equal(ran.status, 0, ran.stderr);
    const out = JSON.parse(ran.stdout);
    const forecast = (r: any, id: string) =>
      r.finish.forecast.players.find((p: any) => p.playerId === id);

    assert.deepEqual(out.all.order, ["availability", "coach", "projector"]);

    // With nothing stored, the coach agent is asked to write the first note.
    // It sees the earlier games with their results, the reference's misses
    // in the last game and two weeks of the coach's sessions.
    const asked = out.all.steps.coach.input;
    assert.equal(asked.note, null);
    assert.equal(asked.tonight.point_spread, -12.5);
    assert.deepEqual(asked.game_log.dates, ["01-01", "01-03"]);
    assert.deepEqual(asked.game_log.results, [
      "+10 (+20 after 3)",
      "+2 (+0 after 3) OT",
    ]);
    assert.deepEqual(
      asked.missing_tonight.map((p: any) => [
        p.name,
        p.status,
        p.games_missed_in_a_row_before_tonight,
      ]),
      [["Al Able", "out", 1]],
    );
    assert.deepEqual(
      asked.players.map((p: any) => p.name),
      ["Bo Baker", "Cy Cole"],
    );
    assert.equal(asked.last_game.date, "01-03");
    assert.deepEqual(asked.last_game.reference_misses, [
      {
        playerId: "2",
        name: "Bo Baker",
        reference_p_play: 0.95,
        reference_minutes_median: 32,
        played: true,
        minutes: 38,
        started: true,
      },
    ]);
    assert.equal(asked.coach_transcripts.shown, 1);

    // The projection agent gets both findings. A number is kept only for a
    // player who may play, with evidence, and in range.
    const task = out.all.steps.projector.input;
    assert.equal(task.availability.players.length, 1);
    assert.equal(task.coach.worked_out, true);
    assert.deepEqual(Object.keys(task.coach.tendencies), [
      "rotation_size",
      "starters",
    ]);
    assert.deepEqual(task.coach.players, [
      {
        playerId: "2",
        name: "Bo Baker",
        expected_minutes: 37,
        evidence: "strong",
        basis: "38 when Able sat.",
      },
      {
        playerId: "3",
        name: "Cy Cole",
        p_used: 0.25,
        evidence: "some",
        basis: "Sat when Able sat.",
      },
    ]);
    assert.equal(task.coach.note, "Able out.");

    // Its numbers are applied player by player; unusable ones are ignored.
    assert.equal(out.all.valid, true);
    assert.equal(forecast(out.all, "1").p_play, 0);
    assert.equal(forecast(out.all, "2").minutes[3], 33);
    assert.deepEqual(forecast(out.all, "3"), out.reference.players[2]);

    // The note is stored with the forecast: known sections only, cut to
    // length, dated and counted.
    const note = out.all.finish.writes.coach_note;
    assert.equal(note.as_of, "2030-01-04T00:00:00.000Z");
    assert.equal(note.updates, 1);
    assert.deepEqual(Object.keys(note.sections), ["rotation_size", "starters"]);
    assert.equal(note.sections.starters.length, 700);

    // At the team's next game the stored note is handed back, and the new
    // one replaces it.
    const again = out.second.steps.coach.input.note;
    assert.equal(again.written_before_game_on, "2030-01-04");
    assert.equal(again.times_updated, 1);
    assert.equal(
      again.sections.rotation_size,
      "Nine in close games (2 games).",
    );
    assert.equal(out.second.finish.writes.coach_note.updates, 2);

    // A stored value in the wrong form is treated as no note.
    assert.equal(out.bad_stored.steps.coach.input.note, null);
    assert.equal(out.bad_stored.finish.writes.coach_note.updates, 1);

    // A failed coach call: the projection still runs and the stored note
    // is left as it was.
    assert.deepEqual(out.coach_failed.steps.projector.input.coach, {
      worked_out: false,
      players: [],
      note: "",
    });
    assert.equal(out.coach_failed.finish.writes, undefined);
    assert.equal(forecast(out.coach_failed, "2").minutes[3], 33);
    assert.equal(out.coach_failed.valid, true);

    // A reply without a usable note: the earlier note still reaches the
    // projection agent, and nothing new is stored.
    assert.equal(
      out.coach_no_note.steps.projector.input.coach.tendencies.rotation_size,
      "Nine in close games (2 games).",
    );
    assert.equal(out.coach_no_note.finish.writes, undefined);

    // A failed availability finding: the official report decides who is
    // available, and the rest still runs.
    const blind = out.availability_failed;
    assert.deepEqual(blind.order, ["availability", "coach", "projector"]);
    assert.equal(
      blind.steps.projector.input.availability.available_tonight,
      false,
    );
    assert.deepEqual(
      blind.steps.coach.input.players.map((p: any) => [p.name, p.availability]),
      [
        ["Bo Baker", undefined],
        ["Al Able", "uncertain"],
        ["Cy Cole", undefined],
      ],
    );
    assert.equal(blind.valid, true);

    // A failed or unreadable projection: the reference, and the note is
    // still stored.
    for (const r of [out.projection_failed, out.projection_unreadable]) {
      assert.deepEqual(r.finish.forecast, out.reference);
      assert.equal(r.finish.writes.coach_note.updates, 1);
    }
  },
);

test(
  "minutes-v8 resolves final pregame injury snapshots so cleared Out reports surface as healthy DNPs",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v8-rev-"));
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
    assert.equal(out.last_g1.reference_misses.length, 1);
    assert.equal(out.last_g1.reference_misses[0].playerId, "1");
    assert.equal(out.last_g1.reference_misses[0].played, false);
    assert.deepEqual(out.last_g4.reference_misses, []);
  },
);
