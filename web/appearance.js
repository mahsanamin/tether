// Apply the browser preference before the first paint.
(() => {
  const media = matchMedia("(prefers-color-scheme: light)");
  const key = "tether-appearance";
  let mode = "system";
  try {
    const saved = localStorage.getItem(key);
    if (["light", "dark"].includes(saved)) mode = saved;
  } catch {}
  function apply() {
    const theme = mode === "system" ? (media.matches ? "light" : "dark") : mode;
    document.documentElement.dataset.theme = theme;
    for (const meta of document.querySelectorAll('meta[name="theme-color"]')) {
      meta.content = theme === "light" ? "#f7f8fa" : "#0f1115";
    }
  }
  apply();
  media.addEventListener("change", apply);
  document.addEventListener("DOMContentLoaded", () => {
    const picker = document.getElementById("appearance");
    picker.value = mode;
    picker.onchange = () => {
      mode = picker.value;
      try { localStorage.setItem(key, mode); } catch {}
      apply();
    };
    apply();
  });
})();
