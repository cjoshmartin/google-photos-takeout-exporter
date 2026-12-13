"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api";

const NAV = [
  { href: "/", label: "Progress" },
  { href: "/review", label: "Review look-alikes" },
  { href: "/auto", label: "Automatic duplicates" },
  { href: "/people", label: "Name people" },
] as const;

export function Header() {
  const path = usePathname();
  const [leaving, setLeaving] = useState(false);
  if (path === "/login") return null;

  async function signOut() {
    setLeaving(true);
    try {
      await api("/api/logout", { body: {} });
    } finally {
      window.location.assign("/login");
    }
  }

  return (
    <header className="top">
      <span className="brand">Takeout import</span>
      <nav aria-label="Main">
        <ul>
          {NAV.map(({ href, label }) => {
            const active = href === "/" ? path === "/" : path === href || path.startsWith(`${href}/`);
            return (
              <li key={href}>
                <Link href={href} className={active ? "active" : undefined} aria-current={active ? "page" : undefined}>
                  {label}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      <button type="button" className="link signout" onClick={signOut} disabled={leaving}>
        {leaving ? "Signing out…" : "Sign out"}
      </button>
    </header>
  );
}
