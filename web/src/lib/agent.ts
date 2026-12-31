import { createScanToken } from "./api";

/** The release of the computer's agent that the install commands fetch. */
const AGENT_VERSION = "0.1.0";
const RELEASE = `https://github.com/edgemason/edgemason-web/releases/download/agent-v${AGENT_VERSION}`;

// The agent talks to the API directly, not through this website's proxy.
export const API_ORIGIN = (
  process.env.NEXT_PUBLIC_API_ORIGIN || "https://edgemason-server-xk1d.onrender.com"
).replace(
  /\/+$/,
  "",
);

export const INSTALL_COMMANDS = [
  {
    system: "Windows (PowerShell)",
    command: `& ([scriptblock]::Create((irm ${RELEASE}/install.ps1))) -Server "${API_ORIGIN}"`,
  },
  {
    system: "macOS or Linux (Terminal)",
    command: `curl -fsSL ${RELEASE}/install.sh | sh -s -- "${API_ORIGIN}"`,
  },
];

const PI_BUILDS = [
  { system: "Raspberry Pi 3, 4 or 5 (64-bit OS)", build: "arm64" },
  { system: "Raspberry Pi Zero or 1, or a 32-bit OS", build: "armv6" },
];

/** Downloads the Pi's agent, checks its SHA-256 and installs it on PATH, then does `tail`. */
function piSteps(build: string, ...tail: string[]): string {
  const binary = `edgemason-agent-linux-${build}`;
  return [
    `cd /tmp && curl -fsSL -O ${RELEASE}/${binary} -O ${RELEASE}/SHA256SUMS`,
    "sha256sum --check --ignore-missing SHA256SUMS",
    `sudo install -m 0755 ${binary} /usr/local/bin/edgemason-agent`,
    ...tail,
  ].join(" && ");
}

/** Puts the agent on the Pi from a release, ready to be paired. */
export const PI_INSTALL_COMMANDS = PI_BUILDS.map(({ system, build }) => ({
  system,
  command: piSteps(build),
}));

export const PI_UPDATE_COMMANDS = PI_BUILDS.map(({ system, build }) => ({
  system,
  command: piSteps(build, "edgemason-agent setup", "sudo systemctl restart edgemason-agent"),
}));

/** One line of a terminal block: a shell command, or a `#` comment introducing it. */
export interface InstallLine {
  text: string;
  comment?: boolean;
}

/** One way of installing the agent: a tab label, the terminal to use, and the lines to paste. */
export interface InstallTrack {
  id: string;
  label: string;
  shell: string;
  lines: InstallLine[];
}

/** The laptop/desktop agent: one install command, then the one-time setup that lets the website launch it. */
export const LAPTOP_TRACKS: InstallTrack[] = [
  {
    id: "win",
    label: "Windows",
    shell: "PowerShell",
    lines: [
      { text: "# 1. install the agent", comment: true },
      { text: `& ([scriptblock]::Create((irm ${RELEASE}/install.ps1))) -Server "${API_ORIGIN}"` },
      { text: '# 2. one-time setup, so "Start testing" on the website launches it', comment: true },
      { text: `edgemason-agent setup-scan --server ${API_ORIGIN}` },
    ],
  },
  {
    id: "mac",
    label: "macOS",
    shell: "Terminal",
    lines: [
      { text: "# 1. install the agent", comment: true },
      { text: `curl -fsSL ${RELEASE}/install.sh | sh -s -- "${API_ORIGIN}"` },
      { text: '# 2. one-time setup, so "Start testing" on the website launches it', comment: true },
      { text: `edgemason-agent setup-scan --server ${API_ORIGIN}` },
    ],
  },
  {
    id: "linux",
    label: "Linux",
    shell: "Terminal",
    lines: [
      { text: "# 1. install the agent", comment: true },
      { text: `curl -fsSL ${RELEASE}/install.sh | sh -s -- "${API_ORIGIN}"` },
      { text: '# 2. one-time setup, so "Start testing" on the website launches it', comment: true },
      { text: `edgemason-agent setup-scan --server ${API_ORIGIN}` },
    ],
  },
];

/** The steps a Raspberry Pi takes, in order, from a fresh download to a running service. */
function piStepLines(build: string): InstallLine[] {
  const binary = `edgemason-agent-linux-${build}`;
  return [
    { text: "# 1. download the agent and its checksum", comment: true },
    { text: `cd /tmp && curl -fsSL -O ${RELEASE}/${binary} -O ${RELEASE}/SHA256SUMS` },
    { text: "# 2. verify the download", comment: true },
    { text: "sha256sum --check --ignore-missing SHA256SUMS" },
    { text: "# 3. install it, with the right permissions", comment: true },
    { text: `sudo install -m 0755 ${binary} /usr/local/bin/edgemason-agent` },
    { text: "# 4. check this Pi is ready (optional, but worth it once)", comment: true },
    { text: "edgemason-agent doctor" },
    { text: "# 5. pair with your account \u2014 prints a code, type it on the website", comment: true },
    { text: `edgemason-agent pair --server ${API_ORIGIN}` },
    { text: "# 6. send this Pi's hardware details", comment: true },
    { text: "edgemason-agent report" },
    { text: "# 7. start it as a background service \u2014 this runs your jobs from now on", comment: true },
    { text: "edgemason-agent setup" },
  ];
}

export const PI_TRACKS: InstallTrack[] = [
  { id: "pi64", label: "Pi 3, 4 or 5 (64-bit)", shell: "SSH session", lines: piStepLines("arm64") },
  { id: "pizero", label: "Pi Zero or 1", shell: "SSH session", lines: piStepLines("armv6") },
];

/**
 * Gets a new token for the test and opens EdgeMason on this computer with it. The token replaces
 * the previous one, so only call this when the user asks. It is never stored or logged. The link
 * carries no server address: the agent uses the one saved when it was installed.
 */
export async function openAgent(jobId: number): Promise<void> {
  const { token } = await createScanToken(jobId);
  window.location.assign(`edgemason-agent://scan?job=${jobId}&token=${encodeURIComponent(token)}`);
}
