import { describe, expect, it } from "vitest";
import { parseEvent } from "./sse";

describe("a live start failure", () => {
  it("is headed by the title its event carries in detail", () => {
    const event = parseEvent("response.error", {
      source: "execution",
      error: { code: "harness_not_configured", message: "m", detail: { title: "A title." } },
    });
    expect(event).toMatchObject({ error: { title: "A title." } });
  });
});
