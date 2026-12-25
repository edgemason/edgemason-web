import { InstallCommands } from "@/components/install-commands";
import type { ScanState } from "@/lib/types";

function message(scan: ScanState): string {
  switch (scan.state) {
    case "not_started":
      return "Waiting for your computer";
    case "in_progress":
      return "Your computer is preparing the models. Keep it on and awake. The layer scan can take a long time.";
    case "silent": {
      const mins = Math.floor(scan.silent_for_s / 60);
      return `Your computer hasn't responded for ${mins} minutes. It may be off, asleep or offline. If it comes back, the test continues by itself. If it was restarted, press Start again.`;
    }
    case "link_expired":
      return "Your computer didn't finish within 24 hours.";
    case "complete":
      return "";
  }
}

/** What the user's computer is doing. Once it has sent everything, there is nothing to say. */
export function ScanNotice({ scan }: { scan: ScanState }) {
  if (scan.state === "complete") return null;

  return (
    <div className="box mt-4 text-[14px] text-ink">
      <p role="status">{message(scan)}</p>
      {scan.state === "not_started" && (
        <details className="mt-2 text-measure">
          <summary className="cursor-pointer font-medium text-accent">Nothing happened? Install it first.</summary>
          <div className="mt-2">
            <InstallCommands />
          </div>
        </details>
      )}
    </div>
  );
}
