import { INSTALL_COMMANDS } from "@/lib/agent";

export function CommandList({ commands }: { commands: { system: string; command: string }[] }) {
  return commands.map(({ system, command }) => (
    <div key={system} className="mt-3">
      <p className="font-medium text-ink">{system}</p>
      <pre className="mt-1 overflow-x-auto rounded-lg border border-rule bg-surface p-3 font-mono text-[13px] text-ink select-all">
        {command}
      </pre>
    </div>
  ));
}

export function InstallCommands() {
  return (
    <>
      <p>
        Paste one command, once per computer. It needs no administrator rights. Windows (x64), macOS 14
        or newer on Apple Silicon, and Linux (x64 or arm64) are supported.
      </p>
      <CommandList commands={INSTALL_COMMANDS} />
    </>
  );
}
