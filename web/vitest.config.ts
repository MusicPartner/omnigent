import { defineConfig, mergeConfig } from "vitest/config";
import viteConfig from "./vite.config";

// Adds the fork's test setup after upstream's, without editing upstream's config.
export default defineConfig((env) =>
  mergeConfig(viteConfig(env), { test: { setupFiles: ["./src/test/forkTestSetup.ts"] } }),
);
