import { PairCodeForm } from "@/components/pair-code";

export default function PairPage() {
  return (
    <section className="mx-auto max-w-[560px]">
      <div className="text-center">
        <h1 className="page-title">Pair a device</h1>
        <p className="mt-2 text-[15px] text-measure">First, run this command on your Pi:</p>
        <code className="mt-3 block overflow-x-auto rounded-2xl bg-tint px-4 py-3 text-[13px] text-ink">
          edgemason-agent pair --server http://&lt;laptop-ip&gt;:8000
        </code>
        <p className="mt-4 text-[15px] text-measure">Then type the code it shows:</p>
      </div>
      <PairCodeForm />
    </section>
  );
}
