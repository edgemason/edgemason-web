import { Suspense } from "react";
import { NewJobForm } from "@/components/new-job-form";

export default function NewJobPage() {
  return (
    <section className="mx-auto max-w-[680px]">
      <div className="text-center">
        <h1 className="page-title">Test a new model</h1>
        <p className="mt-2 text-[15px] text-measure">
          Four short steps. We make smaller versions of your model and test each one on your Pi.
        </p>
      </div>
      <Suspense fallback={<p className="py-6 text-center text-[14px] text-measure">Loading…</p>}>
        <NewJobForm />
      </Suspense>
    </section>
  );
}
