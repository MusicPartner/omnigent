// A ``request_secret`` card marks its field ``writeOnly``; the value must be
// typed into a hidden field, never shown as plain text.

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ElicitationSchemaForm, schemaFields } from "./ElicitationSchemaForm";

afterEach(cleanup);

function renderField(prop: Record<string, unknown>): HTMLElement {
  const fields = schemaFields({ properties: { value: { title: "Value", ...prop } } });
  render(<ElicitationSchemaForm fields={fields} onSubmit={() => {}} onReject={() => {}} />);
  return screen.getByLabelText(/Value/);
}

describe("a writeOnly field", () => {
  it("hides a string and keeps browsers from saving it", () => {
    const input = renderField({ type: "string", writeOnly: true });
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("autocomplete", "off");
  });

  it.each([
    [{ type: "string" }, "text", null],
    [{ type: "string", writeOnly: false }, "text", null],
    [{ type: "integer" }, "number", null],
    [{ type: "number", writeOnly: true }, "number", "off"],
  ])("renders %j as a visible %s input", (prop, type, autoComplete) => {
    const input = renderField(prop);
    expect(input).toHaveAttribute("type", type);
    expect(input.getAttribute("autocomplete")).toBe(autoComplete);
  });
});
