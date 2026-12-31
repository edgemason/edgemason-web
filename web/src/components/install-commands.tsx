import { INSTALL_COMMANDS } from "@/lib/agent";

export function CommandList({ commands }: { commands: { system: string; command: string }[] }) {
  return (
    <div className="mt-3 flex flex-col gap-3">
      {commands.map(({ system, command }) => (
        <div key={system}>
          <p className="text-[13px] font-medium text-ink">{system}</p>
          <pre className="mt-1 overflow-x-auto rounded-xl border border-line bg-ink p-3 font-mono text-[12.5px] leading-[1.6] text-[#D8F3E4] select-all">
            {command}
          </pre>
        </div>
      ))}
    </div>
  );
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
