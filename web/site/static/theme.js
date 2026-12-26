(() => {
  "use strict";
  const root = document.documentElement;
  root.classList.add("js");
  try {
    if (localStorage.getItem("ac-theme") === "light") root.dataset.theme = "light";
  } catch {
  }
})();
