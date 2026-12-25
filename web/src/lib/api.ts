import { getToken } from "@clerk/nextjs";

import type {
  ApiProblemError,
  DeviceReport,
  DeviceSummary,
  JobDetail,
  JobSummary,
  PreprocessMode,
} from "./types";

export class ApiError extends Error {
  status: number;
  code: string;
  retryAfter?: number;

  constructor(status: number, code: string, message: string, retryAfter?: number) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryAfter = retryAfter;
  }
}

function formatRetryWait(seconds: number): string {
  if (seconds >= 60) {
    const mins = Math.ceil(seconds / 60);
    return `${mins} ${mins === 1 ? "minute" : "minutes"}`;
  }
  return `${seconds} ${seconds === 1 ? "second" : "seconds"}`;
}

async function parseError(res: Response): Promise<ApiError> {
  const rawRetry = res.headers.get("Retry-After");
  const parsedRetry = rawRetry ? Number.parseInt(rawRetry, 10) : Number.NaN;
  const retryAfter = Number.isFinite(parsedRetry) && parsedRetry > 0 ? parsedRetry : undefined;

  let code = `http_${res.status}`;
  let msg = `Request failed (${res.status})`;
  try {
    const body = (await res.json()) as ApiProblemError;
    code = body.error || body.detail || code;
    msg = body.error_description || body.detail || body.error || msg;
  } catch {
    // Keep fallback code/message.
  }
  if (res.status === 429 && retryAfter !== undefined) {
    msg = `${msg} Try again in ${formatRetryWait(retryAfter)}.`;
  }
  return new ApiError(res.status, code, msg, retryAfter);
}

// The backend reads Clerk's session cookie directly; it isn't sent as a bearer token.
// Clerk refreshes that cookie's underlying token in the background every ~50s, so a request
// that lands right as the page loads (or after the tab sat idle) can race ahead of that and
// get rejected even though the user is genuinely signed in. On a 401, force a fresh token
// (which updates the cookie) and retry once before giving up.
async function fetchWithAuthRetry(path: string, init: RequestInit): Promise<Response> {
  const first = await fetch(path, init);
  if (first.status !== 401) {
    return first;
  }
  try {
    await getToken({ skipCache: true });
  } catch {
    // Clerk couldn't mint a fresh token (e.g. truly signed out); the retry below will
    // fail the same way and we redirect to sign-in.
  }
  return fetch(path, init);
}

// A 401 that survives the retry above means the user really isn't signed in anymore.
// Send them to sign-in instead of showing a raw error code like "not_signed_in" — and
// never resolve, so callers don't flash a broken UI while the redirect is in flight.
function redirectToSignIn<T>(): Promise<T> {
  if (typeof window !== "undefined") {
    window.location.href = "/sign-in";
  }
  return new Promise<T>(() => {});
}

async function handleResponse<T>(res: Response): Promise<T> {
  if (res.status === 401) {
    return redirectToSignIn<T>();
  }
  if (!res.ok) {
    throw await parseError(res);
  }
  return (await res.json()) as T;
}

export async function apiGet<T>(path: string): Promise<T> {
  const res = await fetchWithAuthRetry(path, {
    method: "GET",
    cache: "no-store",
  });
  return handleResponse<T>(res);
}

export async function apiPostJson<T>(
  path: string,
  body: unknown,
  extraHeaders?: Record<string, string>,
): Promise<T> {
  const res = await fetchWithAuthRetry(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...extraHeaders },
    body: JSON.stringify(body),
  });
  return handleResponse<T>(res);
}

export async function apiPostFile(path: string, file: File): Promise<{ upload_id: string }> {
  const fd = new FormData();
  fd.append("file", file);
  const res = await fetchWithAuthRetry(path, {
    method: "POST",
    body: fd,
  });
  return handleResponse<{ upload_id: string }>(res);
}

export function listDevices(): Promise<{ devices: DeviceSummary[] }> {
  return apiGet<{ devices: DeviceSummary[] }>("/api/v1/devices");
}

export function getDeviceReport(deviceId: number): Promise<DeviceReport> {
  return apiGet<DeviceReport>(`/api/v1/devices/${deviceId}`);
}

export function listJobs(): Promise<{ jobs: JobSummary[] }> {
  return apiGet<{ jobs: JobSummary[] }>("/api/v1/jobs");
}

export function getJobDetail(jobId: number): Promise<JobDetail> {
  return apiGet<JobDetail>(`/api/v1/jobs/${jobId}`);
}

export function createJob(
  payload: {
    device_id: number;
    model_upload_id: string;
    dataset_upload_id: string;
    limit_latency_ms: number;
    limit_memory_mb: number;
    limit_accuracy_drop: number;
    preprocess_mode: PreprocessMode;
  },
  idempotencyKey?: string,
): Promise<{ job_id: number; status: string }> {
  return apiPostJson<{ job_id: number; status: string }>(
    "/api/v1/jobs",
    payload,
    idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined,
  );
}

export function pairDevice(userCode: string): Promise<{ paired: boolean }> {
  return apiPostJson<{ paired: boolean }>("/api/v1/pair", { user_code: userCode });
}

export function cancelJob(jobId: number): Promise<{ id: number; status: string }> {
  return apiPostJson<{ id: number; status: string }>(`/api/v1/jobs/${jobId}/cancel`, {});
}
