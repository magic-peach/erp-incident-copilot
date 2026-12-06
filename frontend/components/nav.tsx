"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { api, type Features } from "@/lib/api";

// Links to the phase 4 pages appear only when the backend has the feature on.
export function Nav() {
  const [features, setFeatures] = useState<Features | null>(null);
  useEffect(() => {
    api.health().then(
      (h) => setFeatures(h.features ?? null),
      () => setFeatures(null),
    );
  }, []);
  const links: [string, string, boolean][] = [
    ["/", "Ticket queue", true],
    ["/dashboard", "Dashboard", true],
    ["/findings", "Config audit", Boolean(features?.auditor)],
    ["/fixes", "Fix library", true],
    ["/audit", "Audit log", true],
  ];
  return (
    <nav className="flex gap-6 text-sm text-slate-600">
      {links
        .filter(([, , on]) => on)
        .map(([href, label]) => (
          <Link key={href} href={href} className="hover:text-slate-900">
            {label}
          </Link>
        ))}
    </nav>
  );
}
