/** The fork's vitest setup, run after upstream's `test-setup.ts`. */
import type * as PathModule from "node:path";
import { expect, vi } from "vitest";

// The Settings source guard compares `node:path` results with the TypeScript compiler's file
// names, which always use `/`. Its tests get a `path` that answers with `/` on Windows too.
if (process.platform === "win32" && expect.getState().testPath?.includes("settingsSearchSource")) {
  vi.doMock("node:path", async (importOriginal) => {
    const { default: path } = await importOriginal<{ default: typeof PathModule }>();
    const forward = <Args extends unknown[]>(native: (...args: Args) => string) => {
      return (...args: Args) => native(...args).replaceAll("\\", "/");
    };
    const slashed = {
      ...path,
      sep: "/",
      dirname: forward(path.dirname),
      join: forward(path.join),
      normalize: forward(path.normalize),
      relative: forward(path.relative),
      resolve: forward(path.resolve),
    };
    return { ...slashed, default: slashed };
  });
}
