import { ForecastBudgetNotices } from "../harness/forecast-budget.js";
import { retryModel, modelError } from "./retry.js";
import { VERSION } from "@anthropic-ai/sdk/version";
import Anthropic from "@anthropic-ai/sdk";
import type {
  MessageCreateParamsNonStreaming,
  Message,
} from "@anthropic-ai/sdk/resources/messages";
import type { MessageCountTokensParams as BetaCountParams } from "@anthropic-ai/sdk/resources/beta/messages/messages";
import { createServer, type Server } from "node:http";
import { randomBytes } from "node:crypto";
import {
  Budget,
  LimitError,
  normalizeUsage,
  tokenTotal,
  chargedInputEstimate,
  cost,
} from "./budget.js";
export const SDK_VERSION: string = VERSION;
export interface ModelProvider {
  count(
    request: MessageCreateParamsNonStreaming,
    signal: AbortSignal,
  ): Promise<number>;
  create(
    request: MessageCreateParamsNonStreaming,
    signal: AbortSignal,
  ): Promise<Message>;
}
/** Construct only in the trusted runner process. No credential or client is passed to a harness. */
export function anthropicProvider(
  apiKey: string,
  baseURL?: string,
  fetch?: typeof globalThis.fetch,
): ModelProvider {
  const client = new Anthropic({ apiKey, baseURL, maxRetries: 0, fetch });
  return {
    async count(r, signal) {
      const { max_tokens, stream, output_config, ...input } = r;
      // A request built for the beta endpoint names its betas, and may use
      // shapes only that endpoint accepts, so it is counted there.
      if ("betas" in input)
        return (
          await client.beta.messages.countTokens(
            input as unknown as BetaCountParams,
            { signal },
          )
        ).input_tokens;
      return (await client.messages.countTokens(input, { signal }))
        .input_tokens;
    },
    create: (r, signal) => client.messages.stream(r, { signal }).finalMessage(),
  };
}
export interface ModelEndpoint {
  baseURL: string;
  apiKey: string;
}
export class MeteringProxy {
  #server: Server;
  #scopes = new Map<
    string,
    {
      budget: Budget;
      signal: AbortSignal;
      busy: boolean;
      closed: boolean;
      pending: Promise<void> | null;
      /** Preflight count of the previous request in this scope, for the cache estimate. */
      previousCount: number;
      forecastBudget?: ForecastBudgetNotices;
    }
  >();
  #url = "";
  constructor(private provider: ModelProvider) {
    this.#server = createServer(async (req, res) => {
      const key =
        req.headers["x-api-key"] ??
        req.headers.authorization?.replace(/^Bearer /, "");
      const scope = typeof key === "string" ? this.#scopes.get(key) : undefined;
      const respond = (status: number, body: unknown) => {
        res.writeHead(status, { "content-type": "application/json" });
        res.end(JSON.stringify(body));
      };
      if (!scope || scope.closed || scope.signal.aborted)
        return respond(401, {
          type: "error",
          error: { type: "authentication_error", message: "Expired session" },
        });
      if (
        req.method !== "POST" ||
        !(req.url === "/v1/messages" || req.url === "/v1/messages?beta=true")
      )
        return respond(404, {
          error: { message: "Only /v1/messages is available" },
        });
      if (scope.busy)
        return respond(409, {
          error: { message: "Concurrent model calls are refused" },
        });
      scope.busy = true;
      let done!: () => void;
      scope.pending = new Promise<void>((resolve) => {
        done = resolve;
      });
      let upstreamErrorRecorded = false;
      try {
        const failed = (error: unknown, attempt: number, terminal: boolean) => {
          upstreamErrorRecorded = true;
          scope.budget.record.append("model_error", scope.budget.scope, {
            ...modelError(error),
            attempt,
            terminal,
            limit: null,
          });
        };
        let body = "";
        for await (const chunk of req) {
          body += chunk;
          if (Buffer.byteLength(body) > 2_000_000)
            throw Error("Request too large");
        }
        if (scope.closed || scope.signal.aborted) throw Error("Session closed");
        const payload = JSON.parse(body);
        const request = this.request(payload, scope.budget);
        const delivery = scope.forecastBudget?.annotate(request, scope.budget);
        const { value: count } = await retryModel(
          (signal) => this.provider.count(request, signal),
          scope.signal,
          scope.budget.config,
          failed,
        );
        upstreamErrorRecorded = false;
        if (!Number.isSafeInteger(count) || count < 0)
          throw Error("Invalid input token count");
        if (scope.closed || scope.signal.aborted) throw Error("Session closed");
        const remaining = scope.budget.remaining().tokens;
        const weight = scope.budget.config.budget.cacheReadWeight ?? 1;
        const charged = chargedInputEstimate(
          count,
          scope.previousCount,
          weight,
        );
        // The provider's preflight count is an estimate, and the cached share is
        // estimated from the previous request in this scope. Preserve actual SDK
        // usage and stop on any overrun; never silently erase it to fit the budget.
        request.max_tokens = Math.min(request.max_tokens, remaining - charged);
        if (request.max_tokens < 1) scope.budget.block("tokens");
        const reservation = scope.budget.reserve(
          charged + request.max_tokens,
          0,
          "model",
        );
        scope.budget.record.append("model_request", scope.budget.scope, {
          reservation,
          request,
          inputEstimate: count,
          chargedEstimate: charged,
          cacheReadWeight: weight,
        });
        scope.previousCount = count;
        // On transport failure/crash the reservation remains charged, since the
        // provider may have generated a response we never received. Retries share it.
        const { value: response, retries } = await retryModel(
          (signal) => this.provider.create(request, signal),
          scope.signal,
          scope.budget.config,
          failed,
        );
        upstreamErrorRecorded = false;
        const usage = normalizeUsage(response.usage);
        scope.budget.record.append("model_response", scope.budget.scope, {
          reservation,
          response,
          retries,
          usage,
        });
        if (delivery)
          scope.budget.record.append(
            "budget_warning_delivered",
            scope.budget.scope,
            { reservation, ...delivery },
          );
        scope.budget.settle(reservation, tokenTotal(usage, weight), 0, {
          usage,
          usd: cost(usage, scope.budget.config.budget.price),
          priceId: scope.budget.config.budget.price.id,
        });
        if (scope.budget.remaining().warning)
          scope.budget.record.append(
            "budget_warning",
            scope.budget.scope,
            scope.budget.remaining(),
          );
        if (payload.stream === true) {
          res.writeHead(200, { "content-type": "text/event-stream" });
          const emit = (type: string, data: object) =>
            res.write(
              `event: ${type}\ndata: ${JSON.stringify({ type, ...data })}\n\n`,
            );
          // Transport adaptation only: upstream requests, reservations, and usage
          // stay on the same metered path as the homemade harness.
          emit("message_start", {
            message: {
              ...response,
              content: [],
              stop_reason: null,
              stop_sequence: null,
              usage: { ...response.usage, output_tokens: 0 },
            },
          });
          for (const [index, block] of response.content.entries()) {
            if (block.type === "tool_use") {
              emit("content_block_start", {
                index,
                content_block: { ...block, input: {} },
              });
              emit("content_block_delta", {
                index,
                delta: {
                  type: "input_json_delta",
                  partial_json: JSON.stringify(block.input),
                },
              });
            } else {
              emit("content_block_start", { index, content_block: block });
            }
            emit("content_block_stop", { index });
          }
          emit("message_delta", {
            delta: {
              stop_reason: response.stop_reason,
              stop_sequence: response.stop_sequence,
            },
            usage: response.usage,
          });
          emit("message_stop", {});
          res.end();
        } else respond(200, response);
      } catch (e) {
        if (!upstreamErrorRecorded)
          scope.budget.record.append("model_error", scope.budget.scope, {
            ...modelError(e),
            terminal: true,
            limit: e instanceof LimitError ? e.limit : null,
          });
        respond(e instanceof LimitError ? 429 : 502, {
          type: "error",
          error: {
            type: e instanceof LimitError ? "rate_limit_error" : "api_error",
            message:
              e instanceof LimitError ? e.message : "Model request failed",
          },
        });
      } finally {
        scope.busy = false;
        done();
      }
    });
    this.#server.requestTimeout = 30_000;
  }
  request(body: any, budget: Budget): MessageCreateParamsNonStreaming {
    if (!body || typeof body !== "object")
      throw Error("Message request required");
    const allowed = new Set([
      "model",
      "max_tokens",
      "messages",
      "system",
      "tools",
      "tool_choice",
      "stream",
      "thinking",
      "output_config",
    ]);
    if (Object.keys(body).some((k) => !allowed.has(k)))
      throw Error(
        `Unsupported model request field: ${Object.keys(body)
          .filter((k) => !allowed.has(k))
          .join(", ")}`,
      );
    if (
      !Array.isArray(body.messages) ||
      !Number.isSafeInteger(body.max_tokens) ||
      body.max_tokens < 1
    )
      throw Error("Invalid model request");
    // Server-side tools, remote content and hosted file references would bypass P3.
    const inspect = (v: any): void => {
      if (!v || typeof v !== "object") return;
      if (
        v.type &&
        ["url", "file", "image", "document", "container_upload"].includes(
          v.type,
        )
      )
        throw Error("External content is not permitted");
      for (const child of Object.values(v)) inspect(child);
    };
    inspect(body);
    if (
      body.tools &&
      (!Array.isArray(body.tools) ||
        body.tools.some((t: any) => t.type && t.type !== "custom"))
    )
      throw Error("Server tools are not permitted");
    return {
      ...body,
      stream: false,
      model: "claude-opus-4-6",
      thinking: { type: budget.config.harness.loop.thinking },
      output_config: { effort: budget.config.harness.loop.effort },
    };
  }
  /** Trusted housekeeping only; never exposed on the analyst HTTP endpoint. */
  countMemory(request: MessageCreateParamsNonStreaming, signal: AbortSignal) {
    return this.provider.count(request, signal);
  }
  async listen(): Promise<void> {
    await new Promise<void>((resolve) =>
      this.#server.listen(0, "127.0.0.1", resolve),
    );
    const address = this.#server.address();
    if (!address || typeof address === "string")
      throw Error("No proxy address");
    this.#url = `http://127.0.0.1:${address.port}`;
  }
  issue(budget: Budget, signal: AbortSignal): ModelEndpoint {
    if (!this.#url) throw Error("Proxy not listening");
    if (budget.config.harness.sdkVersion !== SDK_VERSION)
      throw Error("Harness SDK version does not match installed SDK");
    const apiKey = randomBytes(32).toString("hex");
    this.#scopes.set(apiKey, {
      budget,
      signal,
      busy: false,
      closed: false,
      pending: null,
      previousCount: 0,
      forecastBudget:
        budget.config.profile.memory.version === "forecast-memory-v1"
          ? new ForecastBudgetNotices()
          : undefined,
    });
    return Object.freeze({ baseURL: this.#url, apiKey });
  }
  busy(endpoint: ModelEndpoint): boolean {
    return this.#scopes.get(endpoint.apiKey)?.busy ?? false;
  }
  async revoke(endpoint: ModelEndpoint): Promise<void> {
    const scope = this.#scopes.get(endpoint.apiKey);
    if (!scope) return;
    scope.closed = true;
    await scope.pending;
    this.#scopes.delete(endpoint.apiKey);
  }
  async close(): Promise<void> {
    for (const scope of this.#scopes.values()) scope.closed = true;
    await Promise.all([...this.#scopes.values()].map((s) => s.pending));
    await new Promise<void>((resolve, reject) =>
      this.#server.close((e) => (e ? reject(e) : resolve())),
    );
  }
}
