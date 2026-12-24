import { useLayoutEffect, useState } from "react";
import { Moon, Sun } from "@phosphor-icons/react";

const themeKey = "paperdex.color-theme";

function initialTheme() {
  try {
    const saved = localStorage.getItem(themeKey);
    if (saved === "dark" || saved === "light") return saved;
  } catch {
    // Browser storage is optional.
  }
  return "light";
}

export default function ThemeToggle() {
  const [theme, setTheme] = useState(initialTheme);
  const dark = theme === "dark";

  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  function toggleTheme() {
    const nextTheme = dark ? "light" : "dark";
    setTheme(nextTheme);
    try {
      localStorage.setItem(themeKey, nextTheme);
    } catch {
      // Keep the current session usable when persistence is blocked.
    }
  }

  return (
    <button className="theme-toggle" type="button" role="switch" aria-checked={dark}
      aria-label="Dark mode" title={dark ? "Switch to light mode" : "Switch to dark mode"} onClick={toggleTheme}>
      {dark ? <Moon size={18} aria-hidden="true" /> : <Sun size={18} aria-hidden="true" />}
      <span>Dark mode</span>
    </button>
  );
}
