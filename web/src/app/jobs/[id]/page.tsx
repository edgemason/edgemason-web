"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { PipelineRegister } from "@/components/pipeline-register";
import { ResultsTable } from "@/components/results-table";
import { getJobDetail } from "@/lib/api";
import type { JobDetail } from "@/lib/types";
import { useAuthReady } from "@/lib/use-auth-ready";

export default function JobDetailPage() {
  const params = useParams<{ id: string }>();
  const jobId = Number(params.id);

  const [job, setJob] = useState<JobDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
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

  const winner = job.candidates.find((c) => c.id === job.winner_candidate_id);

  return (
    <section>
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="page-title">
            Measurement #{job.id}
          </h1>
          <p className="mt-2 text-[13px] leading-[1.4] text-measure">
            Device #{job.device_id} · Preprocessing: {job.preprocess_mode} · Limits: latency &le;{" "}
            {job.limits.latency_ms} ms, memory &le; {job.limits.memory_mb} MB, accuracy drop &le;{" "}
            {(job.limits.accuracy_drop * 100).toFixed(2)}%
          </p>
        </div>
        <Link href="/jobs" className="btn-outline">
          Back to measurements
        </Link>
      </div>

      {job.failure_reason && (
        <p className="mt-4 text-[14px] text-mark">Failure: {job.failure_reason}</p>
      )}
      {job.note && <p className="mt-4 text-[13px] text-measure">{job.note}</p>}

      <PipelineRegister job={job} />
      <ResultsTable job={job} />

      {winner?.download_url && (
        <div className="mt-6">
          <a href={winner.download_url} className="btn">
            Download winner (.onnx)
          </a>
        </div>
      )}
    </section>
  );
}
