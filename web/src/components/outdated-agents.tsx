import { CommandList, InstallCommands } from "@/components/install-commands";
import { PI_UPDATE_COMMANDS } from "@/lib/agent";
import type { OutdatedAgent } from "@/lib/types";

const TEXT: Record<OutdatedAgent["agent"], { name: string; how: string }> = {
  computer: {
    name: "The EdgeMason agent on your computer",
    how: "It updates itself when you start your next new test on that computer. If it was not installed with the install command, or the update fails, run the command below on that computer. This notice goes away after your next test.",
  },
  pi: {
    name: "The EdgeMason agent on your Pi",
    how: "To update it, run this command on the Pi. If you start “edgemason-agent work” yourself, stop it and start it again.",
  },
};

export function OutdatedAgents({ agents, expected }: { agents: OutdatedAgent[]; expected: string }) {
  return agents.map(({ agent, version }) => (
    <div key={agent} className="box mt-4 text-[14px] text-ink">
      <p role="status">
        {TEXT[agent].name} is out of date (version {version}, current is {expected}).
      </p>
      <details className="mt-2 text-measure">
        <summary className="cursor-pointer font-medium text-accent">How to update it</summary>
        <p className="mt-2">{TEXT[agent].how}</p>
        <div className="mt-2">
          {agent === "computer" ? <InstallCommands /> : <CommandList commands={PI_UPDATE_COMMANDS} />}
        </div>
      </details>
    </div>
  ));
}
