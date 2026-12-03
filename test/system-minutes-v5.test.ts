import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { systemPackage } from "../scripts/system-request.js";

const dir = resolve("systems/minutes-v5");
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
import main, absences
absences.MIN_GAMES = 1
q = lambda m, w: [m - 2 * w, m - 1.5 * w, m - w, m, m + w, m + 1.5 * w, m + 2 * w]
def player(pid, play, start, minutes):
    return {"playerId": pid, "p_play": play, "p_start": start, "minutes": q(minutes, 3),
            "points": q(10, 2), "rebounds": q(5, 1), "assists": q(3, 1), "fantasy_points": q(20, 4)}
reference = {"version": "forecast-v1", "gameId": "g3",
             "players": [player("1", 0.9, 0.8, 30), player("2", 0.95, 0.9, 32), player("3", 0.6, 0.0, 12)]}
history = [{"gameId": g, "forecast": reference, "errors": [
    {"playerId": "1", "played": g == "g1", "started": g == "g1", "actual": {"minutes": 31 if g == "g1" else 0}},
    {"playerId": "2", "played": True, "started": g == "g2", "actual": {"minutes": 26 if g == "g1" else 33}}]} for g in ("g1", "g2")]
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
    {"playerId": 1, "name": "Al Able", "official_status": "Questionable", "call": "uncertain", "p_available": 0.5, "junk": "x"},
    {"playerId": "3", "name": "Cy Cole", "call": "out", "p_available": 7}], "note": "Report is in."})
clear = json.dumps({"players": [{"playerId": "1", "name": "Al Able", "call": "available", "p_available": 0.97}], "note": ""})
history_reply = "Finding: " + json.dumps({"absences": [
    {"playerId": 1, "name": "Al Able", "status": "uncertain", "minutes_freed": 31, "evidence": "some",
     "games_relied_on": ["01-03"], "detail": "One game.", "junk": 1,
     "takers": [{"playerId": 2, "name": "Bo Baker", "usual_minutes": 26, "expected_minutes_low": 30,
                 "expected_minutes_high": 36, "starts_in_his_place": True, "basis": "33 in the game he missed", "junk": 1}]}],
    "returns": [], "note": "Thin."})
projection = "Here it is: " + json.dumps({"players": [
    {"playerId": "1", "p_play": 0.8, "p_start": 0.9, "minutes": 20, "minutes_low": 17, "minutes_high": 22},
    {"playerId": "2", "minutes": 35},
    {"playerId": "3", "p_play": 2, "minutes": 99},
    {"playerId": "9", "minutes": 10}]})
print(json.dumps({
    "all": play({"availability": doubt, "absence_history": history_reply, "projector": projection}),
    "nothing_new": play({"availability": clear, "absence_history": history_reply, "projector": projection}),
    "history_failed": play({"availability": doubt, "absence_history": None, "projector": projection}),
    "history_unreadable": play({"availability": doubt, "absence_history": "no", "projector": projection}),
    "availability_failed": play({"availability": None, "absence_history": history_reply, "projector": projection}),
    "projection_failed": play({"availability": doubt, "absence_history": history_reply, "projector": None}),
    "projection_unreadable": play({"availability": doubt, "absence_history": history_reply, "projector": "sorry"}),
    "reference": reference,
}))
`;

const revisionDriver = `
import json, sqlite3, sys
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import sheet, absences

con = sqlite3.connect(":memory:")
con.executescript("""
create table injury_teams(game_id, team_id, observed_state, available_at);
create table injury_players(game_id, team_id, player_name, status, reason, observed_state, available_at, player_id);
insert into injury_teams values
  -- g1: Out at 10:00, upgraded to Available at 20:00 (and a post-tip Out at 01:00 must be ignored)
  ('g1','T','players_listed','2030-01-01T10:00:00Z'),
  ('g1','T','players_listed','2030-01-01T20:00:00Z'),
  ('g1','T','players_listed','2030-01-02T01:00:00Z'),
  -- g2: Out at 10:00, removed from later players_listed snapshot at 20:00
  ('g2','T','players_listed','2030-01-02T10:00:00Z'),
  ('g2','T','players_listed','2030-01-02T20:00:00Z'),
  -- g3: Out at 10:00, team clears list with no_injuries at 20:00
  ('g3','T','players_listed','2030-01-03T10:00:00Z'),
  ('g3','T','no_injuries','2030-01-03T20:00:00Z'),
  -- g4: Questionable at 10:00, downgraded to Out at 20:00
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

# Healthy DNP substitute enters rotation when regular sits; injured teammate excluded from OUT game.
shift_log = [
    {
        "gameId": "s1",
        "tip": "2030-01-01T00:00:00.000Z",
        "players": {
            "1": {"played": True, "started": True, "minutes": 32.0, "listed_out": False},
            "2": {"played": False, "started": False, "minutes": 0.0, "listed_out": False},  # healthy DNP
            "3": {"played": False, "started": False, "minutes": 0.0, "listed_out": True},   # unavailable OUT
        },
    },
    {
        "gameId": "s2",
        "tip": "2030-01-03T00:00:00.000Z",
        "players": {
            "1": {"played": False, "started": False, "minutes": 0.0, "listed_out": True},
            "2": {"played": True, "started": True, "minutes": 24.0, "listed_out": False},
            "3": {"played": True, "started": False, "minutes": 18.0, "listed_out": False},
        },
    },
]
rows = [
    {"playerId": "1", "name": "Al Able"},
    {"playerId": "2", "name": "Bo Baker"},
    {"playerId": "3", "name": "Cy Cole"},
]
sh = absences.shifts(shift_log, "1", rows)
print(json.dumps({"listed": listed, "shifts": sh}))
`;

test("the minutes-v5 system assembles into a valid package", () => {
  const { pkg } = systemPackage(dir);
  assert.deepEqual(Object.keys(pkg.agents), [
    "availability",
    "absence_history",
    "projector",
  ]);
  for (const agent of Object.values(pkg.agents)) {
    assert.equal(agent.model, "claude-opus-4-6");
    assert.ok(agent.prompt.length > 1000 && !agent.prompt.startsWith("@"));
  }
  assert.deepEqual(Object.keys(pkg.files), [
    "absences.py",
    "main.py",
    "sheet.py",
  ]);
  assert.deepEqual(pkg.artifacts, {});
});

test(
  "the minutes-v5 entry point asks the absence agent only when needed and always finishes on a valid forecast",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v5-"));
    writeFileSync(join(work, "nba_data.py"), fakeData);
    writeFileSync(join(work, "driver.py"), driver);
    const ran = spawnSync("python3", [join(work, "driver.py"), dir, work], {
      encoding: "utf8",
    });
    assert.equal(ran.status, 0, ran.stderr);
    const out = JSON.parse(ran.stdout);
    const minutes = (r: any, id: string) =>
      r.finish.forecast.players.find((p: any) => p.playerId === id);

    // An uncertain regular: availability, then the absence agent, then the
    // projection agent.
    assert.deepEqual(out.all.order, [
      "availability",
      "absence_history",
      "projector",
    ]);
    const asked = out.all.steps.absence_history.input;
    assert.deepEqual(asked.out_tonight, []);
    assert.equal(asked.uncertain_tonight.length, 1);
    const able = asked.uncertain_tonight[0];
    assert.equal(able.name, "Al Able");
    assert.equal(able.games_missed_in_a_row_before_tonight, 1);
    assert.deepEqual(able.availability, {
      call: "uncertain",
      p_available: 0.5,
    });
    assert.deepEqual(able.earlier_games, {
      games_he_played: 1,
      games_he_missed: 1,
      teammates: [
        {
          playerId: "2",
          name: "Bo Baker",
          avg_minutes_when_he_played: 26,
          games: 1,
          starts: 0,
          avg_minutes_when_he_missed: 33,
          games_missed: 1,
          starts_when_missed: 1,
        },
      ],
    });
    // The game log: Able was listed Out for the game he missed.
    assert.deepEqual(asked.game_log.dates, ["01-01", "01-03"]);
    assert.deepEqual(
      asked.game_log.players.map((p: any) => [p.name, p.games]),
      [
        ["Bo Baker", ["26", "33 S"]],
        ["Al Able", ["31 S", "OUT"]],
        ["Cy Cole", ["", ""]],
      ],
    );

    // The projection agent gets both findings, cleaned.
    const task = out.all.steps.projector.input;
    assert.equal(task.availability.players.length, 2);
    assert.deepEqual(task.absence_history, {
      new_tonight: true,
      long_absences: [],
      worked_out: true,
      absences: [
        {
          playerId: "1",
          name: "Al Able",
          status: "uncertain",
          minutes_freed: 31,
          evidence: "some",
          games_relied_on: ["01-03"],
          detail: "One game.",
          takers: [
            {
              playerId: "2",
              name: "Bo Baker",
              usual_minutes: 26,
              expected_minutes_low: 30,
              expected_minutes_high: 36,
              starts_in_his_place: true,
              basis: "33 in the game he missed",
            },
          ],
        },
      ],
      returns: [],
      note: "Thin.",
    });

    // Its numbers are applied player by player; unusable ones are ignored.
    assert.equal(out.all.valid, true);
    const a = minutes(out.all, "1");
    assert.equal(a.p_play, 0.8);
    assert.equal(a.p_start, 0.8);
    assert.equal(a.minutes[3], 20);
    assert.deepEqual(
      minutes(out.all, "2").minutes,
      [29, 30.5, 32, 35, 38, 39.5, 41],
    );
    assert.deepEqual(minutes(out.all, "3"), out.reference.players[2]);
    assert.equal(out.all.finish.writes, undefined);

    // Nothing new tonight: the absence agent is not asked.
    assert.deepEqual(out.nothing_new.order, ["availability", "projector"]);
    assert.deepEqual(out.nothing_new.steps.projector.input.absence_history, {
      new_tonight: false,
      long_absences: [],
    });

    // A failed or unreadable absence finding: the projection agent is told
    // who is affected and that nothing was worked out.
    for (const r of [out.history_failed, out.history_unreadable]) {
      assert.deepEqual(r.steps.projector.input.absence_history, {
        new_tonight: true,
        long_absences: [],
        worked_out: false,
        out_tonight: [],
        uncertain_tonight: [{ playerId: "1", name: "Al Able" }],
        returning_tonight: [],
      });
      assert.equal(minutes(r, "1").minutes[3], 20);
      assert.equal(r.valid, true);
    }

    // A failed availability finding: the official report decides who is in
    // doubt, and the rest still runs.
    const blind = out.availability_failed;
    assert.deepEqual(blind.order, [
      "availability",
      "absence_history",
      "projector",
    ]);
    assert.equal(
      blind.steps.projector.input.availability.available_tonight,
      false,
    );
    assert.equal(
      blind.steps.absence_history.input.uncertain_tonight[0].name,
      "Al Able",
    );
    assert.equal(blind.valid, true);

    // A failed or unreadable projection: the reference.
    for (const r of [out.projection_failed, out.projection_unreadable])
      assert.deepEqual(r.finish.forecast, out.reference);
  },
);

test(
  "minutes-v5 resolves final pregame injury snapshots and keeps healthy DNPs in absence shifts",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v5-rev-"));
    writeFileSync(join(work, "nba_data.py"), fakeData);
    writeFileSync(join(work, "rev.py"), revisionDriver);
    const ran = spawnSync("python3", [join(work, "rev.py"), dir, work], {
      encoding: "utf8",
    });
    assert.equal(ran.status, 0, ran.stderr);
    const out = JSON.parse(ran.stdout);
    // g1 upgraded Out->Available (post-tip Out ignored), g2 removed from snapshot,
    // g3 cleared via no_injuries, g4 downgraded to Out.
    assert.deepEqual(out.listed, {
      g1: false,
      g2: false,
      g3: false,
      g4: true,
    });
    // Bo Baker (healthy DNP when Able played -> 24 min start when Able sat) is kept;
    // Cy Cole (listed Out when Able played) is excluded from the with-Able group.
    assert.deepEqual(out.shifts.teammates, [
      {
        playerId: "2",
        name: "Bo Baker",
        avg_minutes_when_he_played: 0,
        games: 1,
        starts: 0,
        avg_minutes_when_he_missed: 24,
        games_missed: 1,
        starts_when_missed: 1,
      },
    ]);
  },
);
