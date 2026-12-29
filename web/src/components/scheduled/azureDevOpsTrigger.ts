// Fork: the Azure DevOps automation trigger, while the server names a Server host. Upstream
// trigger templates reach it through one-line seams. This module imports only types from
// triggerTemplates.ts, so the two never form a runtime cycle.

import AzureMono from "@lobehub/icons/es/Azure/components/Mono";
import { type ServerInfo, isFeatureEnabled } from "@/lib/capabilities";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import type {
  SourceText,
  TriggerCondition,
  TriggerConditionField,
  TriggerEvent,
  TriggerFields,
  TriggerTemplate,
  TriggerSource,
} from "./triggerTemplates";

export const AZURE_DEVOPS_TRIGGER_SOURCE = "azure_devops" as const;
export type AzureDevOpsTriggerSource = typeof AZURE_DEVOPS_TRIGGER_SOURCE;

/** Upstream's service-name map spreads this in; the server's openings name the same service. */
export const AZURE_DEVOPS_SERVICE_NAMES: Record<AzureDevOpsTriggerSource, string> = {
  azure_devops: "Azure DevOps",
};

/**
 * The sources a create form offers: Azure DevOps only while azure_devops_server is on, or
 * when it is the current source of an automation being edited. Read at render time.
 */
export function offeredTriggerSources<T>(
  items: readonly T[],
  info: ServerInfo | "loading",
  currentSource: string | null,
  sourceOf: (item: T) => string = String,
): T[] {
  const azureDevOpsOn = isFeatureEnabled(info, "azure_devops_server");
  return items.filter((item) => {
    const source = sourceOf(item);
    return source !== AZURE_DEVOPS_TRIGGER_SOURCE || azureDevOpsOn || source === currentSource;
  });
}

export function useOfferedAutomationTemplates<T extends { id: string }>(templates: readonly T[]) {
  return offeredTriggerSources(templates, useServerInfo(), null, (template) => template.id);
}

export function useOfferedTriggerTypes(
  types: readonly ("schedule" | "omnigent_events" | TriggerSource)[],
  edited: TriggerSource | null,
  eventTriggersSupported: boolean,
) {
  // An automation being edited keeps to the template sources.
  const sources = types.filter((type) =>
    type === "schedule"
      ? edited === null
      : type !== "omnigent_events" || (edited === null && eventTriggersSupported),
  );
  return offeredTriggerSources(sources, useServerInfo(), edited);
}

/** The catalog service that names Azure DevOps by id or by a title containing "devops". */
export function azureDevOpsMcpService<T extends { id: string; title: string }>(
  services: readonly T[],
): T | undefined {
  return services.find(
    (service) =>
      service.id === AZURE_DEVOPS_TRIGGER_SOURCE ||
      service.id.endsWith(`.${AZURE_DEVOPS_TRIGGER_SOURCE}`) ||
      service.title.toLowerCase().includes("devops"),
  );
}

const PROJECT_SCOPE = { scopeLabel: "project", scopePlaceholder: "Project, Other project" };
const REPOSITORY_SCOPE = {
  scopeLabel: "repository",
  scopePlaceholder: "Project/repo, Project/other-repo",
};

const AZURE_DEVOPS_FIELDS: TriggerConditionField[] = [
  { id: "label", label: "Label or tag", operators: ["is", "is_not"], placeholder: "bug" },
  { id: "author", label: "Author", operators: ["is", "is_not"], placeholder: "me, or a name" },
  { id: "reviewer", label: "Reviewer", operators: ["is", "is_not"], placeholder: "me, or a name" },
  { id: "type", label: "Work item type", operators: ["is", "is_not"], placeholder: "Bug" },
  { id: "state", label: "State", operators: ["is", "is_not"], placeholder: "New" },
  { id: "area", label: "Area path", operators: ["is", "is_not"], placeholder: "Project\\Team" },
  {
    id: "assignee",
    label: "Assigned to",
    operators: ["is", "is_not", "empty"],
    operatorLabels: { empty: "is unassigned" },
    placeholder: "me, or a name",
  },
  { id: "pipeline", label: "Pipeline", operators: ["is", "is_not"], placeholder: "CI" },
];

const WORK_ITEM_HIDDEN_FIELDS = ["reviewer", "pipeline"];

// No comment by default: it needs write access, which a read-only connection does not have.
const AZURE_DEVOPS_EVENTS: TriggerEvent[] = [
  {
    id: "pr",
    label: "Pull request created",
    authorAction: "create a pull request in this repository",
    hiddenFields: ["type", "state", "area", "assignee", "pipeline"],
    itemPlural: "pull requests",
    linkBackDefault: false,
    ...REPOSITORY_SCOPE,
  },
  {
    id: "review",
    label: "Review requested",
    authorAction: "request a review on a pull request in this repository",
    hiddenFields: ["reviewer", "type", "state", "area", "assignee", "pipeline"],
    target: {
      word: "from",
      label: "Reviewer",
      placeholder: "me, or a name or email",
      hint: "Enter a reviewer: me, or a name or email.",
      required: true,
    },
    itemPlural: "pull requests",
    description:
      "Runs your automation each time a matching review is requested on an active pull request created after this automation starts. Azure DevOps doesn't record when a reviewer was added, so a reviewer added later to an older pull request isn't seen.",
    linkBackDefault: false,
    ...REPOSITORY_SCOPE,
  },
  {
    id: "work_item",
    label: "Work item created",
    authorAction: "create a work item in this project",
    hiddenFields: WORK_ITEM_HIDDEN_FIELDS,
    itemPlural: "work items",
    linkBackDefault: false,
    ...PROJECT_SCOPE,
  },
  {
    id: "work_item_changed",
    label: "Work item changed",
    authorAction: "change a work item in this project",
    hiddenFields: WORK_ITEM_HIDDEN_FIELDS,
    itemPlural: "work items",
    description:
      "Runs your automation each time a matching work item is saved with a change after this automation starts, once per revision. Older changes are skipped.",
    linkBackDefault: false,
    ...PROJECT_SCOPE,
  },
  {
    id: "pipeline_failed",
    label: "Pipeline run failed",
    authorAction: "run a pipeline in this project",
    hiddenFields: ["reviewer", "type", "state", "area", "assignee", "label"],
    itemPlural: "pipeline runs",
    description:
      "Runs your automation each time a matching pipeline run finishes with a failed result after this automation starts. Runs that succeed, are canceled or finished before it started are skipped.",
    linkBackDefault: false,
    ...PROJECT_SCOPE,
  },
];

/** The Azure DevOps template; upstream's TRIGGER_TEMPLATES spreads it in. */
export const AZURE_DEVOPS_TRIGGER_TEMPLATE: TriggerTemplate = {
  source: AZURE_DEVOPS_TRIGGER_SOURCE,
  icon: AzureMono,
  iconClassName: "text-sky-700 dark:text-sky-400",
  title: "Azure DevOps",
  description:
    "Watch for new pull requests, review requests, work items or failed pipeline runs and start a session for each match.",
  name: "Azure DevOps",
  events: AZURE_DEVOPS_EVENTS,
  scopeLabel: "project",
  scopePlaceholder: "Project, Other project",
  fields: AZURE_DEVOPS_FIELDS,
  instructionsPlaceholder: "Review the change and report any risk you find.",
  linkBackLabel: "Comment the session link on it",
  itemPlural: "work items",
  toolsExample: "an Azure DevOps MCP server, or the Azure CLI with the azure-devops extension",
};

const MCP_FIRST =
  "Use your Azure DevOps MCP server's tools for these reads, matching each tool by what it does, since servers name them differently.";
/** The Azure CLI command to run only when no Azure DevOps MCP server is connected. */
const cliFallback = (command: string) =>
  `Only when no Azure DevOps MCP server is connected, use the Azure CLI instead: ${command}.`;
const READ_ALL_OR_STOP =
  "Read every page of results, then work through the matches oldest first. If you can't read them all, STARTNONE in this run and keep the previous check time.";

function scopeEntries(scope: string): string[] {
  return scope
    .split(",")
    .map((entry) => entry.trim())
    .filter((entry) => entry !== "");
}

/** Escapes a WIQL string literal; `me` becomes the WIQL current-user macro for people fields. */
function wiqlLiteral(value: string, person: boolean): string {
  if (person && value.trim().toLowerCase() === "me") return "@Me";
  return `'${value.replace(/'/g, "''")}'`;
}

/** The WIQL clause for one condition row, or null when the field is not a WIQL column. */
function wiqlCondition(condition: TriggerCondition): string | null {
  const { field, operator, value } = condition;
  const not = operator === "is_not" ? "NOT " : "";
  const equals = operator === "is_not" ? "<>" : "=";
  switch (field) {
    case "label":
      return `${not}[System.Tags] CONTAINS ${wiqlLiteral(value, false)}`;
    case "author":
      return `[System.CreatedBy] ${equals} ${wiqlLiteral(value, true)}`;
    case "type":
      return `[System.WorkItemType] ${equals} ${wiqlLiteral(value, false)}`;
    case "state":
      return `[System.State] ${equals} ${wiqlLiteral(value, false)}`;
    case "area":
      return `${not}[System.AreaPath] UNDER ${wiqlLiteral(value, false)}`;
    case "assignee":
      return operator === "empty"
        ? "[System.AssignedTo] = ''"
        : `[System.AssignedTo] ${equals} ${wiqlLiteral(value, true)}`;
    default:
      return null;
  }
}

/** The conditions in words, for the prompt's filter sentence; empty when there are none. */
function describeFilter(fields: TriggerFields): string {
  if (fields.conditions.length === 0) return "";
  const parts = fields.conditions.map((condition) => {
    if (condition.operator === "empty") return `${condition.field} is empty`;
    const word = condition.operator === "is_not" ? "is not" : "is";
    return `${condition.field} ${word} "${condition.value.trim()}"`;
  });
  return ` Only items where ${parts.join(" and ")} count.`;
}

/** The base WIQL for the project scope and work item conditions; the time clause is added per run. */
export function compileAzureDevOpsWiql(fields: TriggerFields): string {
  const projects = scopeEntries(fields.scope).map((project) => wiqlLiteral(project, false));
  const project =
    projects.length === 1
      ? `[System.TeamProject] = ${projects[0]}`
      : `[System.TeamProject] IN (${projects.join(", ")})`;
  const conditions = fields.conditions.map(wiqlCondition).filter((clause) => clause !== null);
  return [project, ...conditions].join(" AND ");
}

function linkBackText(item: string, handled: string): (link: string) => string {
  return (link) => `Comment "${link}" on each ${item} ${handled}.`;
}

/** The source text for the Azure DevOps events; upstream's sourceText returns it at its seam. */
export function azureDevOpsSourceText(fields: TriggerFields, shared: boolean): SourceText {
  const handled = shared ? "you sent to the task session" : "you started a session for";
  const startNone = shared ? "send no matches" : "start no sessions";
  const readOrder = READ_ALL_OR_STOP.replace("STARTNONE", startNone);
  const scope = scopeEntries(fields.scope).join(", ");
  const filter = describeFilter(fields);

  if (fields.event === "pr") {
    return {
      watch: () => `Watch: new Azure DevOps pull requests in repositories ${scope}${filter}`,
      search: () =>
        `${MCP_FIRST} For each repository in ${scope} (named by project and repository, or by its ID), list its active pull requests one repository at a time, with a status filter. Never list every pull request in the project: that can return hundreds of large results. Keep those created since that time, paging through every result. ${cliFallback("az repos pr list --repository <repository> --status active, once per repository")}${filter}`,
      readOrder,
      createdAt: "created",
      item: "pull request",
      fence: "azure-devops-pull-request",
      title: '"Azure DevOps <project/repo>!<pull request ID>"',
      details:
        "the pull request's ID, project and repository, link, title, description, author and branches",
      linkBack: linkBackText("pull request", handled),
    };
  }
  if (fields.event === "review") {
    const reviewer = (fields.target ?? "me").trim();
    const who = reviewer.toLowerCase() === "me" ? "you" : reviewer;
    return {
      watch: () =>
        `Watch: review requests for ${who} on active Azure DevOps pull requests in repositories ${scope}`,
      search: () =>
        `${MCP_FIRST} For each repository in ${scope}, list its active pull requests one repository at a time with a status filter (never every pull request in the project), keep those created since that time, paging through every result, then read each one's reviewers. A review request counts when ${who} is one of its reviewers, matched by display name or email, ignoring case. Azure DevOps doesn't date reviewer additions, so a pull request created before that time doesn't count. ${cliFallback("az repos pr list with --repository and --status active, then az repos pr show for each pull request's reviewers")}`,
      readOrder,
      createdAt: "created",
      leaveOut:
        "Leave out pull requests created after the time you noted; the next run picks them up.",
      item: "review request",
      fence: "azure-devops-pull-request",
      title: '"Azure DevOps <project/repo>!<pull request ID> review <reviewer>"',
      details:
        "the pull request's ID, project and repository, link, title, description and reviewers",
      linkBack: linkBackText("pull request", handled),
      opening: "new review request",
      watermark: true,
    };
  }
  if (fields.event === "pipeline_failed") {
    return {
      watch: () => `Watch: failed Azure Pipelines runs in projects ${scope}${filter}`,
      search: () =>
        `${MCP_FIRST} First check that one of your tools lists pipeline runs. If none does, end this run with a short reply saying the connected Azure DevOps server exposes no pipeline run tools, start no sessions, and keep the previous check time. Otherwise list the completed runs in projects ${scope} with a failed result, keeping those that finished since that time. ${cliFallback("az pipelines runs list with --project, --status completed and --result failed")}${filter}`,
      readOrder,
      createdAt: "finished",
      item: "pipeline run",
      fence: "azure-devops-pipeline-run",
      title: '"Azure DevOps run <run ID>"',
      details: "the run's ID, link, pipeline name, branch, requester and failed stages or jobs",
      linkBack: linkBackText("pipeline run", handled),
      watermark: true,
    };
  }
  // Work items: created, or changed once per revision.
  const changed = fields.event === "work_item_changed";
  const wiql = compileAzureDevOpsWiql(fields);
  const timeField = changed ? "ChangedDate" : "CreatedDate";
  return {
    watch: () =>
      `Watch: ${changed ? "changed" : "new"} Azure DevOps work items in projects ${scope}${filter}`,
    search: () =>
      `${MCP_FIRST} Run this WIQL query with a [System.${timeField}] >= clause for that time in ISO 8601 UTC, ordered by [System.${timeField}] ascending: ${wiql}. The query returns every field of each item, so take only the IDs (or a count) from it. Then read those items with a batch read by ID that names just these fields, when the tool offers one: System.Title, System.State, System.WorkItemType, System.ChangedDate, System.CreatedDate, System.AreaPath, System.TeamProject, System.Tags. ${cliFallback("az boards query with --wiql, then az boards work-item show for each ID")}${filter}`,
    readOrder,
    createdAt: changed ? "changed" : "created",
    item: "work item",
    fence: "azure-devops-work-item",
    title: changed
      ? '"Azure DevOps work item <ID> revision <revision>"'
      : '"Azure DevOps work item <ID>"',
    details:
      "the work item's ID, link, type, title, state, area path and assignee, and its description only when the instructions need it",
    linkBack: linkBackText("work item", handled),
    watermark: changed,
  };
}
