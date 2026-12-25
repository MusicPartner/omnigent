// Fork: the Azure DevOps trigger's WIQL, flag gate, MCP matching and prompt wording.
import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import {
  AZURE_DEVOPS_TRIGGER_TEMPLATE,
  azureDevOpsMcpService,
  compileAzureDevOpsWiql,
  offeredTriggerSources,
  useOfferedAutomationTemplates,
  useOfferedTriggerTypes,
} from "./azureDevOpsTrigger";
import {
  decodeTriggerPrompt,
  emptyTriggerFields,
  encodeTriggerPrompt,
  isTriggerPrompt,
  renderTriggerPrompt,
  ALL_TRIGGER_SOURCES,
  TRIGGER_SOURCES,
  triggerMcpService,
  triggerPromptSource,
  triggerServiceName,
  type TriggerConfig,
  type TriggerFields,
  type TriggerPromptContext,
} from "./triggerTemplates";

const CTX: TriggerPromptContext = {
  placement: "same_host",
  sessionLink: "https://omni.example.com/c/CONVERSATION_ID",
};

/** An Azure DevOps trigger on a work item event for project Website, unless overridden. */
function fields(overrides: Partial<TriggerFields> = {}): TriggerFields {
  return {
    event: "work_item",
    scope: "Website",
    conditions: [],
    instructions: "Triage the work item.",
    linkBack: false,
    ...overrides,
  };
}

describe("offeredTriggerSources", () => {
  const flagOn = { ...FALLBACK_SERVER_INFO, features: { azure_devops_server: true } };

  it("hides the Azure DevOps source while its flag is off, and shows it when on", () => {
    expect(offeredTriggerSources(ALL_TRIGGER_SOURCES, "loading", null)).not.toContain(
      "azure_devops",
    );
    expect(offeredTriggerSources(ALL_TRIGGER_SOURCES, flagOn, null)).toContain("azure_devops");
  });

  it("keeps the source of an automation being edited even while the flag is off", () => {
    expect(offeredTriggerSources(ALL_TRIGGER_SOURCES, "loading", "azure_devops")).toContain(
      "azure_devops",
    );
  });

  it("hides disabled templates but keeps the edited source without a schedule option", () => {
    const gallery = renderHook(() =>
      useOfferedAutomationTemplates([{ id: "azure_devops" }, { id: "jira" }]),
    );
    expect(gallery.result.current).toEqual([{ id: "jira" }]);
    const dialog = renderHook(
      (edited: "azure_devops" | null) =>
        useOfferedTriggerTypes(
          ["schedule", "omnigent_events", "azure_devops", "jira"],
          edited,
          true,
        ),
      { initialProps: null as "azure_devops" | null },
    );
    expect(dialog.result.current).toEqual(["schedule", "omnigent_events", "jira"]);
    dialog.rerender("azure_devops");
    expect(dialog.result.current).toEqual(["azure_devops", "jira"]);
  });

  it("offers the upstream sources unchanged with the flag off", () => {
    expect(offeredTriggerSources(ALL_TRIGGER_SOURCES, "loading", null)).toEqual(TRIGGER_SOURCES);
  });
});

describe("azureDevOpsMcpService", () => {
  const services = [
    { id: "system.ai.github", title: "GitHub" },
    { id: "ado-mcp", title: "Azure DevOps MCP" },
  ];

  it("matches a service whose title names devops, and leaves other services alone", () => {
    expect(azureDevOpsMcpService(services)?.id).toBe("ado-mcp");
    expect(azureDevOpsMcpService([{ id: "system.ai.github", title: "GitHub" }])).toBeUndefined();
  });

  it("matches a namespaced azure_devops id through the upstream seam", () => {
    const catalog = [{ id: "system.ai.azure_devops", title: "Catalog entry" }];
    expect(triggerMcpService("azure_devops", catalog)?.id).toBe("system.ai.azure_devops");
  });
});

describe("compileAzureDevOpsWiql", () => {
  it("scopes to the project and quotes conditions, with the current-user macro for people", () => {
    const wiql = compileAzureDevOpsWiql(
      fields({
        conditions: [
          { field: "type", operator: "is", value: "Bug" },
          { field: "assignee", operator: "is", value: "me" },
          { field: "area", operator: "is_not", value: "Website\\Legacy" },
        ],
      }),
    );
    expect(wiql).toBe(
      "[System.TeamProject] = 'Website' AND [System.WorkItemType] = 'Bug' AND " +
        "[System.AssignedTo] = @Me AND NOT [System.AreaPath] UNDER 'Website\\Legacy'",
    );
  });

  it("lists several projects with IN and escapes single quotes in values", () => {
    const wiql = compileAzureDevOpsWiql(
      fields({
        scope: "Web, Ops",
        conditions: [
          { field: "state", operator: "is_not", value: "Won't fix" },
          { field: "assignee", operator: "empty", value: "" },
        ],
      }),
    );
    expect(wiql).toBe(
      "[System.TeamProject] IN ('Web', 'Ops') AND [System.State] <> 'Won''t fix' AND " +
        "[System.AssignedTo] = ''",
    );
  });
});

describe("azure devops trigger prompts", () => {
  it("leaves the comment on the item unticked, for each event", () => {
    for (const event of AZURE_DEVOPS_TRIGGER_TEMPLATE.events) {
      expect(event.linkBackDefault, event.id).toBe(false);
    }
    expect(emptyTriggerFields("azure_devops").linkBack).toBe(false);
  });

  it("registers the Azure DevOps source with its template and service name", () => {
    expect(ALL_TRIGGER_SOURCES).toContain("azure_devops");
    expect(TRIGGER_SOURCES).not.toContain("azure_devops");
    expect(AZURE_DEVOPS_TRIGGER_TEMPLATE.title).toBe("Azure DevOps");
    expect(triggerServiceName("azure_devops")).toBe("Azure DevOps");
  });

  it("round-trips through the saved prompt and is recognised as an Azure DevOps trigger", () => {
    const config: TriggerConfig = {
      ...emptyTriggerFields("azure_devops"),
      source: "azure_devops",
      scope: "Website",
      instructions: "Triage the work item.",
      worker: { placement: "same_host", agentId: null, model: "", effort: "", permissionMode: "" },
    };
    const saved = encodeTriggerPrompt(config, CTX);
    expect(decodeTriggerPrompt(saved)).toEqual(config);
    expect(isTriggerPrompt(saved)).toBe(true);
    expect(triggerPromptSource(saved)).toBe("azure_devops");
  });

  it("opens with the shared trigger sentence and tells the agent to use MCP tools first", () => {
    const prompt = renderTriggerPrompt("azure_devops", fields(), CTX);
    expect(
      prompt.startsWith("This automation watches Azure DevOps and starts one Omnigent session"),
    ).toBe(true);
    expect(prompt).toContain("Azure DevOps MCP server's tools");
    expect(prompt).toContain("Only when no Azure DevOps MCP server is connected");
    expect(prompt).toContain("az boards query");
    expect(prompt).not.toContain("gh api");
    expect(prompt).not.toContain("mcp__");
  });

  it("names the changed-date WIQL clause for a changed work item and a watermark", () => {
    const prompt = renderTriggerPrompt(
      "azure_devops",
      fields({
        event: "work_item_changed",
        conditions: [{ field: "type", operator: "is", value: "Bug" }],
      }),
      CTX,
    );
    expect(prompt).toContain("[System.ChangedDate] >=");
    expect(prompt).toContain("[System.WorkItemType] = 'Bug'");
    expect(prompt).toContain("Watching since:");
  });

  it("starts one session per pull request, keyed by project, repository and ID", () => {
    const prompt = renderTriggerPrompt(
      "azure_devops",
      fields({ event: "pr", scope: "Website/web-app" }),
      CTX,
    );
    expect(prompt).toContain("repositories Website/web-app");
    expect(prompt).toContain("Azure DevOps <project/repo>!<pull request ID>");
  });

  it("names the reviewer, and says a reviewer added later to an older PR isn't seen", () => {
    const prompt = renderTriggerPrompt(
      "azure_devops",
      fields({ event: "review", scope: "Website/web-app", target: "reviewer@example.com" }),
      CTX,
    );
    expect(prompt).toContain("review requests for reviewer@example.com");
    expect(prompt).toContain("Azure DevOps doesn't date reviewer additions");
    expect(prompt).toContain("review <reviewer>");
  });

  it("scopes pull request reads per repository and never lists the whole project", () => {
    const prompt = renderTriggerPrompt(
      "azure_devops",
      fields({ event: "pr", scope: "Web/app" }),
      CTX,
    );
    expect(prompt).toContain("one repository at a time");
    expect(prompt).toContain("Never list every pull request in the project");
  });

  it("takes IDs from the WIQL query and reads only named fields for those items", () => {
    const prompt = renderTriggerPrompt("azure_devops", fields(), CTX);
    expect(prompt).toContain("take only the IDs (or a count) from it");
    expect(prompt).toContain("System.Title, System.State");
  });

  it("checks for a pipeline runs tool and ends the run with a message when none exists", () => {
    const prompt = renderTriggerPrompt("azure_devops", fields({ event: "pipeline_failed" }), CTX);
    expect(prompt).toContain("exposes no pipeline run tools");
  });

  it("sends each match to one task session in continue mode", () => {
    const prompt = renderTriggerPrompt("azure_devops", fields(), {
      ...CTX,
      taskSessionMode: "continue",
    });
    expect(prompt).toContain("its task session,");
  });
});
