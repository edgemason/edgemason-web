import Link from "next/link";
import type { DeviceReport, DeviceSummary } from "@/lib/types";

function formatStatus(status: string): { label: string; isAlert: boolean; isMuted: boolean } {
  const upper = status.toUpperCase();
  if (upper === "OK" || upper === "PASS" || upper === "READY") {
    return { label: "Ready", isAlert: false, isMuted: false };
  }
  if (upper === "PENDING") {
    return { label: "Pending", isAlert: false, isMuted: true };
  }
  if (upper === "BLOCK" || upper === "NOT_SUPPORTED") {
    return { label: "Not supported", isAlert: true, isMuted: false };
  }
  return { label: "Error", isAlert: true, isMuted: false };
}

export function DeviceRow({
  device,
  report,
}: {
  device: DeviceSummary;
  report?: DeviceReport;
}) {
  const { label, isAlert, isMuted } = formatStatus(device.status);
  const info = report?.device;
  const specs = info
    ? [
        info.model || "Unknown model",
        info.ram_mb ? `${Math.round(info.ram_mb / 1024)} GB RAM` : null,
        info.arch || null,
        info.os || null,
      ]
        .filter(Boolean)
        .join(" · ")
    : "Awaiting first device report";

  return (
    <div className="border-b border-rule py-5">
      <div className="flex items-baseline justify-between gap-4">
        <span className="text-[18px] font-medium text-ink">{device.name}</span>
        <span
          className={`text-[14px] font-medium ${
            isAlert ? "text-mark" : isMuted ? "text-measure" : "text-ink"
          }`}
        >
          {label}
        </span>
      </div>
      <p className="mt-1 text-[13px] leading-[1.4] text-measure">{specs}</p>
      <div className="mt-2">
        <Link
          href={`/jobs/new?device=${device.id}`}
          className="text-[14px] text-ink underline decoration-rule underline-offset-4 hover:text-mark"
        >
          Measure a model →
        </Link>
      </div>
    </div>
  );
}
