import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ElicitationMessage } from "./ElicitationMessage";

afterEach(() => {
  cleanup();
});

const ENDS = "Without an answer the turn ends, at the latest 3 hours after it began.";

it.each([
  [`Codex wants to use **shell**\n${ENDS}`, `Codex wants to use shell\n${ENDS}`, "shell"],
  // Any other second line is not ours.
  ["Codex wants to use **shell**\nto look", "Codex wants to use **shell**\nto look", undefined],
])("keeps the tool name bold above the line about the turn's end: %s", (message, text, tool) => {
  const { container } = render(<ElicitationMessage message={message} />);

  expect(container.textContent).toBe(text);
  expect(container.querySelector("strong")?.textContent).toBe(tool);
});
