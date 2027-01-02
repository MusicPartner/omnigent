// The Models and Test sections of a managed connection's form: discover what the gateway serves,
// choose the models each harness may use and its default, and test one model on request.
// Discovery and tests use the inference API key; a harness on passthrough keeps its own login,
// so its models cannot be listed or tested here and are added by hand.

import { TriangleAlertIcon } from "lucide-react";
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
import { readJson, writeJson } from "@/projectHome/factoryBoardLanes";
import { useDiscoverModels, useTestModel } from "@/hooks/useConnections";
import type {
  ConnectionBackend,
  ConnectionFamily,
  DiscoveredModel,
  ManagedConnection,
  ModelTestApi,
  ModelTestResult,
} from "@/lib/connectionsApi";
import {
  type DraftModel,
  MODEL_API_LABELS,
  addDraftModel,
  autoModelWarning,
  harnessNames,
  harnessNamesAnd,
  isReservedModelId,
  mergeDiscovery,
  setDefaultModel,
  toggleModelHarness,
} from "@/lib/connectionsForm";
import { MODEL_CONNECTIONS_ENTRY } from "@/pages/settings/search/catalog/forkSettings";
import { settingsControlProps } from "@/pages/settings/search/settingsControl";
import {
  settingsOverlayProps,
  settingsRuntimeChoiceProps,
} from "@/pages/settings/search/settingsOwnership";

const ARCHESTRA_KEY_HINT =
  " Use an Archestra virtual chat key with a provider or subscription added to it. Personal API " +
  "keys don't work here.";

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
  const key = "the inference API key";
  const keyHint = backend === "archestra" ? ARCHESTRA_KEY_HINT : "";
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
        : `This route does not exist on the gateway: ${result.path}. It does not serve the ${MODEL_API_LABELS[result.api]} there.${detail}`;
    case "unreachable":
      return result.error ?? "The gateway could not be reached.";
    default:
      return `The gateway answered HTTP ${result.status ?? "error"} for ${result.path}.${detail}`;
  }
}

/** By provider prefix (ids without one together), then by name; numbers compare as numbers. */
function byProviderAndName(a: DraftModel, b: DraftModel): number {
  const parts = ({ id }: DraftModel) => {
    const colon = id.indexOf(":");
    return [id.slice(0, Math.max(colon, 0)), id.slice(colon + 1)] as const;
  };
  const compare = (x: string, y: string) =>
    x.localeCompare(y, undefined, { numeric: true, sensitivity: "base" });
  const [providerA, nameA] = parts(a);
  const [providerB, nameB] = parts(b);
  return compare(providerA, providerB) || compare(nameA, nameB);
}

/** Where this browser remembers the ids the gateway listed at a connection's last discovery. */
export function listedModelsKey(connectionId: string): string {
  return `omnigent.connectionListedModels.${connectionId}`;
}

/** What the last discovery changed, as one message; empty when it changed nothing. */
function discoverySummary(
  added: number,
  unselected: number,
  gone: readonly DraftModel[],
  limited: readonly ConnectionFamily[],
): string {
  const sentences: string[] = [];
  if (added > 0) {
    sentences.push(`${added} new ${added === 1 ? "model" : "models"} found, not selected.`);
  }
  // Said where nothing tells which of them are new.
  if (unselected > 0) {
    const count = unselected === 1 ? "1 offered model is" : `${unselected} offered models are`;
    sentences.push(`${count} not selected.`);
  }
  if (gone.length > 0) {
    const [count, them] =
      gone.length === 1 ? ["1 model is", "it"] : [`${gone.length} models are`, "them"];
    sentences.push(`${count} no longer offered by the gateway; saving removes ${them}.`);
  }
  for (const { id, harnesses, defaults } of gone) {
    // A default counts only while the harness is limited to the selected models.
    const lost = defaults.filter((family) => limited.includes(family));
    sentences.push(
      lost.length > 0
        ? `${id} is the default for ${harnessNamesAnd(lost)}; choose another before you save, or the first selected model is used.`
        : `${id} is selected for ${harnessNamesAnd(harnesses)}.`,
    );
  }
  return sentences.join(" ");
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
  if (!connection) return "Save the connection to look up and test models.";
  return unsaved ? "Save your changes to look up and test models." : null;
}

/** Sends one prompt to a chosen model with the inference API key; the button is the confirmation. */
function ModelTest({
  connection,
  backend,
  models,
  discovered,
  blocked,
}: {
  connection?: ManagedConnection;
  backend: ConnectionBackend;
  models: DraftModel[];
  discovered: Map<string, DiscoveredModel>;
  blocked: string | null;
}) {
  const test = useTestModel();
  const [modelId, setModelId] = useState<string>("");
  const [api, setApi] = useState<ModelTestApi>("chat");
  const row = models.find((model) => model.id === modelId);

  const pickModel = (id: string) => {
    setModelId(id);
    const picked = models.find((model) => model.id === id);
    if (picked) setApi(defaultTestApi(picked, discovered.get(id)));
    test.reset();
  };

  return (
    <div className="flex flex-col gap-3" data-testid="mc-test">
      <p className="text-muted-foreground text-sm">
        Sends one short prompt to the model. This may cost tokens.
      </p>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-[1fr_1fr_auto]">
        <Select value={modelId} onValueChange={pickModel} disabled={models.length === 0}>
          <SelectTrigger
            {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "testModel")}
            className="w-full"
          >
            <SelectValue placeholder={models.length === 0 ? "No models yet" : "Choose a model"} />
          </SelectTrigger>
          <SelectContent {...settingsOverlayProps(MODEL_CONNECTIONS_ENTRY, "testModel")}>
            {models.map((model) => (
              <SelectItem
                {...settingsRuntimeChoiceProps(MODEL_CONNECTIONS_ENTRY, "testModel")}
                key={model.id}
                value={model.id}
              >
                {model.id}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={api} onValueChange={(value) => setApi(value as ModelTestApi)}>
          <SelectTrigger
            {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "testApi")}
            className="w-full"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent {...settingsOverlayProps(MODEL_CONNECTIONS_ENTRY, "testApi")}>
            {(Object.keys(MODEL_API_LABELS) as ModelTestApi[]).map((key) => (
              <SelectItem key={key} value={key}>
                {MODEL_API_LABELS[key]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button
          {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "sendTest")}
          type="button"
          variant="outline"
          size="sm"
          className="self-center justify-self-start"
          disabled={!connection || blocked !== null || !row}
          loading={test.isPending}
          onClick={() => {
            if (connection && row) test.mutate({ id: connection.id, model: row.id, api });
          }}
        >
          Send test
        </Button>
      </div>
      {test.data && (
        <p
          className={test.data.ok ? "text-ui" : "text-destructive text-ui"}
          data-testid="model-test-result"
          role="status"
        >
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

/** A warning on a connection: the same icon and amber tone as the harness cards, never colour alone. */
export function ConnectionWarning({
  children,
  testId,
}: {
  children: React.ReactNode;
  testId?: string;
}) {
  return (
    <p
      className="flex items-start gap-1.5 text-[#8f5c0a] text-sm dark:text-warning"
      data-testid={testId}
    >
      <TriangleAlertIcon aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span>{children}</span>
    </p>
  );
}

/** Models a test can use: not those only passthrough harnesses use, which hold no key here. */
function testableModels(models: DraftModel[], inference: ConnectionFamily[]): DraftModel[] {
  return models.filter(
    (model) =>
      model.harnesses.length === 0 || model.harnesses.some((family) => inference.includes(family)),
  );
}

export function ManagedConnectionModels({
  connection,
  backend,
  harnesses,
  passthroughFamilies,
  models,
  limited,
  unsaved,
  onChange,
}: {
  /** The saved connection; discovery and tests use its saved settings. Absent while creating. */
  connection?: ManagedConnection;
  backend: ConnectionBackend;
  harnesses: ConnectionFamily[];
  /** The harnesses on passthrough: their models cannot be listed or tested here. */
  passthroughFamilies: ConnectionFamily[];
  models: DraftModel[];
  /** The harnesses limited to their selected models, as the form will save them. */
  limited: ConnectionFamily[];
  /** The form changes the gateway, keys or harnesses, which Discover and Test do not see yet. */
  unsaved: boolean;
  onChange: (models: DraftModel[]) => void;
}) {
  const discover = useDiscoverModels();
  const [discovered, setDiscovered] = useState<Map<string, DiscoveredModel>>(new Map());
  const [discoveredOnce, setDiscoveredOnce] = useState(false);
  const [warnings, setWarnings] = useState<string[]>([]);
  // Since the last discovery: new ids, the chosen rows it dropped, and the ids typed by hand.
  const [gone, setGone] = useState<DraftModel[]>([]);
  const [typed, setTyped] = useState<string[]>([]);
  const [newModel, setNewModel] = useState("");
  const [added, setAdded] = useState<string[]>([]);
  const [remembered, setRemembered] = useState(false);
  const auto = connection?.auto_models;
  const autoWarning = connection ? autoModelWarning(connection, "form") : null;
  const inference = harnesses.filter((family) => !passthroughFamilies.includes(family));
  const passthrough = harnesses.filter((family) => passthroughFamilies.includes(family));
  const ownLists = passthrough.filter((family) => family !== "copilot");
  const blocked = gatewayCallsBlocked(connection, unsaved);
  const canDiscover = inference.length > 0;
  // After a discovery, the inference key has listed models for the harnesses that send it.
  const listedFamilies = discoveredOnce ? inference : undefined;

  const runDiscovery = () => {
    if (!connection) return;
    discover.mutate(connection.id, {
      onSuccess: (result) => {
        const merged = mergeDiscovery(models, result.models, inference);
        const known = new Set([...connection.models, ...models].map((model) => model.id));
        const listed = new Set(result.models.map((model) => model.id));
        const key = listedModelsKey(connection.id);
        const stored = readJson<unknown>(key, null);
        const memory = Array.isArray(stored) ? new Set(stored) : null;
        if (listed.size > 0) writeJson(key, [...listed]);
        setRemembered(memory !== null);
        setAdded((previous) =>
          [...listed].filter(
            (id) => previous.includes(id) || (memory !== null && !memory.has(id) && !known.has(id)),
          ),
        );
        setGone((previous) => [
          ...previous.filter((row) => !listed.has(row.id)),
          ...models.filter((row) => merged.removed.includes(row.id)),
        ]);
        setTyped([]);
        setDiscovered(new Map(result.models.map((model) => [model.id, model])));
        setDiscoveredOnce(true);
        setWarnings(result.warnings);
        onChange(merged.rows);
      },
    });
  };

  // Sorted for reading only: the saved order picks the default where none is marked.
  const selectable = models.filter((row) => !isReservedModelId(row.id));
  const dropped = gone.filter(
    (row) => !isReservedModelId(row.id) && !selectable.some((model) => model.id === row.id),
  );
  const shown = [
    ...[...selectable.filter((row) => !typed.includes(row.id)), ...dropped].sort(byProviderAndName),
    ...selectable.filter((row) => typed.includes(row.id)),
  ];
  const unselected = models.filter((row) => discovered.has(row.id) && row.harnesses.length === 0);
  const summary = discoverySummary(
    unselected.filter((row) => added.includes(row.id)).length,
    remembered ? 0 : unselected.length,
    dropped,
    limited,
  );

  return (
    <>
      <SettingsGroup title="Models" testId="mc-models">
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-3">
            {canDiscover && (
              <>
                <p className="text-muted-foreground text-sm">
                  Ticks and defaults count when a harness's limit is on. With the limit off, they
                  count only if the gateway lists no models for that harness.
                </p>
                <Button
                  {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "discover")}
                  type="button"
                  variant="outline"
                  size="sm"
                  className="self-start"
                  disabled={blocked !== null}
                  loading={discover.isPending}
                  onClick={runDiscovery}
                >
                  Discover models
                </Button>
              </>
            )}
            {passthrough.length > 0 && (
              <p className="text-muted-foreground text-sm" data-testid="mc-passthrough-models">
                {ownLists.length > 0 &&
                  `${harnessNamesAnd(ownLists)} ${ownLists.length > 1 ? "use their" : "uses its"} own model list. `}
                {passthrough.includes("copilot") &&
                  "For Copilot, add at least one model name below. "}
                Models of harnesses on a passthrough key can't be looked up or tested here.
              </p>
            )}
            {!canDiscover && (
              <p className="text-muted-foreground text-sm" data-testid="mc-discover-unavailable">
                No harness uses the inference API key, so there is nothing to discover or test.
              </p>
            )}
            {blocked && canDiscover && <p className="text-muted-foreground text-sm">{blocked}</p>}
            {autoWarning && (
              <ConnectionWarning testId="mc-auto-status">{autoWarning}</ConnectionWarning>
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
            {/* Always there, so that a screen reader announces what appears in it. */}
            <p
              role="status"
              className={summary ? "text-sm" : "sr-only"}
              data-testid="mc-discovery-summary"
            >
              {summary}
            </p>
          </div>
          {shown.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-ui" data-testid="mc-model-table">
                {/* On a phone each model is a block of its own, so no harness is off the edge. */}
                <thead className="text-left text-muted-foreground text-sm max-sm:hidden">
                  <tr>
                    <th className="py-1 pr-3 font-normal">Model</th>
                    <th className="py-1 pr-3 font-normal">API</th>
                    {harnesses.map((family) => (
                      <th key={family} className="py-1 pr-3 font-normal">
                        {harnessNames([family])}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {shown.map((row) => {
                    const removed = dropped.includes(row);
                    const found = discovered.get(row.id);
                    const wireApi = row.details.wire_api ?? found?.wire_api;
                    return (
                      <tr
                        key={row.id}
                        className="border-border border-t max-sm:flex max-sm:flex-wrap"
                        data-testid={`mc-model-${row.id}`}
                      >
                        <td className="py-1.5 pr-3 max-sm:w-full">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <code className="text-sm max-sm:wrap-anywhere">{row.id}</code>
                            {row.auto && (
                              <Badge variant="outline" title="Added automatically from the gateway">
                                auto
                              </Badge>
                            )}
                            {added.includes(row.id) && <Badge variant="outline">New</Badge>}
                            {removed && <Badge variant="outline">No longer offered</Badge>}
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
                        <td className="py-1.5 pr-3 text-sm max-sm:w-full">
                          <span className="text-muted-foreground sm:hidden">API: </span>
                          {wireApi ? MODEL_API_LABELS[wireApi] : "Not reported"}
                        </td>
                        {harnesses.map((family) => {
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
                                <span className="text-muted-foreground text-sm sm:hidden">
                                  {harnessNames([family])}
                                </span>
                                <Checkbox
                                  {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "modelUse", {
                                    runtime: row.id,
                                    variant: family,
                                  })}
                                  checked={used}
                                  disabled={notServed || removed}
                                  onCheckedChange={(checked) =>
                                    onChange(
                                      toggleModelHarness(models, row.id, family, checked === true),
                                    )
                                  }
                                />
                                {/* A default belongs to a harness that uses the model: ticking comes first. */}
                                {removed && row.defaults.includes(family) && (
                                  <span className="text-sm">default</span>
                                )}
                                {used && !removed && (
                                  <label className="flex items-center gap-1 text-sm">
                                    <input
                                      {...settingsControlProps(
                                        MODEL_CONNECTIONS_ENTRY,
                                        "modelDefault",
                                        {
                                          runtime: row.id,
                                          variant: family,
                                        },
                                      )}
                                      type="radio"
                                      className="accent-primary"
                                      name={`mc-default-${family}`}
                                      checked={row.defaults.includes(family)}
                                      onChange={() =>
                                        onChange(setDefaultModel(models, row.id, family))
                                      }
                                    />
                                    default
                                  </label>
                                )}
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
              {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "modelId")}
              placeholder="Add a model ID by hand"
              value={newModel}
              onChange={(e) => setNewModel(e.target.value)}
            />
            <Button
              {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "addModel")}
              type="button"
              variant="outline"
              size="sm"
              disabled={!newModel.trim()}
              onClick={() => {
                onChange(addDraftModel(models, newModel, harnesses));
                const id = newModel.trim();
                if (!models.some((row) => row.id === id)) setTyped((ids) => [...ids, id]);
                setNewModel("");
              }}
            >
              Add model
            </Button>
          </div>
        </div>
      </SettingsGroup>
      {canDiscover && (
        <SettingsGroup title="Test" testId="mc-test-group">
          <ModelTest
            connection={connection}
            backend={backend}
            models={testableModels(models, inference)}
            discovered={discovered}
            blocked={blocked}
          />
        </SettingsGroup>
      )}
    </>
  );
}
