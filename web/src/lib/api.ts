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

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function parseError(res: Response): Promise<ApiError> {
  try {
    const body = (await res.json()) as ApiProblemError;
    const code = body.error || body.detail || `http_${res.status}`;
    const msg = body.error_description || body.detail || body.error || `Request failed (${res.status})`;
    return new ApiError(res.status, code, msg);
  } catch {
    return new ApiError(res.status, `http_${res.status}`, `Request failed (${res.status})`);
  }
}

export async function apiGet<T>(path: string): Promise<T> {
  const res = await fetch(path, {
    method: "GET",
    cache: "no-store",
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return (await res.json()) as T;
}

export async function apiPostJson<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return (await res.json()) as T;
}

export async function apiPostFile(path: string, file: File): Promise<{ upload_id: string }> {
  const fd = new FormData();
  fd.append("file", file);
  const res = await fetch(path, {
    method: "POST",
    body: fd,
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return (await res.json()) as { upload_id: string };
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

export function createJob(payload: {
  device_id: number;
  model_upload_id: string;
  dataset_upload_id: string;
  limit_latency_ms: number;
  limit_memory_mb: number;
  limit_accuracy_drop: number;
  preprocess_mode: PreprocessMode;
}): Promise<{ job_id: number; status: string }> {
  return apiPostJson<{ job_id: number; status: string }>("/api/v1/jobs", payload);
}

export function pairDevice(userCode: string): Promise<{ paired: boolean }> {
  return apiPostJson<{ paired: boolean }>("/api/v1/pair", { user_code: userCode });
}
