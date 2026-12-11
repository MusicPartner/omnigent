// Fork cases for `parseSseStream`'s readiness callback, kept out of the upstream `sse.test.ts`.

import { describe, expect, it } from "vitest";
import { parseSseStream } from "./sse";

describe("parseSseStream readiness callback", () => {
  it("reports an ignored session heartbeat as soon as the wire frame arrives", async () => {
    let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
    const stream = new ReadableStream<Uint8Array>({
      start(next) {
        controller = next;
      },
    });
    const seen: string[] = [];
    const events: unknown[] = [];

    controller!.enqueue(new TextEncoder().encode("event: session.heartbeat\ndata: {}\n\n"));
    controller!.close();
    for await (const event of parseSseStream(stream, undefined, (eventType) =>
      seen.push(eventType),
    )) {
      events.push(event);
    }

    expect(seen).toEqual(["session.heartbeat"]);
    expect(events).toEqual([]);
  });
});
