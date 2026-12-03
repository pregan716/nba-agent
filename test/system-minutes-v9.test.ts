import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { systemPackage } from "../scripts/system-request.js";
import { scanner, type Identity } from "../src/evaluation/review/scan.js";

const dir = resolve("systems/minutes-v9");
const python = spawnSync("python3", ["--version"]).status === 0;

const fakeData = `
import sqlite3

def session():
    con = sqlite3.connect(":memory:")
    con.executescript("""
    create table player_reference(player_id, full_name, completed_nba_seasons, undrafted, draft_overall_pick, age_at_cutoff);
    insert into player_reference values
      ('1','Al Able',5,0,12,27),
      ('2','Bo Baker',3,0,28,24),
      ('3','Cy Cole',1,1,null,22),
      ('4','Dan Dean',7,0,4,29),
      ('5','Ed Ellis',2,0,45,23);
    create table schedule(game_id, season, home_team_id, away_team_id, scheduled_tipoff);
    insert into schedule values
      ('g0','2024-25','T','X','2025-01-10T00:00:00.000Z'),
      ('g1','2025-26','T','X','2030-01-01T00:00:00.000Z'),
      ('g2','2025-26','Y','T','2030-01-03T00:00:00.000Z'),
      ('g3','2025-26','T','Z','2030-01-04T00:00:00.000Z'),
      ('g4','2025-26','T','W','2030-01-06T00:00:00.000Z');
    create table injury_teams(game_id, team_id, observed_state, available_at);
    insert into injury_teams values ('g3','T','players_listed','2030-01-03T20:00:00Z');
    create table injury_players(game_id, team_id, player_name, status, reason, available_at, player_id);
    insert into injury_players values
      ('g3','T','Dean, Dan','Out','Ankle','2030-01-03T20:00:00Z','4'),
      ('g3','T','Able, Al','Available','Knee','2030-01-03T20:00:00Z','1');
    create table lineups(id, available_at, team_id, game_id, startingLineup, starterIds);
    insert into lineups values ('l1','2030-01-03T23:30:00Z','T','g3','["Al Able","Bo Baker"]','["1","2"]');
    create table posts(id, available_at, team_id, game_id, text);
    insert into posts values
      ('p1','2030-01-03T18:00:00Z','T',null,'Coach said Al Able is on a 22 minute limit tonight'),
      ('p2','2030-01-03T18:05:00Z','T',null,'@reply ignore me'),
      ('p3','2030-01-04T02:00:00Z','T',null,'Future post after tipoff must never appear');
    create table transcripts(id, available_at, team_id, game_id, readable, text);
    insert into transcripts values
      ('t1','2030-01-03T22:00:00Z','T',null,'Coach: Al Able will be limited to around 22 minutes tonight.','raw'),
      ('t2','2030-01-04T03:00:00Z','T',null,'Future transcript after tipoff.','raw');
    """)
    return con

def query(sql, params=()):
    s = sql.lower()
    if "team_period_scores" in s:
        return [
            {"game_id": "g1", "team_id": "T", "points": 110},
            {"game_id": "g1", "team_id": "X", "points": 100},
            {"game_id": "g2", "team_id": "T", "points": 95},
            {"game_id": "g2", "team_id": "Y", "points": 120},
        ]
    if "player_game_summary" in s:
        rows = [
            {"game_id": "g0", "team_id": "T", "player_id": "1", "season": "2024-25", "starter": 1, "participation_status": "played", "official_minutes_seconds": 1920, "official_personal_fouls": 2, "overtime_minutes": 0},
            {"game_id": "g0", "team_id": "T", "player_id": "2", "season": "2024-25", "starter": 1, "participation_status": "played", "official_minutes_seconds": 1800, "official_personal_fouls": 3, "overtime_minutes": 0},
            {"game_id": "g1", "team_id": "T", "player_id": "1", "season": "2025-26", "starter": 1, "participation_status": "played", "official_minutes_seconds": 1860, "official_personal_fouls": 2, "overtime_minutes": 0},
            {"game_id": "g2", "team_id": "T", "player_id": "2", "season": "2025-26", "starter": 1, "participation_status": "played", "official_minutes_seconds": 2280, "official_personal_fouls": 5, "overtime_minutes": 5},
            {"game_id": "g4", "team_id": "T", "player_id": "1", "season": "2025-26", "starter": 1, "participation_status": "played", "official_minutes_seconds": 2100, "official_personal_fouls": 1, "overtime_minutes": 0},
        ]
        if params:
            pset = set(str(x) for x in params)
            rows = [r for r in rows if str(r["player_id"]) in pset]
        return rows
    return []
`;

const driver = `
import json, sqlite3, sys, tempfile
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import features as F
import model as M
import agent_layer as A
import main
import tool_news
import tool_log
import train_minutes

# 1. Test train_minutes.build_training_dataset on synthetic 2024-25 SQLite matching real schema
tmpdb = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
tcon = sqlite3.connect(tmpdb.name)
tcon.executescript("""
create table schedule(game_id, season, home_team_id, away_team_id, scheduled_tipoff);
create table team_period_scores(game_id, team_id, period, points);
create table player_game_summary(game_id, team_id, player_id, participation_status, starter, official_minutes_seconds, official_personal_fouls, overtime_minutes);
insert into schedule values
  ('tg1','2024-25','T','X','2024-11-01T00:00:00Z'),
  ('tg2','2024-25','T','Y','2024-11-03T00:00:00Z');
insert into team_period_scores values
  ('tg1','T',1,100),('tg1','X',1,102),
  ('tg2','T',1,125),('tg2','Y',1,95);
insert into player_game_summary values
  ('tg1','T','p1','played',1,2040,2,0),
  ('tg1','T','p2','played',0,960,1,0),
  ('tg1','T','p3','inactive',0,0,0,0),
  ('tg2','T','p1','played',1,1920,5,3),
  ('tg2','T','p2','dnp',0,0,0,0),
  ('tg2','T','p3','played',0,1200,2,0);
""")
tcon.commit()
tcon.close()
xm, ym, xp, yp = train_minutes.build_training_dataset(tmpdb.name)

# 2. Test active-only team context masking inactive star
f_act = F.extract_player_features([{"minutes": 20.0, "played": True, "started": False, "ot": False, "foul_trouble": False, "blowout": False}], 0.0, 2.0, inactive=False)
f_inact = F.extract_player_features([{"minutes": 36.0, "played": True, "started": True, "ot": False, "foul_trouble": False, "blowout": False}], 0.0, 2.0, inactive=True)
ctx_rows = F.add_team_context([f_act, f_inact])

# 3. Mock pretrained bundle for inference tests
class MockReg:
    def __init__(self, delta): self.delta = delta
    def predict(self, X):
        return [max(0.0, float(r[F.FEAT_INDEX["cond8"]] or 15.0) + self.delta) for r in X]
class MockClf:
    def predict_proba(self, Xp):
        return [[0.75, 0.25] for _ in Xp]

M.set_model_for_test({
    "version": 1,
    "features": list(F.FEATURES),
    "play_indices": list(F.PLAY_INDICES),
    "quantiles": {t: MockReg((t - 0.5) * 14.0) for t in F.TAUS},
    "play_model": MockClf(),
})

q = lambda m, w: [max(0.0, m - 2*w), max(0.0, m - 1.5*w), max(0.0, m - w), m, m + w, m + 1.5*w, m + 2*w]
def player(pid, play, start, mins):
    return {"playerId": pid, "p_play": play, "p_start": start, "minutes": q(mins, 3.0),
            "points": q(10.0, 2.0), "rebounds": q(5.0, 1.0), "assists": q(3.0, 1.0), "fantasy_points": q(20.0, 4.0)}

ref = {"version": "forecast-v1", "gameId": "g3", "players": [
    player("1", 0.96, 0.90, 32.0),  # settled regular (or returning)
    player("2", 0.95, 0.85, 30.0),  # settled regular
    player("3", 0.40, 0.00, 10.0),  # low-p active fringe player (0 < p <= 0.5)
    player("4", 0.00, 0.00, 28.0),  # inactive
    player("5", 0.72, 0.00, 16.0),  # mid-p rotation player (0.5 < p <= 0.9)
]}

def make_history(n_games):
    out = []
    for idx in range(n_games):
        gid = "g1" if idx % 2 == 0 else "g2"
        out.append({"gameId": gid, "forecast": ref, "errors": [
            {"playerId": "1", "played": True, "started": True, "actual": {"minutes": 31.0}},
            {"playerId": "2", "played": True, "started": True, "actual": {"minutes": 29.0}},
            {"playerId": "3", "played": (idx % 3 == 0), "started": False, "actual": {"minutes": 12.0 if idx % 3 == 0 else 0.0}},
            {"playerId": "4", "played": False, "started": False, "actual": {"minutes": 0.0}},
            {"playerId": "5", "played": True, "started": False, "actual": {"minutes": 18.0}},
        ]})
    return out

def make_ctx(n_games=2, artifacts=None):
    return {
        "teamId": "T", "gameId": "g3", "tip": "2030-01-04T00:00:00.000Z",
        "spread": -6.5, "total": 222.0,
        "roster": [
            {"playerId": "1", "inactive": False},
            {"playerId": "2", "inactive": False},
            {"playerId": "3", "inactive": False},
            {"playerId": "4", "inactive": True},
            {"playerId": "5", "inactive": False},
        ],
        "reference": ref,
        "referenceHistory": make_history(n_games),
        "scores": [],
        "artifacts": artifacts or {},
    }

def run_game(ctx, reply_seq):
    calls = []
    action = main.run(ctx, None)
    idx = 0
    while action["type"] == "agent":
        calls.append(action)
        val = reply_seq[idx] if idx < len(reply_seq) else None
        idx += 1
        rep = {"ok": False, "error": "refused"} if val is None else {"ok": True, "value": val}
        action = main.run(ctx, {"state": action["state"], "reply": rep})
    return {"calls": len(calls), "first_input": calls[0]["input"] if calls else None, "finish": action, "valid": main.valid(action["forecast"], ctx["roster"])}

# Early season -> K=3 calls
early_reply = json.dumps({
    "adjustments": [
        {"playerId": "1", "p_play": None, "median_minutes": 22.0, "confidence": "high", "reason": "Coach confirmed 22 min cap"},
        {"playerId": "3", "p_play": 0.15, "median_minutes": 8.0, "confidence": "low", "reason": "Hunch he might sit"},
        {"playerId": "5", "p_play": 0.88, "median_minutes": 22.0, "confidence": "medium", "reason": "Absorbs Dean minutes"},
    ],
    "commitments": [
        {"playerId": "1", "name": "Al Able", "date": "2030-01-03", "fact": "Coach stated 22-minute cap tonight", "expires_days": 5},
    ],
    "summary": "Able capped; Ellis boosted."
})
early_res = run_game(make_ctx(n_games=2), [early_reply, early_reply, early_reply])

# Established season -> K=2 calls; test core deadband & low-p asymmetry guard
est_reply = json.dumps({
    "adjustments": [
        {"playerId": "2", "p_play": None, "median_minutes": 30.8, "confidence": "low", "reason": "Tiny low-conf nudge on settled regular"},
        {"playerId": "3", "p_play": 0.10, "median_minutes": None, "confidence": "low", "reason": "Low-conf attempt to crush low-p player"},
        {"playerId": "5", "p_play": 0.90, "median_minutes": 21.0, "confidence": "medium", "reason": "Rotation boost"},
    ],
    "commitments": [],
    "summary": "Established check."
})
est_ctx = make_ctx(n_games=16, artifacts=early_res["finish"]["writes"])
est_res = run_game(est_ctx, [est_reply, est_reply])

# Refused first call -> stops after 1 call on valid calibrated ML base (both early & established)
refused_early = run_game(make_ctx(n_games=2), [None])
refused_res = run_game(make_ctx(n_games=16), [None])

# Expired commitment check
expired_art = {"agent_log": {"games": [], "commitments": [
    {"playerId": "1", "name": "Al Able", "date": "2029-12-01", "fact": "Old cap", "expires_at": "2029-12-10T00:00:00Z"},
    {"playerId": "2", "name": "Bo Baker", "date": "2030-01-02", "fact": "Active cap", "expires_at": "2030-01-10T00:00:00Z"},
]}}
active_c = A.active_commitments(expired_art["agent_log"], "2030-01-04T00:00:00Z")

# Tools check
news_out = tool_news.run(make_ctx(2), {"query": "Able limit", "days": 10})
log_out = tool_log.run(make_ctx(2), {"playerId": "1", "games": 10})

# 8. Zero trust (mult=0) & wholly guard-rejected proposals on a 250-min forecast must NOT rebalance
base_250_players = [
    player("1", 0.96, 0.90, 40.0),
    player("2", 0.96, 0.90, 30.0),
    player("3", 0.96, 0.90, 30.0),
    player("4", 0.96, 0.90, 30.0),
    player("5", 0.96, 0.90, 30.0),
    player("6", 0.96, 0.90, 30.0),
    player("7", 0.96, 0.90, 30.0),
    player("8", 0.96, 0.90, 30.0),
    player("9", 0.40, 0.00, 10.0),
]
base_250 = {"version": "forecast-v1", "gameId": "g3", "players": base_250_players}
ctx_250 = {
    "roster": [{"playerId": p["playerId"], "inactive": False} for p in base_250_players],
}
diag_250 = {"starters": {"1", "2", "3", "4", "5"}, "missed_streak": {}, "role_change": {}}
zero_trust_fc, zero_trust_rec, zero_trust_changed = A.apply_adjs(
    ctx_250,
    base_250,
    [{"pid": "1", "p": 0.96, "med": 22.0, "conf": "ens", "max_conf": "high", "why": "cap"}],
    0.0,
    diag_250,
    early=False,
)
rejected_fc, rejected_rec, rejected_changed = A.apply_adjs(
    ctx_250,
    base_250,
    [
        {"pid": "1", "p": None, "med": 40.5, "conf": "ens", "max_conf": "low", "why": "jitter"},
        {"pid": "9", "p": 0.10, "med": None, "conf": "ens", "max_conf": "low", "why": "hunch"},
    ],
    1.0,
    diag_250,
    early=False,
)

# 9. Malformed analyst replies must preserve the valid ML core forecast (not reference!)
#    and must not discard other usable ensemble responses.
bad_dict_res = run_game(make_ctx(n_games=16), [{"adjustments": 1}, {"adjustments": "bad"}])
bad_str_res = run_game(make_ctx(n_games=16), [json.dumps({"adjustments": 1}), "[1, 2, 3]"])
good_only_reply = {
    "adjustments": [
        {"playerId": "5", "p_play": 0.90, "median_minutes": 21.0, "confidence": "medium", "reason": "Rotation boost"},
    ],
    "commitments": [],
}
mixed_res = run_game(make_ctx(n_games=16), [{"adjustments": 1}, good_only_reply])
# Distinct core-vs-reference check: override reference median for player 5 to 12.0 while core stays ~16+
diff_ref = json.loads(json.dumps(ref))
diff_ref["players"][4]["minutes"] = q(12.0, 3.0)
diff_ctx = make_ctx(n_games=16)
diff_ctx["reference"] = diff_ref
diff_base_res = run_game(diff_ctx, [None])
diff_bad_res = run_game(diff_ctx, [{"adjustments": 1}, {"adjustments": 1}])

print(json.dumps({
    "train_counts": [len(xm), len(ym), len(xp), len(yp), len(xm[0])],
    "active_ctx": {
        "act_cond8_sum": ctx_rows[0][F.FEAT_INDEX["act_cond8_sum"]],
        "team_missing_min": ctx_rows[0][F.FEAT_INDEX["team_missing_min"]],
        "team_missing_starters": ctx_rows[0][F.FEAT_INDEX["team_missing_starters"]],
        "n_active": ctx_rows[0][F.FEAT_INDEX["n_active"]],
    },
    "early": early_res,
    "refused_early": refused_early,
    "est": est_res,
    "refused": refused_res,
    "active_commits": active_c,
    "news": news_out,
    "log": log_out,
    "zero_trust_equal": zero_trust_fc == base_250,
    "zero_trust_rec_len": len(zero_trust_rec),
    "zero_trust_changed_len": len(zero_trust_changed),
    "rejected_equal": rejected_fc == base_250,
    "rejected_changed_len": len(rejected_changed),
    "bad_dict_res": bad_dict_res,
    "bad_str_res": bad_str_res,
    "mixed_res": mixed_res,
    "diff_base_res": diff_base_res,
    "diff_bad_res": diff_bad_res,
}))
`;

test("the minutes-v9 system assembles into a valid package with training and tools", () => {
  const { pkg } = systemPackage(dir);
  assert.equal(pkg.version, "game-loop-v1");
  assert.equal(pkg.entry, "main.py");
  assert.deepEqual(pkg.training, ["train_minutes.py"]);
  assert.deepEqual(pkg.artifacts, { agent_log: "team" });
  assert.deepEqual(Object.keys(pkg.agents), ["analyst"]);
  assert.equal(pkg.agents.analyst.model, "claude-opus-4-6");
  assert.equal(pkg.agents.analyst.thinking, "medium");
  assert.ok(
    pkg.agents.analyst.prompt.length > 1000 &&
      !pkg.agents.analyst.prompt.startsWith("@"),
  );
  assert.deepEqual(Object.keys(pkg.agents.analyst.tools).sort(), [
    "player_log",
    "search_news",
  ]);
  assert.deepEqual(Object.keys(pkg.files).sort(), [
    "agent_layer.py",
    "features.py",
    "main.py",
    "model.py",
    "tool_log.py",
    "tool_news.py",
    "train_minutes.py",
  ]);
});

test("the minutes-v9 package passes the automated leakage scanner", () => {
  const { pkg } = systemPackage(dir);
  const idDoc = JSON.parse(
    readFileSync(resolve("config/identities.json"), "utf8"),
  );
  const staffDoc = JSON.parse(
    readFileSync(resolve("config/celtics-staff-2025-26.json"), "utf8"),
  );
  const identities: Identity[] = [];
  for (const p of idDoc.players ?? []) {
    if (p.name) identities.push({ kind: "player", value: String(p.name) });
    if (p.player_id)
      identities.push({ kind: "player", value: String(p.player_id) });
  }
  for (const name of staffDoc.names ?? [])
    identities.push({ kind: "coach", value: String(name) });
  const teams = (idDoc.teams ?? []).map((t: any) => ({
    team_id: String(t.team_id),
    abbreviation: String(t.abbreviation ?? ""),
    name: String(t.name),
  }));
  const scan = scanner(identities, teams);
  const findings = scan(pkg);
  assert.deepEqual(findings, []);
});

test(
  "the minutes-v9 training dataset builder, ML core, guards, tools and fallbacks work end to end",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v9-"));
    writeFileSync(join(work, "nba_data.py"), fakeData);
    writeFileSync(join(work, "driver.py"), driver);
    const ran = spawnSync("python3", [join(work, "driver.py"), dir, work], {
      encoding: "utf8",
    });
    assert.equal(ran.status, 0, ran.stderr);
    const out = JSON.parse(ran.stdout);
    const findP = (res: any, id: string) =>
      res.finish.forecast.players.find((p: any) => p.playerId === id);

    // 1. Training dataset builder matches feature dimensionality & rows
    assert.equal(out.train_counts[0], 2); // p1 and p3 played in tg2 with n_hist >= 1
    assert.equal(out.train_counts[2], 3); // all 3 active players (p1, p2, p3) in tg2
    assert.equal(out.train_counts[4], 56);

    // 2. Active-only team context excludes inactive 36-min starter and records missing workload
    assert.equal(out.active_ctx.act_cond8_sum, 20);
    assert.equal(out.active_ctx.team_missing_min, 36);
    assert.equal(out.active_ctx.team_missing_starters, 1);
    assert.equal(out.active_ctx.n_active, 1);

    // 3. Early season runs K=3 calls, records commitment, respects low-p asymmetry guard
    assert.equal(out.early.valid, true);
    assert.equal(out.early.calls, 3);
    assert.equal(out.early.first_input.tonight.season_phase, "EARLY");
    const earlyAble = findP(out.early, "1");
    const baseEarlyAble = findP(out.refused_early, "1");
    assert.ok(earlyAble.minutes[3] < baseEarlyAble.minutes[3] - 4.0);
    // Rigid quantile shift preserves spread (q90 - q10) within clamping tolerance
    const baseSpread = baseEarlyAble.minutes[5] - baseEarlyAble.minutes[1];
    const earlySpread = earlyAble.minutes[5] - earlyAble.minutes[1];
    assert.ok(Math.abs(earlySpread - baseSpread) < 0.1);
    // Low-confidence attempt to crush low-p player ("3", base_p ~ 0.40) is blocked!
    const earlyFringe = findP(out.early, "3");
    const baseEarlyFringe = findP(out.refused_early, "3");
    assert.ok(earlyFringe.p_play >= baseEarlyFringe.p_play - 1e-6);
    // Inactive player stays locked at 0
    assert.equal(findP(out.early, "4").p_play, 0);
    // Commitment persisted
    assert.equal(out.early.finish.writes.agent_log.commitments.length, 1);

    // 4. Established season runs K=2 calls, receives active commitment, blocks low-conf core nudge
    assert.equal(out.est.valid, true);
    assert.equal(out.est.calls, 2);
    assert.equal(out.est.first_input.tonight.season_phase, "ESTABLISHED");
    assert.equal(out.est.first_input.coach_commitments.length, 1);
    // Settled regular ("2") had its low-confidence 0.8-min nudge rejected and was NOT
    // marked touched, so it moves identically to untouched teammate ("1") under rebalance
    const estBaker = findP(out.est, "2");
    const baseBaker = findP(out.refused, "2");
    const estAble = findP(out.est, "1");
    const baseAble = findP(out.refused, "1");
    assert.ok(
      Math.abs(
        estBaker.minutes[3] -
          baseBaker.minutes[3] -
          (estAble.minutes[3] - baseAble.minutes[3]),
      ) < 1e-6,
    );
    // Mid-p player ("5") WAS boosted
    assert.ok(
      findP(out.est, "5").p_play > findP(out.refused, "5").p_play + 0.05,
    );

    // 5. Refused agent stops after 1 call and returns valid calibrated ML core forecast;
    // established regulars (ref_p=0.95) are NEVER dragged down even when MockClf predicts 0.25!
    assert.equal(out.refused.valid, true);
    assert.equal(out.refused.calls, 1);
    assert.ok(findP(out.refused, "1").p_play >= 0.96);
    assert.ok(findP(out.refused, "2").p_play >= 0.95);

    // 6. Expired commitments drop automatically
    assert.deepEqual(
      out.active_commits.map((c: any) => c.playerId),
      ["2"],
    );

    // 7. Tools respect strict tipoff cutoff (no future posts/transcripts/games!)
    assert.equal(out.news.posts_newest_first.length, 1);
    assert.equal(out.news.coach_media_snippets.length, 1);
    assert.ok(!JSON.stringify(out.news).includes("Future"));
    assert.equal(out.log.games_oldest_first.length, 2); // g0 and g1 only; g4 is after tipoff!

    // 8. Zero trust (mult=0) and wholly guard-rejected proposals leave base_250 unchanged
    assert.equal(out.zero_trust_equal, true);
    assert.equal(out.zero_trust_rec_len, 1);
    assert.equal(out.zero_trust_changed_len, 0);
    assert.equal(out.rejected_equal, true);
    assert.equal(out.rejected_changed_len, 0);

    // 9. Malformed analyst replies preserve the valid ML core forecast (not reference)
    //    and do not discard other usable ensemble responses
    assert.equal(out.bad_dict_res.valid, true);
    assert.deepEqual(
      out.bad_dict_res.finish.forecast,
      out.refused.finish.forecast,
    );
    assert.equal(out.bad_str_res.valid, true);
    assert.deepEqual(
      out.bad_str_res.finish.forecast,
      out.refused.finish.forecast,
    );
    assert.equal(out.diff_bad_res.valid, true);
    assert.deepEqual(
      out.diff_bad_res.finish.forecast,
      out.diff_base_res.finish.forecast,
    );
    assert.notEqual(findP(out.diff_bad_res, "5").minutes[3], 12.0);
    assert.equal(out.mixed_res.valid, true);
    assert.ok(
      findP(out.mixed_res, "5").p_play > findP(out.refused, "5").p_play + 0.05,
    );
    assert.ok(
      findP(out.mixed_res, "5").minutes[3] >
        findP(out.refused, "5").minutes[3] + 1.0,
    );
  },
);
