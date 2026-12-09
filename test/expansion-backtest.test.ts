import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { teamIds, type Team } from "../src/data/teams.js";
import { releaseTime } from "../src/env/visibility.js";
import { defaultProfile, type TeamGame } from "../src/game-loop/replay.js";
import { presetConfig } from "../src/harness/presets.js";
import type { Forecast, Range } from "../src/projection/forecast.js";
import { scoreGame } from "../src/projection/scoring.js";
import type { RunConfig } from "../src/runner/config.js";
import { RecordStore } from "../src/runner/record.js";
import {
  checkReusableRun,
  scoreExpansionRuns,
  type ExpectedRunIdentity,
  type TrainedModelDigest,
} from "../scripts/expansion-backtest.js";
import { systemPackage } from "../scripts/system-request.js";
import { parseCrosscheckArgs } from "../scripts/roster-crosscheck-input.js";

const SANDBOX_A = "sandbox@sha256:" + "a".repeat(64);
const SANDBOX_B = "sandbox@sha256:" + "b".repeat(64);
const PROJECTION_A = "projection@sha256:" + "1".repeat(64);

const MODEL_A: Record<string, TrainedModelDigest> = {
  "train.py": { format: "binary", sha256: "c".repeat(64), bytes: 1024 },
};
const MODEL_B: Record<string, TrainedModelDigest> = {
  "train.py": { format: "binary", sha256: "d".repeat(64), bytes: 1024 },
};

function makeSystemDir(root: string, name: string, mainBody: string): string {
  const dir = join(root, name);
  mkdirSync(dir, { recursive: true });
  writeFileSync(
    join(dir, "package.json"),
    JSON.stringify({
      version: "game-loop-v1",
      entry: "main.py",
      training: [],
      agents: {},
      artifacts: {},
      hypothesis: `fixture ${name}`,
    }),
  );
  writeFileSync(join(dir, "main.py"), mainBody);
  return dir;
}

function makeConfig(overrides?: {
  sandboxImage?: string;
  projectionImage?: string;
  evidencePin?: string;
}): RunConfig {
  const config = presetConfig({
    harness: "pi",
    runId: "expansion-backtest",
    replicateId: "v5",
    purpose: "scored",
    memory: {
      version: "forecast-memory-v1",
      horizon: "stateless",
      revision: "editable",
      process: "voluntary",
    },
    dataSources: [
      {
        source: "pbp-2025-26",
        release: "2026-04-14",
        manifest_sha256: overrides?.evidencePin ?? "e".repeat(64),
      },
    ],
  });
  config.profile.capabilities.enabled.push("code_execution");
  config.harness.sandboxImage = overrides?.sandboxImage ?? SANDBOX_A;
  config.harness.projectionImage = overrides?.projectionImage ?? PROJECTION_A;
  return config;
}

function makeForecast(g: TeamGame, val: number): Forecast {
  const range: Range = [val, val, val, val, val, val, val];
  return {
    version: "forecast-v1",
    gameId: g.gameId,
    players: [
      {
        playerId: "p1",
        p_play: 1,
        p_start: 1,
        minutes: range,
        fantasy_points: range,
        points: range,
        rebounds: range,
        assists: range,
      },
    ],
  };
}

function makeTeamGame(team: Team, gameId: string, tip: string): TeamGame {
  return { teamId: teamIds[team], gameId, tip };
}

function writeRunRecord(options: {
  root: string;
  systemDir: string;
  games: TeamGame[];
  config: RunConfig;
  trainedModels?: Record<string, TrainedModelDigest>;
  agentsOff?: boolean;
  clearArtifacts?: boolean;
  development?: boolean;
  complete?: boolean;
  predVal?: number;
}) {
  const { pkg, hash } = systemPackage(options.systemDir);
  const record = new RecordStore(options.root, {
    schemaVersion: "game-loop-v1",
    development: options.development ?? false,
    packageHash: hash,
    trainedModels: options.trainedModels ?? MODEL_A,
    package: pkg,
    config: options.config,
    profile: defaultProfile,
    games: options.games,
    agentsOff: !!options.agentsOff,
    clearArtifacts: !!options.clearArtifacts,
  });
  try {
    const roster = [{ playerId: "p1", inactive: false }];
    for (const g of options.games) {
      const scope = JSON.stringify([g.teamId, g.gameId]);
      const pred = makeForecast(g, options.predVal ?? 24);
      const ref = makeForecast(g, 20);
      const outcome = {
        ...g,
        release: releaseTime(g.tip),
        season: "2025-26",
        boston: false,
        players: [
          {
            teamId: g.teamId,
            playerId: "p1",
            inactive: false,
            played: true,
            starter: true,
            minutes: 25,
            fantasy_points: 25,
            points: 15,
            rebounds: 5,
            assists: 5,
          },
        ],
      };
      const score = scoreGame(
        { ...g, roster },
        pred,
        ref,
        outcome,
        { costUsd: 0.1, wallClockMs: 10 },
        g.teamId,
      );
      record.append("team_game", scope, {
        pre: { ...g, roster },
        reference: ref,
        frozen: pred,
        costUsd: 0.1,
        unresolvedUsd: 0,
        wallClockMs: 10,
      });
      record.append("game_score", scope, score);
    }
    if (options.complete !== false) {
      record.append("replay_end", "run", { games: options.games.length });
    }
  } finally {
    record.close();
  }
}

test("checkReusableRun accepts matching completed runs and rejects changed identity", (t) => {
  const tmp = mkdtempSync(join(tmpdir(), "exp-backtest-reuse-"));
  t.after(() => rmSync(tmp, { recursive: true, force: true }));

  const sysA = makeSystemDir(
    tmp,
    "sys-a",
    "def run(ctx, arg):\n  return dict(type='finish', forecast=ctx['reference'])\n",
  );
  const sysB = makeSystemDir(
    tmp,
    "sys-b",
    "def run(ctx, arg):\n  # changed\n  return dict(type='finish', forecast=ctx['reference'])\n",
  );
  const hashA = systemPackage(sysA).hash;
  const hashB = systemPackage(sysB).hash;
  const configA = makeConfig();
  const gamesA = [makeTeamGame("LAL", "0022500001", "2025-10-22T02:00:00Z")];

  const baseExpected: ExpectedRunIdentity = {
    packageHash: hashA,
    trainedModels: MODEL_A,
    config: configA,
    profile: defaultProfile,
    games: gamesA,
    development: false,
    agentsOff: false,
    clearArtifacts: false,
  };

  // Missing directory -> not complete (false)
  const missingRoot = join(tmp, "out", "nominated", "LAL");
  assert.equal(
    checkReusableRun(missingRoot, baseExpected, "nominated LAL"),
    false,
  );

  // Incomplete record (no replay_end) -> not complete (false)
  const incompleteRoot = join(tmp, "out-incomplete", "nominated", "LAL");
  writeRunRecord({
    root: incompleteRoot,
    systemDir: sysA,
    games: gamesA,
    config: configA,
    complete: false,
  });
  assert.equal(
    checkReusableRun(incompleteRoot, baseExpected, "nominated LAL"),
    false,
  );

  // Matching completed record -> reusable (true)
  writeRunRecord({
    root: missingRoot,
    systemDir: sysA,
    games: gamesA,
    config: configA,
  });
  assert.equal(
    checkReusableRun(missingRoot, baseExpected, "nominated LAL"),
    true,
  );

  // Changed package hash into existing OUT_DIR -> throws
  assert.throws(
    () =>
      checkReusableRun(
        missingRoot,
        { ...baseExpected, packageHash: hashB },
        "nominated LAL",
      ),
    /packageHash/,
  );

  // Changed trained model weights -> throws
  assert.throws(
    () =>
      checkReusableRun(
        missingRoot,
        { ...baseExpected, trainedModels: MODEL_B },
        "nominated LAL",
      ),
    /trainedModels/,
  );

  // Changed image pin -> throws
  assert.throws(
    () =>
      checkReusableRun(
        missingRoot,
        {
          ...baseExpected,
          config: makeConfig({ sandboxImage: SANDBOX_B }),
        },
        "nominated LAL",
      ),
    /config/,
  );

  // Changed evidence pin -> throws
  assert.throws(
    () =>
      checkReusableRun(
        missingRoot,
        {
          ...baseExpected,
          config: makeConfig({ evidencePin: "f".repeat(64) }),
        },
        "nominated LAL",
      ),
    /config/,
  );

  // Changed game schedule -> throws
  assert.throws(
    () =>
      checkReusableRun(
        missingRoot,
        {
          ...baseExpected,
          games: [makeTeamGame("LAL", "0022500002", "2025-10-24T02:00:00Z")],
        },
        "nominated LAL",
      ),
    /games/,
  );

  // Changed agentsOff mode -> throws
  assert.throws(
    () =>
      checkReusableRun(
        missingRoot,
        { ...baseExpected, agentsOff: true },
        "agents-off LAL",
      ),
    /agentsOff/,
  );
});

test("scoreExpansionRuns validates package hash, cross-team identity, and ablation compatibility", (t) => {
  const tmp = mkdtempSync(join(tmpdir(), "exp-backtest-score-"));
  t.after(() => rmSync(tmp, { recursive: true, force: true }));

  const sysA = makeSystemDir(
    tmp,
    "sys-a",
    "def run(ctx, arg):\n  return dict(type='finish', forecast=ctx['reference'])\n",
  );
  const sysB = makeSystemDir(
    tmp,
    "sys-b",
    "def run(ctx, arg):\n  # v2\n  return dict(type='finish', forecast=ctx['reference'])\n",
  );
  const configA = makeConfig();
  const lalGames = [makeTeamGame("LAL", "0022500001", "2025-10-22T02:00:00Z")];
  const nykGames = [makeTeamGame("NYK", "0022500002", "2025-10-22T23:30:00Z")];

  // 1. Clean matching nominated + agents-off runs -> succeeds
  const cleanOut = join(tmp, "clean");
  for (const mode of ["nominated", "agents-off"] as const) {
    const agentsOff = mode === "agents-off";
    writeRunRecord({
      root: join(cleanOut, mode, "LAL"),
      systemDir: sysA,
      games: lalGames,
      config: configA,
      agentsOff,
      predVal: agentsOff ? 22 : 24,
    });
    writeRunRecord({
      root: join(cleanOut, mode, "NYK"),
      systemDir: sysA,
      games: nykGames,
      config: configA,
      agentsOff,
      predVal: agentsOff ? 22 : 24,
    });
  }

  const report = scoreExpansionRuns({
    outDir: cleanOut,
    systemDir: sysA,
    teams: ["LAL", "NYK"],
    sandboxImage: SANDBOX_A,
    projectionImage: PROJECTION_A,
  });
  assert.equal(report.packageHash, systemPackage(sysA).hash);
  assert.ok((report.modes as Record<string, unknown>).nominated);
  assert.ok((report.modes as Record<string, unknown>)["agents-off"]);
  assert.ok(report.nominatedVsAgentsOff);

  // Scoring with mismatched SYSTEM_DIR -> throws
  assert.throws(
    () =>
      scoreExpansionRuns({
        outDir: cleanOut,
        systemDir: sysB,
        teams: ["LAL", "NYK"],
      }),
    /Package hash mismatch/,
  );

  // Scoring with mismatched image pin -> throws
  assert.throws(
    () =>
      scoreExpansionRuns({
        outDir: cleanOut,
        systemDir: sysA,
        teams: ["LAL", "NYK"],
        sandboxImage: SANDBOX_B,
      }),
    /Sandbox image mismatch/,
  );

  // 2. Mixed package hashes across teams -> throws
  const mixedPkgOut = join(tmp, "mixed-pkg");
  writeRunRecord({
    root: join(mixedPkgOut, "nominated", "LAL"),
    systemDir: sysA,
    games: lalGames,
    config: configA,
  });
  writeRunRecord({
    root: join(mixedPkgOut, "nominated", "NYK"),
    systemDir: sysB,
    games: nykGames,
    config: configA,
  });
  assert.throws(
    () =>
      scoreExpansionRuns({
        outDir: mixedPkgOut,
        systemDir: sysA,
        teams: ["LAL", "NYK"],
      }),
    /Package hash mismatch/,
  );

  // 3. Mixed trainedModels / config across teams -> throws
  const mixedModelOut = join(tmp, "mixed-model");
  writeRunRecord({
    root: join(mixedModelOut, "nominated", "LAL"),
    systemDir: sysA,
    games: lalGames,
    config: configA,
    trainedModels: MODEL_A,
  });
  writeRunRecord({
    root: join(mixedModelOut, "nominated", "NYK"),
    systemDir: sysA,
    games: nykGames,
    config: configA,
    trainedModels: MODEL_B,
  });
  assert.throws(
    () =>
      scoreExpansionRuns({
        outDir: mixedModelOut,
        systemDir: sysA,
        teams: ["LAL", "NYK"],
      }),
    /Incompatible run records within nominated.*trainedModels/,
  );

  // 4. Incompatible nominated vs agents-off (different evidence pin / config) -> throws
  const mixedModeOut = join(tmp, "mixed-mode");
  writeRunRecord({
    root: join(mixedModeOut, "nominated", "LAL"),
    systemDir: sysA,
    games: lalGames,
    config: configA,
    agentsOff: false,
  });
  writeRunRecord({
    root: join(mixedModeOut, "agents-off", "LAL"),
    systemDir: sysA,
    games: lalGames,
    config: makeConfig({ evidencePin: "f".repeat(64) }),
    agentsOff: true,
  });
  assert.throws(
    () =>
      scoreExpansionRuns({
        outDir: mixedModeOut,
        systemDir: sysA,
        teams: ["LAL"],
      }),
    /Incompatible nominated vs agents-off records: differ on config/,
  );

  // 5. Incomplete record in output dir -> throws
  const partialOut = join(tmp, "partial");
  writeRunRecord({
    root: join(partialOut, "nominated", "LAL"),
    systemDir: sysA,
    games: lalGames,
    config: configA,
    complete: false,
  });
  assert.throws(
    () =>
      scoreExpansionRuns({
        outDir: partialOut,
        systemDir: sysA,
        teams: ["LAL"],
      }),
    /Incomplete evaluation record/,
  );
});

test("parseCrosscheckArgs restricts --full-season to expansion teams", () => {
  for (const team of ["LAL", "NYK", "ORL", "SAC"]) {
    assert.deepEqual(parseCrosscheckArgs([team]), { team, fullSeason: false });
    assert.deepEqual(parseCrosscheckArgs([team, "--full-season"]), {
      team,
      fullSeason: true,
    });
  }
  for (const team of ["BOS", "OKC", "WAS", "DEN", "MEM"]) {
    assert.deepEqual(parseCrosscheckArgs([team]), { team, fullSeason: false });
    assert.throws(
      () => parseCrosscheckArgs([team, "--full-season"]),
      /--full-season is restricted to expansion teams/,
    );
  }
});
