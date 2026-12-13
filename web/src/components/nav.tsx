"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Show, UserButton } from "@clerk/nextjs";

function NavLink({ href, active, label }: { href: string; active: boolean; label: string }) {
  return (
    <Link
      href={href}
      aria-current={active ? "page" : undefined}
      className={`rounded-full px-4 py-1.5 text-[14px] font-medium ${
        active ? "bg-[#c2e7ff] text-[#001d35]" : "text-measure hover:bg-tint"
      }`}
    >
      {label}
    </Link>
  );
}

export function Nav() {
  const pathname = usePathname();

  return (
    <header className="border-b border-rule">
      <div className="mx-auto max-w-[1040px] px-4 sm:px-6">
        <div className="flex min-h-16 flex-wrap items-center justify-between gap-3">
          <Link href="/welcome" className="flex items-center gap-2.5 text-[21px] font-medium">
            <svg viewBox="0 0 24 24" className="h-7 w-7" aria-hidden="true">
              <rect x="2" y="2" width="9" height="9" rx="2.5" fill="#1a73e8" />
              <rect x="13" y="2" width="9" height="9" rx="4.5" fill="#d93025" />
              <rect x="2" y="13" width="9" height="9" rx="4.5" fill="#f9ab00" />
              <rect x="13" y="13" width="9" height="9" rx="2.5" fill="#188038" />
            </svg>
            EdgeMason
          </Link>
          <Show when="signed-in">
            <UserButton />
          </Show>
          <Show when="signed-out">
            <div className="flex items-center gap-4">
              <Link href="/sign-in" className="text-[14px] font-medium text-accent">
                Sign in
              </Link>
              <Link href="/sign-up" className="btn">
                Sign up
              </Link>
            </div>
          </Show>
        </div>
        <nav aria-label="Primary" className="flex flex-wrap justify-center gap-1 pb-2.5">
          <NavLink href="/welcome" label="Home" active={pathname === "/welcome"} />
          <Show when="signed-in">
            <NavLink href="/" label="Devices" active={pathname === "/"} />
            <NavLink href="/jobs" label="Jobs" active={pathname.startsWith("/jobs")} />
            <NavLink href="/pair" label="Pair" active={pathname === "/pair"} />
          </Show>
        </nav>
      </div>
    </header>
  );
}
