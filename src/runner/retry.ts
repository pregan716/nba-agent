import { APIConnectionError } from "@anthropic-ai/sdk";
import { setTimeout as delay } from "node:timers/promises";
import type { RunConfig } from "./config.js";

export function modelError(error: any) {
  const clean = (value: unknown) => {
    let text = String(value ?? "");
    for (const [key, secret] of Object.entries(process.env))
      if (
        /KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL/i.test(key) &&
        secret &&
        secret.length >= 8
      )
        text = text.split(secret).join("[REDACTED]");
    return text
      .replace(/\b(?:sk-|Bearer\s+)[\w.-]+/gi, "[REDACTED]")
      .replace(
        /((?:api[_-]?key|authorization|token|secret|password)["']?\s*[=:]\s*["']?)[^\s,;"']+/gi,
        "$1[REDACTED]",
      )
      .slice(0, 4096);
  };
  return {
    status: Number.isInteger(error?.status) ? error.status : null,
    type: clean(
      error?.error?.error?.type ??
        error?.error?.type ??
        error?.type ??
        error?.constructor?.name ??
        "Error",
    ),
    requestId:
      clean(
        error?.requestID ??
          error?.request_id ??
          error?.headers?.get?.("request-id") ??
          error?.headers?.["request-id"],
      ) || null,
    message: clean(
      error?.error?.error?.message ??
        error?.error?.message ??
        error?.message ??
        error,
    ),
  };
}
export function transientModelFailure(
  error: any,
  scope: "runner" | "architect" = "runner",
): boolean {
  if (typeof error?.status === "number")
    return (
      [500, 502, 503, 529, 408].includes(error.status) ||
      (scope === "architect" && error.status === 429)
    );
  return (
    error instanceof APIConnectionError ||
    ["APIConnectionError", "APIConnectionTimeoutError"].includes(error?.name) ||
    [
      "ECONNRESET",
      "ECONNREFUSED",
      "ETIMEDOUT",
      "EPIPE",
      "ENETUNREACH",
      "EHOSTUNREACH",
      "EAI_AGAIN",
      "UND_ERR_SOCKET",
      "UND_ERR_CONNECT_TIMEOUT",
    ].includes(error?.code ?? error?.cause?.code)
  );
}

/** Whether a request failed while its connection was being made, so that
 * nothing was sent and nothing can have been billed. A hostname with several
 * addresses reports one error for each address tried. */
export function connectFailure(error: any): boolean {
  const codes = [
    "ETIMEDOUT",
    "ECONNREFUSED",
    "ENETUNREACH",
    "EHOSTUNREACH",
    "EADDRNOTAVAIL",
  ];
  for (let e = error, depth = 0; e && depth < 5; e = e.cause, depth++) {
    if (e.code === "UND_ERR_CONNECT_TIMEOUT" || e.code === "EAI_AGAIN")
      return true;
    const parts: any[] = Array.isArray(e.errors) ? e.errors : [e];
    if (
      parts.length &&
      parts.every((p) => p?.syscall === "connect" && codes.includes(p.code))
    )
      return true;
  }
  return false;
}

/** Runs a call again, at most twice, when it failed while connecting. */
export async function retryConnect<T>(
  call: () => Promise<T>,
  signal: AbortSignal,
  failed: (attempt: number) => void = () => {},
  waits: readonly number[] = connectRetryWaits,
): Promise<T> {
  for (let attempt = 1; ; attempt++)
    try {
      signal.throwIfAborted();
      return await call();
    } catch (error) {
      if (signal.aborted || !connectFailure(error) || attempt > waits.length)
        throw error;
      failed(attempt);
      await delay(waits[attempt - 1], undefined, { signal });
    }
}
export const connectRetryWaits: readonly number[] = [1000, 3000];

export function unbilledProviderFailure(error: unknown) {
  const status = (error as { status?: unknown } | null)?.status;
  return (
    typeof status === "number" &&
    status >= 400 &&
    status < 500 &&
    status !== 408
  );
}

function rateLimitDelay(error: any): number | undefined {
  if (error?.status !== 429) return undefined;
  const header =
    error.headers?.get?.("retry-after") ?? error.headers?.["retry-after"];
  if (!header) return 0;
  if (/^\d+(?:\.\d+)?$/.test(header)) return Number(header) * 1000;
  return Math.max(0, Date.parse(header) - Date.now()) || 0;
}

/** The deadline bounds retry starts, never an in-flight generation. */
export async function retryModel<T>(
  call: (signal: AbortSignal) => Promise<T>,
  parent: AbortSignal,
  config: Pick<RunConfig, "recovery">,
  failed: (error: unknown, attempt: number, terminal: boolean) => void,
  scope: "runner" | "architect" = "runner",
): Promise<{ value: T; retries: number }> {
  const policy = {
    retries: 3,
    baseMs: 2000,
    capMs: 30000,
    totalMs: 60000,
    ...config.recovery?.model,
  };
  const signal = parent;
  const runnerDeadline = Date.now() + policy.totalMs;
  let rejectAbort!: (reason: unknown) => void;
  const aborted = new Promise<never>((_, reject) => {
    rejectAbort = reject;
  });
  // Parent may already be cancelled before the first provider invocation.
  void aborted.catch(() => {});
  const onAbort = () => rejectAbort(signal.reason);
  signal.addEventListener("abort", onAbort, { once: true });
  if (signal.aborted) onAbort();
  try {
    for (let attempt = 0; ; attempt++) {
      try {
        signal.throwIfAborted();
        const value = await Promise.race([call(signal), aborted]);
        return { value, retries: attempt };
      } catch (error) {
        // Long architect generations may take minutes before a stream fails.
        // Bound each recovery wait and the attempt count independently.
        const end =
          scope === "architect" ? Date.now() + policy.totalMs : runnerDeadline;
        const retryAfter =
          scope === "architect" ? rateLimitDelay(error) : undefined;
        const backoff =
          Math.min(policy.capMs, policy.baseMs * 2 ** attempt) *
          (0.5 + Math.random() * 0.5);
        const wait = Math.max(backoff, retryAfter ?? 0);
        const terminal =
          signal.aborted ||
          !transientModelFailure(error, scope) ||
          attempt >= policy.retries ||
          Date.now() + wait >= end;
        if (terminal) {
          failed(error, attempt + 1, true);
          throw error;
        }
        try {
          await delay(wait, undefined, { signal });
        } catch (cancelled) {
          failed(error, attempt + 1, true);
          throw cancelled;
        }
        // A delayed timer/event loop must not start another request past the
        // retry window. Record this failed attempt once with its final outcome.
        const expired = Date.now() >= end;
        failed(error, attempt + 1, expired);
        if (expired) throw error;
      }
    }
  } finally {
    signal.removeEventListener("abort", onAbort);
  }
}

/** Architect and leakage reviewer policy. Replay agents keep their own policy. */
export async function retryArchitectProvider<T>(
  call: (signal: AbortSignal) => Promise<T>,
  signal: AbortSignal,
) {
  return (await retryModel(call, signal, {}, () => {}, "architect")).value;
}
