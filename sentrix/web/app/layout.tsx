import type { Metadata, Viewport } from 'next';
import './globals.css';
import { Nav } from '@/components/Nav';
import { Providers } from './providers';

export const metadata: Metadata = {
  title: 'SentriX AI — Gridvane AI Solutions',
  description:
    'The AI Surveillance Operating System for India. Works with the CCTV you already own.',
  applicationName: 'SentriX AI',
  authors: [{ name: 'Gridvane AI Solutions', url: 'https://gridvane.in' }],
};

export const viewport: Viewport = {
  width: 'device-width',
  initialScale: 1,
  themeColor: '#0B0E14',
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body>
        <Providers>
          <Nav />
          {children}
        </Providers>
      </body>
    </html>
  );
}
