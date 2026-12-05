// Run a system package backtest on the four expansion teams (LAL, NYK, SAC, ORL)
// using the exact replay, reference-model, and paired-bootstrap scoring primitives.
//
//   npx tsx scripts/expansion-backtest.ts MODE SYSTEM_DIR OUT_DIR PINNED_SANDBOX PINNED_PROJECTION [--teams=LAL,NYK,SAC,ORL] [--models-pool=POOL_DIR]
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
import { DopplerStore } from "../src/data/store.js";
import { openCorpus } from "../src/data/corpus.js";
import { fiveTeamData, fiveTeamReplay } from "../src/data/five-team.js";
import { expansionTeams, teamIds, type Team } from "../src/data/teams.js";
import { specialists } from "../src/game-loop/agents.js";
import type { BuiltModels } from "../src/game-loop/models.js";
import { readPackage } from "../src/game-loop/package.js";
import { defaultProfile, replay } from "../src/game-loop/replay.js";
import { presetConfig } from "../src/harness/presets.js";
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

const [mode, systemDir, outDirArg, sandboxImage, projectionImage, ...rest] =
  process.argv.slice(2);
if (
  !["reference", "agents-off", "nominated", "score"].includes(mode) ||
  !systemDir ||
  !outDirArg ||
  (mode !== "score" &&
    ![sandboxImage, projectionImage].every(
      (s) => s && /@sha256:[a-f0-9]{64}$/.test(s),
    ))
)
  throw Error(
    "Usage: npx tsx scripts/expansion-backtest.ts MODE SYSTEM_DIR OUT_DIR PINNED_SANDBOX PINNED_PROJECTION [--teams=LAL,NYK,SAC,ORL] [--models-pool=POOL_DIR]",
  );

const opt = (name: string) =>
  rest.find((a) => a.startsWith(`--${name}=`))?.slice(name.length + 3);
const selectedTeams = (
  opt("teams") ? opt("teams")!.split(",") : [...expansionTeams]
) as Team[];
for (const t of selectedTeams)
  if (!Object.hasOwn(teamIds, t)) throw Error("Unknown team: " + t);
const modelsPoolDir = opt("models-pool");
const outDir = resolve(outDirArg);
mkdirSync(outDir, { recursive: true });

function isComplete(root: string): boolean {
  const rec = join(root, "record.sqlite");
  if (!existsSync(rec)) return false;
  const db = new DatabaseSync(rec, { readOnly: true });
  try {
    return !!db.prepare("SELECT 1 FROM events WHERE kind='replay_end'").get();
  } finally {
    db.close();
  }
}

function loadCachedModels(hash: string): BuiltModels | null {
  const localPath = join(outDir, `models-${hash.slice(0, 12)}.json`);
  if (existsSync(localPath)) {
    return JSON.parse(readFileSync(localPath, "utf8")) as BuiltModels;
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
          writeFileSync(localPath, row.weights);
          return parsed;
        }
      } finally {
        db.close();
      }
    }
  }
  return null;
}

if (mode === "score") {
  const report: Record<string, unknown> = { teams: selectedTeams, modes: {} };
  const allScoresByMode: Record<
    string,
    ReturnType<typeof archiveRun>["scores"]
  > = {};
  for (const m of ["nominated", "agents-off"]) {
    const perTeam: Record<string, unknown> = {};
    const pooled: ReturnType<typeof archiveRun>["scores"] = [];
    for (const t of selectedTeams) {
      const root = join(outDir, m, t);
      if (!isComplete(root)) continue;
      const arc = archiveRun(root);
      pooled.push(...arc.scores);
      perTeam[t] = {
        games: arc.scores.length,
        againstReference: pairedComparison(arc.scores, arc.scores, "reference"),
        system: summarize(arc.scores, "agent"),
        reference: summarize(arc.scores, "reference"),
      };
    }
    if (pooled.length) {
      allScoresByMode[m] = pooled;
      (report.modes as Record<string, unknown>)[m] = {
        totalGames: pooled.length,
        againstReference: pairedComparison(pooled, pooled, "reference"),
        system: summarize(pooled, "agent"),
        reference: summarize(pooled, "reference"),
        perTeam,
      };
    }
  }
  if (
    allScoresByMode.nominated?.length &&
    allScoresByMode["agents-off"]?.length &&
    allScoresByMode.nominated.length === allScoresByMode["agents-off"].length
  ) {
    report.nominatedVsAgentsOff = pairedComparison(
      allScoresByMode.nominated,
      allScoresByMode["agents-off"],
      "agent",
    );
  }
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
    const cached = loadCachedModels(hash);
    if (cached) {
      console.error(`Reusing cached trained models for ${hash.slice(0, 12)}`);
      trainedModels = cached;
    } else {
      console.error(`Training models for ${hash.slice(0, 12)}...`);
      trainedModels = await buildModels(config, pkg, data, outDir);
      writeFileSync(
        join(outDir, `models-${hash.slice(0, 12)}.json`),
        JSON.stringify(trainedModels),
      );
    }
  }

  const runAgent = specialists({
    anthropic: process.env.ANTHROPIC_API_KEY,
    typesafe: process.env.TYPESAFE_API_KEY,
  });

  const agentsOff = mode === "agents-off";
  console.error(
    `Launching ${mode} replay for ${selectedTeams.join(", ")} in parallel...`,
  );
  mkdirSync(join(outDir, mode), { recursive: true });
  const settled = await Promise.allSettled(
    selectedTeams.map(async (t) => {
      const root = join(outDir, mode, t);
      if (isComplete(root)) {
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
        games: gamesByTeam.get(t)!,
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
