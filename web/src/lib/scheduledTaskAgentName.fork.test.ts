// A schedule names its agent, for a reader whose own list does not have that agent.
import { afterEach, expect, it, vi } from "vitest";
import { getScheduledTask } from "./scheduledTasksApi";

afterEach(() => vi.unstubAllGlobals());

it.each([["my-tool"], [undefined]])("reads the agent name %s", async (agent_name) => {
  const body = JSON.stringify({ id: "st_1", agent_id: "ag_1", agent_name });
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(body, { status: 200 })),
  );

  const task = await getScheduledTask("st_1");
  expect([task.agentId, task.agentName]).toEqual(["ag_1", agent_name]);
});
