// Light, dark or the system's, applied before the first paint (the CSP allows no inline script).
// The choice is this browser's own: a phone and a laptop may want different ones.
const THEME_CANVAS = { light: "#E9E9EC", dark: "#07071A" };

function applyTheme(choice) {
  const root = document.documentElement;
  if (choice === "light" || choice === "dark") root.dataset.theme = choice;
  else delete root.dataset.theme;
  // The browser's own chrome follows the page: both theme-color tags name the chosen canvas,
  // or each its own scheme's when the system decides.
  document.querySelectorAll('meta[name="theme-color"]').forEach((meta) => {
    meta.content = THEME_CANVAS[root.dataset.theme] ?? THEME_CANVAS[meta.media.includes("dark") ? "dark" : "light"];
  });
}

applyTheme(localStorage.getItem("beacon-theme"));
