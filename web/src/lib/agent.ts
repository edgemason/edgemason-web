import { createScanToken } from "./api";

/** The release of the computer's agent that the install commands fetch. */
const AGENT_VERSION = "0.1.0";
const RELEASE = `https://github.com/edgemason/edgemason-web/releases/download/agent-v${AGENT_VERSION}`;

// The agent talks to the API directly, not through this website's proxy.
const API_ORIGIN = (process.env.NEXT_PUBLIC_API_ORIGIN || "http://localhost:8000").replace(/\/+$/, "");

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

/** Checks that this device can run what a job needs, before pairing it. */
export const DOCTOR_COMMAND = "edgemason-agent doctor";

/** Pairs this device with the signed-in account; prints a code to enter on this page. */
export const PAIR_COMMAND = `edgemason-agent pair --server ${API_ORIGIN}`;

/** Sends this device's hardware details, once it's paired. */
export const REPORT_COMMAND = "edgemason-agent report";

/** Installs the agent as a background service and starts it. */
export const SETUP_COMMAND = "edgemason-agent setup";

/**
 * Gets a new token for the test and opens EdgeMason on this computer with it. The token replaces
 * the previous one, so only call this when the user asks. It is never stored or logged. The link
 * carries no server address: the agent uses the one saved when it was installed.
 */
export async function openAgent(jobId: number): Promise<void> {
  const { token } = await createScanToken(jobId);
  window.location.assign(`edgemason-agent://scan?job=${jobId}&token=${encodeURIComponent(token)}`);
}
