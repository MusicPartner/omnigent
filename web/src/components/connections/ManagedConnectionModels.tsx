// The models block of a managed connection's form: discover what the gateway serves, choose
// the models each harness may use and its default, and test one model on request. Harnesses
// left without a model get one picked by the server when the connection is saved.

import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useDiscoverModels, useTestModel } from "@/hooks/useConnections";
import {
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
export function describeTestResult(result: ModelTestResult): string {
  if (result.ok) {
    const took = result.latency_ms !== undefined ? ` in ${result.latency_ms} ms` : "";
    return `The model answered${took}: ${result.output || "(empty reply)"}`;
  }
  const detail = result.error ? ` ${result.error}` : "";
  switch (result.reason) {
    case "auth":
      return `The gateway refused the key (401).${detail}`;
    case "access":
      return `The key may not use this model (403); the API itself may still be right.${detail}`;
    case "not_served":
      return result.api === "messages"
        ? `The gateway does not answer Anthropic Messages at ${result.path}, so Claude Code cannot use this route.${detail}`
        : `The gateway does not serve this API at ${result.path}.${detail}`;
    case "unreachable":
      return `The gateway could not be reached.${detail}`;
    default:
      return `The gateway answered ${result.status ?? "with an error"}.${detail}`;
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

function TestDialog({
  connectionId,
  row,
  discovered,
  onClose,
}: {
  connectionId: string;
  row: DraftModel;
  discovered?: DiscoveredModel;
  onClose: () => void;
}) {
  const test = useTestModel();
  const [api, setApi] = useState<ModelTestApi>(() => defaultTestApi(row, discovered));
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !test.isPending) onClose();
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Test {row.id}?</DialogTitle>
          <DialogDescription>
            Sends one short prompt to this model through the gateway. It may cost tokens.
          </DialogDescription>
        </DialogHeader>
        <Select value={api} onValueChange={(v) => setApi(v as ModelTestApi)}>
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
        {test.data && (
          <p
            className={test.data.ok ? "text-ui" : "text-destructive text-ui"}
            data-testid="model-test-result"
            role="status"
          >
            {describeTestResult(test.data)}
          </p>
        )}
        {test.isError && (
          <p className="text-destructive text-ui" role="alert">
            {errorMessage(test.error)}
          </p>
        )}
        <DialogFooter>
          <Button type="button" variant="ghost" onClick={onClose} disabled={test.isPending}>
            Close
          </Button>
          <Button
            type="button"
            loading={test.isPending}
            onClick={() => test.mutate({ id: connectionId, model: row.id, api })}
          >
            Send test
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function ManagedConnectionModels({
  connection,
  harnesses,
  models,
  onChange,
}: {
  /** The saved connection; discovery and tests use its stored key. Absent while creating. */
  connection?: ManagedConnection;
  harnesses: ConnectionFamily[];
  models: DraftModel[];
  onChange: (models: DraftModel[]) => void;
}) {
  const discover = useDiscoverModels();
  const [discovered, setDiscovered] = useState<Map<string, DiscoveredModel>>(new Map());
  const [warnings, setWarnings] = useState<string[]>([]);
  const [removed, setRemoved] = useState<string[]>([]);
  const [newModel, setNewModel] = useState("");
  const [testing, setTesting] = useState<DraftModel | null>(null);
  const auto = connection?.auto_models;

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
    <div className="flex flex-col gap-3" data-testid="mc-models">
      <div className="flex flex-col">
        <span className="font-medium text-ui">Models</span>
        <span className="text-muted-foreground text-sm">
          Discover lists what the gateway serves. Tick the models each harness may use and pick its
          default. A harness with no model gets one automatically when you save.
        </span>
      </div>
      {auto && auto.status !== "ok" && (
        <p className="text-amber-600 text-sm dark:text-amber-400" data-testid="mc-auto-status">
          No automatic model for {auto.families.map((f) => FAMILY_LABELS[f]).join(", ")}:{" "}
          {auto.message}. Those harnesses run on their own default model.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={!connection}
          loading={discover.isPending}
          onClick={runDiscovery}
        >
          Discover models
        </Button>
        {!connection && (
          <span className="text-muted-foreground text-sm">
            Create the connection first; discovery uses its stored key.
          </span>
        )}
      </div>
      {discover.isError && (
        <p className="text-destructive text-ui" role="alert">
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
                <th />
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
                                onChange={() => onChange(setDefaultModel(models, row.id, family))}
                              />
                              default
                            </label>
                          </div>
                        </td>
                      );
                    })}
                    <td className="py-1.5">
                      {connection && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          onClick={() => setTesting(row)}
                        >
                          Test
                        </Button>
                      )}
                    </td>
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
      {testing && connection && (
        <TestDialog
          connectionId={connection.id}
          row={testing}
          discovered={discovered.get(testing.id)}
          onClose={() => setTesting(null)}
        />
      )}
    </div>
  );
}
