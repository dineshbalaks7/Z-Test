import { useQuery } from "@tanstack/react-query";
import { fetchHealthStatus, type HealthResult } from "../api/health";
import { ApiClientError } from "../types/api";

export const HEALTH_QUERY_KEY = ["system", "health"] as const;

export function useBackendHealth() {
  return useQuery<HealthResult, ApiClientError>({
    queryKey: HEALTH_QUERY_KEY,
    queryFn: fetchHealthStatus,
    refetchInterval: 15_000,
    retry: 1,
    staleTime: 5_000,
  });
}

