"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { PipelineRegister } from "@/components/pipeline-register";
import { ResultCharts } from "@/components/result-charts";
import { ResultSummary } from "@/components/result-summary";
import { ResultsTable } from "@/components/results-table";
import { ScanNotice } from "@/components/scan-notice";
import { openAgent } from "@/lib/agent";
import { cancelJob, getJobDetail } from "@/lib/api";
import type { DeviceAlert, JobDetail } from "@/lib/types";
import { useAuthReady } from "@/lib/use-auth-ready";

function alertMessage(alert: DeviceAlert): string {
  if (alert.kind === "benchmark_silent") {
    const mins = Math.max(1, Math.floor((alert.silent_for_s ?? 0) / 60));
    return `Your Pi hasn't responded for ${mins} minutes. Check its power and network. If it comes back, the test continues automatically.`;
  }
  if (alert.silent_for_s === null) {
    return "Your Pi hasn't connected yet. Start the EdgeMason agent on it.";
  }
  return "Your Pi looks offline, so this test is waiting. Check its power and network. The test starts automatically when it's back.";
}

export default function JobDetailPage() {
  const params = useParams<{ id: string }>();
  const jobId = Number(params.id);

  const [job, setJob] = useState<JobDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cancelConfirm, setCancelConfirm] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [opening, setOpening] = useState(false);
  const [openError, setOpenError] = useState<string | null>(null);
  const authReady = useAuthReady();

  useEffect(() => {
    if (!Number.isFinite(jobId)) {
      setError("Invalid job id");
      return;
    }
    if (!authReady) return;

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function load() {
      try {
        const data = await getJobDetail(jobId);
        if (cancelled) return;
        setJob(data);
        if (data.status === "pending" || data.status === "running") {
          timer = setTimeout(() => {
            void load();
          }, 3000);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load job");
        }
      }
    }

    void load();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [jobId, authReady]);

  if (error) {
    return (
      <section>
        <p className="text-[14px] text-mark">{error}</p>
        <Link href="/jobs" className="mt-4 inline-block text-[14px] text-ink underline">
          Back to measurements
        </Link>
      </section>
    );
  }

  if (!job) {
    return <p className="py-6 text-[14px] text-measure">Loading measurement #{params.id}…</p>;
  }

  const finished = job.status !== "pending" && job.status !== "running";

  const scanState = job.scan?.state;
  // While the computer isn't working, "testing" and its progress bar would be untrue.
  const computerIdle = scanState === "not_started" || scanState === "silent" || scanState === "link_expired";
  const launchLabel =
    scanState === "not_started"
      ? "Open EdgeMason"
      : scanState === "silent" || scanState === "link_expired"
        ? "Start again"
        : null;

  async function handleOpen() {
    setOpening(true);
    setOpenError(null);
    try {
      await openAgent(jobId);
    } catch (err) {
      setOpenError(err instanceof Error ? err.message : "Failed to open EdgeMason");
    } finally {
      setOpening(false);
    }
  }

  async function handleCancel() {
    setCancelling(true);
    setCancelError(null);
    try {
      await cancelJob(jobId);
      const fresh = await getJobDetail(jobId);
      setJob(fresh);
      setCancelConfirm(false);
    } catch (err) {
      setCancelError(err instanceof Error ? err.message : "Failed to cancel test");
    } finally {
      setCancelling(false);
    }
  }

  return (
    <section className="mx-auto max-w-[920px]">
      <div className="text-center">
        <h1 className="page-title">Test #{job.id}</h1>
        <p className="mt-2 text-[13px] leading-[1.6] text-measure">
          Device #{job.device_id} · Limits: {job.limits.latency_ms} ms per image,{" "}
          {job.limits.memory_mb} MB memory, {(job.limits.accuracy_drop * 100).toFixed(2)} points
          accuracy loss · Preprocessing: {job.preprocess_mode}
        </p>
      </div>

      {job.device_alert && (
        <div role="status" className="box mt-4 text-[14px] text-ink">
          {alertMessage(job.device_alert)}
        </div>
      )}

      {job.scan && <ScanNotice scan={job.scan} />}

      {!finished && (
        <div className="mt-4 flex flex-wrap items-center justify-center gap-3">
          {launchLabel && !cancelConfirm && (
            <button type="button" disabled={opening} onClick={() => void handleOpen()} className="btn">
              {opening ? "Opening…" : launchLabel}
            </button>
          )}
          {!cancelConfirm ? (
            <button
              type="button"
              onClick={() => {
                setCancelConfirm(true);
                setCancelError(null);
              }}
              className="btn-outline"
            >
              Cancel test
            </button>
          ) : (
            <div className="box flex flex-wrap items-center justify-center gap-3 text-[14px]">
              <span className="text-ink">
                Cancel this test? Results measured so far are kept, but no best version is picked.
                {scanState === "in_progress" && " Your computer stops within about a minute."}
              </span>
              <button
                type="button"
                disabled={cancelling}
                onClick={() => void handleCancel()}
                className="btn-outline text-mark"
              >
                {cancelling ? "Cancelling…" : "Yes, cancel"}
              </button>
              <button
                type="button"
                disabled={cancelling}
                onClick={() => {
                  setCancelConfirm(false);
                  setCancelError(null);
                }}
                className="btn-outline"
              >
                Keep testing
              </button>
            </div>
          )}
          {openError && launchLabel && <span className="text-[13px] text-mark">{openError}</span>}
          {cancelError && <span className="text-[13px] text-mark">{cancelError}</span>}
        </div>
      )}

      {job.note && <p className="mt-4 text-center text-[13px] text-measure">{job.note}</p>}

      {!computerIdle && <ResultSummary job={job} />}
      <ResultCharts job={job} />

      <details className="box mt-4">
        <summary className="cursor-pointer text-[15px] font-medium">All numbers</summary>
        <ResultsTable job={job} />
      </details>
      <details className="box mt-4" open={!finished}>
        <summary className="cursor-pointer text-[15px] font-medium">Steps</summary>
        <PipelineRegister job={job} />
      </details>

      <div className="mt-6 text-center">
        <Link href="/jobs" className="btn-outline">
          Back to all tests
        </Link>
      </div>
    </section>
  );
}
