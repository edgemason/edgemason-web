"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { DeviceRow } from "@/components/device-row";
import { getDeviceReport, listDevices } from "@/lib/api";
import type { DeviceReport, DeviceSummary } from "@/lib/types";

export default function DevicesPage() {
  const [devices, setDevices] = useState<DeviceSummary[] | null>(null);
  const [reports, setReports] = useState<Record<number, DeviceReport>>({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const data = await listDevices();
        if (cancelled) return;
        setDevices(data.devices);

        const entries = await Promise.all(
          data.devices.map(async (dev) => {
            try {
              const rep = await getDeviceReport(dev.id);
              return [dev.id, rep] as const;
            } catch {
              return null;
            }
          }),
        );
        if (cancelled) return;
        const next: Record<number, DeviceReport> = {};
        for (const entry of entries) {
          if (entry) next[entry[0]] = entry[1];
        }
        setReports(next);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load devices");
        }
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <section>
      <div className="border-b border-rule pb-4">
        <h1 className="text-[32px] font-bold leading-[1.1] text-ink">Devices</h1>
        <p className="mt-2 text-[13px] leading-[1.4] text-measure">
          {devices === null ? "Loading paired devices…" : `${devices.length} paired`}
        </p>
      </div>

      {error && <p className="mt-4 text-[14px] text-mark">{error}</p>}

      {devices !== null && devices.length === 0 && (
        <div className="py-6">
          <p className="text-[16px] text-ink">
            No devices paired yet.{" "}
            <Link
              href="/pair"
              className="font-medium text-mark underline decoration-mark underline-offset-4"
            >
              Pair a device
            </Link>
          </p>
        </div>
      )}

      {devices !== null &&
        devices.map((dev) => (
          <DeviceRow key={dev.id} device={dev} report={reports[dev.id]} />
        ))}
    </section>
  );
}
