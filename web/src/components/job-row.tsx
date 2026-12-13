import Link from "next/link";
import type { JobSummary } from "@/lib/types";

function formatRelativeTime(iso: string): string {
  const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDay = Math.floor(diffHr / 24);
  return `${diffDay}d ago`;
}

function statusDisplay(job: JobSummary): { label: string; isAlert: boolean; isMuted: boolean } {
  if (job.status === "succeeded") {
    return { label: "measured", isAlert: false, isMuted: false };
  }
  if (job.status === "no_fit") {
    return { label: "over budget", isAlert: true, isMuted: false };
  }
  if (job.status === "failed") {
    return { label: "failed", isAlert: true, isMuted: false };
  }
  if (job.status === "cancelled") {
    return { label: "cancelled", isAlert: false, isMuted: true };
  }
  const total = job.progress.total || 8;
  const current = job.progress.current || 0;
  return { label: `measuring ${current}/${total}`, isAlert: false, isMuted: false };
}

function chipTone(job: JobSummary): string {
  if (job.status === "succeeded") return "chip-ok";
  if (job.status === "no_fit") return "chip-warn";
  if (job.status === "failed") return "chip-bad";
  if (job.status === "cancelled") return "chip-idle";
  return "chip-busy";
}

function summaryLine(job: JobSummary): string {
  if (job.status === "succeeded") {
    return "Optimization complete — open sheet for measured candidate table";
  }
  if (job.status === "no_fit") {
    return "no candidate met submitted limits";
  }
  if (job.status === "failed") {
    return job.progress.label || "job failed";
  }
  if (job.status === "cancelled") {
    return "cancelled by user";
  }
  return job.progress.label || "queued";
}

export function JobRow({
  job,
  deviceName,
}: {
  job: JobSummary;
  deviceName?: string;
}) {
  const { label } = statusDisplay(job);

  return (
    <Link href={`/jobs/${job.id}`} className="tile">
      <div className="flex items-center justify-between gap-4">
        <span className="text-[16px] font-medium">
          #{job.id} · {deviceName || `Device #${job.device_id}`}
        </span>
        <span className={`chip tabular-nums ${chipTone(job)}`}>{label}</span>
      </div>
      <p className="mt-1 text-[14px] text-ink">{summaryLine(job)}</p>
      <p className="mt-1 text-[13px] leading-[1.4] text-measure">
        {formatRelativeTime(job.created_at)}
      </p>
    </Link>
  );
}
