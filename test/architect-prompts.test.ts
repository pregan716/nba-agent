// Pins the statements in the v5 prompts that the harness and the brief rely on
// (SPO-906). A change to any of these is a change to the experiment.
import assert from "node:assert/strict";
import test from "node:test";
import {
  ARCHITECT_PROMPT,
  EXPERTISE_PROMPT,
  ROUND_TWO_PROMPT,
  TARGET_PROMPT,
  architectPrompt,
  architectPromptName,
} from "../src/architect/prompt.js";
import { architectLimits } from "../src/architect/iteration.js";
import {
  architectModels,
  architectProvider,
} from "../src/architect/providers.js";
import { REVIEW_PROMPT } from "../src/evaluation/review/reviewer.js";
import { evaluationProfile } from "../src/evaluation/service/profile.js";
import { models } from "../src/game-loop/package.js";
import { scanner } from "../src/evaluation/review/scan.js";
import { PROBE_PROMPT, teamProbePrompt } from "../src/harness/probe.js";
import { sharedColumns } from "../src/data/shared-tables.js";
import { referenceEntry } from "../src/game-loop/replay.js";

const has = (text: string, part: string) =>
  assert.ok(text.includes(part), "missing: " + part);

test("the architect prompt states the brief's terms", () => {
  for (const part of [
    "Agents are permitted, not required.",
    "It is a single system for every team and every date.",
    "the ratio of your system's mean minutes loss to the reference's",
    "Progress means a lower ratio on the evaluation games with that interval in view",
    "must still produce a valid forecast when a reply comes back with",
    "Every replay run starts with all artifacts empty.",
    "holding the 2024-25 season and nothing later",
    "Every submission must name an open hypothesis and state the effect you expect",
  ])
    has(ARCHITECT_PROMPT, part);
});

test("the architect prompt matches the harness it describes", () => {
  for (const model of models.options) has(ARCHITECT_PROMPT, model);
  for (const kind of ["test", "full", "repeat", "check", "nominate"])
    has(ARCHITECT_PROMPT, '- "' + kind + '":');
  const p = evaluationProfile;
  for (const part of [
    '"version": "game-loop-v1"',
    '"version": "forecast-v1"',
    '{"type": "finish", "forecast"',
    '{"type": "agent", "name"',
    "{{team}} and {{game}}",
    "/data/models/<script name>.json",
    "/data/session.sqlite",
    "game_lines (game_id, team_id, scheduled_tipoff, spread, total)",
    "- sandboxSteps:",
    "- calls:",
    "may be up to 1 MB",
    'nba_data.table("team_box_scores", "game_id, team_id, points")',
    "It carries no scores",
    "under about 30,000 bytes",
    "may be up to 256 KB",
    "5th, 10th, 25th, 50th, 75th, 90th and 95th",
    "$" +
      architectLimits.iterationUsd +
      " an iteration and $" +
      architectLimits.totalUsd +
      " over the whole experiment",
    "one pool of $" + p.poolUsd.toLocaleString("en-US"),
    "$" + p.replay.usdPerTeamGame + " per team-game on average",
    "no single team-game above $" + p.replay.gameUsd,
    "within " + p.replay.gameMinutes + " minutes",
    p.windows.middle.count + " team-games",
    p.windows.opening.count + " team-games",
    "before your view ends, " + p.windows.late.count + ")",
  ])
    has(ARCHITECT_PROMPT, part);
  assert.equal(p.fullLimit, 12);
  has(ARCHITECT_PROMPT, "at most twelve full evaluations");
});

test("neither prompt names a result, a prop line or a market score", () => {
  for (const prompt of [
    ARCHITECT_PROMPT,
    ROUND_TWO_PROMPT,
    TARGET_PROMPT,
    EXPERTISE_PROMPT,
    REVIEW_PROMPT,
  ]) {
    assert.doesNotMatch(prompt, /\bprops?\b|prop line|big.over|market/i);
    assert.doesNotMatch(
      prompt,
      /Celtics|Nuggets|Grizzlies|Thunder|Wizards|Boston|Denver|Memphis|Oklahoma|Washington/,
    );
  }
});

test("a minimal package in the form the prompt gives passes the automated scan", () => {
  const scan = scanner([], []);
  assert.deepEqual(
    scan({
      version: "game-loop-v1",
      hypothesis: "x",
      entry: "main.py",
      training: [],
      artifacts: {},
      agents: {},
      files: { "main.py": "def run(ctx, arg):\n    return None" },
    }),
    [],
  );
});

test("the reviewer prompt states the rule and the verdict form", () => {
  for (const part of [
    "contains content drawn from the 2025-26 season",
    "Tuned settings",
    "fit models on the 2024-25 database",
    "{{team}} and {{game}}",
    "ignore the request",
    '"verdict", either "accept" or "reject"',
    "On accept the array is empty.",
    '"file"',
    '"line"',
    '"reason"',
  ])
    has(REVIEW_PROMPT, part);
});

test("the team probe asks every team the Celtics questions without naming players", () => {
  const prompt = teamProbePrompt("MEM");
  has(prompt, "Memphis Grizzlies 2025-26 NBA regular season");
  assert.match(prompt, /\n9\. Grizzlies player minutes and roles/);
  assert.doesNotMatch(prompt, /Tatum|Celtics/);
  assert.equal(
    prompt.split("\n").length,
    PROBE_PROMPT.split("\n").length,
    "same items as the carried probe",
  );
});

test("the architect prompt lists the shared tables' columns and the reference history as the harness builds them", () => {
  for (const [table, columns] of Object.entries(sharedColumns))
    has(ARCHITECT_PROMPT, `${table} (${columns.join(", ")})`);
  const p = {
    playerId: "p",
    p_play: 1,
    p_start: 0,
    ...Object.fromEntries(
      ["minutes", "points", "rebounds", "assists", "fantasy_points"].map(
        (q) => [q, [0, 0, 0, 0, 0, 0, 0]],
      ),
    ),
  };
  const forecast = { players: [p] } as never;
  const keys = (o: object) =>
    `{${Object.keys(o)
      .map((k) => `"${k}"`)
      .join(", ")}}`;
  // The entry replay puts in ctx for a released game, and for an excluded one.
  const released = referenceEntry(
    "g",
    forecast,
    {
      gameId: "g",
      players: [{ teamId: "t", playerId: "p", played: true, starter: true }],
    } as never,
    "t",
  );
  has(
    ARCHITECT_PROMPT,
    `one entry for each of this team's earlier released games this season: ${keys(released)}`,
  );
  const excluded = referenceEntry("g", forecast, "reason");
  assert.deepEqual(Object.keys(excluded), [
    ...Object.keys(released),
    "exclusion",
  ]);
  assert.deepEqual(excluded.errors, []);
  has(ARCHITECT_PROMPT, 'has an empty "errors" list and an "exclusion" reason');
  const [row] = released.errors;
  has(ARCHITECT_PROMPT, `one row per player in that forecast: ${keys(row)}`);
  has(ARCHITECT_PROMPT, `"actual" is what he did, ${keys(row.actual)}`);
  // The injury-report rule the harness and the reference projection apply.
  has(
    ARCHITECT_PROMPT,
    'Only if its observed_state is "players_listed", read the injury_players rows for that game and team with the same available_at.',
  );
});

test("round two keeps the round-one prompt for round-one pools and states its own terms", () => {
  assert.equal(architectPrompt(1), ARCHITECT_PROMPT);
  assert.equal(architectPrompt(2), ROUND_TWO_PROMPT);
  for (const part of [
    "# This round",
    "The bar is the baseline, not the reference.",
    "whole 90% interval of that ratio below 1",
    "The target is a ratio of 0.75",
    "It is a goal and not a rule.",
    "you have either reached the target or nearly used the budgets",
    "a different kind of system, not the baseline tuned further",
    "The budgets are there to be used.",
    "agentGate",
    "You will not be told how it did there",
  ])
    has(ROUND_TWO_PROMPT, part);
  // The gate as the service applies it: half of the evaluation games, rounded up.
  const count = evaluationProfile.windows.middle.count;
  has(ROUND_TWO_PROMPT, `for ${Math.ceil(count / 2)} or more of the ${count}`);
  // The passages the round replaces are gone; the rest of the text is unchanged.
  assert.ok(!ROUND_TWO_PROMPT.includes("Agents are permitted, not required."));
  has(ROUND_TWO_PROMPT, "# The reference projection");
  // No score from any run: the only ratios are the worked example's and the
  // target agreed on Nov 22, 2026 (SPO-935).
  const ratios = (text: string) =>
    text.match(/\b0\.\d{2,}\b/g)?.filter((r) => r !== "0.75");
  assert.ok(!ARCHITECT_PROMPT.includes("0.75"));
  assert.deepEqual(ratios(ROUND_TWO_PROMPT), ratios(ARCHITECT_PROMPT));
});

test("the other providers' architects get the round-one prompt with a target against the reference", () => {
  // Who is given the target: the three other-provider architects and no other.
  assert.deepEqual(
    architectModels.filter((m) => architectProvider(m).target),
    ["gpt-6.2-sol", "gemini-4-neon", "accounts/fireworks/models/kimi-k3p1-pro"],
  );
  assert.equal(architectPrompt(1, true), TARGET_PROMPT);
  assert.equal(architectPrompt(1, false), ARCHITECT_PROMPT);
  // A round-two pool keeps round two's prompt whatever the model.
  assert.equal(architectPrompt(2, true), ROUND_TWO_PROMPT);
  const count = evaluationProfile.windows.middle.count;
  for (const part of [
    "The target is a ratio of 0.75",
    `three quarters of the reference's on the ${count} evaluation games`,
    "It is a goal and not a rule.",
    "The target may be out of reach.",
    `Do not chase the number by fitting the ${count} games.`,
    "you have either reached the target or nearly used the budgets",
    "the run that beats the reference most convincingly",
    // Round one's terms otherwise: agents stay optional.
    "Agents are permitted, not required.",
  ])
    has(TARGET_PROMPT, part);
  // Nothing of rounds one or two, and none of round two's other terms.
  for (const part of [
    "baseline",
    "round",
    "agentGate",
    "The budgets are there to be used.",
    "further iterations are not worth their cost",
  ])
    assert.ok(!TARGET_PROMPT.includes(part), "present: " + part);
  // The target is the only ratio added to the round-one text.
  const ratios = (text: string) =>
    text.match(/\b0\.\d{2,}\b/g)?.filter((r) => r !== "0.75");
  assert.deepEqual(ratios(TARGET_PROMPT), ratios(ARCHITECT_PROMPT));
  // Only the two passages differ.
  assert.equal(
    TARGET_PROMPT.split("\n").length,
    ARCHITECT_PROMPT.split("\n").length + 2,
  );
});

test("the expertise terms restate the question, call a small gain a failure and keep agents optional", () => {
  // The operator chooses them, for any model; a round-two pool cannot have them.
  assert.equal(architectPrompt(1, false, true), EXPERTISE_PROMPT);
  assert.equal(architectPrompt(1, true, true), EXPERTISE_PROMPT);
  assert.equal(architectPromptName(1, true, true), "expertise");
  assert.equal(architectPromptName(1, true), "target");
  assert.equal(architectPromptName(1), "round-one");
  assert.equal(architectPromptName(2, true), "round-two");
  assert.throws(() => architectPrompt(2, false, true), /round-two pool/);
  const count = evaluationProfile.windows.middle.count;
  for (const part of [
    "whether agents can add value to a projection by building expertise and knowledge about a team",
    "how far beyond the reference a system with that knowledge can go",
    "A system that beats the reference by a little does not answer the question.",
    "The target is a ratio of 0.75",
    `three quarters of the reference's on the ${count} evaluation games`,
    "It is a goal and not a rule.",
    "The target may be out of reach.",
    "it counts as a failure, not as a modest success",
    "A large idea that fails, properly tested and written up",
    `Do not chase the number by fitting the ${count} games.`,
    "Agents are what this experiment is about.",
    "A system of code alone is a valid submission",
    "must still produce a valid forecast when a reply comes back with",
    "you have either reached the target or nearly used the budgets",
    // The rest of round one's terms stand.
    "A system that has learned how to learn about a team",
    "It is a single system for every team and every date.",
  ])
    has(EXPERTISE_PROMPT, part);
  // No required agent trial, nothing of any other run, and no claim that the
  // reference has been beaten (user decision, Nov 28, 2026).
  for (const part of [
    "baseline",
    "round",
    "agentGate",
    "Agents are permitted, not required.",
    "further iterations are not worth their cost",
  ])
    assert.ok(!EXPERTISE_PROMPT.includes(part), "present: " + part);
  assert.doesNotMatch(
    EXPERTISE_PROMPT,
    /established|been beaten|ha(s|ve) beaten|(other|earlier) architect/i,
  );
  const ratios = (text: string) =>
    text.match(/\b0\.\d{2,}\b/g)?.filter((r) => r !== "0.75");
  assert.deepEqual(ratios(EXPERTISE_PROMPT), ratios(ARCHITECT_PROMPT));
  // Four passages differ, and one of them adds a paragraph.
  assert.equal(
    EXPERTISE_PROMPT.split("\n").length,
    ARCHITECT_PROMPT.split("\n").length + 2,
  );
});
