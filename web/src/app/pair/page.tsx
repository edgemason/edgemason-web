import { PairCodeForm } from "@/components/pair-code";

export default function PairPage() {
  return (
    <section>
      <div className="border-b border-rule pb-4">
        <h1 className="text-[32px] font-bold leading-[1.1] text-ink">Pair a device</h1>
        <p className="mt-2 text-[14px] text-ink">
          Run{" "}
          <code className="border-b border-rule">
            edgemason-agent pair --server http://&lt;laptop-ip&gt;:8000
          </code>{" "}
          on your Pi, then enter the code it prints:
        </p>
      </div>
      <PairCodeForm />
    </section>
  );
}
