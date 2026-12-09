// Run a system package backtest on the four expansion teams (LAL, NYK, SAC, ORL)
// using the exact replay, reference-model, and paired-bootstrap scoring primitives.
//
//   npx tsx scripts/expansion-backtest.ts MODE SYSTEM_DIR OUT_DIR [PINNED_SANDBOX PINNED_PROJECTION] [--teams=LAL,NYK,SAC,ORL] [--models-pool=POOL_DIR]
//
// MODE: reference | agents-off | nominated | score
import {
  existsSync,
  mkdirSync,
  rmSync,
  writeFileSync,
  readFileSync,
} from "node:fs";
import { setDefaultAutoSelectFamilyAttemptTimeout } from "node:net";
import { join, resolve } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { fileURLToPath } from "node:url";
import { DopplerStore } from "../src/data/store.js";
import { openCorpus } from "../src/data/corpus.js";
import { fiveTeamData, fiveTeamReplay } from "../src/data/five-team.js";
import { expansionTeams, teamIds, type Team } from "../src/data/teams.js";
import { specialists } from "../src/game-loop/agents.js";
import type { BuiltModels } from "../src/game-loop/models.js";
import {
  defaultProfile,
  replay,
  type TeamGame,
} from "../src/game-loop/replay.js";
import { presetConfig } from "../src/harness/presets.js";
import type { RunConfig } from "../src/runner/config.js";
import { archiveRun } from "../src/evaluation/service/archive.js";
import { buildModels } from "../src/evaluation/service/training.js";
import {
  pairedComparison,
  summarize,
} from "../src/evaluation/service/scores.js";
import { seasonScanner } from "../src/evaluation/review/catalog.js";
import { restoreAcceptance, review } from "../src/evaluation/review/index.js";
import { reviewer } from "../src/evaluation/review/reviewer.js";
import { systemPackage } from "./system-request.js";

setDefaultAutoSelectFamilyAttemptTimeout(2000);

export interface TrainedModelDigest {
  format: "json" | "binary";
  sha256: string;
  bytes: number;
}

export interface RunManifest {
  schemaVersion: string;
  development: boolean;
  packageHash: string;
  trainedModels?: Record<string, TrainedModelDigest>;
  package: unknown;
  config: RunConfig;
  profile: typeof defaultProfile;
  games: TeamGame[];
  agentsOff: boolean;
  clearArtifacts: boolean;
}

export interface ExpectedRunIdentity {
  packageHash: string;
  trainedModels: Record<string, TrainedModelDigest>;
  config: RunConfig;
  profile: typeof defaultProfile;
  games: TeamGame[];
  development: boolean;
  agentsOff: boolean;
  clearArtifacts: boolean;
}

export interface ScoreOptions {
  outDir: string;
  systemDir: string;
  teams: Team[];
  sandboxImage?: string;
  projectionImage?: string;
}

export function trainedModelDigests(
  models: BuiltModels,
): Record<string, TrainedModelDigest> {
  return Object.fromEntries(
    Object.entries(models).map(([k, v]) => [
      k,
      { format: v.format, sha256: v.sha256, bytes: v.bytes },
    ]),
  );
}

function canonicalValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalValue);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.keys(value as Record<string, unknown>)
        .sort()
        .map((k) => [k, canonicalValue((value as Record<string, unknown>)[k])]),
    );
  }
  return value;
}

function canonicalJson(value: unknown): string {
  const normalized =
    value === undefined ? null : JSON.parse(JSON.stringify(value));
  return JSON.stringify(canonicalValue(normalized));
}

export function readCompletedRunManifest(root: string): RunManifest | null {
  const rec = join(root, "record.sqlite");
  if (!existsSync(rec)) return null;
  const db = new DatabaseSync(rec, { readOnly: true });
  try {
    const ended = db
      .prepare("SELECT 1 FROM events WHERE kind='replay_end'")
      .get();
    if (!ended) return null;
    const row = db
      .prepare("SELECT data FROM events WHERE kind='manifest'")
      .get() as { data: string } | undefined;
    if (!row) {
      throw Error(`Completed run at ${root} is missing a manifest event`);
    }
    return JSON.parse(row.data) as RunManifest;
  } finally {
    db.close();
  }
}

export function checkReusableRun(
  root: string,
  expected: ExpectedRunIdentity,
  label: string,
): boolean {
  const saved = readCompletedRunManifest(root);
  if (!saved) return false;

  const arc = archiveRun(root);
  const mismatches: string[] = [];
  if (saved.schemaVersion !== "game-loop-v1") {
    mismatches.push(`schemaVersion (${String(saved.schemaVersion)})`);
  }
  if (
    saved.packageHash !== expected.packageHash ||
    arc.hash !== expected.packageHash
  ) {
    mismatches.push(
      `packageHash (recorded ${saved.packageHash.slice(0, 12)} != expected ${expected.packageHash.slice(0, 12)})`,
    );
  }
  if (
    canonicalJson(saved.trainedModels ?? {}) !==
    canonicalJson(expected.trainedModels)
  ) {
    mismatches.push("trainedModels");
  }
  if (canonicalJson(saved.config) !== canonicalJson(expected.config)) {
    mismatches.push("config");
  }
  if (canonicalJson(saved.profile) !== canonicalJson(expected.profile)) {
    mismatches.push("profile");
  }
  if (canonicalJson(saved.games) !== canonicalJson(expected.games)) {
    mismatches.push("games");
  }
  if (Boolean(saved.development) !== Boolean(expected.development)) {
    mismatches.push(
      `development (recorded ${saved.development} != expected ${expected.development})`,
    );
  }
  if (Boolean(saved.agentsOff) !== Boolean(expected.agentsOff)) {
    mismatches.push(
      `agentsOff (recorded ${saved.agentsOff} != expected ${expected.agentsOff})`,
    );
  }
  if (Boolean(saved.clearArtifacts) !== Boolean(expected.clearArtifacts)) {
    mismatches.push(
      `clearArtifacts (recorded ${saved.clearArtifacts} != expected ${expected.clearArtifacts})`,
    );
  }

  if (mismatches.length) {
    throw Error(
      `Existing completed run for ${label} at ${root} does not match requested run identity (${mismatches.join(", ")}); use a fresh OUT_DIR or remove stale records`,
    );
  }
  return true;
}

type SharedRunMeta = {
  team: Team;
  trainedModels: string;
  config: string;
  profile: string;
  development: boolean;
  clearArtifacts: boolean;
};

function compareSharedMeta(a: SharedRunMeta, b: SharedRunMeta): string[] {
  const diffs: string[] = [];
  if (a.trainedModels !== b.trainedModels) diffs.push("trainedModels");
  if (a.config !== b.config) diffs.push("config");
  if (a.profile !== b.profile) diffs.push("profile");
  if (a.development !== b.development) diffs.push("development");
  if (a.clearArtifacts !== b.clearArtifacts) diffs.push("clearArtifacts");
  return diffs;
}

export function scoreExpansionRuns(options: ScoreOptions) {
  const { outDir, systemDir, teams, sandboxImage, projectionImage } = options;
  const { hash: expectedHash } = systemPackage(systemDir);
  const report: Record<string, unknown> = {
    packageHash: expectedHash,
    teams,
    modes: {},
  };
  const allScoresByMode: Record<
    string,
    ReturnType<typeof archiveRun>["scores"]
  > = {};
  const modeMeta: Record<string, SharedRunMeta> = {};
  const modeTeams: Record<string, Team[]> = {};
  const teamGamesByMode: Record<string, Map<Team, string>> = {};

  for (const m of ["nominated", "agents-off"] as const) {
    const perTeam: Record<string, unknown> = {};
    const pooled: ReturnType<typeof archiveRun>["scores"] = [];
    const scoredTeams: Team[] = [];
    const gamesByTeam = new Map<Team, string>();
    let baseline: SharedRunMeta | null = null;

    for (const t of teams) {
      const root = join(outDir, m, t);
      if (!existsSync(join(root, "record.sqlite"))) continue;
      const manifest = readCompletedRunManifest(root);
      if (!manifest) {
        throw Error(`Incomplete evaluation record for ${m} ${t} at ${root}`);
      }
      const arc = archiveRun(root);
      if (manifest.schemaVersion !== "game-loop-v1") {
        throw Error(
          `Unsupported schemaVersion for ${m} ${t}: ${String(manifest.schemaVersion)}`,
        );
      }
      if (manifest.packageHash !== expectedHash || arc.hash !== expectedHash) {
        throw Error(
          `Package hash mismatch for ${m} ${t}: recorded ${manifest.packageHash.slice(0, 12)}, expected ${expectedHash.slice(0, 12)} (${systemDir})`,
        );
      }
      const expectedAgentsOff = m === "agents-off";
      if (Boolean(manifest.agentsOff) !== expectedAgentsOff) {
        throw Error(
          `Mode mismatch for ${m} ${t}: recorded agentsOff=${String(manifest.agentsOff)}`,
        );
      }
      if (
        sandboxImage &&
        manifest.config?.harness?.sandboxImage !== sandboxImage
      ) {
        throw Error(
          `Sandbox image mismatch for ${m} ${t}: recorded ${String(manifest.config?.harness?.sandboxImage)}, expected ${sandboxImage}`,
        );
      }
      if (
        projectionImage &&
        manifest.config?.harness?.projectionImage !== projectionImage
      ) {
        throw Error(
          `Projection image mismatch for ${m} ${t}: recorded ${String(manifest.config?.harness?.projectionImage)}, expected ${projectionImage}`,
        );
      }
      const expectedTeamId = teamIds[t];
      if (
        !manifest.games.length ||
        manifest.games.some((g) => g.teamId !== expectedTeamId)
      ) {
        throw Error(
          `Recorded games for ${m} ${t} do not match team ${t} (${expectedTeamId})`,
        );
      }

      const meta: SharedRunMeta = {
        team: t,
        trainedModels: canonicalJson(manifest.trainedModels ?? {}),
        config: canonicalJson(manifest.config),
        profile: canonicalJson(manifest.profile),
        development: Boolean(manifest.development),
        clearArtifacts: Boolean(manifest.clearArtifacts),
      };
      if (!baseline) {
        baseline = meta;
      } else {
        const diffs = compareSharedMeta(baseline, meta);
        if (diffs.length) {
          throw Error(
            `Incompatible run records within ${m}: ${t} differs from ${baseline.team} on ${diffs.join(", ")}`,
          );
        }
      }

      scoredTeams.push(t);
      gamesByTeam.set(t, canonicalJson(manifest.games));
      pooled.push(...arc.scores);
      perTeam[t] = {
        games: arc.scores.length,
        againstReference: pairedComparison(arc.scores, arc.scores, "reference"),
        system: summarize(arc.scores, "agent"),
        reference: summarize(arc.scores, "reference"),
      };
    }

    if (pooled.length && baseline) {
      allScoresByMode[m] = pooled;
      modeMeta[m] = baseline;
      modeTeams[m] = scoredTeams;
      teamGamesByMode[m] = gamesByTeam;
      (report.modes as Record<string, unknown>)[m] = {
        totalGames: pooled.length,
        againstReference: pairedComparison(pooled, pooled, "reference"),
        system: summarize(pooled, "agent"),
        reference: summarize(pooled, "reference"),
        perTeam,
      };
    }
  }

  if (modeMeta.nominated && modeMeta["agents-off"]) {
    const modeDiffs = compareSharedMeta(
      modeMeta.nominated,
      modeMeta["agents-off"],
    );
    if (modeDiffs.length) {
      throw Error(
        `Incompatible nominated vs agents-off records: differ on ${modeDiffs.join(", ")}`,
      );
    }
    const nomTeams = modeTeams.nominated;
    const offTeams = modeTeams["agents-off"];
    for (const t of nomTeams) {
      const offGames = teamGamesByMode["agents-off"].get(t);
      if (offGames && offGames !== teamGamesByMode.nominated.get(t)) {
        throw Error(
          `Incompatible nominated vs agents-off game list for team ${t}`,
        );
      }
    }
    if (
      nomTeams.length === offTeams.length &&
      nomTeams.every((t, i) => t === offTeams[i])
    ) {
      report.nominatedVsAgentsOff = pairedComparison(
        allScoresByMode.nominated,
        allScoresByMode["agents-off"],
        "agent",
      );
    }
  }

  return report;
}

function loadCachedModels(
  outDir: string,
  hash: string,
  modelsPoolDir?: string,
): BuiltModels | null {
  const fullPath = join(outDir, `models-${hash}.json`);
  if (existsSync(fullPath)) {
    return JSON.parse(readFileSync(fullPath, "utf8")) as BuiltModels;
  }
  const shortPath = join(outDir, `models-${hash.slice(0, 12)}.json`);
  if (existsSync(shortPath)) {
    return JSON.parse(readFileSync(shortPath, "utf8")) as BuiltModels;
  }
  if (modelsPoolDir) {
    const poolDbPath = join(resolve(modelsPoolDir), "evaluations.sqlite");
    if (existsSync(poolDbPath)) {
      const db = new DatabaseSync(poolDbPath, { readOnly: true });
      try {
        const row = db
          .prepare("SELECT weights FROM models WHERE hash = ?")
          .get(hash) as { weights: string } | undefined;
        if (row?.weights) {
          const parsed = JSON.parse(row.weights) as BuiltModels;
          writeFileSync(fullPath, row.weights);
          return parsed;
        }
      } finally {
        db.close();
      }
    }
  }
  return null;
}

const isPinnedImage = (s?: string) => !!s && /@sha256:[a-f0-9]{64}$/.test(s);

async function main() {
  const argv = process.argv.slice(2);
  const positional = argv.filter((a) => !a.startsWith("--"));
  const flags = argv.filter((a) => a.startsWith("--"));
  const [mode, systemDir, outDirArg, sandboxImage, projectionImage] =
    positional;
  if (
    !["reference", "agents-off", "nominated", "score"].includes(mode) ||
    !systemDir ||
    !outDirArg ||
    (mode !== "score" &&
      ![sandboxImage, projectionImage].every(isPinnedImage)) ||
    (mode === "score" &&
      ((sandboxImage && !isPinnedImage(sandboxImage)) ||
        (projectionImage && !isPinnedImage(projectionImage))))
  ) {
    throw Error(
      "Usage: npx tsx scripts/expansion-backtest.ts MODE SYSTEM_DIR OUT_DIR [PINNED_SANDBOX PINNED_PROJECTION] [--teams=LAL,NYK,SAC,ORL] [--models-pool=POOL_DIR]",
    );
  }

  const opt = (name: string) =>
    flags.find((a) => a.startsWith(`--${name}=`))?.slice(name.length + 3);
  const selectedTeams = (
    opt("teams") ? opt("teams")!.split(",") : [...expansionTeams]
  ) as Team[];
  for (const t of selectedTeams)
    if (!Object.hasOwn(teamIds, t)) throw Error("Unknown team: " + t);
  const modelsPoolDir = opt("models-pool");
  const outDir = resolve(outDirArg);
  mkdirSync(outDir, { recursive: true });

  if (mode === "score") {
    const report = scoreExpansionRuns({
      outDir,
      systemDir,
      teams: selectedTeams,
      sandboxImage,
      projectionImage,
    });
    console.log(JSON.stringify(report, null, 2));
    process.exit(0);
  }

  const store = new DopplerStore();
  try {
    const data = await fiveTeamData(
      await openCorpus(store, process.cwd(), ".cache/objects"),
    );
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
      dataSources: data.data.versions,
    });
    config.profile.capabilities.enabled.push("code_execution");
    config.harness.sandboxImage = sandboxImage;
    config.harness.projectionImage = projectionImage;
    const source = await fiveTeamReplay(
      data,
      projectionImage,
      join(outDir, "reference"),
    );

    const gamesByTeam = new Map<Team, typeof source.schedule>();
    for (const t of selectedTeams) {
      const tid = teamIds[t];
      const tg = source.schedule
        .filter((g) => g.teamId === tid)
        .sort((a, b) => a.tip.localeCompare(b.tip));
      if (tg.length !== 82)
        throw Error(`Expected 82 games for ${t}, found ${tg.length}`);
      gamesByTeam.set(t, tg);
    }

    if (mode === "reference") {
      console.error(
        `Precomputing reference fits for ${selectedTeams.join(", ")} (328 games max)...`,
      );
      await Promise.all(
        selectedTeams.map(async (t) => {
          const games = gamesByTeam.get(t)!;
          let done = 0;
          for (const g of games) {
            await source.projection(g);
            done++;
            if (done % 10 === 0 || done === games.length)
              console.error(`  [ref ${t}] ${done}/${games.length}`);
          }
        }),
      );
      console.log(JSON.stringify({ ok: true, mode, teams: selectedTeams }));
      process.exit(0);
    }

    const { pkg: rawPkg, hash } = systemPackage(systemDir);
    let pkg = rawPkg;
    const reviewRoot = modelsPoolDir ? resolve(modelsPoolDir) : outDir;
    if (existsSync(join(reviewRoot, "reviews.sqlite"))) {
      pkg = restoreAcceptance(reviewRoot, rawPkg);
      console.error(
        `Restored recorded leakage-review acceptance for ${hash.slice(0, 12)}`,
      );
    } else {
      const scan = await seasonScanner(data);
      pkg = await review(outDir, { scan, reviewer: reviewer() }, rawPkg);
      console.error(`Completed leakage review for ${hash.slice(0, 12)}`);
    }

    let trainedModels: BuiltModels = {};
    if (pkg.training.length) {
      const cached = loadCachedModels(outDir, hash, modelsPoolDir);
      if (cached) {
        console.error(`Reusing cached trained models for ${hash.slice(0, 12)}`);
        trainedModels = cached;
      } else {
        console.error(`Training models for ${hash.slice(0, 12)}...`);
        trainedModels = await buildModels(config, pkg, data, outDir);
        writeFileSync(
          join(outDir, `models-${hash}.json`),
          JSON.stringify(trainedModels),
        );
      }
    }

    const runAgent = specialists({
      anthropic: process.env.ANTHROPIC_API_KEY,
      typesafe: process.env.TYPESAFE_API_KEY,
    });

    const agentsOff = mode === "agents-off";
    const expectedDigests = trainedModelDigests(trainedModels);
    console.error(
      `Launching ${mode} replay for ${selectedTeams.join(", ")} in parallel...`,
    );
    mkdirSync(join(outDir, mode), { recursive: true });
    const settled = await Promise.allSettled(
      selectedTeams.map(async (t) => {
        const root = join(outDir, mode, t);
        const games = gamesByTeam.get(t)!;
        if (
          checkReusableRun(
            root,
            {
              packageHash: hash,
              trainedModels: expectedDigests,
              config,
              profile: defaultProfile,
              games,
              development: false,
              agentsOff,
              clearArtifacts: false,
            },
            `${mode} ${t}`,
          )
        ) {
          console.error(`  [${mode} ${t}] already complete, skipping`);
          return { team: t, skipped: true };
        }
        if (existsSync(root)) rmSync(root, { recursive: true, force: true });
        await replay({
          root,
          config,
          source,
          runAgent,
          package: pkg,
          profile: defaultProfile,
          games,
          development: false,
          trainedModels,
          agentsOff,
          clearArtifacts: false,
        });
        console.error(`  [${mode} ${t}] COMPLETE`);
        return { team: t, skipped: false };
      }),
    );
    for (const r of settled) if (r.status === "rejected") throw r.reason;
    console.log(JSON.stringify({ ok: true, mode, teams: selectedTeams, hash }));
  } finally {
    store.close();
  }
}

if (
  process.argv[1] &&
  fileURLToPath(import.meta.url) === resolve(process.argv[1])
) {
  await main();
}
