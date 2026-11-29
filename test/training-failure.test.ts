import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { DockerSandbox } from "../src/env/sandbox.js";
import {
  developmentService,
  type EvaluationHost,
} from "../src/evaluation/service/index.js";
import { evaluationProfile } from "../src/evaluation/service/profile.js";
import { TrainingScriptFailure } from "../src/evaluation/service/training.js";
import { Iteration } from "../src/architect/iteration.js";
import { architectTools } from "../src/architect/tools.js";
import { inspectPool } from "../src/architect/watch.js";
import { fixtureCorpus } from "./fixtures/session/corpus.js";
import { fixtureReview } from "./review-fixture.js";
import { teamIds } from "../src/data/teams.js";

const pkg = {
  version: "game-loop-v1",
  hypothesis: "train a model",
  entry: "main.py",
  training: ["train.py"],
  agents: {},
  artifacts: {},
  files: {
    "main.py":
      "def run(ctx,arg): return dict(type='finish',forecast=ctx['reference'])",
    "train.py": "def train(path): raise RuntimeError('bad fit')",
  },
};
const game = { teamId: teamIds.BOS, gameId: "g", tip: "2026-01-05T23:00:00Z" };
function setup(t: test.TestContext) {
  const root = mkdtempSync(join(tmpdir(), "training-failure-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const f = fixtureCorpus();
  const profile = structuredClone(evaluationProfile);
  profile.windows.middle.count = 1;
  const host: EvaluationHost = {
    root,
    config: f.config,
    profile,
    review: fixtureReview,
    training: {} as EvaluationHost["training"],
    runAgent: async () => {
      throw Error("unexpected agent");
    },
    source: {
      data: f.source,
      schedule: [game],
      projection: async () => {
        throw Error("unexpected replay");
      },
      outcomes: async () => {
        throw Error("unexpected outcome");
      },
    },
  };
  const service = developmentService(host);
  t.after(() => service.close());
  const i = new Iteration(root);
  t.after(() => i.close());
  const { files, ...metadata } = pkg;
  i.db
    .prepare("INSERT INTO documents VALUES('draft','package.json',?)")
    .run(JSON.stringify(metadata));
  for (const [name, content] of Object.entries(files))
    i.db
      .prepare("INSERT INTO documents VALUES('draft',?,?)")
      .run(name, content);
  i.db.prepare("INSERT INTO hypotheses VALUES('h','training',0)").run();
  const tools = architectTools(i, service, async () => null);
  async function submit(kind = "test") {
    const r = await tools
      .find((t) => t.name === "submit")!
      .execute("call", {
        kind,
        hypothesis: "h",
        expectedEffect: "better",
        ...(kind === "test"
          ? { games: [{ teamId: game.teamId, gameId: game.gameId }] }
          : {}),
      });
    assert.equal(r.content[0].type, "text");
    return JSON.parse((r.content[0] as { text: string }).text);
  }
  function failures() {
    const db = new DatabaseSync(join(root, "evaluations.sqlite"), {
      readOnly: true,
    });
    try {
      return db
        .prepare(
          "SELECT r.status,f.* FROM runs r JOIN run_failures f ON f.id=r.id ORDER BY r.rowid",
        )
        .all();
    } finally {
      db.close();
    }
  }
  return { root, service, i, submit, failures, tools };
}

test("training failure is bounded feedback, logged in full, persisted, and only test failures leave the watcher running", async (t) => {
  t.mock.method(DockerSandbox.prototype, "prepare", async () => {});
  t.mock.method(DockerSandbox.prototype, "close", async () => {});
  const stderr =
    "START_OF_FULL_ERROR" + "x".repeat(4000) + "RuntimeError: bad fit";
  const execute = t.mock.method(
    DockerSandbox.prototype,
    "execute",
    async () => ({
      exitStatus: 1,
      stderr,
      stdout: "",
      limit: null,
      truncated: false,
      computeSeconds: 0,
    }),
  );
  const log = t.mock.method(console, "error", () => {});
  const p = setup(t);
  const reply = await p.submit();
  assert.equal(
    reply.error,
    new TrainingScriptFailure("train.py", stderr, "exit 1").architectMessage(),
  );
  assert.ok(!reply.error.includes("START_OF_FULL_ERROR"));
  assert.ok(reply.error.endsWith(stderr.slice(-2000)));
  assert.equal(p.i.status, "running");
  assert.equal(p.failures()[0].kind, "training");
  assert.ok(String(p.failures()[0].reason).includes(stderr));
  assert.ok(
    log.mock.calls.some((c) => String(c.arguments[1]).includes(stderr)),
  );
  assert.equal(
    inspectPool(p.root, { maxUsd: 100, maxAgentErrors: 5 }, new Set()).stop,
    null,
  );
  // An operator-only reason must not escape through the development list.
  assert.ok(!JSON.stringify(p.service.list()).includes(stderr));
  const second = await p.submit();
  assert.match(second.error, /bad fit/);
  assert.equal(execute.mock.callCount(), 2);
  const full = await p.submit("full");
  assert.equal(full.error, "Development request failed");
  assert.match(
    inspectPool(p.root, { maxUsd: 100, maxAgentErrors: 5 }, new Set()).stop!,
    /full run .*train.py/,
  );
  assert.equal(p.service.budget().fullEvaluations, 11);
});

test("sandbox limit is training feedback but a service error stays private and stops the watcher", async (t) => {
  t.mock.method(DockerSandbox.prototype, "prepare", async () => {});
  t.mock.method(DockerSandbox.prototype, "close", async () => {});
  const execute = t.mock.method(
    DockerSandbox.prototype,
    "execute",
    async () => ({
      exitStatus: 137,
      stderr: "",
      stdout: "",
      limit: "compute",
      truncated: false,
      computeSeconds: 1,
    }),
  );
  const log = t.mock.method(console, "error", () => {});
  const p = setup(t);
  assert.match((await p.submit()).error, /train.py \(compute\)/);
  assert.equal(
    inspectPool(p.root, { maxUsd: 100, maxAgentErrors: 5 }, new Set()).stop,
    null,
  );
  execute.mock.mockImplementation(async () => {
    throw Error("PRIVATE_HOST_ERROR", { cause: Error("ORIGINAL_CAUSE") });
  });
  assert.equal((await p.submit()).error, "Development request failed");
  const failed = p.failures().at(-1)!;
  assert.equal(failed.kind, "environment");
  assert.match(String(failed.reason), /PRIVATE_HOST_ERROR/);
  assert.match(
    inspectPool(p.root, { maxUsd: 100, maxAgentErrors: 5 }, new Set()).stop!,
    /PRIVATE_HOST_ERROR/,
  );
  assert.ok(
    log.mock.calls.some((c) =>
      String(c.arguments[1]).includes("ORIGINAL_CAUSE"),
    ),
  );
  assert.ok(!JSON.stringify(p.service.list()).includes("PRIVATE_HOST_ERROR"));
  assert.equal(p.i.status, "running"); // The external watcher owns environment-failure termination.
});
