import Link from "next/link";
import { Show, UserButton } from "@clerk/nextjs";

export function Nav() {
  return (
    <header className="border-b border-rule">
      <div className="mx-auto flex max-w-[920px] flex-wrap items-center justify-between gap-4 px-4 py-4 sm:px-6">
        <div className="flex flex-wrap items-baseline gap-6">
          <Link href="/" className="text-[18px] font-bold tracking-tight text-ink">
            EdgeMason
          </Link>
          <nav aria-label="Primary" className="flex items-baseline gap-5 text-[14px]">
            <Link href="/" className="text-ink hover:text-mark">
              Devices
            </Link>
            <Link href="/jobs" className="text-ink hover:text-mark">
              Jobs
            </Link>
            <Link href="/pair" className="text-ink hover:text-mark">
              Pair
            </Link>
          </nav>
        </div>
        <Show when="signed-in">
          <UserButton />
        </Show>
      </div>
    </header>
  );
}
