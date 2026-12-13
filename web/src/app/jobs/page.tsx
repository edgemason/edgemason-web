"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Blankslate } from "@/components/blankslate";
import { JobRow } from "@/components/job-row";
import { listDevices, listJobs } from "@/lib/api";
import type { JobSummary } from "@/lib/types";
import { useAuthReady } from "@/lib/use-auth-ready";

export default function JobsPage() {
  const [jobs, setJobs] = useState<JobSummary[] | null>(null);
  const [deviceNames, setDeviceNames] = useState<Record<number, string>>({});
  const [error, setError] = useState<string | null>(null);
  const authReady = useAuthReady();

  useEffect(() => {
    if (!authReady) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function load() {
      try {
        const [jobsData, devicesData] = await Promise.all([listJobs(), listDevices()]);
        if (cancelled) return;
        setJobs(jobsData.jobs);
        const names: Record<number, string> = {};
        for (const d of devicesData.devices) {
          names[d.id] = d.name;
        }
        setDeviceNames(names);

        const hasActive = jobsData.jobs.some(
          (j) => j.status === "pending" || j.status === "running",
        );
        if (hasActive) {
          timer = setTimeout(() => {
            void load();
          }, 3000);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load measurements");
        }
      }
    }

    void load();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [authReady]);

  return (
    <section className="mx-auto max-w-[760px]">
      <div className="mb-6 flex flex-col items-center gap-3 text-center">
        <div>
          <h1 className="page-title">Measurements</h1>
          <p className="mt-2 text-[13px] leading-[1.4] text-measure">
            {jobs === null ? "Loading measurements…" : `${jobs.length} recorded`}
          </p>
        </div>
        <Link
          href="/jobs/new"
          className="btn"
        >
          + New measurement
        </Link>
      </div>

      {error && <p className="mt-4 text-[14px] text-mark">{error}</p>}

      {jobs !== null && jobs.length === 0 && (
        <Blankslate icon="chart" title="Run your first optimization">
          No measurements recorded yet.
        </Blankslate>
      )}

      <div className="flex flex-col gap-3">
        {jobs?.map((job) => (
          <JobRow key={job.id} job={job} deviceName={deviceNames[job.device_id]} />
        ))}
      </div>
    </section>
  );
}
