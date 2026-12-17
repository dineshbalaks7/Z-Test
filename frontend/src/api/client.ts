import axios, { AxiosError } from "axios";
import { ApiClientError, type ApiErrorEnvelope } from "../types/api";

const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000/api/v1";

export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL?.trim() || DEFAULT_API_BASE_URL
).replace(/\/+$/, "");

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 10_000,
  headers: {
    Accept: "application/json",
    "Content-Type": "application/json",
  },
});

export function normalizeApiError(error: unknown): ApiClientError {
  if (error instanceof ApiClientError) {
    return error;
  }

  if (axios.isAxiosError(error)) {
    const axiosError = error as AxiosError<ApiErrorEnvelope>;
    const statusCode = axiosError.response?.status ?? null;
    const payload = axiosError.response?.data;
    const headerRequestId =
      typeof axiosError.response?.headers?.["x-request-id"] === "string"
        ? axiosError.response.headers["x-request-id"]
        : null;

    if (payload?.error) {
      return new ApiClientError({
        message: payload.error.message || axiosError.message || "Request failed",
        statusCode,
        code: payload.error.code || `HTTP_${statusCode ?? "UNKNOWN"}`,
        requestId: payload.request_id ?? headerRequestId,
        details: payload.error.details,
      });
    }

    if (axiosError.code === "ECONNABORTED") {
      return new ApiClientError({
        message: "Backend request timed out.",
        statusCode,
        code: "REQUEST_TIMEOUT",
        requestId: headerRequestId,
      });
    }

    if (!axiosError.response) {
      return new ApiClientError({
        message: `Cannot reach backend API at ${API_BASE_URL}.`,
        statusCode: null,
        code: "NETWORK_ERROR",
      });
    }

    return new ApiClientError({
      message: axiosError.message || "Unexpected API error",
      statusCode,
      code: `HTTP_${statusCode ?? "UNKNOWN"}`,
      requestId: headerRequestId,
    });
  }

  if (error instanceof Error) {
    return new ApiClientError({
      message: error.message,
      code: "UNEXPECTED_ERROR",
    });
  }

  return new ApiClientError({
    message: "An unknown error occurred.",
    code: "UNKNOWN_ERROR",
  });
}

apiClient.interceptors.response.use(
  (response) => response,
  (error: unknown) => Promise.reject(normalizeApiError(error)),
);

