import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

export interface PublicFrontendConfig {
  apiBaseUrl: string;
}

export function loadPublicFrontendConfig(repoRoot: string): PublicFrontendConfig {
  const configDirectory = join(repoRoot, "config");
  const localProjectPath = join(configDirectory, "project.json");
  const templatePath = join(configDirectory, "project.template.json");
  const userProjectPath = join(configDirectory, "user.project.json");
  const basePath = existsSync(localProjectPath) ? localProjectPath : templatePath;
  const baseConfig = readJson(basePath);
  const userConfig = existsSync(userProjectPath) ? readJson(userProjectPath) : undefined;
  const userApiBaseUrl = readFrontendApiBaseUrl(userConfig);
  const selected = userApiBaseUrl.present
    ? { value: userApiBaseUrl.value, sourcePath: userProjectPath }
    : { value: readFrontendApiBaseUrl(baseConfig).value, sourcePath: basePath };

  if (typeof selected.value !== "string" || selected.value.trim() === "") {
    throw new Error(
      `${selected.sourcePath}: frontend.apiBaseUrl must be a non-blank string`
    );
  }

  return { apiBaseUrl: selected.value };
}

function readJson(path: string): unknown {
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    throw new Error(`Could not read or parse frontend configuration at ${path}`);
  }
}

function readFrontendApiBaseUrl(
  config: unknown
): { present: boolean; value: unknown } {
  if (
    !isRecord(config) ||
    !isRecord(config.frontend) ||
    !Object.prototype.hasOwnProperty.call(config.frontend, "apiBaseUrl")
  ) {
    return { present: false, value: undefined };
  }
  return { present: true, value: config.frontend.apiBaseUrl };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
