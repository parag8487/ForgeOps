// SPDX-License-Identifier: Apache-2.0
/**
 * The backend as the screens see it: answers by method and path, and a record of what was asked. Only the network is
 * played. The API client, the stream reader and every component are the real ones.
 */
import { vi } from "vitest";

export interface Call {
  method: string;
  path: string;
  body: unknown;
  init: RequestInit;
}

type Answer = unknown | ((body: never, path: string) => unknown);

export class Refusal {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {}
}

/** The frames of a server-sent stream. */
export class Frames {
  constructor(readonly events: [string, Record<string, unknown>][]) {}
}

/** A stream that stays open and is spoken to frame by frame. */
export class LiveFrames {
  private controller!: ReadableStreamDefaultController<Uint8Array>;
  private readonly body = new ReadableStream<Uint8Array>({
    start: (controller) => void (this.controller = controller),
  });
  readonly response = new Response(this.body, {
    headers: { "content-type": "text/event-stream" },
  });

  say(event: string, data: unknown): void {
    const frame = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
    this.controller.enqueue(new TextEncoder().encode(frame));
  }

  end(): void {
    this.controller.close();
  }

  /** What a browser reports when the server is gone in the middle of an answer. */
  breakOff(): void {
    this.controller.error(new TypeError("network error"));
  }
}

export class FakeServer {
  readonly calls: Call[] = [];
  private readonly routes: [string, RegExp, Answer][] = [];

  /** `on("GET /projects/:id", answer)`. The latest one for a path wins, so a test can change its mind. */
  on(route: string, answer: Answer): this {
    const [method, path] = route.split(" ");
    const pattern = new RegExp(`^${path.replace(/:[a-z]+/gi, "[^/?]+")}(\\?.*)?$`);
    this.routes.unshift([method, pattern, answer]);
    return this;
  }

  made(method: string, part: string): Call[] {
    return this.calls.filter((call) => call.method === method && call.path.includes(part));
  }

  install(): this {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
        const url = new URL(String(input), "http://localhost");
        const path = `${url.pathname.replace(/^.*?\/api\/v1/, "")}${url.search}`;
        const method = (init.method ?? "GET").toUpperCase();
        const body: unknown = init.body ? JSON.parse(String(init.body)) : undefined;
        this.calls.push({ method, path, body, init });
        const route = this.routes.find(([m, pattern]) => m === method && pattern.test(path));
        const found = route?.[2];
        const answer = typeof found === "function" ? await found(body as never, path) : found;
        if (route === undefined)
          return this.problem(new Refusal(404, `nothing serves ${method} ${path}`));
        if (answer instanceof Refusal) return this.problem(answer);
        if (answer instanceof LiveFrames) return answer.response;
        if (answer instanceof Frames) {
          const text = answer.events
            .map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
            .join("");
          return new Response(text, { headers: { "content-type": "text/event-stream" } });
        }
        return new Response(JSON.stringify(answer ?? null), {
          headers: { "content-type": "application/json" },
        });
      }),
    );
    return this;
  }

  private problem({ status, detail }: Refusal): Response {
    return new Response(
      JSON.stringify({ type: "https://errors.test/refused", title: "Refused", status, detail }),
      { status, headers: { "content-type": "application/problem+json" } },
    );
  }
}
