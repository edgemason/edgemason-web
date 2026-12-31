"use client";

import { useState } from "react";
import { LAPTOP_TRACKS, PI_TRACKS, type InstallLine, type InstallTrack } from "@/lib/agent";

const LAPTOP_ICONS: Record<string, React.ReactNode> = {
  win: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6">
      <path d="M3 5.5 10.5 4.4V11H3V5.5Z" />
      <path d="M11.5 4.3 21 3v8H11.5V4.3Z" />
      <path d="M3 12h7.5v6.6L3 17.5V12Z" />
      <path d="M11.5 12H21v9l-9.5-1.3V12Z" />
    </svg>
  ),
  mac: (
    <svg viewBox="0 0 24 24" fill="currentColor">
      <path d="M16.1 2.9c-.1 1-.6 2-1.2 2.7-.7.8-1.8 1.4-2.8 1.3-.1-1 .5-2.1 1.1-2.8.7-.8 1.9-1.4 2.9-1.2Zm3.9 15.4c-.5 1.1-1 2.1-1.8 3.1-1 1.3-2.1 2.9-3.5 2.9-1.3 0-1.7-.8-3.2-.8s-2 .8-3.2.9c-1.3.1-2.4-1.5-3.5-2.9-1.9-2.5-3.3-7-1.4-10 1-1.6 2.6-2.5 4.2-2.5 1.3 0 2.5.9 3.2.9.8 0 2.2-1.1 3.8-.9 1 0 2.8.4 3.9 2.1-3.4 1.9-2.9 6.6 1.5 7.2Z" />
    </svg>
  ),
  linux: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6">
      <circle cx="12" cy="9" r="4.3" />
      <path d="M9 13.5c0 3-1.5 4.3-1.5 6.3 0 1.3 1 2.2 2 1.6.6-.4.8-1 1.5-1s1.2.9 2 .9 1.4-.9 2-.9.9.6 1.5 1c1 .6 2-.3 2-1.6 0-2-1.5-3.3-1.5-6.3" />
      <path d="M9.3 8c.2.5.5.5.7 0M13.9 8c.2.5.5.5.7 0" />
    </svg>
  ),
};

const PI_ICON = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6">
    <rect x="3" y="6" width="14" height="12" rx="1" />
    <path d="M6 6V3.5M9 6V3.5M12 6V3.5M15 6V3.5M6 18v2.5M9 18v2.5M12 18v2.5M15 18v2.5M17 9h4M17 12h4M17 15h4" />
  </svg>
);

const COPY_ICON = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <rect x="9" y="9" width="12" height="12" rx="2" />
    <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
  </svg>
);

function linesText(lines: InstallLine[]): string {
  return lines.map((l) => l.text).join("\n");
}

function TermBlock({
  id,
  shell,
  lines,
  copyLabel,
}: {
  id: string;
  shell: string;
  lines: InstallLine[];
  copyLabel: string;
}) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(linesText(lines));
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    } catch {
      // Clipboard can be blocked (insecure origin or denied permission); the text stays selectable.
    }
  }

  return (
    <div className="term">
      <div className="term-head">
        <span>{shell}</span>
        <button type="button" className="copy-btn" onClick={() => void copy()}>
          {COPY_ICON}
          {copied ? "copied" : copyLabel}
        </button>
      </div>
      <div className="term-body" id={id}>
        {lines.map((line, n) =>
          line.comment ? (
            <span key={n} className="cmdline">
              <span className="n">{line.text}</span>
            </span>
          ) : (
            <span key={n} className="cmdline">
              {line.text}
            </span>
          ),
        )}
      </div>
    </div>
  );
}

function Tabs({
  tracks,
  active,
  onSelect,
  icons,
}: {
  tracks: InstallTrack[];
  active: string;
  onSelect: (id: string) => void;
  icons?: Record<string, React.ReactNode>;
}) {
  return (
    <div className="tabs" role="tablist">
      {tracks.map((t) => (
        <button
          key={t.id}
          type="button"
          role="tab"
          aria-selected={active === t.id}
          className="tab-btn"
          onClick={() => onSelect(t.id)}
        >
          {icons?.[t.id] ?? PI_ICON}
          {t.label}
        </button>
      ))}
    </div>
  );
}

/** The "Get the agent running" section: one command per computer and four steps for the Pi. */
export function LandingInstall() {
  const [laptopId, setLaptopId] = useState(LAPTOP_TRACKS[0].id);
  const [piId, setPiId] = useState(PI_TRACKS[0].id);

  const laptop = LAPTOP_TRACKS.find((t) => t.id === laptopId) ?? LAPTOP_TRACKS[0];

  return (
    <section id="install" className="landing-block" style={{ paddingTop: 0 }}>
      <div
        style={{
          display: "flex",
          alignItems: "baseline",
          gap: 12,
          flexWrap: "wrap",
          marginBottom: 12,
        }}
      >
        <h2 style={{ fontSize: 26 }}>Get the agent running</h2>
        <span className="badge">one-time setup</span>
      </div>
      <p
        style={{
          fontSize: 16,
          color: "var(--color-ink-soft)",
          maxWidth: "60ch",
          marginBottom: 28,
        }}
      >
        Paste one command per computer, once — no administrator rights needed. Windows, macOS 14+ on
        Apple Silicon, and Linux are supported. Your model and images go only to your own account:
        every number you get back is measured by actually running it on your Pi, never estimated and
        never someone else&apos;s benchmark.
      </p>

      <div className="install-cols">
        {/* ============ laptop: one command, picked by OS ============ */}
        <div className="install-track">
          <div className="laptop-shell" aria-hidden="true">
            <svg viewBox="0 0 220 160" fill="none">
              <defs>
                <linearGradient id="lidGrad" x1="0" y1="0" x2="1" y2="1">
                  <stop offset="0" stopColor="#2a2f30" />
                  <stop offset="1" stopColor="#0D0F10" />
                </linearGradient>
                <linearGradient id="screenGrad" x1="0" y1="0" x2="1" y2="1">
                  <stop offset="0" stopColor="#17231d" />
                  <stop offset="1" stopColor="#0c1a14" />
                </linearGradient>
                <linearGradient id="deckGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0" stopColor="#2a2f30" />
                  <stop offset="1" stopColor="#15181a" />
                </linearGradient>
              </defs>
              <rect x="14" y="8" width="192" height="118" rx="9" fill="url(#lidGrad)" />
              <rect x="20" y="14" width="180" height="98" rx="3" fill="url(#screenGrad)" />
              <path
                d="M20 16q90 -10 180 0"
                stroke="#ffffff"
                strokeOpacity=".06"
                strokeWidth="10"
                fill="none"
              />
              <path d="M4 130 216 130 200 156 20 156Z" fill="url(#deckGrad)" />
              <g opacity=".5" stroke="#000" strokeOpacity=".3">
                <path d="M24 136h172M27 142h166M30 148h160" />
              </g>
              <rect x="94" y="150" width="32" height="4" rx="2" fill="#000" opacity=".3" />
            </svg>
            <div className="laptop-screen-text">{linesText(laptop.lines)}</div>
          </div>
          <h3>On your laptop or desktop</h3>
          <p className="track-note">Run once per computer. No administrator rights needed.</p>

          <Tabs
            tracks={LAPTOP_TRACKS}
            active={laptopId}
            onSelect={setLaptopId}
            icons={LAPTOP_ICONS}
          />

          {LAPTOP_TRACKS.map((t) => (
            <div
              key={t.id}
              className={`tab-panel${t.id === laptopId ? " active" : ""}`}
              role="tabpanel"
            >
              <TermBlock id={`laptop-${t.id}`} shell={t.shell} lines={t.lines} copyLabel="copy" />
            </div>
          ))}

          <p className="track-note" style={{ marginTop: 12 }}>
            Then open EdgeMason, create a job, and press{" "}
            <strong style={{ color: "var(--color-ink)" }}>Start testing</strong> — the agent launches
            on its own with your model and images.
          </p>
        </div>

        {/* ============ pi: a bigger, real-looking board, with all its steps in one terminal ============ */}
        <div className="install-track">
          <h3>On your Raspberry Pi</h3>
          <p className="track-note">
            SSH into the Pi, then run these steps in order — all in one place below.
          </p>

          <Tabs tracks={PI_TRACKS} active={piId} onSelect={setPiId} />

          <div className="pi-shell">
            <svg viewBox="0 0 170 190" aria-hidden="true">
              <defs>
                <linearGradient id="pcbGrad" x1="0" y1="0" x2="1" y2="1">
                  <stop offset="0" stopColor="#17a556" />
                  <stop offset="1" stopColor="#0c5e2e" />
                </linearGradient>
              </defs>
              <rect x="10" y="14" width="120" height="162" rx="5" fill="url(#pcbGrad)" />
              <rect x="22" y="6" width="68" height="12" rx="1.5" fill="#d7b24a" />
              <g stroke="#9c7a2e" strokeWidth="1">
                <path d="M28 6v12M34 6v12M40 6v12M46 6v12M52 6v12M58 6v12M64 6v12M70 6v12M76 6v12M82 6v12" />
              </g>
              <rect x="30" y="56" width="42" height="42" rx="2" fill="#0c0f10" />
              <rect x="78" y="56" width="26" height="20" rx="1.5" fill="#1b1f20" />
              <rect x="18" y="178" width="18" height="8" rx="2" fill="#c7cdd0" />
              <rect x="46" y="178" width="14" height="7" rx="1.5" fill="#0c0f10" />
              <rect x="64" y="178" width="14" height="7" rx="1.5" fill="#0c0f10" />
              <rect x="130" y="24" width="28" height="22" rx="2" fill="#c7cdd0" />
              <rect x="130" y="50" width="28" height="22" rx="2" fill="#c7cdd0" />
              <rect x="130" y="80" width="28" height="26" rx="2" fill="#1b1f20" />
              <rect x="0" y="120" width="12" height="22" rx="1.5" fill="#5B6460" />
              <circle cx="20" cy="24" r="3" fill="#0a331a" />
              <circle cx="120" cy="24" r="3" fill="#0a331a" />
              <circle cx="20" cy="166" r="3" fill="#0a331a" />
              <circle cx="120" cy="166" r="3" fill="#0a331a" />
            </svg>

            <div className="pi-term">
              {PI_TRACKS.map((t) => (
                <div
                  key={t.id}
                  className={`tab-panel${t.id === piId ? " active" : ""}`}
                  role="tabpanel"
                >
                  <TermBlock
                    id={`pi-${t.id}`}
                    shell={t.shell}
                    lines={t.lines}
                    copyLabel="copy all"
                  />
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
