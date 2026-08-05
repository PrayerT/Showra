export interface GrowthHealth {
  status: "ok";
  service: "showra-growth-api";
  phase: string;
}

const apiBaseUrl = import.meta.env.VITE_GROWTH_API_BASE_URL ?? "/api/v1/growth";

export async function getGrowthHealth(signal?: AbortSignal): Promise<GrowthHealth> {
  const response = await fetch(`${apiBaseUrl}/health/live`, {
    headers: { Accept: "application/json" },
    signal,
  });
  if (!response.ok) {
    throw new Error(`Growth API 健康检查失败（HTTP ${response.status}）`);
  }
  return (await response.json()) as GrowthHealth;
}
