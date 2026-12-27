// A closing menu hands focus back to its chip, and the chip's tooltip opens on focus. It stayed
// over the composer after a pick, and after a slow close once the person was somewhere else.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { ComposerPermissionPicker } from "./ComposerControls";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const OPTIONS = [
  { value: "default", label: "Manual" },
  { value: "plan", label: "Plan" },
];

/** Keeps a closed menu mounted until its `animationend`, as a slow browser does. */
function holdCloseAnimation() {
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((node, pseudo) => {
    const style = computed(node, pseudo);
    if (node.getAttribute("role") === "menu") {
      Object.defineProperty(style, "animationName", {
        get: () => (node.getAttribute("data-state") === "closed" ? "exit" : "enter"),
      });
    }
    return style;
  });
}

it.each([
  ["at once", false],
  ["after the person has moved on", true],
])("opens no tooltip when the menu closes %s", async (_when, slow) => {
  const user = userEvent.setup();
  if (slow) holdCloseAnimation();
  render(
    <>
      <ComposerPermissionPicker
        label="Permission mode"
        value="Manual"
        options={OPTIONS}
        onSelect={() => {}}
      />
      <button type="button">Elsewhere</button>
    </>,
  );
  const chip = screen.getByTestId("composer-permission-chip");

  await user.click(chip);
  await user.click(screen.getByTestId("composer-permission-option-plan"));
  if (slow) {
    await user.click(screen.getByText("Elsewhere"));
    const end = new Event("animationend", { bubbles: true });
    fireEvent(screen.getByRole("menu"), Object.assign(end, { animationName: "exit" }));
  }

  await waitFor(() => expect(chip).toHaveFocus());
  expect(screen.queryByRole("tooltip")).toBeNull();

  // Keyboard focus still names the mode.
  await user.tab();
  await user.tab({ shift: true });
  expect(await screen.findByRole("tooltip")).toHaveTextContent("Permission mode: Manual");
});
