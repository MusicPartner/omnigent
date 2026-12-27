import { RouteIcon } from "lucide-react";
import type { ComponentProps } from "react";
import { ComposerPermissionPicker } from "@/components/composer/ComposerControls";
import type { useCopilotPermission } from "./useCopilotPermission";

type PickerProps = ComponentProps<typeof ComposerPermissionPicker>;

/** The permission picker and, for Copilot, the execution picker next to it. */
export function CopilotPermissionPickers({
  permission,
  loading,
  interactiveWhileLoading,
}: {
  permission: NonNullable<ReturnType<typeof useCopilotPermission>>;
  loading: PickerProps["loading"];
  interactiveWhileLoading: PickerProps["interactiveWhileLoading"];
}) {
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
