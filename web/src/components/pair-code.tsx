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
    <form onSubmit={handleSubmit} className="box mt-4 flex flex-col gap-4 text-center">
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
          className="field mt-2 text-center !text-[26px] font-medium tracking-[0.1em] uppercase"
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
          className="btn"
        >
          {submitting ? "Pairing…" : "Pair device"}
        </button>
      </div>
    </form>
  );
}
