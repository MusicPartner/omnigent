// A ``request_secret`` card marks its field ``writeOnly``; the value must be
// typed into a hidden field, never shown as plain text.

import { describe, expect, it } from "vitest";
import { inputType } from "./ElicitationSchemaForm";

describe("inputType", () => {
  it("hides a writeOnly string", () => {
    expect(inputType({ type: "string", writeOnly: true })).toBe("password");
  });

  it("keeps plain strings and numbers visible", () => {
    expect(inputType({ type: "string" })).toBe("text");
    expect(inputType({ type: "string", writeOnly: false })).toBe("text");
    expect(inputType({ type: "integer" })).toBe("number");
    expect(inputType({ type: "number", writeOnly: true })).toBe("number");
  });
});
