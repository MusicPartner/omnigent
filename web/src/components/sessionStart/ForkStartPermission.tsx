// The permission mode of a session-start form for the agents that take it as a field of the new
// session: GitHub Copilot in all its forms, the SDK agents and ACP. New Chat's own choice, so
// both offer the same.
import { useId } from "react";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { CopilotPermissionPickers } from "@/shell/CopilotPermissionPickers";
import { useCopilotPermission } from "@/shell/useCopilotPermission";

/** `remembered` is the mode this form last started the agent with, by its one name. */
export function useStartPermission(harness: string | null, remembered: string | undefined) {
  return useCopilotPermission(harness, {
    options:
      remembered === "plan"
        ? { mode: "manual", execution: "plan" }
        : remembered
          ? { mode: remembered }
          : {},
    // The form keeps the mode with its other choices once the session starts.
    remember: () => undefined,
  });
}

type Permission = ReturnType<typeof useStartPermission>;

/** The modes as fields of the form, under the agent. */
export function StartPermissionFields({
  permission,
  testIdPrefix,
}: {
  permission: Permission;
  testIdPrefix: string;
}) {
  const id = useId();
  if (permission === null) return null;
  const pickers = [
    { ...permission.picker, name: "permission" },
    ...(permission.executionPicker ? [{ ...permission.executionPicker, name: "execution" }] : []),
  ];
  return pickers.map((picker) => (
    <div key={picker.name} className="flex flex-col gap-1.5">
      <label htmlFor={`${id}-${picker.name}`} className="text-sm font-medium text-muted-foreground">
        {picker.label}
      </label>
      <Select value={picker.selectedValue} onValueChange={picker.onSelect}>
        <SelectTrigger
          id={`${id}-${picker.name}`}
          className="w-full text-sm"
          data-testid={`${testIdPrefix}-${picker.name}`}
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {picker.options.map((option) => (
            <SelectItem key={option.value} value={option.value} className="text-sm">
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  ));
}

/** The modes as the pickers of a message box's footer. */
export function StartPermissionPickers({
  permission,
  testIdPrefix,
}: {
  permission: Permission;
  testIdPrefix: string;
}) {
  return permission && <CopilotPermissionPickers {...{ permission, testIdPrefix }} />;
}
