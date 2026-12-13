"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { pairDevice } from "@/lib/api";

export function PairCodeForm() {
  const router = useRouter();
  const [userCode, setUserCode] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await pairDevice(userCode.trim());
      router.push("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Pairing failed");
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="mt-6 flex max-w-[420px] flex-col gap-4">
      <div>
        <label htmlFor="user_code" className="block text-[14px] font-medium text-ink">
          Pairing code
        </label>
        <input
          id="user_code"
          name="user_code"
          type="text"
          placeholder="ABCD-1234"
          required
          value={userCode}
          onChange={(e) => setUserCode(e.target.value)}
          className="mt-2 w-full border-b border-rule bg-paper py-2 text-[28px] font-medium tracking-[0.1em] text-ink uppercase"
        />
        <p className="mt-1.5 text-[13px] leading-[1.4] text-measure">
          Enter the 8-character code printed by edgemason-agent pair. Codes expire after 10 minutes.
        </p>
        {error && <p className="mt-2 text-[13px] text-mark">{error}</p>}
      </div>

      <div>
        <button
          type="submit"
          disabled={submitting}
          className="border border-ink bg-ink px-5 py-2 text-[14px] font-medium text-paper disabled:opacity-50"
        >
          {submitting ? "Pairing…" : "Pair device"}
        </button>
      </div>
    </form>
  );
}
