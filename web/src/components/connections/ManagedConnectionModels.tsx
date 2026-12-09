// The Models and Test sections of a managed connection's form: discover what the gateway serves,
// choose the models each harness may use and its default, and test one model on request.
// A harness left without a model is offered every suitable one by the server on save.

import { type ReactNode, useState } from "react";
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
import {
  type ConnectionBackend,
  type ConnectionFamily,
  type DiscoveredModel,
  FAMILY_LABELS,
  type ManagedConnection,
  type ModelTestApi,
  type ModelTestResult,
} from "@/lib/connectionsApi";
import {
  type DraftModel,
  addDraftModel,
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
  const keyHint = backend === "archestra" ? ARCHESTRA_KEY_HINT : "";
  switch (result.reason) {
    case "auth":
      return `The gateway rejected the inference API key (HTTP 401).${keyHint}${detail}`;
    case "access":
      return `The gateway rejected the inference API key for this model (HTTP 403): the key may not be allowed to use it.${keyHint}${detail}`;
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
  subscription: boolean,
): string | null {
  if (subscription) {
    return (
      "A Claude subscription connection cannot Discover or Test from the server: the request " +
      "needs your own Claude login, which only your host has. Add the Claude model names to " +
      "offer, or leave the list empty to use Claude Code's own default."
    );
  }
  if (!connection) return "Create the connection first: Discover and Test use its stored keys.";
  if (unsaved) return "Save first: Discover and Test use the saved gateway URL, route and keys.";
  return null;
}

/** Sends one prompt to a chosen model over a chosen API; the button is the confirmation. */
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
        Sends one short prompt to the model through the gateway with the inference API key. It may
        cost tokens.
      </p>
      <div className="grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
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
          disabled={!connection || blocked !== null || !row}
          loading={test.isPending}
          onClick={() => {
            if (connection && row) test.mutate({ id: connection.id, model: row.id, api });
          }}
        >
          Send test
        </Button>
      </div>
      {blocked && <p className="text-muted-foreground text-sm">{blocked}</p>}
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

export function ManagedConnectionModels({
  connection,
  backend,
  subscription,
  harnesses,
  harnessPicker,
  models,
  unsaved,
  onChange,
}: {
  /** The saved connection; discovery and tests use its stored key. Absent while creating. */
  connection?: ManagedConnection;
  backend: ConnectionBackend;
  /** A Claude subscription connection: Discover and Test cannot run from the server. */
  subscription: boolean;
  harnesses: ConnectionFamily[];
  /** The connection's harness choice, shown at the top of the Models section. */
  harnessPicker: ReactNode;
  models: DraftModel[];
  /** The form changes the gateway URL, route or keys, which Discover and Test do not see yet. */
  unsaved: boolean;
  onChange: (models: DraftModel[]) => void;
}) {
  const discover = useDiscoverModels();
  const [discovered, setDiscovered] = useState<Map<string, DiscoveredModel>>(new Map());
  const [warnings, setWarnings] = useState<string[]>([]);
  const [removed, setRemoved] = useState<string[]>([]);
  const [newModel, setNewModel] = useState("");
  const auto = connection?.auto_models;
  const blocked = gatewayCallsBlocked(connection, unsaved, subscription);

  const runDiscovery = () => {
    if (!connection) return;
    discover.mutate(connection.id, {
      onSuccess: (result) => {
        const merged = mergeDiscovery(models, result.models);
        setDiscovered(new Map(result.models.map((model) => [model.id, model])));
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
          {harnessPicker}
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <span className="text-muted-foreground text-sm sm:max-w-[70%]">
                Discover lists what the gateway serves with the inference API key. Tick the models
                each harness may use and pick its default. A harness with no model is offered every
                suitable one automatically when you save.
              </span>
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
            </div>
            {blocked && <p className="text-muted-foreground text-sm">{blocked}</p>}
            {auto && auto.status !== "ok" && (
              <p
                className="text-amber-600 text-sm dark:text-amber-400"
                data-testid="mc-auto-status"
              >
                No automatic model for {auto.families.map((f) => FAMILY_LABELS[f]).join(", ")}:{" "}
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
                        {FAMILY_LABELS[family]}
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
                          const label = FAMILY_LABELS[family];
                          return (
                            <td key={family} className="py-1.5 pr-3">
                              <div className="flex items-center gap-2">
                                <Checkbox
                                  aria-label={`${label} uses ${row.id}`}
                                  checked={row.harnesses.includes(family)}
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
          models={models}
          discovered={discovered}
          blocked={blocked}
        />
      </SettingsGroup>
    </>
  );
}
