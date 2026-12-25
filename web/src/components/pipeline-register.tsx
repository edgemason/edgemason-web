import { recipeName, skipText } from "@/lib/names";
import type { JobDetail } from "@/lib/types";

const BASE_STEPS = [
  "Validate dataset images",
  "Baseline fp32 accuracy",
  "Sensitivity scan",
];

export function PipelineRegister({ job }: { job: JobDetail }) {
  const candidateRecipes = job.candidates.map((c) => recipeName(c.recipe));
  const steps = [...BASE_STEPS, ...candidateRecipes];
  const isTerminal =
    job.status === "succeeded" ||
    job.status === "no_fit" ||
    job.status === "failed" ||
    job.status === "cancelled";

  // Until the computer is working again, none of its steps is running.
  const computerIdle =
    job.scan?.state === "not_started" || job.scan?.state === "silent" || job.scan?.state === "link_expired";

  return (
    <section>
      <ol className="mt-3 divide-y divide-rule">
        {steps.map((label, idx) => {
          const stepNum = idx + 1;
          const cand = idx >= BASE_STEPS.length ? job.candidates[idx - BASE_STEPS.length] : null;

          let marker = "";
          let markerTone = "text-measure";
          let labelTone = "text-measure";

          if (cand) {
            if (isTerminal && job.winner_candidate_id === cand.id) {
              marker = "← winner";
              markerTone = "text-ink font-medium";
              labelTone = "text-ink font-medium";
            } else if (cand.status === "failed") {
              marker = "← failed";
              markerTone = "text-mark font-medium";
              labelTone = "text-ink";
            } else if (cand.status === "running" && !isTerminal) {
              marker = "← measuring now";
              markerTone = "text-ink font-medium";
              labelTone = "text-ink font-medium";
            } else if (cand.status === "completed") {
              marker = "done";
              markerTone = "text-measure";
              labelTone = "text-ink";
            } else if (cand.status === "skipped") {
              marker = cand.skip_reason ? `skipped: ${skipText(cand.skip_reason)}` : "skipped";
              markerTone = "text-measure";
              labelTone = "text-measure";
            }
          } else {
            if (job.status === "failed" && job.progress_current < stepNum) {
              if (job.progress_current + 1 === stepNum) {
                marker = "← failed";
                markerTone = "text-mark font-medium";
                labelTone = "text-ink";
              }
            } else if (!isTerminal && !computerIdle && job.progress_current + 1 === stepNum) {
              marker = "← measuring now";
              markerTone = "text-ink font-medium";
              labelTone = "text-ink font-medium";
            } else if (job.progress_current >= stepNum || isTerminal) {
              marker = "done";
              markerTone = "text-measure";
              labelTone = "text-ink";
            }
          }

          return (
            <li
              key={`${stepNum}-${label}`}
              className="flex items-baseline justify-between gap-4 py-2.5 text-[14px]"
            >
              <span className={`tabular-nums ${labelTone}`}>
                {stepNum}. {label}
              </span>
              <span className={`tabular-nums ${markerTone}`}>{marker}</span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
