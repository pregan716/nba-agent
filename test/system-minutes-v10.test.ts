import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { systemPackage } from "../scripts/system-request.js";
import { scanner, type Identity } from "../src/evaluation/review/scan.js";

const dir = resolve("systems/minutes-v10");
const python = spawnSync("python3", ["--version"]).status === 0;

const fakeData = `
import json, sqlite3

def session():
    con = sqlite3.connect(":memory:")
    con.executescript("""
    create table player_reference(
      player_id, full_name, listed_position, height_cm, weight_kg, two_way,
      draft_overall_pick, undrafted, completed_nba_seasons, age_at_cutoff,
      career_games_played, career_games_started, career_minutes_per_game
    );
    insert into player_reference values
      ('1','Al Able','G',191,86,0,12,0,5,27,320,280,31.5),
      ('2','Bo Baker','F',203,102,0,28,0,3,24,180,120,28.0),
      ('3','Cy Cole','G',193,88,1,null,1,1,22,12,0,6.0),
      ('4','Dan Dean','G',190,85,0,4,0,7,29,450,430,33.0),
      ('5','Ed Ellis','C',213,115,0,45,0,2,23,90,10,16.5),
      ('6','Fay Fox','F',201,98,0,6,0,0,19,0,0,null);
    create table schedule(game_id, season, home_team_id, away_team_id, scheduled_tipoff);
    insert into schedule values
      ('g0','2024-25','T','X','2025-01-10T00:00:00.000Z'),
      ('g0_tank','2024-25','T','X','2025-04-05T00:00:00.000Z'),
      ('g1','2025-26','T','X','2030-01-01T00:00:00.000Z'),
      ('g2','2025-26','Y','T','2030-01-03T00:00:00.000Z'),
      ('g3','2025-26','T','Z','2030-01-04T00:00:00.000Z'),
      ('g4','2025-26','T','W','2030-01-06T00:00:00.000Z');
    create table injury_teams(game_id, team_id, observed_state, available_at);
    insert into injury_teams values ('g3','T','players_listed','2030-01-03T20:00:00Z');
    create table injury_players(game_id, team_id, player_name, status, reason, available_at, player_id);
    insert into injury_players values
      ('g3','T','Dean, Dan','Out','Ankle','2030-01-03T20:00:00Z','4'),
      ('g3','T','Ellis, Ed','Questionable','Hamstring','2030-01-03T20:00:00Z','5'),
      ('g3','T','Able, Al','Available','Knee','2030-01-03T20:00:00Z','1');
    create table lineups(id, available_at, team_id, game_id, startingLineup, starterIds);
    insert into lineups values ('l1','2030-01-03T23:30:00Z','T','g3','["Al Able","Bo Baker","Fay Fox","Ed Ellis"]','["1","2","6","5"]');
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
    if "player_game_summary" in s:
        mbp_st = json.dumps({"1": 9.0, "2": 7.0, "3": 8.0, "4": 8.0})
        fec_st = json.dumps({"1": 720000})
        mbp_gt = json.dumps({"4": 8.0})
        fec_gt = json.dumps({"4": 480000})
        rows = [
            {"game_id": "g0", "season": "2024-25", "team_id": "T", "player_id": "1", "participation_status": "played", "starter": 1, "official_minutes_seconds": 1920, "official_personal_fouls": 2, "overtime_minutes": 0, "fourth_quarter_minutes": 8.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 20, "official_rebounds": 4, "official_offensive_rebounds": 0, "official_assists": 7, "official_blocks": 0, "official_three_pointers_attempted": 6, "team_margin": 8},
            {"game_id": "g0_tank", "season": "2024-25", "team_id": "T", "player_id": "3", "participation_status": "played", "starter": 1, "official_minutes_seconds": 2160, "official_personal_fouls": 2, "overtime_minutes": 0, "fourth_quarter_minutes": 10.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 14, "official_rebounds": 3, "official_offensive_rebounds": 0, "official_assists": 5, "official_blocks": 0, "official_three_pointers_attempted": 5, "team_margin": -22},
            {"game_id": "g0", "season": "2024-25", "team_id": "T", "player_id": "2", "participation_status": "played", "starter": 1, "official_minutes_seconds": 1800, "official_personal_fouls": 3, "overtime_minutes": 0, "fourth_quarter_minutes": 7.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 16, "official_rebounds": 7, "official_offensive_rebounds": 1, "official_assists": 3, "official_blocks": 1, "official_three_pointers_attempted": 4, "team_margin": 8},
            {"game_id": "g1", "season": "2025-26", "team_id": "T", "player_id": "1", "participation_status": "played", "starter": 1, "official_minutes_seconds": 1920, "official_personal_fouls": 2, "overtime_minutes": 0, "fourth_quarter_minutes": 8.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 21, "official_rebounds": 4, "official_offensive_rebounds": 0, "official_assists": 8, "official_blocks": 0, "official_three_pointers_attempted": 7, "team_margin": 10},
            {"game_id": "g2", "season": "2025-26", "team_id": "T", "player_id": "2", "participation_status": "played", "starter": 1, "official_minutes_seconds": 1860, "official_personal_fouls": 3, "overtime_minutes": 0, "fourth_quarter_minutes": 7.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 15, "official_rebounds": 6, "official_offensive_rebounds": 1, "official_assists": 2, "official_blocks": 1, "official_three_pointers_attempted": 5, "team_margin": -24},
            {"game_id": "g2", "season": "2025-26", "team_id": "T", "player_id": "3", "participation_status": "played", "starter": 0, "official_minutes_seconds": 480, "official_personal_fouls": 1, "overtime_minutes": 0, "fourth_quarter_minutes": 8.0, "minutes_by_period": mbp_gt, "first_entry_clock_ms_by_period": fec_gt, "official_points": 4, "official_rebounds": 1, "official_offensive_rebounds": 0, "official_assists": 2, "official_blocks": 0, "official_three_pointers_attempted": 2, "team_margin": -24},
            {"game_id": "g4", "season": "2025-26", "team_id": "T", "player_id": "1", "participation_status": "played", "starter": 1, "official_minutes_seconds": 2100, "official_personal_fouls": 1, "overtime_minutes": 0, "fourth_quarter_minutes": 9.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 25, "official_rebounds": 5, "official_offensive_rebounds": 0, "official_assists": 7, "official_blocks": 0, "official_three_pointers_attempted": 8, "team_margin": 6},
        ]
        if params:
            pset = set(str(x) for x in params)
            rows = [r for r in rows if str(r["player_id"]) in pset or str(r["team_id"]) in pset]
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

# 1. Test train_minutes.build_training_dataset on synthetic 2024-25 SQLite
tmpdb = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
tcon = sqlite3.connect(tmpdb.name)
tcon.executescript("""
create table schedule(game_id, season, home_team_id, away_team_id, scheduled_tipoff);
create table team_game_summary(game_id, team_id, official_final_margin);
create table player_game_summary(
  game_id, team_id, player_id, participation_status, starter,
  official_minutes_seconds, official_personal_fouls, overtime_minutes,
  fourth_quarter_minutes, minutes_by_period, first_entry_clock_ms_by_period,
  official_points, official_rebounds, official_offensive_rebounds,
  official_assists, official_blocks, official_three_pointers_attempted
);
insert into schedule values
  ('tg1','2024-25','T','X','2024-11-01T00:00:00Z'),
  ('tg2','2024-25','T','Y','2024-11-03T00:00:00Z');
insert into team_game_summary values
  ('tg1','T',-2),('tg2','T',28);
insert into player_game_summary values
  ('tg1','T','p1','played',1,2040,2,0,8.0,'{"1":9,"2":8,"3":9,"4":8}','{"1":720000}',22,4,0,8,0,6),
  ('tg1','T','p2','played',0,960,1,0,4.0,'{"1":3,"2":5,"3":4,"4":4}','{"1":300000}',8,6,2,1,2,0),
  ('tg1','T','p3','inactive',0,0,0,0,0.0,null,null,0,0,0,0,0,0),
  ('tg2','T','p1','played',1,1920,5,3,6.0,'{"1":9,"2":8,"3":9,"4":6}','{"1":720000}',20,3,0,7,0,5),
  ('tg2','T','p2','dnp',0,0,0,0,0.0,null,null,0,0,0,0,0,0),
  ('tg2','T','p3','played',0,1200,2,0,10.0,'{"4":10}','{"4":600000}',10,4,1,2,0,3);
""")
tcon.commit()
tcon.close()
tgs = train_minutes.build_training_dataset(tmpdb.name)

# 1b. Game-grouped OOF folds keep both sides of every game in the same fold
six_sides = [
    {"gid": "gA", "tid": "T1"}, {"gid": "gA", "tid": "T2"},
    {"gid": "gB", "tid": "T3"}, {"gid": "gB", "tid": "T4"},
    {"gid": "gC", "tid": "T5"}, {"gid": "gC", "tid": "T6"},
]
folds_six = train_minutes.assign_game_folds(six_sides, n_folds=3)
assert folds_six[0] == folds_six[1]
assert folds_six[2] == folds_six[3]
assert folds_six[4] == folds_six[5]
assert len(set(folds_six)) == 3
for f_id in range(3):
    tr_g = {x["gid"] for x, f in zip(six_sides, folds_six) if f != f_id}
    va_g = {x["gid"] for x, f in zip(six_sides, folds_six) if f == f_id}
    assert tr_g.isdisjoint(va_g)

# 2. Clean April prior excludes post-March-15 tanking rows
priors = F.clean_prior_from_prev_season(
    [
        {"pid": "1", "tip": "2025-01-10T00:00:00Z", "status": "played", "played": True, "started": True, "minutes": 30.0, "q123": 22.0, "first_q": 1, "pts": 20, "reb": 4, "orb": 0, "ast": 7, "blk": 0, "tpa": 6},
        {"pid": "3", "tip": "2025-04-05T00:00:00Z", "status": "played", "played": True, "started": True, "minutes": 36.0, "q123": 26.0, "first_q": 1, "pts": 15, "reb": 3, "orb": 0, "ast": 4, "blk": 0, "tpa": 4},
    ],
    cutoff_iso="2025-03-16T00:00:00Z",
)

# 3. Rookie/two-way/career prior differentiation
p_tw = F.rookie_or_profile_prior("tw", None, {"two_way": 1, "pos": "G"})
p_lot = F.rookie_or_profile_prior("lot", None, {"two_way": 0, "draft_pick": 4, "undrafted": 0, "pos": "F"})

# 4. Positional teammate-absence redistribution: inactive guard lifts active guard more than active center
h_guard = [{"minutes": 34.0, "played": True, "was_inactive": False, "started": True, "ot": False, "foul_trouble": False, "blowout": False, "q123": 26.0, "q4": 8.0, "first_q": 1, "q1_s": 720.0, "margin": 4.0, "pts": 22.0, "reb": 3.0, "orb": 0.0, "ast": 8.0, "blk": 0.0, "tpa": 7.0}]
h_center = [{"minutes": 26.0, "played": True, "was_inactive": False, "started": True, "ot": False, "foul_trouble": False, "blowout": False, "q123": 20.0, "q4": 6.0, "first_q": 1, "q1_s": 720.0, "margin": 4.0, "pts": 12.0, "reb": 12.0, "orb": 4.0, "ast": 1.0, "blk": 2.5, "tpa": 0.0}]
f_g_act = F.build_player_feat(h_guard, 1.0, 2.0, False, None, {"pos": "G"}, {})
f_c_act = F.build_player_feat(h_center, 1.0, 2.0, False, None, {"pos": "C"}, {})
f_g_out = F.build_player_feat(h_guard, 0.0, 2.0, True, None, {"pos": "G"}, {})
F.add_team_context_v10([f_g_act, f_c_act, f_g_out])

# 5. Mock two-pass pretrained bundle (works with or without numpy)
cond8_idx = F.FEATS_P1.index("cond8")
class MockReg:
    def __init__(self, delta): self.delta = delta
    def predict(self, X):
        return [max(0.0, float(r[cond8_idx]) + self.delta) for r in X]
class MockClf:
    def __init__(self, p): self.p = p
    def predict_proba(self, X):
        return [[1.0 - self.p, self.p] for _ in X]

M.set_model_for_test({
    "version": 10,
    "feats_p1": list(F.FEATS_P1),
    "feats_p2": list(F.FEATS_P2),
    "qm1": {t: MockReg((t - 0.5) * 14.0) for t in F.TAUS},
    "clf1": MockClf(0.45),
    "qm2": {t: MockReg((t - 0.5) * 14.0) for t in F.TAUS},
    "clf2": MockClf(0.45),
})

q = lambda m, w: [max(0.0, m - 2*w), max(0.0, m - 1.5*w), max(0.0, m - w), m, m + w, m + 1.5*w, m + 2*w]
def player(pid, play, start, mins):
    return {"playerId": pid, "p_play": play, "p_start": start, "minutes": q(mins, 3.0),
            "points": q(10.0, 2.0), "rebounds": q(5.0, 1.0), "assists": q(3.0, 1.0), "fantasy_points": q(20.0, 4.0)}

ref = {"version": "forecast-v1", "gameId": "g3", "players": [
    player("1", 0.96, 0.90, 32.0),  # announced starter
    player("2", 0.95, 0.85, 30.0),  # announced starter
    player("3", 0.40, 0.00, 10.0),  # two-way low-p player
    player("4", 0.00, 0.00, 28.0),  # inactive
    player("5", 0.80, 0.50, 22.0),  # questionable starter (test starter lock & non-starter cap)
    player("6", 0.72, 0.00, 20.0),  # lottery rookie starter
]}

def make_history(n_games):
    out = []
    for idx in range(n_games):
        gid = "g1" if idx % 2 == 0 else "g2"
        out.append({"gameId": gid, "forecast": ref, "errors": [
            {"playerId": "1", "played": True, "started": True, "actual": {"minutes": 31.0}},
            {"playerId": "2", "played": True, "started": True, "actual": {"minutes": 29.0}},
            {"playerId": "3", "played": (idx % 3 == 0), "started": False, "actual": {"minutes": 8.0 if idx % 3 == 0 else 0.0}},
            {"playerId": "4", "played": False, "started": False, "actual": {"minutes": 0.0}},
            {"playerId": "5", "played": True, "started": False, "actual": {"minutes": 18.0}},
            {"playerId": "6", "played": True, "started": True, "actual": {"minutes": 24.0}},
        ]})
    return out

def make_ctx(n_games=2, spread=-4.0):
    return {
        "teamId": "T", "gameId": "g3", "tip": "2030-01-04T00:00:00.000Z",
        "spread": spread, "total": 222.0,
        "roster": [
            {"playerId": "1", "inactive": False},
            {"playerId": "2", "inactive": False},
            {"playerId": "3", "inactive": False},
            {"playerId": "4", "inactive": True},
            {"playerId": "5", "inactive": False},
            {"playerId": "6", "inactive": False},
        ],
        "reference": ref,
        "referenceHistory": make_history(n_games),
        "scores": [],
        "artifacts": {},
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

# Blowout spread test: starters shifted down on spread=-16.5 vs spread=-3.0
fc_close, _ = M.base_forecast(make_ctx(n_games=10, spread=-3.0))
fc_blow, _ = M.base_forecast(make_ctx(n_games=10, spread=-16.5))

# Early season (<8 games) -> K=3 calls, stateless (no writes!)
early_reply = json.dumps({
    "adjustments": [
        {"playerId": "1", "p_play": None, "median_minutes": 22.0, "confidence": "high", "reason": "Coach confirmed 22 min cap"},
        {"playerId": "3", "p_play": 0.10, "median_minutes": 6.0, "confidence": "low", "reason": "Hunch he might sit"},
    ],
    "summary": "Able capped."
})
early_res = run_game(make_ctx(n_games=2), [early_reply, early_reply, early_reply])
refused_early = run_game(make_ctx(n_games=2), [None])

# Established season (>=8 games) -> K=2 calls, settled-core deadband & low-p guard
est_reply = json.dumps({
    "adjustments": [
        {"playerId": "2", "p_play": None, "median_minutes": 30.8, "confidence": "low", "reason": "Tiny low-conf nudge"},
        {"playerId": "3", "p_play": 0.10, "median_minutes": None, "confidence": "low", "reason": "Low-conf drop on fringe player"},
        {"playerId": "6", "p_play": None, "median_minutes": 27.0, "confidence": "high", "reason": "Coach confirmed bigger role"},
    ],
    "summary": "Established check."
})
est_res = run_game(make_ctx(n_games=12), [est_reply, est_reply])
refused_est = run_game(make_ctx(n_games=12), [None])

# Zero-trust / wholly guard-rejected proposals must NOT rebalance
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
ctx_250 = {"roster": [{"playerId": p["playerId"], "inactive": False} for p in base_250_players]}
diag_250 = {"starters": {"1", "2", "3", "4", "5"}, "missed_streak": {}, "role_change": {}, "target_team_min": 241.5}
zero_fc, zero_chg = A.apply_adjs(ctx_250, base_250, [{"pid": "1", "p": 0.96, "med": 22.0, "conf": "ens", "max_conf": "high", "why": "cap"}], diag_250, mult=0.0, early=False)
rej_fc, rej_chg = A.apply_adjs(ctx_250, base_250, [
    {"pid": "1", "p": None, "med": 40.5, "conf": "ens", "max_conf": "low", "why": "jitter"},
    {"pid": "9", "p": 0.10, "med": None, "conf": "ens", "max_conf": "low", "why": "hunch"},
], diag_250, mult=1.0, early=False)

# Malformed replies preserve valid ML core (NOT reference!) and usable ensemble peers
diff_ref = json.loads(json.dumps(ref))
diff_ref["players"][5]["minutes"] = q(11.0, 3.0)
diff_ctx = make_ctx(n_games=12)
diff_ctx["reference"] = diff_ref
diff_base_res = run_game(diff_ctx, [None])
diff_bad_res = run_game(diff_ctx, [{"adjustments": 1}, "[1, 2, 3]"])
mixed_res = run_game(make_ctx(n_games=12), [{"adjustments": 1}, {"adjustments": [{"playerId": "6", "p_play": None, "median_minutes": 28.0, "confidence": "high", "reason": "Bigger role"}]}])

# Tools cutoff check
news_out = tool_news.run(make_ctx(2), {"query": "Able limit", "days": 10})
log_out = tool_log.run(make_ctx(2), {"playerId": "1", "games": 10})

print(json.dumps({
    "n_tgs": len(tgs),
    "n_feats_p1": len(F.FEATS_P1),
    "n_feats_p2": len(F.FEATS_P2),
    "tg2_has_all_p1": all(k in tgs[1]["fdicts"][0] for k in F.FEATS_P1),
    "priors_keys": sorted(priors.keys()),
    "p_tw_mean": p_tw["mean"],
    "p_lot_mean": p_lot["mean"],
    "pos_miss_guard": f_g_act["miss_pos_min"],
    "pos_miss_center": f_c_act["miss_pos_min"],
    "close_p1_m": fc_close["players"][0]["minutes"][3],
    "blow_p1_m": fc_blow["players"][0]["minutes"][3],
    "close_p3_m": fc_close["players"][2]["minutes"][3],
    "blow_p3_m": fc_blow["players"][2]["minutes"][3],
    "early": early_res,
    "refused_early": refused_early,
    "est": est_res,
    "refused_est": refused_est,
    "zero_equal": zero_fc == base_250,
    "zero_chg": len(zero_chg),
    "rej_equal": rej_fc == base_250,
    "rej_chg": len(rej_chg),
    "diff_base_res": diff_base_res,
    "diff_bad_res": diff_bad_res,
    "mixed_res": mixed_res,
    "news": news_out,
    "log": log_out,
}))
`;

test("the minutes-v10 system assembles into a valid stateless package", () => {
  const { pkg } = systemPackage(dir);
  assert.equal(pkg.version, "game-loop-v1");
  assert.equal(pkg.entry, "main.py");
  assert.deepEqual(pkg.training, ["train_minutes.py"]);
  assert.deepEqual(pkg.artifacts, {});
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

test("the minutes-v10 package passes the automated leakage scanner", () => {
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
  "the minutes-v10 training pipeline, two-pass ML core, priors, blowout shift, guards and tools work end to end",
  { skip: !python && "python3 is not installed" },
  () => {
    const work = mkdtempSync(join(tmpdir(), "minutes-v10-"));
    writeFileSync(join(work, "nba_data.py"), fakeData);
    writeFileSync(join(work, "driver.py"), driver);
    const ran = spawnSync("python3", [join(work, "driver.py"), dir, work], {
      encoding: "utf8",
    });
    assert.equal(ran.status, 0, ran.stderr);
    const out = JSON.parse(ran.stdout);
    const findP = (res: any, id: string) =>
      res.finish.forecast.players.find((p: any) => p.playerId === id);

    // 1. Training builder & feature dimensionality
    assert.equal(out.n_tgs, 2);
    assert.equal(out.n_feats_p1, 81);
    assert.equal(out.n_feats_p2, 90);
    assert.equal(out.tg2_has_all_p1, true);

    // 2. Clean prior excludes post-March-15 tanking rows ("3")
    assert.deepEqual(out.priors_keys, ["1"]);

    // 3. Two-way vs lottery rookie prior differentiation
    assert.ok(out.p_tw_mean <= 6.0);
    assert.ok(out.p_lot_mean >= 24.0);

    // 4. Positional teammate-absence redistribution favors matching position
    assert.ok(out.pos_miss_guard > out.pos_miss_center + 15.0);

    // 5. Starter-only Vegas blowout shift lowers starters on -16.5 spread vs -3.0
    assert.ok(out.blow_p1_m < out.close_p1_m - 0.8);
    assert.ok(out.blow_p3_m >= out.close_p3_m - 0.1);

    // 6. Early season (<8 games): K=3, stateless (no writes), cap applied, low-p guard holds
    assert.equal(out.early.valid, true);
    assert.equal(out.early.calls, 3);
    assert.equal(out.early.first_input.tonight.season_phase, "EARLY");
    assert.equal(out.early.finish.writes, undefined);
    const earlyAble = findP(out.early, "1");
    const baseEarlyAble = findP(out.refused_early, "1");
    assert.ok(earlyAble.minutes[3] < baseEarlyAble.minutes[3] - 4.0);
    assert.ok(
      findP(out.early, "3").p_play >=
        findP(out.refused_early, "3").p_play - 1e-6,
    );
    assert.equal(findP(out.early, "4").p_play, 0);
    // Briefing includes TWO_WAY tag and stint summary
    assert.ok(out.early.first_input.players.includes("TWO_WAY"));
    assert.ok(out.early.first_input.players.includes("q123="));

    // 7. Established season (>=8 games): K=2, settled-core deadband & low-p guard
    assert.equal(out.est.valid, true);
    assert.equal(out.est.calls, 2);
    assert.equal(out.est.first_input.tonight.season_phase, "ESTABLISHED");
    assert.equal(out.est.finish.writes, undefined);
    assert.ok(
      findP(out.est, "6").minutes[3] >
        findP(out.refused_est, "6").minutes[3] + 2.0,
    );

    // 8. Zero-trust & wholly guard-rejected proposals do NOT rebalance
    assert.equal(out.zero_equal, true);
    assert.equal(out.zero_chg, 0);
    assert.equal(out.rej_equal, true);
    assert.equal(out.rej_chg, 0);

    // 9. Malformed replies preserve valid ML core (NOT reference) and usable ensemble peers
    assert.equal(out.diff_bad_res.valid, true);
    assert.deepEqual(
      out.diff_bad_res.finish.forecast,
      out.diff_base_res.finish.forecast,
    );
    assert.notEqual(findP(out.diff_bad_res, "6").minutes[3], 11.0);
    assert.equal(out.mixed_res.valid, true);
    assert.ok(
      findP(out.mixed_res, "6").minutes[3] >
        findP(out.refused_est, "6").minutes[3] + 2.0,
    );

    // 10. Tools respect strict tipoff cutoff
    assert.equal(out.news.posts_newest_first.length, 1);
    assert.equal(out.news.coach_media_snippets.length, 1);
    assert.ok(!JSON.stringify(out.news).includes("Future"));
    assert.equal(out.log.games_oldest_first.length, 2);
  },
);
