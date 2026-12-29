import { defineConfig } from "vitest/config";
import { fileURLToPath } from "node:url";

export default defineConfig({
  test: {
    globals: true,
    environment: "node",
    pool: "forks",
    setupFiles: ["./vitest.setup.ts"],
    coverage: {
      provider: "v8",
      reporter: ["text", "json", "html"],
      exclude: [
        "node_modules/**",
        "dist/**",
        "**/*.test.ts",
        "**/*.spec.ts",
        "scripts/**",
        "testdata/**",
        "eval/**",
        "docs/**",
      ],
    },
    server: {
      deps: {
        external: ["@raycast/api"],
      },
    },
  },
  resolve: {
    conditions: ["node"],
    alias: {
      "@raycast/api": fileURLToPath(new URL("./__mocks__/@raycast/api.ts", import.meta.url)),
    },
  },
});
