export type PreprocessMode = "zero_to_one" | "imagenet_meanstd" | "symmetric" | "caffe" | "raw_0_255";

export interface DeviceFinding {
  code: string | null;
  level: string | null;
}

export interface DeviceSummary {
  id: number;
  name: string;
  status: string;
  last_seen_at: string | null;
  findings: DeviceFinding[];
}

export interface DeviceReport {
  schema_version?: number;
  agent_version?: string;
  collected_at?: string;
  device?: {
    model?: string;
    hostname?: string;
    arch?: string;
    os?: string;
    ram_mb?: number;
    ram_available_mb?: number;
  };
  verdict?: {
    status?: string;
    findings?: Array<{
      code?: string;
      level?: string;
      message?: string;
    }>;
  };
}

export interface JobProgress {
  current: number;
  total: number;
  label: string | null;
}

export interface JobSummary {
  id: number;
  status: string;
  device_id: number;
  progress: JobProgress;
  created_at: string;
  finished_at: string | null;
}

export interface JobCandidate {
  id: number;
  recipe: string;
  status: string;
  accuracy: number | null;
  accuracy_top5: number | null;
  accuracy_drop: number | null;
  latency_p50_ms: number | null;
  memory_peak_mb: number | null;
  download_url: string | null;
  skip_reason: string | null;
  failure_reason: string | null;
}

export interface DeviceAlert {
  kind: "benchmark_silent" | "device_offline";
  silent_for_s: number | null;
}

/** Where the computer's part of an unfinished test is; null once the test has finished. */
export type ScanState =
  | { state: "not_started" | "in_progress" | "link_expired" | "complete" }
  | { state: "silent"; silent_for_s: number };

/** An agent older than the version the server expects. */
export interface OutdatedAgent {
  agent: "computer" | "pi";
  version: string;
}

export interface JobDetail {
  id: number;
  device_id: number;
  status: string;
  preprocess_mode: PreprocessMode | string;
  progress_current: number;
  progress_total: number;
  progress_label: string | null;
  limits: {
    latency_ms: number;
    memory_mb: number;
    accuracy_drop: number;
  };
  candidates: JobCandidate[];
  winner_id: number | null;
  winner_candidate_id: number | null;
  winner_recipe: string | null;
  failure_reason: string | null;
  device_alert: DeviceAlert | null;
  expected_agent_version: string;
  outdated_agents: OutdatedAgent[];
  scan: ScanState | null;
  note: string | null;
}

export interface ApiProblemError {
  error: string;
  error_description?: string;
  detail?: string;
  request_id?: string;
}
