/** @type {import('tailwindcss').Config} */
const v = (name) => `rgb(var(${name}) / <alpha-value>)`;

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  darkMode: ['class', '[data-theme="dark"]'],
  theme: {
    extend: {
      colors: {
        // Theme-aware surfaces (CSS variables, see src/index.css)
        canvas: v('--c-canvas'),
        surface: v('--c-surface'),
        'surface-alt': v('--c-surface-alt'),
        sidebar: v('--c-sidebar'),
        'sidebar-text': v('--c-sidebar-text'),
        'sidebar-muted': v('--c-sidebar-muted'),
        ink: v('--c-ink'),
        'ink-2': v('--c-ink-2'),
        'ink-3': v('--c-ink-3'),
        line: v('--c-line'),
        link: v('--c-link'),
        // Brand constants
        brand: { DEFAULT: '#194F6B', hover: '#22688C' },
        accent: { DEFAULT: '#F09021', hover: '#D97D14', ink: '#102A3A' },
        teal: '#00A6A6',
        green: '#6DBE45',
        gold: '#FDB913',
        coral: '#E05252',
      },
      fontFamily: {
        sans: [
          '-apple-system',
          'BlinkMacSystemFont',
          '"Segoe UI Variable Text"',
          '"Segoe UI"',
          'Inter',
          'Roboto',
          'Helvetica',
          'Arial',
          'sans-serif',
        ],
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', '"Liberation Mono"', 'monospace'],
      },
      boxShadow: {
        card: '0 1px 2px rgb(16 42 58 / 0.06), 0 1px 3px rgb(16 42 58 / 0.04)',
        pop: '0 12px 32px rgb(8 17 24 / 0.22), 0 2px 6px rgb(8 17 24 / 0.12)',
      },
      keyframes: {
        'fade-in': { from: { opacity: '0' }, to: { opacity: '1' } },
        'slide-in-right': { from: { transform: 'translateX(100%)' }, to: { transform: 'translateX(0)' } },
        'slide-in-left': { from: { transform: 'translateX(-100%)' }, to: { transform: 'translateX(0)' } },
        'slide-up': { from: { transform: 'translateY(12px)', opacity: '0' }, to: { transform: 'translateY(0)', opacity: '1' } },
        indeterminate: { '0%': { transform: 'translateX(-100%)' }, '100%': { transform: 'translateX(350%)' } },
      },
      animation: {
        'fade-in': 'fade-in 150ms ease-out',
        'slide-in-right': 'slide-in-right 200ms cubic-bezier(0.2, 0.8, 0.2, 1)',
        'slide-in-left': 'slide-in-left 200ms cubic-bezier(0.2, 0.8, 0.2, 1)',
        'slide-up': 'slide-up 180ms ease-out',
        indeterminate: 'indeterminate 1.4s ease-in-out infinite',
      },
    },
  },
  plugins: [],
};
