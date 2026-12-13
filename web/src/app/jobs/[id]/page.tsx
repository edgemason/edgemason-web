"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { PipelineRegister } from "@/components/pipeline-register";
import { ResultsTable } from "@/components/results-table";
import { getJobDetail } from "@/lib/api";
import type { JobDetail } from "@/lib/types";

export default function JobDetailPage() {
  const params = useParams<{ id: string }>();
  const jobId = Number(params.id);

  const [job, setJob] = useState<JobDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!Number.isFinite(jobId)) {
      setError("Invalid job id");
      return;
    }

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
  }, [jobId]);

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
      <div className="flex flex-wrap items-baseline justify-between gap-4 border-b border-rule pb-4">
        <div>
          <h1 className="text-[32px] font-bold leading-[1.1] text-ink">
            Measurement #{job.id}
          </h1>
          <p className="mt-2 text-[13px] leading-[1.4] text-measure">
            Device #{job.device_id} · Preprocessing: {job.preprocess_mode} · Limits: latency &le;{" "}
            {job.limits.latency_ms} ms, memory &le; {job.limits.memory_mb} MB, accuracy drop &le;{" "}
            {(job.limits.accuracy_drop * 100).toFixed(2)}%
          </p>
        </div>
        <Link
          href="/jobs"
          className="text-[14px] text-ink underline decoration-rule underline-offset-4 hover:text-mark"
        >
          Back to measurements
        </Link>
      </div>

      {job.failure_reason && (
        <p className="mt-4 text-[14px] text-mark">Failure: {job.failure_reason}</p>
      )}
      {job.note && <p className="mt-4 text-[13px] text-measure">{job.note}</p>}

      <PipelineRegister job={job} />

      <div className="border-t border-rule" />

      <ResultsTable job={job} />

      {winner?.download_url && (
        <div className="border-t border-rule pt-6">
          <a
            href={winner.download_url}
            className="inline-block border border-mark bg-mark px-5 py-2.5 text-[14px] font-medium text-paper"
          >
            Download winner (.onnx)
          </a>
        </div>
      )}
    </section>
  );
}
