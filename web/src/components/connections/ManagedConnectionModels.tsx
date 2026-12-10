// The Models and Test sections of a managed connection's form: discover what the gateway serves
// each harness, choose the models each harness may use and its default, and test one model on
// request. Each harness is listed and tested with the key its sessions send: the connection's
// key, or the viewer's own personal chat key. A harness on own login cannot be listed.

import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { SettingsGroup } from "@/components/SettingsGroup";
import { useDiscoverModels, useTestModel } from "@/hooks/useConnections";
import type {
  ConnectionBackend,
  ConnectionCapabilities,
  ConnectionFamily,
  DiscoveredModel,
  DiscoverySource,
  ManagedConnection,
  ModelTestApi,
  ModelTestResult,
} from "@/lib/connectionsApi";
import {
  autoModelFamilies,
  ACCESS_MODE_LABELS,
  type DraftModel,
  type FamilyModelSource,
  addDraftModel,
  familyLabel,
  mergeDiscovery,
  setDefaultModel,
  toggleModelHarness,
} from "@/lib/connectionsForm";

const API_LABELS: Record<ModelTestApi, string> = {
  responses: "Responses API",
  chat: "Chat Completions",
  messages: "Anthropic Messages (Claude Code)",
};

const ARCHESTRA_KEY_HINT =
  " The inference API key must be a virtual chat key with providers or subscriptions mapped to " +
  "it in Archestra; a personal platform API key (Personal Settings > API Keys) is refused.";

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}

/** The API a test of *row* uses first: Claude Code's own call for a Claude model. */
export function defaultTestApi(row: DraftModel, discovered?: DiscoveredModel): ModelTestApi {
  if (row.harnesses.includes("claude") || discovered?.vendor_family === "anthropic") {
    return "messages";
  }
  return row.details.wire_api ?? discovered?.wire_api ?? "chat";
}

/** One line explaining a test result, in terms of what to fix. */
export function describeTestResult(result: ModelTestResult, backend: ConnectionBackend): string {
  if (result.ok) {
    const took = result.latency_ms !== undefined ? ` in ${result.latency_ms} ms` : "";
    return `The model answered${took}: ${result.output || "(empty reply)"}`;
  }
  const detail = result.error ? ` Gateway said: ${result.error}` : "";
  const personal = result.key === "personal";
  const key = personal ? "your personal chat key" : "the inference API key";
  const keyHint = backend === "archestra" && !personal ? ARCHESTRA_KEY_HINT : "";
  switch (result.reason) {
    case "auth":
      return `The gateway rejected ${key} (HTTP 401).${keyHint}${detail}`;
    case "access":
      return `The gateway rejected ${key} for this model (HTTP 403): the key may not be allowed to use it.${keyHint}${detail}`;
    case "not_served":
      return result.api === "messages"
        ? backend === "archestra"
          ? `This route does not serve the Anthropic Messages API that Claude Code needs; Claude needs a route such as /v1/anthropic with a key mapped to an Anthropic provider (${result.path}).${detail}`
          : `This route does not exist on the gateway: ${result.path}. It does not answer Anthropic Messages there, so Claude Code cannot use this route.${detail}`
        : `This route does not exist on the gateway: ${result.path}. It does not serve the ${API_LABELS[result.api]} there.${detail}`;
    case "unreachable":
      return result.error ?? "The gateway could not be reached.";
    default:
      return `The gateway answered HTTP ${result.status ?? "error"} for ${result.path}.${detail}`;
  }
}

function capabilities(model: DiscoveredModel | undefined): string {
  if (!model) return "";
  const flags = [
    model.tools && "tools",
    model.vision && "vision",
    model.reasoning && "reasoning",
  ].filter(Boolean);
  return flags.join(" · ");
}

/** Why Discover and Test are off, or `null` when they use the saved connection as shown. */
function gatewayCallsBlocked(
  connection: ManagedConnection | undefined,
  unsaved: boolean,
): string | null {
  if (!connection) return "Create the connection first: Discover and Test use its saved settings.";
  if (unsaved) {
    return "Save first: Discover and Test use the saved gateway URL, route, keys and access.";
  }
  return null;
}

/** Sends one prompt to a chosen model as one harness; the button is the confirmation. */
function ModelTest({
  connection,
  backend,
  labels,
  models,
  sources,
  discovered,
  blocked,
}: {
  connection?: ManagedConnection;
  backend: ConnectionBackend;
  labels: ConnectionCapabilities;
  models: DraftModel[];
  sources: FamilyModelSource[];
  discovered: Map<string, DiscoveredModel>;
  blocked: string | null;
}) {
  const test = useTestModel();
  const testable = sources.filter((source) => source.usable);
  const [modelId, setModelId] = useState<string>("");
  const [api, setApi] = useState<ModelTestApi>("chat");
  const [chosenFamily, setChosenFamily] = useState<ConnectionFamily | null>(null);
  const row = models.find((model) => model.id === modelId);
  // The harness whose key the test carries: the chosen one, else the first that has a key.
  const source = sources.find((s) => s.family === chosenFamily) ?? testable[0] ?? sources[0];

  const pickModel = (id: string) => {
    setModelId(id);
    const picked = models.find((model) => model.id === id);
    if (picked) {
      setApi(defaultTestApi(picked, discovered.get(id)));
      // Test as a harness that uses the model, when one has a key.
      const user = testable.find((s) => picked.harnesses.includes(s.family));
      if (user) setChosenFamily(user.family);
    }
    test.reset();
  };

  return (
    <div className="flex flex-col gap-3" data-testid="mc-test">
      <p className="text-muted-foreground text-sm">
        Sends one short prompt to the model through the gateway, with the key the chosen harness
        sends. It may cost tokens.
      </p>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-[10rem_1fr_1fr_auto]">
        <Select
          value={source?.family ?? ""}
          onValueChange={(value) => {
            setChosenFamily(value as ConnectionFamily);
            test.reset();
          }}
          disabled={sources.length === 0}
        >
          <SelectTrigger aria-label="Harness to test as" className="w-full">
            <SelectValue placeholder="Harness" />
          </SelectTrigger>
          <SelectContent>
            {sources.map((entry) => (
              <SelectItem key={entry.family} value={entry.family}>
                {familyLabel(labels, entry.family)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={modelId} onValueChange={pickModel} disabled={models.length === 0}>
          <SelectTrigger aria-label="Model to test" className="w-full">
            <SelectValue placeholder={models.length === 0 ? "No models yet" : "Choose a model"} />
          </SelectTrigger>
          <SelectContent>
            {models.map((model) => (
              <SelectItem key={model.id} value={model.id}>
                {model.id}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={api} onValueChange={(value) => setApi(value as ModelTestApi)}>
          <SelectTrigger aria-label="API to test" className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {(Object.keys(API_LABELS) as ModelTestApi[]).map((key) => (
              <SelectItem key={key} value={key}>
                {API_LABELS[key]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="self-center"
          disabled={!connection || blocked !== null || !row || !source?.usable}
          loading={test.isPending}
          onClick={() => {
            if (connection && row && source) {
              test.mutate({ id: connection.id, model: row.id, api, family: source.family });
            }
          }}
        >
          Send test
        </Button>
      </div>
      {source && (
        <p className="text-muted-foreground text-sm" data-testid="mc-test-key">
          {source.note}
        </p>
      )}
      {blocked && <p className="text-muted-foreground text-sm">{blocked}</p>}
      {test.data && (
        <p
          className={test.data.ok ? "text-ui" : "text-destructive text-ui"}
          data-testid="model-test-result"
          role="status"
        >
          {test.data.key === "personal"
            ? "Tested with your personal chat key. "
            : test.data.key === "connection"
              ? "Tested with the connection's Inference API key. "
              : ""}
          {describeTestResult(test.data, backend)}
        </p>
      )}
      {test.isError && (
        <p className="text-destructive text-ui" role="alert">
          {errorMessage(test.error)}
        </p>
      )}
    </div>
  );
}

export function ManagedConnectionModels({
  connection,
  backend,
  labels,
  harnesses,
  sources,
  models,
  unsaved,
  onChange,
}: {
  /** The saved connection; discovery and tests use its saved settings. Absent while creating. */
  connection?: ManagedConnection;
  backend: ConnectionBackend;
  /** The server's capabilities, for the harness names. */
  labels: ConnectionCapabilities;
  harnesses: ConnectionFamily[];
  /** Per served harness, the key behind its model list for the viewer, or why there is none. */
  sources: FamilyModelSource[];
  models: DraftModel[];
  /** The form changes the gateway, keys or access, which Discover and Test do not see yet. */
  unsaved: boolean;
  onChange: (models: DraftModel[]) => void;
}) {
  const discover = useDiscoverModels();
  const [discovered, setDiscovered] = useState<Map<string, DiscoveredModel>>(new Map());
  const [listed, setListed] = useState<DiscoverySource[] | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [removed, setRemoved] = useState<string[]>([]);
  const [newModel, setNewModel] = useState("");
  const auto = connection?.auto_models;
  const autoFamilies = connection ? autoModelFamilies(connection) : [];
  const blocked = gatewayCallsBlocked(connection, unsaved);
  const canDiscover = sources.some((source) => source.usable);
  // The harnesses whose key listed models in the last discovery.
  const listedFamilies = listed?.filter((s) => s.status === "ok").map((s) => s.family);

  const runDiscovery = () => {
    if (!connection) return;
    discover.mutate(connection.id, {
      onSuccess: (result) => {
        const families = result.sources?.filter((s) => s.status === "ok").map((s) => s.family);
        const merged = mergeDiscovery(models, result.models, families);
        setDiscovered(new Map(result.models.map((model) => [model.id, model])));
        setListed(result.sources ?? null);
        setWarnings(result.warnings);
        setRemoved(merged.removed);
        onChange(merged.rows);
      },
    });
  };

  return (
    <>
      <SettingsGroup title="Models" testId="mc-models">
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <span className="text-muted-foreground text-sm sm:max-w-[70%]">
                Models are chosen per harness. Discover lists what the gateway serves each harness
                with the key that harness sends. Tick the models each harness may use and pick its
                default. A harness on the connection key with no model is offered every suitable one
                automatically when you save.
              </span>
              {canDiscover && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={blocked !== null}
                  loading={discover.isPending}
                  onClick={runDiscovery}
                >
                  Discover models
                </Button>
              )}
            </div>
            <ul className="flex flex-col gap-1.5" data-testid="mc-model-sources">
              {sources.map((source) => {
                // After a discovery the server says which key listed this harness's models.
                const result = unsaved
                  ? undefined
                  : listed?.find((s) => s.family === source.family);
                const failed = result?.status === "failed";
                return (
                  <li
                    key={source.family}
                    className="flex flex-wrap items-baseline gap-x-2 text-sm"
                    data-testid={`mc-model-source-${source.family}`}
                  >
                    <span className="font-medium text-ui">
                      {familyLabel(labels, source.family)}
                    </span>
                    <Badge variant="outline">{ACCESS_MODE_LABELS[source.access]}</Badge>
                    <span className={failed ? "text-destructive" : "text-muted-foreground"}>
                      {result?.message ?? source.note}
                    </span>
                  </li>
                );
              })}
            </ul>
            {!canDiscover && connection && sources.length > 0 && (
              <p className="text-muted-foreground text-sm" data-testid="mc-discover-unavailable">
                No harness of this connection can be listed from the server with a key you have, so
                there is nothing to discover. Add model names by hand below.
              </p>
            )}
            {blocked && (canDiscover || !connection) && (
              <p className="text-muted-foreground text-sm">{blocked}</p>
            )}
            {auto && auto.status !== "ok" && autoFamilies.length > 0 && (
              <p
                className="text-amber-600 text-sm dark:text-amber-400"
                data-testid="mc-auto-status"
              >
                No automatic model for {autoFamilies.map((f) => familyLabel(labels, f)).join(", ")}:{" "}
                {auto.message.replace(/\.?$/, ".")} Those harnesses run on their own default model.
              </p>
            )}
            {auto && auto.status === "ok" && auto.message && (
              <p className="text-muted-foreground text-sm" data-testid="mc-auto-note">
                {auto.message.replace(/\.?$/, ".")}
              </p>
            )}
            {discover.isError && (
              <p className="text-destructive text-ui" role="alert" data-testid="mc-discover-error">
                {errorMessage(discover.error)}
              </p>
            )}
            {warnings.map((warning) => (
              <p key={warning} className="text-muted-foreground text-sm">
                {warning}
              </p>
            ))}
            {removed.length > 0 && (
              <p className="text-sm" data-testid="mc-unlisted">
                The gateway no longer lists {removed.join(", ")}; saving removes{" "}
                {removed.length === 1 ? "it" : "them"}.
              </p>
            )}
          </div>
          {models.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-ui" data-testid="mc-model-table">
                <thead className="text-left text-muted-foreground text-sm">
                  <tr>
                    <th className="py-1 pr-3 font-normal">Model</th>
                    <th className="py-1 pr-3 font-normal">API</th>
                    {harnesses.map((family) => (
                      <th key={family} className="py-1 pr-3 font-normal">
                        {familyLabel(labels, family)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {models.map((row) => {
                    const found = discovered.get(row.id);
                    return (
                      <tr
                        key={row.id}
                        className="border-border border-t"
                        data-testid={`mc-model-${row.id}`}
                      >
                        <td className="py-1.5 pr-3">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <code className="text-sm">{row.id}</code>
                            {row.auto && <Badge variant="outline">auto</Badge>}
                            {found?.unusable && <Badge variant="outline">{found.unusable}</Badge>}
                          </div>
                          {(row.details.display_name || found) && (
                            <span className="text-muted-foreground text-sm">
                              {[row.details.display_name, found?.vendor_family, capabilities(found)]
                                .filter(Boolean)
                                .join(" · ")}
                            </span>
                          )}
                        </td>
                        <td className="py-1.5 pr-3 text-sm">
                          {row.details.wire_api ?? found?.wire_api ?? "unknown"}
                        </td>
                        {harnesses.map((family) => {
                          const label = familyLabel(labels, family);
                          const used = row.harnesses.includes(family);
                          // This harness's own key listed models, and this one is not among
                          // them: another harness's key found it, so it cannot be chosen here.
                          const notServed =
                            !used &&
                            found !== undefined &&
                            listedFamilies !== undefined &&
                            listedFamilies.includes(family) &&
                            !found.harnesses.includes(family);
                          return (
                            <td key={family} className="py-1.5 pr-3">
                              <div className="flex items-center gap-2">
                                <Checkbox
                                  aria-label={`${label} uses ${row.id}`}
                                  checked={used}
                                  disabled={notServed}
                                  onCheckedChange={(checked) =>
                                    onChange(
                                      toggleModelHarness(models, row.id, family, checked === true),
                                    )
                                  }
                                />
                                <label className="flex items-center gap-1 text-sm">
                                  <input
                                    type="radio"
                                    className="accent-primary"
                                    name={`mc-default-${family}`}
                                    aria-label={`${label} default ${row.id}`}
                                    checked={row.defaults.includes(family)}
                                    disabled={notServed}
                                    onChange={() =>
                                      onChange(setDefaultModel(models, row.id, family))
                                    }
                                  />
                                  default
                                </label>
                              </div>
                            </td>
                          );
                        })}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
          <div className="flex items-center gap-2">
            <Input
              id="mc-add-model"
              aria-label="Model id"
              placeholder="Add a model id by hand"
              value={newModel}
              onChange={(e) => setNewModel(e.target.value)}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!newModel.trim()}
              onClick={() => {
                onChange(addDraftModel(models, newModel, harnesses));
                setNewModel("");
              }}
            >
              Add model
            </Button>
          </div>
        </div>
      </SettingsGroup>
      <SettingsGroup title="Test" testId="mc-test-group">
        <ModelTest
          connection={connection}
          backend={backend}
          labels={labels}
          models={models}
          sources={sources}
          discovered={discovered}
          blocked={blocked}
        />
      </SettingsGroup>
    </>
  );
}
