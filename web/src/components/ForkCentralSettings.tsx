import { useState } from "react";

import { CentralSettingHostSummary } from "@/components/CentralSettingHosts";
import { SettingsGroup } from "@/components/SettingsGroup";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { RadioGroupSegment, RadioGroupSegmented } from "@/components/ui/radio-group";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { useCentralSettings, useSaveCentralSetting } from "@/hooks/forkCentralSettings";
import {
  CENTRAL_SETTING_MODE_LABELS,
  CENTRAL_SETTING_NOT_ENFORCED_TEXT,
  centralSettingDirty,
  centralSettingDraft,
  centralSettingForcesOn,
  centralSettingNumberHint,
  centralSettingStateKey,
  centralSettingUpdate,
  centralSettingValueHidden,
  centralSettingValueText,
  type CentralSetting,
  type CentralSettingDraft,
} from "@/lib/forkCentralSettings";

export { useCentralSettingsOn } from "@/hooks/forkCentralSettings";

/** Admin section: one row per central setting this server offers. */
export function ForkCentralSettings() {
  const { data: settings, error, isLoading } = useCentralSettings();
  return (
    <SettingsGroup
      title="Central settings"
      testId="settings-group-central-settings"
      // The Admin page stacks its groups without a gap.
      className="mt-6"
      contentClassName="flex flex-col gap-4"
    >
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

/** The edit control for a setting's value type. */
function CentralSettingField({
  setting,
  draft,
  onChange,
  disabled,
}: {
  setting: CentralSetting;
  draft: CentralSettingDraft;
  onChange: (draft: CentralSettingDraft) => void;
  disabled: boolean;
}) {
  const setText = (text: string) => onChange({ ...draft, text });
  if (centralSettingValueHidden(setting, draft.mode)) {
    return <p className="text-sm text-muted-foreground">{CENTRAL_SETTING_NOT_ENFORCED_TEXT}</p>;
  }
  switch (setting.value_type) {
    case "bool":
      if (centralSettingForcesOn(setting, draft.mode)) {
        return <p className="text-sm">On for every host</p>;
      }
      return (
        <div className="flex items-center gap-3 text-sm">
          <Switch
            aria-label={setting.title}
            checked={draft.boolValue}
            onCheckedChange={(boolValue) => onChange({ ...draft, boolValue })}
            disabled={disabled}
          />
          <span>{draft.boolValue ? "On" : "Off"}</span>
        </div>
      );
    case "string_list":
      return (
        <Textarea
          aria-label={`${setting.title} entries`}
          placeholder="One entry per line"
          rows={4}
          value={draft.text}
          onChange={(event) => setText(event.target.value)}
          disabled={disabled}
        />
      );
    case "number":
      return (
        <div className="flex items-center gap-3 text-sm">
          <Input
            aria-label={setting.title}
            inputMode="numeric"
            className="w-40"
            value={draft.text}
            onChange={(event) => setText(event.target.value)}
            disabled={disabled}
          />
          <span className="text-muted-foreground">{centralSettingNumberHint(setting)}</span>
        </div>
      );
    case "text":
      return setting.allowed_values === null ? (
        <Input
          aria-label={setting.title}
          maxLength={setting.max_length}
          value={draft.text}
          onChange={(event) => setText(event.target.value)}
          disabled={disabled}
        />
      ) : (
        <Select value={draft.text} onValueChange={setText} disabled={disabled}>
          <SelectTrigger aria-label={setting.title} className="w-full md:w-64">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {setting.allowed_values.map((choice) => (
              <SelectItem key={choice} value={choice}>
                {choice}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      );
  }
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
      className="flex flex-col gap-3 border-t border-border pt-4"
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
            {centralSettingValueText(setting)}
          </p>
          <p className="text-muted-foreground">
            {setting.pinned_source ?? "Set by the server configuration"}
            {setting.pinned_key && (
              <>
                {": "}
                <code className="rounded bg-muted px-2 py-1 text-sm">{setting.pinned_key}</code>
              </>
            )}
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
          <CentralSettingField
            setting={setting}
            draft={draft}
            onChange={setDraft}
            disabled={save.isPending}
          />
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
      <CentralSettingHostSummary setting={setting} />
      <p className="text-xs text-muted-foreground">
        {setting.applies === "new_sessions"
          ? "Takes effect when a session starts or is resumed."
          : "Takes effect on hosts immediately, and in a running session after it restarts."}
      </p>
      {setting.stricter_locally && (
        <p className="text-xs text-muted-foreground">
          A host may keep this stricter locally, but cannot loosen an enforced value.
        </p>
      )}
    </div>
  );
}
