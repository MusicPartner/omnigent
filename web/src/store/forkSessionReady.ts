interface StreamReadiness {
  promise: Promise<void>;
  resolve: () => void;
  reject: (reason: unknown) => void;
  settled: boolean;
  state: "connecting" | "awaiting_ready" | "failed";
}

// A controller is installed in the conversation entry before its SSE pump has
// received the server's ready heartbeat. Sends must wait for that handshake or
// a fast first turn can publish into the live-tail gap and lose every response.
const streamReadinessByController = new WeakMap<AbortController, StreamReadiness>();
const STREAM_READY_TIMEOUT_MS = 120_000;

export function streamReadiness(controller: AbortController): StreamReadiness {
  const existing = streamReadinessByController.get(controller);
  if (existing !== undefined) return existing;
  let resolvePromise!: () => void;
  let rejectPromise!: (reason: unknown) => void;
  const promise = new Promise<void>((resolve, reject) => {
    resolvePromise = resolve;
    rejectPromise = reject;
  });
  // A stream can be torn down without any send waiting on it. Keep that
  // lifecycle rejection from becoming an unhandled promise rejection while
  // preserving the rejection for a concurrent sender.
  void promise.catch(() => {});
  const readiness = {
    promise,
    resolve: resolvePromise,
    reject: rejectPromise,
    settled: false,
    state: "connecting" as const,
  };
  streamReadinessByController.set(controller, readiness);
  return readiness;
}

export function markStreamReady(controller: AbortController): void {
  const readiness = streamReadiness(controller);
  if (readiness.settled) return;
  readiness.settled = true;
  readiness.resolve();
}

export function markStreamAttemptStarted(controller: AbortController): void {
  const readiness = streamReadiness(controller);
  if (!readiness.settled) readiness.state = "connecting";
}

export function markStreamAttemptFailed(controller: AbortController): void {
  const readiness = streamReadiness(controller);
  if (!readiness.settled) readiness.state = "failed";
}

export function markStreamAwaitingReady(controller: AbortController): void {
  const readiness = streamReadiness(controller);
  if (!readiness.settled) readiness.state = "awaiting_ready";
}

export function failStreamReadiness(controller: AbortController, reason: unknown): void {
  const readiness = streamReadiness(controller);
  if (readiness.settled) return;
  readiness.settled = true;
  readiness.reject(reason);
}

export async function waitForStreamReady(controller: AbortController): Promise<void> {
  const readiness = streamReadinessByController.get(controller);
  if (readiness === undefined) return;
  // Preserve the existing graceful-degradation path: if the stream endpoint
  // is currently returning HTTP/network failures, the message may still post
  // while the pump retries. Once a valid SSE response exists, the send waits
  // for its ready frame so the live tail cannot miss the turn.
  if (readiness.state === "failed") return;
  let timer: ReturnType<typeof setTimeout> | null = null;
  try {
    await Promise.race([
      readiness.promise,
      new Promise<void>((_, reject) => {
        timer = setTimeout(() => {
          const error = new Error("session stream did not become ready");
          failStreamReadiness(controller, error);
          controller.abort();
          reject(error);
        }, STREAM_READY_TIMEOUT_MS);
      }),
    ]);
  } finally {
    if (timer !== null) clearTimeout(timer);
  }
}

/** Wait for the conversation's stream handshake, if it has a live controller. */
export async function waitForBoundStreamReady(
  controller: AbortController | null | undefined,
): Promise<void> {
  if (controller !== null && controller !== undefined) await waitForStreamReady(controller);
}

/**
 * Pass bytes through unchanged and mark the stream ready on the first complete
 * `event:`/`data:` pair, matching the SSE parser's own acknowledgement rule.
 */
export function tapStreamReady(
  controller: AbortController,
  body: ReadableStream<Uint8Array>,
): ReadableStream<Uint8Array> {
  const decoder = new TextDecoder("utf-8");
  let buf = "";
  let hasEvent = false;
  let acknowledged = false;
  const scan = (chunk: string) => {
    buf += chunk;
    let idx = buf.indexOf("\n");
    while (idx !== -1 && !acknowledged) {
      let line = buf.slice(0, idx);
      buf = buf.slice(idx + 1);
      if (line.endsWith("\r")) line = line.slice(0, -1);
      if (line.startsWith("event: ")) {
        hasEvent = true;
      } else if (line.startsWith("data: ")) {
        const data = line.slice(6);
        if (data.trim() === "[DONE]") {
          acknowledged = true;
        } else if (hasEvent) {
          try {
            JSON.parse(data);
            markStreamReady(controller);
            acknowledged = true;
          } catch {
            hasEvent = false;
          }
        }
      } else if (line === "") {
        hasEvent = false;
      }
      idx = buf.indexOf("\n");
    }
    if (acknowledged) buf = "";
  };
  return body.pipeThrough(
    new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, out) {
        if (!acknowledged) scan(decoder.decode(chunk, { stream: true }));
        out.enqueue(chunk);
      },
    }),
  );
}

/**
 * Open one stream attempt and record its outcome for `waitForStreamReady`:
 * connecting while pending, failed on a network error or a non-SSE answer,
 * awaiting the ready frame once a valid SSE response arrives. An aborted
 * attempt leaves the state untouched; the pump settles readiness on exit.
 */
export async function trackStreamOpen(
  controller: AbortController,
  open: () => Promise<Response>,
): Promise<Response> {
  markStreamAttemptStarted(controller);
  let response: Response;
  try {
    response = await open();
  } catch (err) {
    if (!(err instanceof Error && err.name === "AbortError")) markStreamAttemptFailed(controller);
    throw err;
  }
  const contentType = response.headers.get("content-type") ?? "";
  if (response.ok && response.body && contentType.toLowerCase().includes("text/event-stream")) {
    markStreamAwaitingReady(controller);
  } else {
    markStreamAttemptFailed(controller);
  }
  return response;
}
