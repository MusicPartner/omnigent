// A dropdown of checkboxes for choosing several harnesses; the closed button names the choice.

import { ChevronDownIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { type ConnectionFamily, FAMILY_LABELS } from "@/lib/connectionsApi";
import { harnessNames } from "@/lib/connectionsForm";

export function HarnessMultiSelect({
  id,
  options,
  value,
  onChange,
  emptyLabel = "None",
}: {
  id: string;
  /** The harnesses that can be ticked, in display order. */
  options: readonly ConnectionFamily[];
  value: readonly ConnectionFamily[];
  onChange: (value: ConnectionFamily[]) => void;
  /** Shown on the closed button while nothing is ticked. */
  emptyLabel?: string;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          id={id}
          type="button"
          variant="outline"
          className="w-full justify-between font-normal"
        >
          <span className="truncate">{value.length > 0 ? harnessNames(value) : emptyLabel}</span>
          <ChevronDownIcon className="ui-icon shrink-0 opacity-60" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {options.map((family) => (
          <DropdownMenuCheckboxItem
            key={family}
            checked={value.includes(family)}
            // Keep the menu open so several harnesses can be ticked in one visit.
            onSelect={(event) => event.preventDefault()}
            onCheckedChange={(checked) =>
              onChange(
                checked
                  ? [...value.filter((f) => f !== family), family]
                  : value.filter((f) => f !== family),
              )
            }
          >
            {FAMILY_LABELS[family]}
          </DropdownMenuCheckboxItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
