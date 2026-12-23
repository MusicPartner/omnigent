// Which of the fork's own settings the server turns on, read from the hooks their pages read, so
// Settings search leaves out what no page shows.

import { useMemo } from "react";

import { useConnectionsEnabled } from "@/hooks/useConnections";
import { useCentralSettingsOn } from "@/hooks/forkCentralSettings";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { isFeatureEnabled } from "@/lib/capabilities";

export interface ForkSettingsFeatures {
  /** The Admin page lists the central settings. */
  centralSettings: boolean;
  /** Settings has the Model connections page. */
  modelConnections: boolean;
  /** Harness cards show the installed version, and Harnesses checks for newer ones. */
  harnessVersions: boolean;
}

export function useForkSettingsFeatures(): ForkSettingsFeatures {
  const centralSettings = useCentralSettingsOn();
  const modelConnections = useConnectionsEnabled();
  const harnessVersions = isFeatureEnabled(useServerInfo(), "harness_install");
  return useMemo(
    () => ({ centralSettings, modelConnections, harnessVersions }),
    [centralSettings, modelConnections, harnessVersions],
  );
}
