import { RouteIcon } from "lucide-react";
import type { ComponentProps } from "react";
import { ComposerPermissionPicker } from "@/components/composer/ComposerControls";
import type { useCopilotPermission } from "./useCopilotPermission";

type PickerProps = ComponentProps<typeof ComposerPermissionPicker>;

/** The permission picker and, for Copilot, the execution picker next to it. */
export function CopilotPermissionPickers({
  permission,
  project,
  loading,
  interactiveWhileLoading,
}: {
  permission: NonNullable<ReturnType<typeof useCopilotPermission>>;
  /** For a new project, which gives its roles one mode: the modes to pick it from. */
  project?: Pick<PickerProps, "options" | "onSelect" | "disabled">;
  loading: PickerProps["loading"];
  interactiveWhileLoading: PickerProps["interactiveWhileLoading"];
}) {
  if (project) {
    const picked = project.options.find((option) => option.value === permission.mode);
    return (
      <ComposerPermissionPicker
        {...permission.picker}
        {...project}
        value={picked?.label ?? permission.mode}
        selectedValue={permission.mode}
        loading={loading}
        interactiveWhileLoading={interactiveWhileLoading}
        testIdPrefix="new-chat-landing"
      />
    );
  }
  return (
    <>
      <ComposerPermissionPicker
        {...permission.picker}
        loading={loading}
        interactiveWhileLoading={interactiveWhileLoading}
        testIdPrefix="new-chat-landing"
      />
      {permission.executionPicker && (
        <ComposerPermissionPicker
          {...permission.executionPicker}
          icon={RouteIcon}
          loading={loading}
          interactiveWhileLoading={interactiveWhileLoading}
          testIdPrefix="new-chat-landing-execution"
        />
      )}
    </>
  );
}
