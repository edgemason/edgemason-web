import { PairCodeForm } from "@/components/pair-code";

export default function PairPage() {
  return (
    <section>
      <div>
        <h1 className="page-title">Pair a device</h1>
        <p className="mt-2 text-[15px] text-measure">
          Run{" "}
          <code className="rounded-md bg-tint px-1.5 py-0.5 text-[13px] text-ink">
            edgemason-agent pair --server http://&lt;laptop-ip&gt;:8000
          </code>{" "}
          on your Pi, then enter the code it prints:
        </p>
      </div>
      <PairCodeForm />
    </section>
  );
}
