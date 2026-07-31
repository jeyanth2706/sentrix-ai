import type { Config } from 'tailwindcss';

// Dark-first: control rooms and night guards are the primary context.
// Light theme is a full first-class variant — Indian shop floors are bright.
const config: Config = {
  content: ['./app/**/*.{ts,tsx}', './components/**/*.{ts,tsx}'],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        bg:      { base: '#0B0E14', raised: '#141922', overlay: '#1C2230' },
        fg:      { primary: '#E8EDF5', secondary: '#94A3B8', muted: '#64748B' },
        brand:   { DEFAULT: '#0EA5E9', deep: '#0369A1', glow: '#38BDF8' },
        saffron: '#F59E0B',
        state:   {
          ok: '#10B981', warn: '#F59E0B', error: '#EF4444',
          crit: '#DC2626', offline: '#6B7280',
          ai: '#8B5CF6',   // AI-generated content is always marked purple
        },
      },
      fontFamily: {
        sans: ['Inter var', 'Noto Sans Tamil', 'Noto Sans Devanagari',
               'Noto Sans Telugu', 'Noto Sans Kannada', 'Noto Sans Malayalam',
               'Noto Sans Bengali', 'system-ui', 'sans-serif'],
        mono: ['JetBrains Mono', 'monospace'],
      },
      // Indic scripts need more vertical room for conjuncts and vowel marks.
      lineHeight: { indic: '1.65' },
      borderRadius: { sm: '6px', md: '10px', lg: '14px', xl: '20px' },
    },
  },
  plugins: [],
};
export default config;
