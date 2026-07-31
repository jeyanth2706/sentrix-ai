'use client';

import { usePathname } from 'next/navigation';

const LINKS = [
  { href: '/dashboard', label: 'Overview' },
  { href: '/devices', label: 'Devices' },
  { href: '/search', label: 'Ask' },
  { href: '/compliance', label: 'Compliance' },
  { href: '/billing', label: 'Billing' },
];

export function Nav() {
  const path = usePathname();
  if (path === '/login') return null;

  return (
    <nav className="sticky top-0 z-40 border-b border-white/5 bg-bg-base/90 backdrop-blur">
      <div className="mx-auto flex max-w-7xl items-center gap-1 px-6 py-3">
        <a href="/dashboard" className="mr-4 font-semibold tracking-tight">
          SentriX<span className="text-brand">AI</span>
        </a>
        {LINKS.map((l) => (
          <a
            key={l.href}
            href={l.href}
            className={`rounded-md px-3 py-2 text-sm transition-colors ${
              path.startsWith(l.href)
                ? 'bg-white/10 text-fg-primary'
                : 'text-fg-secondary hover:bg-white/5'
            }`}
          >
            {l.label}
          </a>
        ))}
        <span className="ml-auto text-xs text-fg-muted">Data resident in India</span>
      </div>
    </nav>
  );
}
