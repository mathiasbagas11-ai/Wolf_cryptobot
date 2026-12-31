"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const ITEMS = [
  { href: "/", label: "Overview", exact: true },
  { href: "/signals", label: "Sinyal aktif" },
  { href: "/v2", label: "Strategi v2" },
];

export default function Nav() {
  const pathname = usePathname() || "/";
  return (
    <nav className="nav-rail" aria-label="Utama">
      {ITEMS.map((item) => {
        const active = item.exact
          ? pathname === item.href
          : pathname === item.href || pathname.startsWith(`${item.href}/`);
        return (
          <Link
            key={item.href}
            href={item.href}
            className={active ? "nav-link active" : "nav-link"}
            aria-current={active ? "page" : undefined}
          >
            {item.label}
          </Link>
        );
      })}
    </nav>
  );
}
