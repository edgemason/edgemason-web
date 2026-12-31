import { CommandList, InstallCommands } from "@/components/install-commands";
import { PairCodeForm } from "@/components/pair-code";
import {
  DOCTOR_COMMAND,
  PAIR_COMMAND,
  PI_INSTALL_COMMANDS,
  REPORT_COMMAND,
  SETUP_COMMAND,
} from "@/lib/agent";

export default function PairPage() {
  return (
    <section className="mx-auto max-w-[560px]">
      <div className="text-center">
        <h1 className="page-title">Pair a device</h1>
        <details className="group box mt-4 text-left">
          <summary className="flex cursor-pointer list-none items-center justify-between gap-3 text-[14px] font-medium text-ink [&::-webkit-details-marker]:hidden">
            First time on this computer? Install the agent
            <svg
              aria-hidden="true"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="h-5 w-5 shrink-0 transition-transform group-open:rotate-180"
            >
              <path d="m6 9 6 6 6-6" />
            </svg>
          </summary>
          <div className="mt-3 rounded-2xl bg-paper p-4 text-[14px] leading-[1.5] text-measure">
            <InstallCommands />
          </div>
        </details>
        <details className="group box mt-4 text-left">
          <summary className="flex cursor-pointer list-none items-center justify-between gap-3 text-[14px] font-medium text-ink [&::-webkit-details-marker]:hidden">
            First time on this Pi? Install the agent
            <svg
              aria-hidden="true"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="h-5 w-5 shrink-0 transition-transform group-open:rotate-180"
            >
              <path d="m6 9 6 6 6-6" />
            </svg>
          </summary>
          <div className="mt-3 rounded-2xl bg-paper p-4 text-[14px] leading-[1.5] text-measure">
            <p>Paste one command in a terminal on your Raspberry Pi itself:</p>
            <CommandList commands={PI_INSTALL_COMMANDS} />
            <p className="mt-3 text-[13px] leading-[1.4] text-measure">
              The command checks the download&apos;s SHA-256 and copies the agent to{" "}
              <code>/usr/local/bin/edgemason-agent</code>. Run it again to upgrade.
            </p>
          </div>
        </details>
        <p className="mt-6 text-[15px] text-measure">
          (Optional, but worth it once) check the Pi is ready for what a job needs:
        </p>
        <code className="mt-3 block overflow-x-auto rounded-2xl bg-tint px-4 py-3 text-[13px] text-ink">
          {DOCTOR_COMMAND}
        </code>
        <p className="mt-6 text-[15px] text-measure">Then pair the Pi with your account:</p>
        <code className="mt-3 block overflow-x-auto rounded-2xl bg-tint px-4 py-3 text-[13px] text-ink">
          {PAIR_COMMAND}
        </code>
        <p className="mt-4 text-[15px] text-measure">Then type the code it shows:</p>
      </div>
      <PairCodeForm />
      <div className="mt-6 text-center text-[15px] text-measure">
        <p>Once paired, send the Pi&apos;s hardware details:</p>
        <code className="mt-3 block overflow-x-auto rounded-2xl bg-tint px-4 py-3 text-[13px] text-ink">
          {REPORT_COMMAND}
        </code>
        <p className="mt-6">Then start it as a background service, so it runs your jobs from now on:</p>
        <code className="mt-3 block overflow-x-auto rounded-2xl bg-tint px-4 py-3 text-[13px] text-ink">
          {SETUP_COMMAND}
        </code>
      </div>
    </section>
  );
}
