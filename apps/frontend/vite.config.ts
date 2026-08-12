import { fileURLToPath, URL } from "node:url";

import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

import { loadPublicFrontendConfig } from "./build/publicFrontendConfig";

const TEST_API_BASE_URL = "http://127.0.0.1:8000";

export function resolvePublicFrontendConfigForMode(mode: string, repoRoot: string) {
  return mode === "test"
    ? { apiBaseUrl: TEST_API_BASE_URL }
    : loadPublicFrontendConfig(repoRoot);
}

export default defineConfig(({ mode }) => {
  const repoRoot = fileURLToPath(new URL("../..", import.meta.url));
  const publicFrontendConfig = resolvePublicFrontendConfigForMode(mode, repoRoot);

  return {
    define: {
      __AIOPS_API_BASE_URL__: JSON.stringify(publicFrontendConfig.apiBaseUrl)
    },
    plugins: [vue()],
    resolve: {
      alias: {
        "@": fileURLToPath(new URL("./src", import.meta.url)),
        "@aiops-diagnosis-agent/api-contracts": fileURLToPath(
          new URL("../../packages/api-contracts/src/index.ts", import.meta.url)
        )
      }
    },
    test: {
      include: ["tests/**/*.test.ts"]
    }
  };
});
