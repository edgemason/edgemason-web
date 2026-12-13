"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { PipelineRegister } from "@/components/pipeline-register";
import { ResultCharts } from "@/components/result-charts";
import { ResultSummary } from "@/components/result-summary";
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

  const finished = job.status !== "pending" && job.status !== "running";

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

      {job.note && <p className="mt-4 text-center text-[13px] text-measure">{job.note}</p>}

      <ResultSummary job={job} />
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
