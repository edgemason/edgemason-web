"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { JobRow } from "@/components/job-row";
import { listDevices, listJobs } from "@/lib/api";
import type { JobSummary } from "@/lib/types";

export default function JobsPage() {
  const [jobs, setJobs] = useState<JobSummary[] | null>(null);
  const [deviceNames, setDeviceNames] = useState<Record<number, string>>({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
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
  }, []);

  return (
    <section>
      <div className="flex flex-wrap items-baseline justify-between gap-4 border-b border-rule pb-4">
        <div>
          <h1 className="text-[32px] font-bold leading-[1.1] text-ink">Measurements</h1>
          <p className="mt-2 text-[13px] leading-[1.4] text-measure">
            {jobs === null ? "Loading measurements…" : `${jobs.length} recorded`}
          </p>
        </div>
        <Link
          href="/jobs/new"
          className="text-[14px] font-medium text-mark underline decoration-mark underline-offset-4"
        >
          + New measurement
        </Link>
      </div>

      {error && <p className="mt-4 text-[14px] text-mark">{error}</p>}

      {jobs !== null && jobs.length === 0 && (
        <p className="py-6 text-[16px] text-ink">No measurements recorded yet.</p>
      )}

      {jobs !== null &&
        jobs.map((job) => (
          <JobRow key={job.id} job={job} deviceName={deviceNames[job.device_id]} />
        ))}
    </section>
  );
}
