import { setDefaultAutoSelectFamilyAttemptTimeout } from "node:net";
import {
  architectIteration,
  architectModels,
} from "../src/architect/session.js";
import { readFileSync } from "node:fs";
import { resolve, join } from "node:path";
import { DopplerStore } from "../src/data/store.js";
import { openCorpus } from "../src/data/corpus.js";
import { fiveTeamData, fiveTeamReplay } from "../src/data/five-team.js";
import { holdoutBoundary } from "../src/data/architect-view.js";
import { specialists } from "../src/game-loop/agents.js";
import { presetConfig } from "../src/harness/presets.js";
import {
  developmentService,
  finalEvaluation,
} from "../src/evaluation/service/index.js";
import { seedRoundTwo } from "../src/evaluation/service/seed.js";
import { developmentRequest } from "../src/evaluation/service/profile.js";
import { submissionKinds } from "../src/architect/tools.js";
import { z } from "zod";

import { seasonScanner } from "../src/evaluation/review/catalog.js";
import { reviewer } from "../src/evaluation/review/reviewer.js";

const [mode, dir, sandboxImage, projectionImage, ...args] =
  process.argv.slice(2);
if (
  ![
    "architect",
    "evaluate",
    "list",
    "archive",
    "compare",
    "refusals",
    "final",
    "seed-round-two",
  ].includes(mode) ||
  !dir ||
  ![sandboxImage, projectionImage].every(
    (s) => s && /@sha256:[a-f0-9]{64}$/.test(s),
  )
)
  throw Error(
    "Usage: npm run evaluation -- MODE POOL_DIRECTORY PINNED_SANDBOX PINNED_PROJECTION [REQUEST_FILE | RUN_ID ... | --only=KIND,... --model=ID --terms=expertise] (seed-round-two requires SOURCE_POOL; final accepts RUN_ID [ROUND_ONE_FINAL])",
  );
// Node tries each address of a hostname in turn and by default gives each
// attempt 250 ms, which requests from a busy evaluation have missed (SPO-945).
setDefaultAutoSelectFamilyAttemptTimeout(2000);
// `architect ... --only=test` restricts what that iteration may submit;
// `--model=ID` runs the architect on another permitted model.
const option = (name: string) =>
  mode === "architect"
    ? args.find((a) => a.startsWith(`--${name}=`))?.slice(name.length + 3)
    : undefined;
const onlyKinds = option("only");
const only =
  onlyKinds === undefined
    ? undefined
    : z.array(z.enum(submissionKinds)).min(1).parse(onlyKinds.split(","));
const modelId = option("model");
const model =
  modelId === undefined ? undefined : z.enum(architectModels).parse(modelId);
// `--terms=expertise` gives the pool the expertise prompt (SPO-944).
const terms = z.literal("expertise").optional().parse(option("terms"));
if (mode === "architect" && args.some((a) => !/^--(only|model|terms)=/.test(a)))
  throw Error("Unknown architect option");
const request =
  mode === "evaluate"
    ? developmentRequest.parse(JSON.parse(readFileSync(args[0], "utf8")))
    : undefined;
const store = new DopplerStore();
try {
  const data = await fiveTeamData(
    await openCorpus(store, process.cwd(), ".cache/objects"),
  );
  const root = resolve(dir);
  const config = presetConfig({
    harness: "pi",
    runId: "evaluation-service",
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
    join(root, "reference"),
    mode === "final" ? undefined : holdoutBoundary(data.games),
  );
  let scan: ReturnType<typeof seasonScanner> | undefined;
  const host = {
    review: {
      async scan(raw: unknown) {
        scan ??= seasonScanner(data);
        return (await scan)(raw);
      },
      reviewer: reviewer(),
    },
    root,
    config,
    source,
    training: data,
    roundOneFinal: mode === "final" ? args[1] : undefined,
    runAgent: specialists({
      anthropic: process.env.ANTHROPIC_API_KEY,
      typesafe: process.env.TYPESAFE_API_KEY,
    }),
  };
  if (mode === "seed-round-two") {
    if (args.length !== 1) throw Error("Pass the round-one pool directory");
    console.log(JSON.stringify(await seedRoundTwo(host, args[0])));
  } else if (mode === "architect")
    console.log(
      JSON.stringify(
        await architectIteration(host, {
          only,
          model,
          expertise: terms === "expertise",
        }),
      ),
    );
  else if (mode === "final")
    console.log(JSON.stringify(await finalEvaluation(host, args[0])));
  else {
    const service = developmentService(host);
    try {
      const result =
        mode === "evaluate"
          ? await service.evaluate(request)
          : mode === "compare"
            ? service.compare(args[0], args[1])
            : mode === "archive"
              ? service.archive(args[0])
              : mode === "refusals"
                ? service.refusals()
                : service.list();
      console.log(JSON.stringify(result));
    } finally {
      service.close();
    }
  }
} finally {
  store.close();
}
