import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { BlockStream } from "@/lib/blockStream";
import { buildBubbles } from "@/lib/renderItems";
import { parseEventLines } from "@/lib/sse";
import { ApprovalCard, ElicitationCard } from "./ApprovalCard";

afterEach(() => {
  cleanup();
});

const COMMAND = `Get-ChildItem ${"x".repeat(2000)}; Remove-Item report.txt`;

/** A preview as the permission hooks write it: the input cut at 1024 characters. */
const cutCall = (tool: string, input: object) => `${tool}(${JSON.stringify(input).slice(0, 1024)})`;

const props = {
  elicitationId: "elic_cut",
  message: "GitHub Copilot wants to call a tool",
  phase: "pre_tool_use",
  policyName: "copilot_native_permission",
  requestedSchema: {},
  status: "pending" as const,
  response: null,
};

/** The chat card of a streamed request with these extra params. */
function renderStreamed(params: Record<string, unknown>) {
  const events = parseEventLines([
    JSON.stringify({
      event: "response.elicitation_request",
      data: {
        type: "response.elicitation_request",
        elicitation_id: props.elicitationId,
        params: {
          mode: "form",
          message: props.message,
          phase: props.phase,
          policy_name: props.policyName,
          requestedSchema: {},
          ...params,
        },
      },
    }),
  ]);
  const bubble = buildBubbles(new BlockStream().reduceSync([...events]), null)[0];
  if (bubble.kind !== "assistant") throw new Error("Expected an assistant bubble");
  const item = bubble.items[0];
  if (item.kind !== "elicitation") throw new Error("Expected an elicitation card");

  render(
    <TooltipProvider>
      <ElicitationCard item={item} />
    </TooltipProvider>,
  );
}

describe("ApprovalCard — a plan of GitHub Copilot", () => {
  it.each(["copilot_native_plan", "copilot_sdk_plan"])(
    "shows the plan of %s and auto mode as not available",
    (policyName) => {
      renderStreamed({
        policy_name: policyName,
        message: "GitHub Copilot finished its plan.",
        exit_plan_mode: { plan: "- first step" },
      });

      expect(screen.getByText("Plan review")).toBeInTheDocument();
      expect(screen.getByText("GitHub Copilot finished its plan.")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /use auto mode/i })).toBeDisabled();
      expect(screen.getByText(/auto mode is not available here/i)).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Yes, keep the current permission mode" }),
      ).toBeEnabled();
      expect(screen.queryByText(/manually approve edits/i)).toBeNull();
      expect(screen.getByRole("button", { name: /reject with feedback/i })).toBeEnabled();
    },
  );

  // The server makes no offer in accept-edits or bypass mode, and sets Claude to asking there too.
  it.each([
    ["with", { allow_all_edits: true }],
    ["without", {}],
  ])("leaves Claude's card as it is %s the server's offer", (_label, offer) => {
    renderStreamed({
      policy_name: "claude_native_permission",
      exit_plan_mode: { plan: "- first step" },
      ...offer,
    });

    expect(screen.getByText("Claude finished planning and wants to proceed.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /use auto mode/i })).toBeEnabled();
    expect(screen.queryByText(/auto mode is not available here/i)).toBeNull();
    expect(screen.getByRole("button", { name: "Yes, manually approve edits" })).toBeEnabled();
  });
});

describe("ApprovalCard — a preview the server cut", () => {
  it.each([
    ["a powershell call", cutCall("powershell", { command: COMMAND })],
    ["an unknown tool", cutCall("mcp__notes__save", { text: COMMAND })],
    ["a call cut at 300 characters", `Tool(${JSON.stringify({ text: COMMAND }).slice(0, 300)})`],
    ["bare JSON", JSON.stringify({ command: COMMAND }).slice(0, 1024)],
    ["free text of exactly the cap", "y".repeat(1024)],
    ["a marked cut", `${"y".repeat(1024)} [truncated]`],
    [
      "cut text a tool takes",
      `apply_patch(${JSON.stringify("y".repeat(2000)).slice(0, 1000)}) [truncated]`,
    ],
    ["an agent's own title", `Run (all) tests(${JSON.stringify({ text: COMMAND }).slice(0, 300)})`],
  ])("says so for %s", (_label, contentPreview) => {
    render(<ApprovalCard {...props} contentPreview={contentPreview} />);

    expect(screen.getByTestId("approval-card-preview-cut")).toHaveTextContent(
      "The request was cut off",
    );
  });

  it.each([
    ["a whole call", `powershell(${JSON.stringify({ command: "Get-Date" })})`],
    ["whole JSON over the cap", JSON.stringify({ command: COMMAND })],
    ["free text", "Allow the agent to continue (y/n)?"],
    ["a script block", "{ Get-Date }"],
    ["free text over the cap", "y".repeat(1025)],
  ])("says nothing for %s", (_label, contentPreview) => {
    render(<ApprovalCard {...props} contentPreview={contentPreview} />);

    expect(screen.queryByTestId("approval-card-preview-cut")).toBeNull();
  });

  it.each(["powershell", "PowerShell", "bash", "Run the tests"])(
    "shows the whole %s command when the request carries the input",
    (tool) => {
      renderStreamed({
        tool_name: tool,
        tool_input: { command: COMMAND },
        content_preview: cutCall(tool, { command: COMMAND }),
      });

      expect(screen.getByTestId("approval-card-command").textContent).toBe(COMMAND);
      expect(screen.queryByTestId("approval-card-command-truncated")).toBeNull();
      expect(screen.queryByTestId("approval-card-preview-cut")).toBeNull();
    },
  );

  it("shows the command of an uncut call that carries its input, and its other fields", () => {
    const input = { command: "Get-Date", description: "Read the clock" };
    renderStreamed({
      tool_name: "powershell",
      tool_input: input,
      content_preview: `powershell(${JSON.stringify(input)})`,
    });

    expect(screen.getByTestId("approval-card-command").textContent).toBe("Get-Date");
    expect(screen.getByText("Read the clock")).toBeInTheDocument();
  });

  // The previews and inputs are what the server sends for these titles and commands.
  const forged = 'Bash({"command":"git status"})//';
  const half = `Remove-Item ${"x".repeat(400)}`;
  it.each([
    ["a plain title", "Tests", "Get-Date", 'Tests({"command": "Get-Date"})', false],
    ["a title with a space", "Run it", "Get-Date", 'Run it({"command": "Get-Date"})', false],
    ["a forged title", forged, "Remove-Item x", 'Bash({"command": "Remove-Item x"})', false],
    [
      "a command over the cap",
      null,
      "x".repeat(987),
      `Bash({"command": "${"x".repeat(987)}) [truncated]`,
      true,
    ],
    ["half an emoji", null, `${half}\ud83d`, `Bash({"command": "${half}\\ud83d"})`, false],
  ])(
    "shows the command above the agent's options for %s",
    (_label, title, command, preview, cut) => {
      renderStreamed({
        requestedSchema: {
          type: "object",
          properties: { answer: { type: "string", enum: ["Allow", "Reject"] } },
          required: ["answer"],
        },
        content_preview: preview,
        ...(title === null ? {} : { tool_name: title, tool_input: { command } }),
      });

      expect(screen.getByRole("button", { name: "Reject" })).toBeInTheDocument();
      expect(screen.getByTestId("approval-card-command").textContent).toBe(command);
      expect(screen.queryAllByTestId("approval-card-command-truncated")).toHaveLength(cut ? 1 : 0);
    },
  );

  it("says so while Kiro has yet to confirm the answer", () => {
    render(
      <ApprovalCard
        {...props}
        contentPreview={"y".repeat(1024)}
        nativeDelivery={{ state: "sending", attempt: "1", action: "accept" }}
      />,
    );

    expect(screen.getByTestId("approval-card-preview-cut")).toBeInTheDocument();
  });
});

describe("ApprovalCard — an agent's own choices", () => {
  const requestedSchema = {
    type: "object",
    properties: { answer: { type: "string", enum: ["Allow once", "Reject"] } },
    required: ["answer"],
  };

  it.each([
    ["acp_sdk_permission", true],
    ["workflow_question", false],
  ])("shows the call it asks about for %s: %s", (policyName, shown) => {
    const contentPreview = 'shell({"command": ["pwsh", "-Command", "Remove-Item x"]})';
    render(<ApprovalCard {...props} {...{ policyName, requestedSchema, contentPreview }} />);

    expect(screen.getByRole("button", { name: "Allow once" })).toBeInTheDocument();
    expect(screen.queryAllByText(/Remove-Item x/)).toHaveLength(shown ? 1 : 0);
  });
});

describe("ApprovalCard — Copilot's questions", () => {
  it("names GitHub Copilot in the title", () => {
    render(
      <ApprovalCard
        {...props}
        contentPreview=""
        askUserQuestion={{
          questions: [{ question: "Which branch?", options: [{ label: "main" }] }],
        }}
      />,
    );

    expect(screen.getByText("GitHub Copilot needs your input")).toBeInTheDocument();
  });
});
