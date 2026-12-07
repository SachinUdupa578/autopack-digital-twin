/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        // Product colors
        'p1': '#ef4444',    // Red
        'p2': '#eab308',    // Yellow
        'p3': '#3b82f6',    // Blue
        'p4': '#22c55e',    // Green
        // Status colors
        'status-ok': '#22c55e',
        'status-warn': '#f59e0b',
        'status-error': '#ef4444',
      }
    }
  },
  plugins: []
}
