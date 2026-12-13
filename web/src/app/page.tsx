"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Blankslate } from "@/components/blankslate";
import { DeviceRow } from "@/components/device-row";
import { getDeviceReport, listDevices } from "@/lib/api";
import type { DeviceReport, DeviceSummary } from "@/lib/types";
import { useAuthReady } from "@/lib/use-auth-ready";

export default function DevicesPage() {
  const [devices, setDevices] = useState<DeviceSummary[] | null>(null);
  const [reports, setReports] = useState<Record<number, DeviceReport>>({});
  const [error, setError] = useState<string | null>(null);
  const authReady = useAuthReady();

  useEffect(() => {
    if (!authReady) return;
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
  }, [authReady]);

  return (
    <section className="mx-auto max-w-[760px]">
      <div className="mb-6 flex flex-col items-center gap-3 text-center">
        <div>
          <h1 className="page-title">Devices</h1>
          <p className="mt-1 text-[14px] text-measure">
            {devices === null ? "Loading paired devices…" : `${devices.length} paired`}
          </p>
        </div>
        <Link href="/jobs/new" className="btn">
          Start a job
        </Link>
      </div>

      {error && <p className="mt-4 text-[14px] text-mark">{error}</p>}

      {devices !== null && devices.length === 0 && (
        <Blankslate icon="chip" title="Connect your Raspberry Pi">
          No devices paired yet.{" "}
          <Link href="/pair" className="font-medium text-accent underline underline-offset-4">
            Pair a device
          </Link>
        </Blankslate>
      )}

      <div className="flex flex-col gap-3">
        {devices?.map((dev) => (
          <DeviceRow key={dev.id} device={dev} report={reports[dev.id]} />
        ))}
      </div>
    </section>
  );
}
