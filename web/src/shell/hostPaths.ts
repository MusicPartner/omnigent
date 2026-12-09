/** True for a Windows drive-letter path such as `C:/Users/me` or `C:\Users\me`. */
export function isWindowsDrivePath(path: string): boolean {
  return /^[A-Za-z]:[\\/]/.test(path);
}

/** True for a bare Windows drive root such as `C:`, `C:\` or `D:/`. */
export function isWindowsDriveRoot(path: string): boolean {
  return /^[A-Za-z]:[\\/]?$/.test(path);
}

/** Path separator a host path uses: backslash only for an all-backslash Windows path. */
export function separatorOf(path: string): "/" | "\\" {
  return path.includes("\\") && !path.slice(path.indexOf(":") + 1).includes("/") ? "\\" : "/";
}
