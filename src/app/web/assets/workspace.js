(() => {
  const pages = {
    chat: { path: "/chat.html", port: "8001" },
    import: { path: "/import.html", port: "8002" },
  };
  const current = pages[document.body.dataset.workspacePage];
  if (!current) return;

  for (const anchor of document.querySelectorAll("a[data-workspace-link]")) {
    const target = pages[anchor.dataset.workspaceLink];
    if (!target) continue;
    const url = new URL(target.path, window.location.href);
    // The standard local launcher serves the two pages from separate ports.
    // A shared origin (for example a reverse proxy) already serves relative links.
    if (url.port === current.port) url.port = target.port;
    anchor.href = url.href;
  }
})();
