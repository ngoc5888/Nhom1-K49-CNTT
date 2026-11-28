/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./app/templates/**/*.html",
    "./app/static/js/**/*.js",
    "./app/services/**/*.py"
  ],
  theme: {
    extend: {
      colors: {
        navy: {
          800: "#1e293b",
          900: "#0f172a",
          950: "#090d16"
        },
        pink: {
          500: "#ec4899",
          600: "#db2777"
        },
        purple: {
          600: "#7c3aed",
          700: "#6d28d9"
        }
      }
    }
  },
  plugins: []
};
