export const API_BASE_URL = resolveApiBaseUrl(__AIOPS_API_BASE_URL__);

export function resolveApiBaseUrl(apiBaseUrl: string): string {
  return apiBaseUrl.trim().replace(/\/+$/, "");
}
