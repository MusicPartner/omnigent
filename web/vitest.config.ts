import path from "node:path";
import { pathToFileURL } from "node:url";
import { defineConfig, mergeConfig } from "vitest/config";
import viteConfig from "./vite.config";

// Adds the fork's test setup after upstream's, without editing upstream's config.
export default defineConfig((env) => {
  const config = mergeConfig(viteConfig(env), {
    test: { setupFiles: ["./src/test/forkTestSetup.ts"] },
  });
  // Node's `--import` reads a Windows path such as D:\... as a URL with the scheme `d:`.
  config.test.execArgv = config.test.execArgv?.map((argument: string) =>
    path.isAbsolute(argument) ? pathToFileURL(argument).href : argument,
  );
  return config;
});
