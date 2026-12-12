import { useState } from "react";

import { SettingsGroup } from "@/components/SettingsGroup";
import { Button } from "@/components/ui/button";
import { RadioGroupSegment, RadioGroupSegmented } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { useCentralSettings, useSaveCentralSetting } from "@/hooks/forkCentralSettings";
import {
  CENTRAL_SETTING_MODE_LABELS,
  centralSettingDirty,
  centralSettingDraft,
  centralSettingForcesOn,
  centralSettingStateKey,
  centralSettingUpdate,
  type CentralSetting,
  type CentralSettingDraft,
} from "@/lib/forkCentralSettings";

/** Admin section: one row per central setting whose release flag is on. */
export function ForkCentralSettings() {
  const { data: settings, error, isLoading } = useCentralSettings();
  return (
    <SettingsGroup title="Central settings" testId="settings-group-central-settings">
      <p className="text-sm text-muted-foreground">
        Set once for every host and agent. Hosts that cannot apply a setting are listed on its row.
      </p>
      {isLoading && <p className="text-sm text-muted-foreground">Loading...</p>}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error.message}
        </p>
      )}
      {settings?.length === 0 && (
        <p className="text-sm text-muted-foreground">No central settings are available.</p>
      )}
      {settings?.map((setting) => (
        <CentralSettingRow key={centralSettingStateKey(setting)} setting={setting} />
      ))}
    </SettingsGroup>
  );
}

function valueText(setting: CentralSetting): string {
  if (setting.value_type === "bool") return setting.value ? "On" : "Off";
  return setting.value.length > 0 ? setting.value.join(", ") : "None";
}

function CentralSettingRow({ setting }: { setting: CentralSetting }) {
  const save = useSaveCentralSetting();
  const [draft, setDraft] = useState<CentralSettingDraft>(() => centralSettingDraft(setting));
  const dirty = centralSettingDirty(setting, draft);

  function chooseMode(value: string) {
    const mode = setting.modes.find((option) => option === value);
    if (mode) setDraft({ ...draft, mode });
  }

  return (
    <div
      className="flex flex-col gap-3 border-t border-border pt-4 first:border-t-0 first:pt-0"
      data-testid={`central-setting-${setting.name}`}
    >
      <div className="flex flex-col gap-1">
        <h3 className="text-ui font-medium">{setting.title}</h3>
        <p className="text-sm text-muted-foreground">{setting.description}</p>
      </div>
      {setting.pinned ? (
        <div className="flex flex-col gap-1 text-sm">
          <p>
            <span className="font-medium">{CENTRAL_SETTING_MODE_LABELS[setting.mode]}</span>
            {" · "}
            {valueText(setting)}
          </p>
          <p className="text-muted-foreground">
            {setting.pinned_reason ?? "Set by the server configuration."}
          </p>
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <RadioGroupSegmented
            aria-label={`${setting.title} mode`}
            value={draft.mode}
            onValueChange={chooseMode}
            disabled={save.isPending}
            className="self-start"
          >
            {setting.modes.map((mode) => (
              <RadioGroupSegment key={mode} value={mode}>
                {CENTRAL_SETTING_MODE_LABELS[mode]}
              </RadioGroupSegment>
            ))}
          </RadioGroupSegmented>
          {setting.value_type === "bool" && centralSettingForcesOn(setting, draft.mode) ? (
            <p className="text-sm">On for every host</p>
          ) : setting.value_type === "bool" ? (
            <div className="flex items-center gap-3 text-sm">
              <Switch
                aria-label={setting.title}
                checked={draft.boolValue}
                onCheckedChange={(boolValue) => setDraft({ ...draft, boolValue })}
                disabled={save.isPending}
              />
              <span>{draft.boolValue ? "On" : "Off"}</span>
            </div>
          ) : (
            <Textarea
              aria-label={`${setting.title} entries`}
              placeholder="One entry per line"
              rows={4}
              value={draft.listText}
              onChange={(event) => setDraft({ ...draft, listText: event.target.value })}
              disabled={save.isPending}
            />
          )}
          <div className="flex items-center gap-3">
            <Button
              size="sm"
              disabled={!dirty || save.isPending}
              onClick={() =>
                save.mutate({ name: setting.name, update: centralSettingUpdate(setting, draft) })
              }
            >
              Save
            </Button>
          </div>
          {save.error && (
            <p role="alert" className="text-sm text-destructive">
              {save.error.message}
            </p>
          )}
        </div>
      )}
      <HostStatuses setting={setting} />
      {setting.applies === "new_sessions" && (
        <p className="text-xs text-muted-foreground">Applies to new sessions.</p>
      )}
      {setting.stricter_locally && (
        <p className="text-xs text-muted-foreground">
          A host may keep this stricter locally, but cannot loosen an enforced value.
        </p>
      )}
    </div>
  );
}

function HostStatuses({ setting }: { setting: CentralSetting }) {
  if (setting.hosts.length === 0) {
    return <p className="text-sm text-muted-foreground">No hosts connected.</p>;
  }
  return (
    <ul className="flex flex-col gap-2 text-sm" aria-label={`${setting.title} hosts`}>
      {setting.hosts.map((host) => (
        <li key={host.host_id} className="flex flex-col gap-0.5">
          <div className="flex gap-2">
            <span>{host.name || host.host_id}</span>
            <span className="text-muted-foreground">
              {host.status === "applies" ? "Applies" : "Not supported"}
            </span>
          </div>
          {host.status === "unsupported" && (
            <p className="text-xs text-muted-foreground">
              This host runs an older client that cannot apply central settings. Update it to apply
              this setting.
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}
