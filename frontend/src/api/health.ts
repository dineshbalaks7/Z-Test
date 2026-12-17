import { apiClient } from "./client";
import type { HealthResponse } from "../types/api";

export interface HealthResult {
  data: HealthResponse;
  requestId: string | null;
}

export async function fetchHealthStatus(): Promise<HealthResult> {
  const response = await apiClient.get<HealthResponse>("/health");
  const requestId =
    typeof response.headers["x-request-id"] === "string"
      ? response.headers["x-request-id"]
      : null;

  return {
    data: response.data,
    requestId,
  };
}

