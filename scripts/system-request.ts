// Assembles a hand-built system (SPO-947) into an evaluation request.
//
//   tsx scripts/system-request.ts systems/minutes-v1 test TEAM:GAME [TEAM:GAME ...]
//   tsx scripts/system-request.ts systems/minutes-v1 full
//
// The directory holds package.json, the package's Python files and its
// prompts. An agent prompt written as "@path" is read from that file. The
// result is checked against the package schema and printed to stdout; the
// package hash goes to stderr.
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { readPackage } from "../src/game-loop/package.js";

export function systemPackage(dir: string) {
  const raw = JSON.parse(readFileSync(join(dir, "package.json"), "utf8"));
  for (const agent of Object.values<{ prompt: string }>(raw.agents ?? {}))
    if (agent.prompt.startsWith("@"))
      agent.prompt = readFileSync(join(dir, agent.prompt.slice(1)), "utf8");
  raw.files = Object.fromEntries(
    readdirSync(dir)
      .filter((f) => f.endsWith(".py"))
      .sort()
      .map((f) => [f, readFileSync(join(dir, f), "utf8")]),
  );
  return readPackage(raw);
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const [dir, kind, ...games] = process.argv.slice(2);
  if (
    !dir ||
    !["test", "full"].includes(kind) ||
    (kind === "full") !== !games.length
  )
    throw Error(
      "Usage: tsx scripts/system-request.ts DIRECTORY test TEAM:GAME ... | full",
    );
  const { pkg, hash } = systemPackage(dir);
  console.error(hash);
  console.log(
    JSON.stringify(
      kind === "full"
        ? { kind, package: pkg }
        : {
            kind,
            package: pkg,
            games: games.map((g) => {
              const [teamId, gameId] = g.split(":");
              if (!teamId || !gameId) throw Error("Write a game as TEAM:GAME");
              return { teamId, gameId };
            }),
          },
    ),
  );
}
