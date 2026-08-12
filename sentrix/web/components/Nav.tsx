'use client';

import { useQuery } from '@tanstack/react-query';
import { usePathname } from 'next/navigation';
import { api } from '@/lib/api';

const LINKS = [
  { href: '/dashboard', label: 'Overview' },
  { href: '/incidents', label: 'Incidents' },
  { href: '/notifications', label: 'Notifications' },
  { href: '/devices', label: 'Devices' },
  { href: '/search', label: 'Ask' },
  { href: '/compliance', label: 'Compliance' },
  { href: '/billing', label: 'Billing' },
];

export function Nav() {
  const path = usePathname();
  // Unread count lives in the nav so an operator on any screen still knows an
  // alert is waiting. Disabled on /login, where there is no session to query.
  const counts = useQuery({
    queryKey: ['notification-counts'],
    queryFn: api.notifications.counts,
    enabled: path !== '/login',
    refetchInterval: 60_000,
    retry: false,
  });
  const unread = counts.data?.unread ?? 0;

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
            {l.href === '/notifications' && unread > 0 && (
              <span className="ml-1.5 rounded-full bg-brand px-1.5 py-0.5 text-[10px] font-medium text-white">
                {unread > 99 ? '99+' : unread}
              </span>
            )}
          </a>
        ))}
        <span className="ml-auto text-xs text-fg-muted">Data resident in India</span>
      </div>
    </nav>
  );
}
