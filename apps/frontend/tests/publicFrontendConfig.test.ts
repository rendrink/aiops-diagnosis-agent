import { afterEach, describe, expect, test } from "vitest";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { loadPublicFrontendConfig } from "../build/publicFrontendConfig";
import { resolvePublicFrontendConfigForMode } from "../vite.config";

const temporaryRoots: string[] = [];

async function createRepoRoot(): Promise<string> {
  const repoRoot = await mkdtemp(join(tmpdir(), "aiops-public-frontend-config-"));
  temporaryRoots.push(repoRoot);
  await mkdir(join(repoRoot, "config"));
  return repoRoot;
}

async function writeConfig(
  repoRoot: string,
  filename: string,
  config: Record<string, unknown>
): Promise<void> {
  await writeFile(
    join(repoRoot, "config", filename),
    JSON.stringify(config),
    "utf8"
  );
}

async function writeRawConfig(
  repoRoot: string,
  filename: string,
  contents: string
): Promise<void> {
  await writeFile(join(repoRoot, "config", filename), contents, "utf8");
}

function captureLoadError(repoRoot: string): Error {
  try {
    loadPublicFrontendConfig(repoRoot);
  } catch (error) {
    expect(error).toBeInstanceOf(Error);
    return error as Error;
  }
  throw new Error("Expected loadPublicFrontendConfig to fail");
}

afterEach(async () => {
  await Promise.all(
    temporaryRoots.splice(0).map((root) => rm(root, { recursive: true, force: true }))
  );
});

describe("loadPublicFrontendConfig", () => {
  test("falls back to the tracked template when local config files are absent", async () => {
    const repoRoot = await createRepoRoot();
    await writeConfig(repoRoot, "project.template.json", {
      frontend: { apiBaseUrl: "http://template.test:8000" }
    });

    expect(loadPublicFrontendConfig(repoRoot)).toEqual({
      apiBaseUrl: "http://template.test:8000"
    });
  });

  test("uses the local project config instead of the tracked template", async () => {
    const repoRoot = await createRepoRoot();
    await writeConfig(repoRoot, "project.template.json", {
      frontend: { apiBaseUrl: "http://template.test:8000" }
    });
    await writeConfig(repoRoot, "project.json", {
      frontend: { apiBaseUrl: "http://local.test:8001" }
    });

    expect(loadPublicFrontendConfig(repoRoot)).toEqual({
      apiBaseUrl: "http://local.test:8001"
    });
  });

  test("lets user config override only the public frontend URL", async () => {
    const repoRoot = await createRepoRoot();
    const fixtureSecret = "fixture-secret-not-for-browser";
    await writeConfig(repoRoot, "project.json", {
      frontend: {
        apiBaseUrl: "http://local.test:8001",
        accidentalSecret: fixtureSecret
      },
      backend: { apiKey: fixtureSecret }
    });
    await writeConfig(repoRoot, "user.project.json", {
      frontend: {
        apiBaseUrl: "http://override.test:8123",
        accidentalSecret: fixtureSecret
      },
      backend: { apiKey: fixtureSecret }
    });

    const publicConfig = loadPublicFrontendConfig(repoRoot);

    expect(publicConfig).toEqual({ apiBaseUrl: "http://override.test:8123" });
    expect(Object.keys(publicConfig)).toEqual(["apiBaseUrl"]);
    expect(JSON.stringify(publicConfig)).not.toContain(fixtureSecret);
  });

  test("falls back to the base URL when user config omits the public field", async () => {
    const repoRoot = await createRepoRoot();
    await writeConfig(repoRoot, "project.json", {
      frontend: { apiBaseUrl: "http://local.test:8001" }
    });
    await writeConfig(repoRoot, "user.project.json", {
      frontend: { title: "Local title only" }
    });

    expect(loadPublicFrontendConfig(repoRoot)).toEqual({
      apiBaseUrl: "http://local.test:8001"
    });
  });

  test("reports the template path when both base files are absent", async () => {
    const repoRoot = await createRepoRoot();
    const templatePath = join(repoRoot, "config", "project.template.json");

    const error = captureLoadError(repoRoot);

    expect(error.message).toContain(templatePath);
    expect(error.message).toMatch(/could not read or parse frontend configuration/i);
  });

  test.each([
    ["project.template.json", false],
    ["project.json", false],
    ["user.project.json", true]
  ])("reports the source path for malformed %s", async (filename, needsBase) => {
    const repoRoot = await createRepoRoot();
    if (needsBase) {
      await writeConfig(repoRoot, "project.json", {
        frontend: { apiBaseUrl: "http://local.test:8001" }
      });
    }
    const malformedContents = '{"fixture":"fixture-secret-not-for-browser",';
    await writeRawConfig(repoRoot, filename, malformedContents);

    const error = captureLoadError(repoRoot);

    expect(error.message).toContain(join(repoRoot, "config", filename));
    expect(error.message).toMatch(/could not read or parse frontend configuration/i);
    expect(error.message).not.toContain(malformedContents);
    expect(error.message).not.toContain("fixture-secret-not-for-browser");
  });

  test.each([
    ["missing", {}],
    ["blank", { frontend: { apiBaseUrl: "   " } }],
    ["non-string", { frontend: { apiBaseUrl: 42 } }]
  ])("rejects a %s base frontend.apiBaseUrl with its source path", async (_case, config) => {
    const repoRoot = await createRepoRoot();
    await writeConfig(repoRoot, "project.template.json", config);

    const error = captureLoadError(repoRoot);

    expect(error.message).toContain(
      join(repoRoot, "config", "project.template.json")
    );
    expect(error.message).toMatch(/frontend\.apiBaseUrl must be a non-blank string/i);
  });

  test.each([
    ["blank", "   "],
    ["non-string", 42]
  ])("rejects an explicit %s user apiBaseUrl with the user path", async (_case, value) => {
    const repoRoot = await createRepoRoot();
    await writeConfig(repoRoot, "project.json", {
      frontend: { apiBaseUrl: "http://local.test:8001" }
    });
    await writeConfig(repoRoot, "user.project.json", {
      frontend: { apiBaseUrl: value }
    });

    const error = captureLoadError(repoRoot);

    expect(error.message).toContain(join(repoRoot, "config", "user.project.json"));
    expect(error.message).toMatch(/frontend\.apiBaseUrl must be a non-blank string/i);
  });
});

test("test-mode Vite config does not require repository configuration", async () => {
  const repoRoot = await createRepoRoot();

  const publicConfig = resolvePublicFrontendConfigForMode("test", repoRoot);

  expect(publicConfig).toEqual({
    apiBaseUrl: "http://127.0.0.1:8000"
  });
});
