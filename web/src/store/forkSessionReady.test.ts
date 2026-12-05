import { describe, expect, it } from "vitest";
import {
  failStreamReadiness,
  streamReadiness,
  tapStreamReady,
  trackStreamOpen,
  waitForStreamReady,
} from "./forkSessionReady";

function sseResponse(init: { status?: number; contentType?: string } = {}): Response {
  return new Response("event: x\ndata: {}\n\n", {
    status: init.status ?? 200,
    headers: { "content-type": init.contentType ?? "text/event-stream" },
  });
}

describe("trackStreamOpen", () => {
  it("marks a valid SSE response as awaiting the ready frame", async () => {
    const controller = new AbortController();
    await trackStreamOpen(controller, () => Promise.resolve(sseResponse()));
    expect(streamReadiness(controller).state).toBe("awaiting_ready");
  });

  it.each([
    ["an HTTP error", { status: 502 }],
    ["a non-SSE answer", { contentType: "text/html" }],
  ])("marks %s as failed so a send does not wait", async (_name, init) => {
    const controller = new AbortController();
    await trackStreamOpen(controller, () => Promise.resolve(sseResponse(init)));
    expect(streamReadiness(controller).state).toBe("failed");
    await expect(waitForStreamReady(controller)).resolves.toBeUndefined();
  });

  it("marks a network error as failed and rethrows it", async () => {
    const controller = new AbortController();
    await expect(
      trackStreamOpen(controller, () => Promise.reject(new TypeError("offline"))),
    ).rejects.toThrow("offline");
    expect(streamReadiness(controller).state).toBe("failed");
  });

  it("leaves the state connecting when only the attempt was aborted", async () => {
    const controller = new AbortController();
    const abort = Object.assign(new Error("aborted"), { name: "AbortError" });
    await expect(trackStreamOpen(controller, () => Promise.reject(abort))).rejects.toBe(abort);
    expect(streamReadiness(controller).state).toBe("connecting");
  });

  it("resets a failed state to connecting when the next attempt starts", async () => {
    const controller = new AbortController();
    await trackStreamOpen(controller, () => Promise.resolve(sseResponse({ status: 500 })));
    let release!: (response: Response) => void;
    const pending = trackStreamOpen(
      controller,
      () =>
        new Promise<Response>((resolve) => {
          release = resolve;
        }),
    );
    expect(streamReadiness(controller).state).toBe("connecting");
    release(sseResponse());
    await pending;
    expect(streamReadiness(controller).state).toBe("awaiting_ready");
  });
});

describe("stream readiness", () => {
  it("resolves a waiting send on the first complete event frame", async () => {
    const controller = new AbortController();
    streamReadiness(controller).state = "awaiting_ready";
    const waiting = waitForStreamReady(controller);
    const body = new Response("event: session.heartbeat\ndata: {}\n\n").body!;
    await new Response(tapStreamReady(controller, body)).text();
    await expect(waiting).resolves.toBeUndefined();
  });

  it("rejects a waiting send when the stream is failed", async () => {
    const controller = new AbortController();
    streamReadiness(controller).state = "awaiting_ready";
    const waiting = waitForStreamReady(controller);
    failStreamReadiness(controller, new Error("gone"));
    await expect(waiting).rejects.toThrow("gone");
  });
});
