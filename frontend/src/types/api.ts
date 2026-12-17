export interface DatabaseHealth {
  status: "ok" | "error";
  dialect: string;
}

export interface StorageHealth {
  status: "ok" | "error";
  directories: string[];
}

export interface HealthChecks {
  database: DatabaseHealth;
  storage: StorageHealth;
}

export interface HealthResponse {
  status: "healthy" | "degraded";
  app_name: string;
  environment: string;
  version: string;
  timestamp: string;
  checks: HealthChecks;
}

export interface ApiErrorEnvelope {
  error?: {
    code?: string;
    message?: string;
    details?: unknown;
  };
  request_id?: string | null;
}

export class ApiClientError extends Error {
  public readonly statusCode: number | null;
  public readonly code: string;
  public readonly requestId: string | null;
  public readonly details?: unknown;

  constructor(options: {
    message: string;
    statusCode?: number | null;
    code?: string;
    requestId?: string | null;
    details?: unknown;
  }) {
    super(options.message);
    this.name = "ApiClientError";
    this.statusCode = options.statusCode ?? null;
    this.code = options.code ?? "API_ERROR";
    this.requestId = options.requestId ?? null;
    this.details = options.details;
  }
}

