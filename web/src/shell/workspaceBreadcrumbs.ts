import { pathInWorktree } from "@/hooks/useHostWorktrees";

export interface WorkspaceBreadcrumbItem {
  label: string;
  path: string;
}

/** True for a Windows drive-letter path such as `C:/Users/me` or `C:\Users\me`. */
function isWindowsDrivePath(path: string): boolean {
  return /^[A-Za-z]:[\\/]/.test(path);
}

/** Path separator a host path uses: backslash only for an all-backslash Windows path. */
function separatorOf(path: string): "/" | "\\" {
  return path.includes("\\") && !path.slice(path.indexOf(":") + 1).includes("/") ? "\\" : "/";
}

/** Separator shown between breadcrumb segments for the current host path. */
export function workspaceBreadcrumbSeparator(path: string): "/" | "\\" {
  return isWindowsDrivePath(path) ? separatorOf(path) : "/";
}

/** Crumbs for a path with a drive letter, in the host's syntax; null for every other path. */
export function driveBreadcrumbItems(
  currentAbsolute: string,
  resolvedHome: string | null,
  homeLabel: string,
): WorkspaceBreadcrumbItem[] | null {
  if (!isWindowsDrivePath(currentAbsolute)) return null;

  if (resolvedHome !== null) {
    const belowHome = pathInWorktree(resolvedHome, currentAbsolute);
    if (belowHome !== null) {
      const relativeParts = belowHome.split("/").filter(Boolean);
      const sep = separatorOf(resolvedHome);
      const home = resolvedHome.replace(/[\\/]$/, "");
      return [
        { label: homeLabel, path: resolvedHome },
        ...relativeParts.map((label, index) => ({
          label,
          path: `${home}${sep}${relativeParts.slice(0, index + 1).join(sep)}`,
        })),
      ];
    }
  }

  const sep = separatorOf(currentAbsolute);
  const root = `${currentAbsolute.slice(0, 2)}${sep}`;
  const parts = currentAbsolute.slice(3).split(/[\\/]/).filter(Boolean);
  return [
    { label: currentAbsolute.slice(0, 2), path: root },
    ...parts.map((label, index) => ({
      label,
      path: `${root}${parts.slice(0, index + 1).join(sep)}`,
    })),
  ];
}
