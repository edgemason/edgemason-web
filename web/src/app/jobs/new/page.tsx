import { Suspense } from "react";
import { NewJobForm } from "@/components/new-job-form";

export default function NewJobPage() {
  return (
    <section>
      <div className="border-b border-rule pb-4">
        <h1 className="text-[32px] font-bold leading-[1.1] text-ink">New measurement</h1>
        <p className="mt-2 text-[13px] leading-[1.4] text-measure">
          Upload an ONNX model, calibration/eval dataset ZIP, and target device limits.
        </p>
      </div>
      <Suspense fallback={<p className="py-6 text-[14px] text-measure">Loading worksheet…</p>}>
        <NewJobForm />
      </Suspense>
    </section>
  );
}
