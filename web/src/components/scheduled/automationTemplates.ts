import { ALL_TRIGGER_SOURCES, TRIGGER_TEMPLATES } from "./triggerTemplates";

// Shared by the full gallery and the empty-state preview. The gallery filters out
// sources whose flag is off, e.g. Azure DevOps.
export const AUTOMATION_TEMPLATES = ALL_TRIGGER_SOURCES.map((source) => ({
  ...TRIGGER_TEMPLATES[source],
  id: source,
  trigger: source,
  prefill: { name: TRIGGER_TEMPLATES[source].name, prompt: "" },
  needs: `Requires ${TRIGGER_TEMPLATES[source].toolsExample}.`,
  testId: `suggestion-trigger-${source}`,
}));
