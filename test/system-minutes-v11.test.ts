import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { systemPackage } from "../scripts/system-request.js";
import { scanner, type Identity } from "../src/evaluation/review/scan.js";

const dir = resolve("systems/minutes-v11");
const python = spawnSync("python3", ["--version"]).status === 0;

const fakeData = `
import json, sqlite3

def session():
    con = sqlite3.connect(":memory:")
    con.executescript("""
    create table player_reference(
      player_id, full_name, listed_position, height_cm, weight_kg, two_way,
      draft_overall_pick, undrafted, completed_nba_seasons, age_at_cutoff,
      career_games_played, career_games_started, career_minutes_per_game,
      career_minutes, career_points_per_36, career_rebounds_per_36,
      career_assists_per_36, career_steals_per_36, career_blocks_per_36,
      career_turnovers_per_36, career_three_pointers_made_per_36,
      career_field_goals_attempted_per_36, career_free_throws_attempted_per_36
    );
    insert into player_reference values
      ('1','Al Able','G',191,86,0,12,0,5,27,320,280,31.5,9500,24.0,5.0,8.0,1.5,0.4,2.8,2.8,18.0,5.5),
      ('2','Bo Baker','F',203,102,0,28,0,3,24,180,120,28.0,4500,17.0,7.5,3.5,1.1,0.9,1.8,2.0,13.5,3.2),
      ('3','Cy Cole','G',193,88,1,null,1,1,22,12,0,6.0,72,11.0,3.5,3.0,0.9,0.2,1.5,1.2,10.0,2.0),
      ('4','Dan Dean','G',190,85,0,4,0,7,29,450,430,33.0,14000,26.0,4.5,7.0,1.4,0.3,3.0,3.0,19.5,6.0),
      ('5','Ed Ellis','C',213,115,0,45,0,2,23,90,10,16.5,1485,14.0,12.5,2.0,0.8,2.4,1.6,0.2,10.0,3.5),
      ('6','Fay Fox','F',201,98,0,6,0,0,19,0,0,null,0,null,null,null,null,null,null,null,null,null);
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
      ('g3','T','Ellis, Ed','Questionable','Hamstring','2030-01-03T20:00:00Z','5'),
      ('g3','T','Able, Al','Available','Knee','2030-01-03T20:00:00Z','1');
    create table lineups(id, available_at, team_id, game_id, startingLineup, starterIds);
    insert into lineups values ('l1','2030-01-03T23:30:00Z','T','g3','["Al Able","Bo Baker","Fay Fox","Ed Ellis"]','["1","2","6","5"]');
    create table posts(id, available_at, team_id, game_id, text);
    insert into posts values
      ('p1','2030-01-03T18:00:00Z','T',null,'Coach said Al Able is on a 22 minute limit tonight');
    create table transcripts(id, available_at, team_id, game_id, readable, text);
    """)
    return con

def query(sql, params=()):
    s = sql.lower()
    if "player_game_summary" in s:
        mbp_st = json.dumps({"1": 9.0, "2": 7.0, "3": 8.0, "4": 8.0})
        fec_st = json.dumps({"1": 720000})
        rows = [
            {"game_id": "g0", "season": "2024-25", "team_id": "T", "opponent_team_id": "X", "player_id": "1", "participation_status": "played", "starter": 1, "official_minutes_seconds": 1920, "official_personal_fouls": 2, "overtime_minutes": 0, "fourth_quarter_minutes": 8.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 22, "official_field_goals_attempted": 16, "official_three_pointers_made": 3, "official_three_pointers_attempted": 6, "official_free_throws_attempted": 5, "official_rebounds": 5, "official_offensive_rebounds": 1, "official_assists": 10, "official_steals": 2, "official_blocks": 0, "official_turnovers": 2, "team_margin": 8},
            {"game_id": "g1", "season": "2025-26", "team_id": "T", "opponent_team_id": "X", "player_id": "1", "participation_status": "played", "starter": 1, "official_minutes_seconds": 1920, "official_personal_fouls": 2, "overtime_minutes": 0, "fourth_quarter_minutes": 8.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 24, "official_field_goals_attempted": 17, "official_three_pointers_made": 3, "official_three_pointers_attempted": 7, "official_free_throws_attempted": 6, "official_rebounds": 4, "official_offensive_rebounds": 0, "official_assists": 9, "official_steals": 1, "official_blocks": 0, "official_turnovers": 3, "team_margin": 10},
            {"game_id": "g2", "season": "2025-26", "team_id": "T", "opponent_team_id": "Y", "player_id": "2", "participation_status": "played", "starter": 1, "official_minutes_seconds": 1860, "official_personal_fouls": 3, "overtime_minutes": 0, "fourth_quarter_minutes": 7.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 16, "official_field_goals_attempted": 12, "official_three_pointers_made": 2, "official_three_pointers_attempted": 5, "official_free_throws_attempted": 3, "official_rebounds": 7, "official_offensive_rebounds": 1, "official_assists": 3, "official_steals": 1, "official_blocks": 1, "official_turnovers": 2, "team_margin": -12},
            {"game_id": "g1", "season": "2025-26", "team_id": "X", "opponent_team_id": "Z", "player_id": "99", "participation_status": "played", "starter": 1, "official_minutes_seconds": 1800, "official_personal_fouls": 2, "overtime_minutes": 0, "fourth_quarter_minutes": 7.0, "minutes_by_period": mbp_st, "first_entry_clock_ms_by_period": fec_st, "official_points": 18, "official_field_goals_attempted": 14, "official_three_pointers_made": 2, "official_three_pointers_attempted": 5, "official_free_throws_attempted": 4, "official_rebounds": 6, "official_offensive_rebounds": 1, "official_assists": 5, "official_steals": 1, "official_blocks": 1, "official_turnovers": 2, "team_margin": 4},
        ]
        return rows
    if "team_game_summary" in s:
        return [
            {"game_id": "g1", "season": "2025-26", "team_id": "T", "opponent_team_id": "X", "official_points": 118, "official_field_goals_made": 44, "official_field_goals_attempted": 88, "official_free_throws_attempted": 24, "official_three_pointers_made": 15, "official_offensive_rebounds": 10, "official_rebounds": 45, "official_assists": 28, "official_steals": 9, "official_blocks": 5, "official_turnovers": 13},
            {"game_id": "g1", "season": "2025-26", "team_id": "X", "opponent_team_id": "T", "official_points": 108, "official_field_goals_made": 40, "official_field_goals_attempted": 86, "official_free_throws_attempted": 20, "official_three_pointers_made": 12, "official_offensive_rebounds": 9, "official_rebounds": 41, "official_assists": 24, "official_steals": 7, "official_blocks": 4, "official_turnovers": 15},
            {"game_id": "g1", "season": "2025-26", "team_id": "Z", "opponent_team_id": "X", "official_points": 112, "official_field_goals_made": 41, "official_field_goals_attempted": 87, "official_free_throws_attempted": 21, "official_three_pointers_made": 13, "official_offensive_rebounds": 10, "official_rebounds": 43, "official_assists": 25, "official_steals": 8, "official_blocks": 5, "official_turnovers": 14},
        ]
    return []
`;

const driver = `
import json, sqlite3, sys, tempfile
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import prod_features as PF
import train_minutes as TM
import train_production as TP
import prod_model as PM
import model as M
import main

# 0. Game-grouped OOF folds in train_minutes keep both sides of every game together
six_sides = [
    {"gid": "gA", "tid": "T1"}, {"gid": "gA", "tid": "T2"},
    {"gid": "gB", "tid": "T3"}, {"gid": "gB", "tid": "T4"},
    {"gid": "gC", "tid": "T5"}, {"gid": "gC", "tid": "T6"},
]
folds_six = TM.assign_game_folds(six_sides, n_folds=3)
assert folds_six[0] == folds_six[1] and folds_six[2] == folds_six[3] and folds_six[4] == folds_six[5]
assert len(set(folds_six)) == 3

# 1. Exact DraftKings scoring parity (regular, DD, TD)
tot_reg, base_reg, bon_reg, dd_reg, td_reg = PF.dk_score(18, 2, 5, 4, 1, 1, 2)
assert abs(tot_reg - (18 + 1 + 6.25 + 6 + 4 - 1)) < 1e-9 and bon_reg == 0.0
tot_dd, _, bon_dd, dd_dd, td_dd = PF.dk_score(20, 2, 11, 5, 1, 0, 2)
assert abs(bon_dd - 1.5) < 1e-9 and dd_dd == 1 and td_dd == 0
tot_td, _, bon_td, dd_td, td_td = PF.dk_score(25, 3, 12, 10, 2, 1, 3)
assert abs(bon_td - 4.5) < 1e-9 and dd_td == 1 and td_td == 1

# 2. train_production.build_training_dataset on synthetic 2024-25 SQLite
tmpdb = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
tcon = sqlite3.connect(tmpdb.name)
tcon.executescript("""
create table schedule(game_id, season, home_team_id, away_team_id, scheduled_tipoff);
create table team_game_summary(
  game_id, team_id, opponent_team_id, official_points, official_field_goals_made,
  official_field_goals_attempted, official_free_throws_attempted, official_three_pointers_made,
  official_offensive_rebounds, official_rebounds, official_assists, official_steals,
  official_blocks, official_turnovers
);
create table player_game_summary(
  game_id, team_id, opponent_team_id, player_id, participation_status, starter,
  official_minutes_seconds, official_points, official_field_goals_made,
  official_field_goals_attempted, official_three_pointers_made, official_three_pointers_attempted,
  official_free_throws_made, official_free_throws_attempted, official_offensive_rebounds,
  official_rebounds, official_assists, official_steals, official_blocks, official_turnovers
);
insert into schedule values
  ('tg1','2024-25','T','X','2024-11-01T00:00:00Z'),
  ('tg2','2024-25','T','Y','2024-11-03T00:00:00Z');
insert into team_game_summary values
  ('tg1','T','X',118,43,88,22,14,10,45,27,8,5,13),
  ('tg1','X','T',110,40,86,20,12,9,42,24,7,4,15),
  ('tg2','T','Y',122,45,90,24,16,11,46,29,9,6,12),
  ('tg2','Y','T',105,38,85,18,10,8,40,22,6,4,16);
insert into player_game_summary values
  ('tg1','T','X','p1','played',1,2040,24,9,17,3,7,3,4,1,5,10,2,0,3),
  ('tg1','T','X','p2','played',0,960,8,3,7,1,3,1,2,2,6,1,0,2,1),
  ('tg1','T','X','p3','inactive',0,0,0,0,0,0,0,0,0,0,0,0,0,0,0),
  ('tg1','X','T','px1','played',1,1920,20,8,16,2,6,2,2,1,4,6,1,0,2),
  ('tg2','T','Y','p1','played',1,1920,22,8,15,3,6,3,3,0,4,8,1,1,2),
  ('tg2','T','Y','p2','played',1,1680,14,5,11,2,5,2,2,1,7,3,1,1,1),
  ('tg2','T','Y','p3','inactive',0,0,0,0,0,0,0,0,0,0,0,0,0,0,0),
  ('tg2','Y','T','py1','played',1,1800,18,7,15,2,5,2,3,1,5,5,1,0,2);
""")
tcon.commit()
tcon.close()
rows = TP.build_training_dataset(tmpdb.name)
assert len(rows) == 6
assert len(PF.PROD_FEATS) == 82
assert all(k in rows[-1]["f"] for k in PF.PROD_FEATS)
# Verify DD bonus recorded on tg1 p1 (24 pts, 10 ast)
p1_tg1 = [r for r in rows if r["gid"] == "tg1" and r["y_pts"] == 24][0]
assert abs(p1_tg1["y_bonus"] - 1.5) < 1e-9

# 3. Quantile convolution calibration check (high FP, low-count nonnegative, and exact zero)
mq = [22.0, 25.0, 29.0, 33.0, 36.0, 39.0, 41.0]
zg = {b: [-1.4, -1.0, -0.7, -0.4, -0.15, 0.0, 0.2, 0.45, 0.75, 1.1, 1.6] for b in ("b0","b1","b2","b3")}
qs = PF.convolve_quantiles(mq, 42.0, 32.5, zg, 6.0, True)
assert len(qs) == 7 and all(qs[i] <= qs[i+1] for i in range(6))
assert abs(PF.dist_mean(qs, True) - 42.0) < 1e-6

mq_low = [1.0, 2.0, 3.0, 4.0, 6.0, 8.0, 10.0]
for target in (0.05, 0.2, 0.5, 2.0, 12.0):
    q_low = PF.convolve_quantiles(mq_low, target, 4.0, zg, 1.5, False)
    assert len(q_low) == 7 and all(q >= 0.0 for q in q_low)
    assert all(q_low[i] <= q_low[i+1] for i in range(6))
    assert abs(PF.dist_mean(q_low, False) - target) < 1e-6, (target, q_low, PF.dist_mean(q_low, False))

q_zero = PF.convolve_quantiles(mq_low, 0.0, 4.0, zg, 1.5, False)
assert q_zero == [0.0] * 7 and PF.dist_mean(q_zero, False) == 0.0
q_neg = PF.convolve_quantiles(mq_low, -0.5, 4.0, zg, 1.5, False)
assert q_neg == [0.0] * 7

for target_fp in (-2.0, 0.0, 1.5):
    q_fp = PF.convolve_quantiles(mq_low, target_fp, 4.0, zg, 6.0, True)
    assert all(q >= -10.0 for q in q_fp) and all(q_fp[i] <= q_fp[i+1] for i in range(6))
    assert abs(PF.dist_mean(q_fp, True) - target_fp) < 1e-6

# 3b. Opponent positional DvP parity between training and runtime + invariance to forecast roster
dvpdb = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
dcon = sqlite3.connect(dvpdb.name)
dcon.executescript("""
create table schedule(game_id, season, home_team_id, away_team_id, scheduled_tipoff);
create table team_game_summary(
  game_id, season, team_id, opponent_team_id, official_points, official_field_goals_made,
  official_field_goals_attempted, official_free_throws_attempted, official_three_pointers_made,
  official_offensive_rebounds, official_rebounds, official_assists, official_steals,
  official_blocks, official_turnovers
);
create table player_game_summary(
  game_id, season, team_id, opponent_team_id, player_id, participation_status, starter,
  official_minutes_seconds, official_points, official_field_goals_made,
  official_field_goals_attempted, official_three_pointers_made, official_three_pointers_attempted,
  official_free_throws_made, official_free_throws_attempted, official_offensive_rebounds,
  official_rebounds, official_assists, official_steals, official_blocks, official_turnovers
);
insert into schedule values
  ('dg1','2025-26','O','A','2025-11-01T00:00:00Z'),
  ('dg2','2025-26','A','B','2025-11-03T00:00:00Z'),
  ('dg3','2025-26','O','A','2025-11-05T00:00:00Z'),
  ('dg4','2025-26','T','O','2025-11-07T00:00:00Z');
insert into team_game_summary values
  ('dg1','2025-26','O','A',105,38,85,20,12,9,42,24,7,4,14),
  ('dg1','2025-26','A','O',112,41,88,22,14,10,44,27,8,5,13),
  ('dg2','2025-26','A','B',115,42,88,22,15,10,45,28,8,5,13),
  ('dg2','2025-26','B','A',108,40,86,20,12,9,41,24,7,4,15),
  ('dg3','2025-26','O','A',104,38,84,19,11,9,41,23,7,4,15),
  ('dg3','2025-26','A','O',116,43,89,23,15,10,45,29,9,5,12),
  ('dg4','2025-26','T','O',110,40,86,20,13,9,43,25,8,5,14),
  ('dg4','2025-26','O','T',107,39,85,20,12,9,42,24,7,4,14);
insert into player_game_summary values
  ('dg1','2025-26','A','O','x','played',1,1800,20,7,15,4,8,2,2,0,2,12,2,0,2),
  ('dg1','2025-26','O','A','o1','played',1,1800,16,6,14,2,5,2,2,1,5,4,1,0,2),
  ('dg2','2025-26','A','B','x','played',1,1800,22,8,16,4,9,2,2,0,2,12,2,0,2),
  ('dg2','2025-26','B','A','b1','played',1,1800,15,6,13,1,4,2,2,2,8,2,1,1,2),
  ('dg3','2025-26','A','O','x','played',1,1800,24,9,17,4,9,2,2,0,2,12,2,0,2),
  ('dg3','2025-26','O','A','o1','played',1,1800,14,5,13,2,5,2,2,1,5,4,1,0,2),
  ('dg4','2025-26','T','O','t1','played',1,1800,18,7,14,2,5,2,2,1,4,6,1,0,2),
  ('dg4','2025-26','O','T','o1','played',1,1800,15,6,13,2,5,1,2,1,5,4,1,0,2);
""")
dcon.commit()

class SqliteNbaData:
    def __init__(self, con):
        self.con = con
    def query(self, sql, params=()):
        cur = self.con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

sql_nba = SqliteNbaData(dcon)
tips_d = {
    "dg1": "2025-11-01T00:00:00Z",
    "dg2": "2025-11-03T00:00:00Z",
    "dg3": "2025-11-05T00:00:00Z",
    "dg4": "2025-11-07T00:00:00Z",
}
_, _, _, _, th_a, dvp_a = PM._load_prod_histories(
    sql_nba, ["t1"], "T", "O", tips_d, "2025-26", "2024-25", "2025-11-07T00:00:00Z", {}
)
_, _, _, _, th_b, dvp_b = PM._load_prod_histories(
    sql_nba, ["t1", "x"], "T", "O", tips_d, "2025-26", "2024-25", "2025-11-07T00:00:00Z", {}
)
# Invariance to tonight's forecast roster
assert dvp_a["O"] == dvp_b["O"], (dvp_a["O"], dvp_b["O"])
assert len(dvp_a["O"]) == 2
# dg1 uses pre-game accumulator (0 min -> default 0.25 guard weight -> 7.5 guard min)
assert abs(dvp_a["O"][0][1] - 7.5) < 1e-9, dvp_a["O"][0]
# dg3 uses x's chronological 60 min of prior guard history (> 25 guard min) even when x is not on T's roster
assert dvp_a["O"][1][1] > 25.0, dvp_a["O"][1]

# Exact parity of opp_dvp_pos with train_production.build_training_dataset on the same SQLite DB
dcon.close()
dvp_train_rows = TP.build_training_dataset(dvpdb.name)
t1_dg4 = [r for r in dvp_train_rows if r["gid"] == "dg4" and r["y_pts"] == 18][0]
pv_t1 = PF.pos_vec_from_acc(PF.init_acc(), None)
rt_env = PF.team_env_summary(th_a["T"], th_a["O"], dvp_a["O"], pv_t1)
assert abs(t1_dg4["f"]["opp_dvp_pos"] - rt_env["opp_dvp_pos"]) < 1e-12, (
    t1_dg4["f"]["opp_dvp_pos"], rt_env["opp_dvp_pos"]
)

# 4. Runtime prod_model.apply_production + main.run end-to-end with mock bundle
class MockScaler:
    def transform(self, X): return X
class MockConst:
    def __init__(self, val): self.val = val
    def predict(self, X): return [self.val for _ in X]

mock_prod = {
    "version": 11,
    "feats": list(PF.PROD_FEATS),
    "bonus_feats": list(PF.BONUS_FEATS),
    "scaler": MockScaler(),
    "direct": {"rg": MockConst(0.05), "h3": MockConst(0.05), "h4": MockConst(0.05)},
    "comp": {c: (pk, dw, MockConst(0.02), MockConst(0.02) if c in ("pts","reb","ast") else None) for c, pk, dw in PF.COMP_SPECS},
    "bonus": MockConst(0.4),
    "z_grids": {"fp": zg, "pts": zg, "reb": zg, "ast": zg},
}
PM.set_model_for_test(mock_prod)
M.set_model_for_test(None)

def mk_p(pid, pp, ps, m):
    return {
        "playerId": pid, "p_play": pp, "p_start": ps,
        "minutes": [max(0.0, m + d) for d in (-9,-6,-3,0,3,6,9)],
        "points": [max(0.0, 0.35*m + d) for d in (-4,-3,-1.5,0,2,4,6)],
        "rebounds": [max(0.0, 0.15*m + d) for d in (-2,-1.5,-1,0,1,2,3)],
        "assists": [max(0.0, 0.10*m + d) for d in (-1.5,-1,-0.5,0,1,2,3)],
        "fantasy_points": [max(-5.0, 0.80*m + d) for d in (-8,-6,-3,0,4,8,11)],
    }

ref = {
    "version": "forecast-v1", "gameId": "g3",
    "players": [
        mk_p("1", 0.96, 0.95, 32.0),
        mk_p("2", 0.95, 0.90, 30.0),
        mk_p("3", 0.25, 0.0, 8.0),
        mk_p("4", 0.0, 0.0, 0.0),
        mk_p("5", 0.85, 0.70, 22.0),
        mk_p("6", 0.80, 0.30, 20.0),
    ],
}
ctx = {
    "gameId": "g3", "teamId": "T", "tip": "2030-01-04T00:00:00.000Z",
    "spread": -4.0, "total": 228.0,
    "roster": [
        {"playerId": "1", "inactive": False},
        {"playerId": "2", "inactive": False},
        {"playerId": "3", "inactive": False},
        {"playerId": "4", "inactive": True},
        {"playerId": "5", "inactive": False},
        {"playerId": "6", "inactive": False},
    ],
    "reference": ref,
}

fc_base, _ = M.base_forecast(ctx)
assert M.valid_forecast(fc_base, [r["playerId"] for r in ctx["roster"]])
p1_ref_fp = PF.dist_mean(ref["players"][0]["fantasy_points"], True)
p1_v11_fp = PF.dist_mean(fc_base["players"][0]["fantasy_points"], True)
# Al Able has strong ~1.35+ FP/min history + 0.05 mock bump -> should be well above naive 0.80*32 = 25.6!
assert p1_v11_fp > p1_ref_fp + 10.0

# End-to-end main.run with Opus capping Al Able to 22 min -> prod_model re-runs & lowers FP cleanly!
step = main.run(ctx, None)
assert step["type"] == "agent"
reply = {"ok": True, "value": json.dumps({"adjustments": [{"playerId": "1", "p_play": None, "median_minutes": 22.0, "confidence": "high", "reason": "Coach confirmed 22 min cap"}], "summary": "Able capped."})}
while step["type"] == "agent":
    step = main.run(ctx, {"state": step["state"], "reply": reply})
assert step["type"] == "finish"
assert M.valid_forecast(step["forecast"], [r["playerId"] for r in ctx["roster"]])
p1_post_fp = PF.dist_mean(step["forecast"]["players"][0]["fantasy_points"], True)
assert p1_post_fp < p1_v11_fp - 8.0

# Graceful fallback when prod model is None
PM.set_model_for_test(None)
fc_fb, _ = M.base_forecast(ctx)
assert M.valid_forecast(fc_fb, [r["playerId"] for r in ctx["roster"]])

print(json.dumps({
    "ok": True,
    "n_rows": len(rows),
    "p1_ref_fp": round(p1_ref_fp, 2),
    "p1_v11_fp": round(p1_v11_fp, 2),
    "p1_post_fp": round(p1_post_fp, 2),
}))
`;

test("minutes-v11 package is valid and passes leakage scanner with zero findings", () => {
  const { pkg } = systemPackage(dir);
  assert.equal(pkg.version, "game-loop-v1");
  assert.deepEqual(pkg.training, ["train_minutes.py", "train_production.py"]);
  assert.deepEqual(pkg.artifacts, {});
  assert.deepEqual(Object.keys(pkg.agents), ["analyst"]);
  assert.equal(pkg.agents.analyst.model, "claude-opus-4-6");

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
  const findings = scanner(identities, teams)(pkg);
  assert.deepEqual(findings, []);
});

test(
  "minutes-v11 production features, training builder, quantile convolution, and runtime pipeline",
  { skip: !python },
  () => {
    const tmp = mkdtempSync(join(tmpdir(), "minutes-v11-"));
    writeFileSync(join(tmp, "nba_data.py"), fakeData);
    const ran = spawnSync("python3", ["-c", driver, dir, tmp], {
      encoding: "utf8",
    });
    assert.equal(ran.status, 0, ran.stderr || ran.stdout);
    const out = JSON.parse(ran.stdout);
    assert.equal(out.ok, true);
    assert.equal(out.n_rows, 6);
    assert.ok(out.p1_v11_fp > out.p1_ref_fp + 10.0);
    assert.ok(out.p1_post_fp < out.p1_v11_fp - 8.0);
  },
);
