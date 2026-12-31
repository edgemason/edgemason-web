import Link from "next/link";
import { recipeName } from "@/lib/names";
import { isComputerIdle } from "@/lib/scan";
import type { JobCandidate, JobDetail } from "@/lib/types";

function Tile({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="rounded-2xl border border-rule bg-paper p-4">
      <p className="text-[13px] text-measure">{label}</p>
      <p className="mt-1 text-[28px] leading-tight font-medium">{value}</p>
      <p className="mt-1 text-[13px] leading-[1.4] text-measure">{note}</p>
    </div>
  );
}

function speedNote(best: JobCandidate, base?: JobCandidate): string {
  if (!base?.latency_p50_ms || !best.latency_p50_ms || base.id === best.id) return "per image";
  const ratio = base.latency_p50_ms / best.latency_p50_ms;
  if (ratio >= 1.05) return `${ratio.toFixed(1)}× faster than the original`;
  if (ratio <= 0.95) return `${(1 / ratio).toFixed(1)}× slower than the original`;
  return "about the same as the original";
}

function memoryNote(best: JobCandidate, base?: JobCandidate): string {
  if (!base?.memory_peak_mb || !best.memory_peak_mb || base.id === best.id) return "peak while running";
  const change = Math.round((1 - best.memory_peak_mb / base.memory_peak_mb) * 100);
  if (change > 0) return `${change}% less than the original`;
  if (change < 0) return `${-change}% more than the original`;
  return "same as the original";
}

function accuracyNote(best: JobCandidate, base?: JobCandidate): string {
  if (best.accuracy_drop === null || base?.id === best.id) return "of eval images correct";
  const points = best.accuracy_drop * 100;
  if (points > 0) return `${points.toFixed(2)} points below the original`;
  if (points < 0) return `${(-points).toFixed(2)} points above the original`;
  return "same as the original";
}

/** The one thing a user wants to know first: did it work, and which file should they take? */
export function ResultSummary({ job }: { job: JobDetail }) {
  const winner = job.candidates.find((c) => c.id === job.winner_candidate_id);
  const base = job.candidates.find((c) => c.recipe === "fp32");

  if (winner) {
    return (
      <section className="mt-6 rounded-[20px] border border-line bg-[#DCEFE3] p-6 text-center">
        <p className="font-mono text-[12px] font-medium text-[#1F7A53]">Best version for your Pi</p>
        <h2 className="mt-1 text-[26px] leading-tight font-medium">{recipeName(winner.recipe)}</h2>
        {winner.recipe === "fp32" && (
          <p className="mt-1 text-[14px] text-measure">Your original model already meets all your limits.</p>
        )}
        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          <Tile
            label="Speed"
            value={winner.latency_p50_ms !== null ? `${winner.latency_p50_ms.toFixed(1)} ms` : "—"}
            note={speedNote(winner, base)}
          />
          <Tile
            label="Memory"
            value={winner.memory_peak_mb !== null ? `${winner.memory_peak_mb.toFixed(0)} MB` : "—"}
            note={memoryNote(winner, base)}
          />
          <Tile
            label="Accuracy"
            value={winner.accuracy !== null ? `${(winner.accuracy * 100).toFixed(1)}%` : "—"}
            note={accuracyNote(winner, base)}
          />
        </div>
        {winner.download_url && (
          <a href={winner.download_url} className="btn mt-5">
            Download this model (.onnx)
          </a>
        )}
      </section>
    );
  }

  if (job.status === "pending" || job.status === "running") {
    const done = job.progress_total > 0 ? (job.progress_current / job.progress_total) * 100 : 0;
    // While the computer isn't working, don't say a step is running.
    const idle = isComputerIdle(job.scan);
    return (
      <section className="box mt-6 text-center" role="status">
        <h2 className="text-[22px] font-medium">{idle ? "Not finished yet" : "Testing your model…"}</h2>
        {!idle && (
          <p className="mt-1 text-[14px] text-measure">{job.progress_label?.replace(/^building and measuring (\S+)$/, (_, code) => `testing ${recipeName(code)}`) ??
              "Waiting to start"}</p>
        )}
        <div
          className="mx-auto mt-4 h-2.5 max-w-[480px] overflow-hidden rounded-full bg-[#DCEFE3]"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={job.progress_total}
          aria-valuenow={job.progress_current}
        >
          <div className="h-full rounded-full bg-accent transition-all" style={{ width: `${done}%` }} />
        </div>
        <p className="mt-2 text-[13px] text-measure">
          Step {job.progress_current} of {job.progress_total} done. Keep your Pi switched on.
        </p>
      </section>
    );
  }

  const noFit = job.status === "no_fit";
  const missed = job.progress_label?.includes("limit_latency_ms")
    ? "Most versions were too slow."
    : job.progress_label?.includes("limit_memory_mb")
      ? "Most versions used too much memory."
      : job.progress_label?.includes("limit_accuracy_drop")
        ? "Most versions lost too much accuracy."
        : null;

  return (
    <section className={`mt-6 rounded-[20px] border border-line p-6 text-center ${noFit ? "bg-[#F2E8C9]" : "bg-[#F4DBD4]"}`}>
      <h2 className="text-[22px] font-medium">
        {noFit ? "No version met all your limits" : job.status === "cancelled" ? "This test was cancelled" : "This test failed"}
      </h2>
      <p className="mt-1 text-[14px]">
        {noFit ? `${missed ?? ""} Loosen that limit and test again.` : job.failure_reason ?? job.progress_label}
      </p>
      <Link href={`/jobs/new?device=${job.device_id}`} className="btn mt-4">
        Test again
      </Link>
    </section>
  );
}
