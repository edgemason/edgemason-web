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

/**
 * Gets a new token for the test and opens EdgeMason on this computer with it. The token replaces
 * the previous one, so only call this when the user asks. It is never stored or logged. The link
 * carries no server address: the agent uses the one saved when it was installed.
 */
export async function openAgent(jobId: number): Promise<void> {
  const { token } = await createScanToken(jobId);
  window.location.assign(`edgemason-agent://scan?job=${jobId}&token=${encodeURIComponent(token)}`);
}
