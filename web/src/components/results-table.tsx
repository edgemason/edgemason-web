import { recipeName, skipText } from "@/lib/names";
import type { JobCandidate, JobDetail } from "@/lib/types";

function vsLimitLabel(cand: JobCandidate, limits: JobDetail["limits"]): string {
  if (cand.status === "failed") return "failed";
  if (cand.status === "skipped") return skipText(cand.skip_reason);
  if (cand.status !== "completed") return cand.status;

  if (cand.latency_p50_ms !== null && cand.latency_p50_ms > limits.latency_ms) {
    return "over latency";
  }
  if (cand.memory_peak_mb !== null && cand.memory_peak_mb > limits.memory_mb) {
    return "over memory";
  }
  if (cand.accuracy_drop !== null && cand.accuracy_drop > limits.accuracy_drop) {
    return "accuracy drop too high";
  }
  if (cand.latency_p50_ms === null || cand.memory_peak_mb === null) {
    return "awaiting device";
  }
  return "met";
}

export function ResultsTable({ job }: { job: JobDetail }) {
  const { limits } = job;

  return (
    <section>
      <div className="mt-3 overflow-x-auto rounded-2xl bg-paper px-4">
        <table className="w-full min-w-[720px] border-collapse text-left text-[15px]">
          <thead>
            <tr className="border-b border-rule text-[13px] font-normal text-measure">
              <th className="py-2.5 pr-4 font-normal">candidate</th>
              <th className="py-2.5 px-4 text-right font-normal">latency p50</th>
              <th className="py-2.5 px-4 text-right font-normal">peak memory</th>
              <th className="py-2.5 px-4 text-right font-normal">top-1 accuracy</th>
              <th className="py-2.5 px-4 text-right font-normal">top-5 accuracy</th>
              <th className="py-2.5 px-4 text-right font-normal">vs. limit</th>
              <th className="py-2.5 pl-4 text-right font-normal">artifact</th>
            </tr>
          </thead>
          <tbody>
            {job.candidates.map((cand) => {
              const isWinner = job.winner_candidate_id === cand.id;
              const overLatency =
                cand.latency_p50_ms !== null && cand.latency_p50_ms > limits.latency_ms;
              const overMemory =
                cand.memory_peak_mb !== null && cand.memory_peak_mb > limits.memory_mb;
              const overAccDrop =
                cand.accuracy_drop !== null && cand.accuracy_drop > limits.accuracy_drop;
              const verdict = vsLimitLabel(cand, limits);

              return (
                <tr key={cand.id} className="border-b border-rule">
                  <td className="py-3 pr-4 font-medium text-ink">
                    {recipeName(cand.recipe)}
                    {isWinner && <span className="chip chip-ok ml-2">winner</span>}
                  </td>
                  <td
                    className={`tabular-nums py-3 px-4 text-right font-medium ${
                      overLatency ? "text-mark" : "text-ink"
                    }`}
                  >
                    {cand.latency_p50_ms !== null ? `${cand.latency_p50_ms.toFixed(1)} ms` : "—"}
                  </td>
                  <td
                    className={`tabular-nums py-3 px-4 text-right font-medium ${
                      overMemory ? "text-mark" : "text-ink"
                    }`}
                  >
                    {cand.memory_peak_mb !== null ? `${cand.memory_peak_mb.toFixed(1)} MB` : "—"}
                  </td>
                  <td
                    className={`tabular-nums py-3 px-4 text-right font-medium ${
                      overAccDrop ? "text-mark" : "text-ink"
                    }`}
                  >
                    {cand.accuracy !== null ? `${(cand.accuracy * 100).toFixed(2)}%` : "—"}
                  </td>
                  <td className="tabular-nums py-3 px-4 text-right font-medium text-ink">
                    {cand.accuracy_top5 !== null ? `${(cand.accuracy_top5 * 100).toFixed(2)}%` : "—"}
                  </td>
                  <td
                    className={`py-3 px-4 text-right text-[14px] ${
                      overLatency || overMemory || overAccDrop || cand.status === "failed"
                        ? "text-mark"
                        : "text-measure"
                    }`}
                  >
                    {verdict}
                  </td>
                  <td className="py-3 pl-4 text-right text-[14px]">
                    {cand.download_url ? (
                      <a href={cand.download_url} className="text-ink underline">
                        Download
                      </a>
                    ) : (
                      <span className="text-measure">—</span>
                    )}
                  </td>
                </tr>
              );
            })}
            <tr className="limits-row-rule text-[13px] text-measure">
              <td className="py-3 pr-4">limits</td>
              <td className="tabular-nums py-3 px-4 text-right">
                &le; {limits.latency_ms} ms
              </td>
              <td className="tabular-nums py-3 px-4 text-right">
                &le; {limits.memory_mb} MB
              </td>
              <td className="tabular-nums py-3 px-4 text-right">
                drop &le; {(limits.accuracy_drop * 100).toFixed(2)}%
              </td>
              <td className="py-3 px-4 text-right">—</td>
              <td className="py-3 px-4 text-right">—</td>
              <td className="py-3 pl-4 text-right">—</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  );
}
