import { recipeName, skipText } from "@/lib/names";
import type { JobCandidate, JobDetail } from "@/lib/types";

interface Metric {
  title: string;
  limit: number;
  limitText: string;
  value: (c: JobCandidate) => number | null;
  text: (value: number, c: JobCandidate) => string;
}

// Emphasis, not a rainbow: the winner stands out, the rest stay grey, red means over a limit.
const BEST = "#0b57d0";
const OTHER = "#7c8da8";
const OVER = "#b3261e";

function missingText(c: JobCandidate): string {
  if (c.status === "skipped") return skipText(c.skip_reason);
  if (c.status === "failed") return "failed";
  return "waiting";
}

function Chart({ job, metric }: { job: JobDetail; metric: Metric }) {
  const values = job.candidates.map((c) => metric.value(c) ?? 0);
  const max = Math.max(0, ...values);
  // A very loose limit would squash every bar, so it is only drawn when it is near the data.
  const showLimit = metric.limit <= max * 2;
  const scale = Math.max(max, showLimit ? metric.limit : 0) * 1.05 || 1;

  return (
    <div className="rounded-2xl border border-rule bg-paper p-4">
      <h3 className="text-[15px] font-medium">{metric.title}</h3>
      <p className="text-[12px] text-measure">
        Shorter is better · limit {metric.limitText}
        {showLimit ? " (dashed line)" : " (far off the chart)"}
      </p>
      <ul className="mt-3 flex flex-col gap-3">
        {job.candidates.map((c) => {
          const value = metric.value(c);
          const over = value !== null && value > metric.limit;
          const best = job.winner_candidate_id === c.id;
          const color = over ? OVER : best ? BEST : OTHER;
          const text = value === null ? missingText(c) : metric.text(value, c);
          return (
            <li key={c.id} title={`${recipeName(c.recipe)}: ${text}`}>
              <div className="text-[12px] leading-[1.3]">
                <span className={best ? "font-medium text-ink" : "text-measure"}>
                  {recipeName(c.recipe)}
                  {best && " ★ best"}
                </span>
              </div>
              <div className="mt-1 flex items-center gap-2">
                <div className="relative h-3 flex-1 bg-tint">
                  {value !== null && (
                    <div
                      className="h-full rounded-r"
                      style={{ width: `${(value / scale) * 100}%`, minWidth: 2, background: color }}
                    />
                  )}
                  {showLimit && (
                    <div
                      className="absolute -top-0.5 -bottom-0.5 border-l-2 border-dashed border-ink"
                      style={{ left: `${(metric.limit / scale) * 100}%` }}
                      aria-hidden="true"
                    />
                  )}
                </div>
                <span
                  className={`tabular-nums w-[84px] shrink-0 text-right text-[12px] font-medium ${
                    over ? "text-mark" : "text-ink"
                  }`}
                >
                  {over ? `${text} !` : text}
                </span>
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export function ResultCharts({ job }: { job: JobDetail }) {
  if (!job.candidates.some((c) => c.latency_p50_ms !== null || c.accuracy_drop !== null)) return null;

  const metrics: Metric[] = [
    {
      title: "Time per image",
      limit: job.limits.latency_ms,
      limitText: `${job.limits.latency_ms} ms`,
      value: (c) => c.latency_p50_ms,
      text: (v) => `${v.toFixed(1)} ms`,
    },
    {
      title: "Memory used",
      limit: job.limits.memory_mb,
      limitText: `${job.limits.memory_mb} MB`,
      value: (c) => c.memory_peak_mb,
      text: (v) => `${v.toFixed(0)} MB`,
    },
    {
      title: "Accuracy lost",
      limit: job.limits.accuracy_drop * 100,
      limitText: `${(job.limits.accuracy_drop * 100).toFixed(2)} points`,
      value: (c) => (c.accuracy_drop === null ? null : Math.max(0, c.accuracy_drop * 100)),
      text: (v) => (v === 0 ? "none" : `${v.toFixed(2)} pts`),
    },
  ];

  return (
    <section className="box mt-4" aria-label="Charts comparing all versions">
      <h2 className="text-center text-[18px] font-medium">Compare all versions</h2>
      <p className="mt-1 flex flex-wrap justify-center gap-x-4 gap-y-1 text-[12px] text-measure">
        {[
          [BEST, "Best version"],
          [OTHER, "Other versions"],
          [OVER, "Over your limit (!)"],
        ].map(([color, label]) => (
          <span key={label} className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-sm" style={{ background: color }} aria-hidden="true" />
            {label}
          </span>
        ))}
      </p>
      <div className="mt-3 grid gap-3 md:grid-cols-3">
        {metrics.map((metric) => (
          <Chart key={metric.title} job={job} metric={metric} />
        ))}
      </div>
    </section>
  );
}
