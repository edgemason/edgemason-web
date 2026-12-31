"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Show, UserButton } from "@clerk/nextjs";

function NavLink({ href, active, label }: { href: string; active: boolean; label: string }) {
  return (
    <Link href={href} aria-current={active ? "page" : undefined}>
      {label}
    </Link>
  );
}

export function Nav() {
  const pathname = usePathname();

  return (
    <header className="topbar">
      <Link href="/welcome" className="wordmark">
        <svg
          viewBox="0 0 24 24"
          width="20"
          height="20"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
          aria-hidden="true"
        >
          <rect x="4" y="4" width="16" height="16" rx="3" />
          <rect x="9" y="9" width="6" height="6" rx="1" />
        </svg>
        EdgeMason
      </Link>

      <Show when="signed-in">
        <nav aria-label="Primary" className="links">
          <NavLink href="/" label="Devices" active={pathname === "/"} />
          <NavLink
            href="/jobs"
            label="Measurements"
            active={pathname.startsWith("/jobs")}
          />
          <NavLink href="/pair" label="Pair" active={pathname === "/pair"} />
        </nav>
        <UserButton />
      </Show>

      <Show when="signed-out">
        <nav aria-label="Primary" className="links">
          <Link href="/welcome#how" className="hidden sm:inline">
            How it works
          </Link>
          <Link href="/welcome#install" className="hidden sm:inline">
            Install
          </Link>
          <Link href="/sign-in">Sign in</Link>
        </nav>
        <Link href="/sign-up" className="btn">
          Sign up
        </Link>
      </Show>
    </header>
  );
}
