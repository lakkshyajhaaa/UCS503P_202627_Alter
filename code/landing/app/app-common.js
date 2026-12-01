(function () {
  const TOKEN_KEY = "alter_access_token";
  // Remove legacy Phase 0 mock auth flag if present
  try { localStorage.removeItem("alter_signed_in"); } catch (e) {}

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getToken() {
    try { return localStorage.getItem(TOKEN_KEY) || ""; } catch (e) { return ""; }
  }

  function setToken(tok) {
    try {
      if (tok) localStorage.setItem(TOKEN_KEY, tok);
      else localStorage.removeItem(TOKEN_KEY);
    } catch (e) {}
  }

  function showGlobalBanner(type, message) {
    const main = document.querySelector("main.app-content") || document.body;
    let banner = document.getElementById("alter-global-banner");
    if (!banner) {
      banner = document.createElement("div");
      banner.id = "alter-global-banner";
      banner.setAttribute("role", "alert");
      banner.style.cssText =
        "padding:10px 14px;border-radius:8px;margin-bottom:16px;font-size:13px;display:flex;justify-content:space-between;align-items:center;gap:12px;";
      main.insertBefore(banner, main.firstChild);
    }
    if (type === "error") {
      banner.style.background = "rgba(248,113,113,0.14)";
      banner.style.border = "1px solid rgba(248,113,113,0.4)";
      banner.style.color = "#fca5a5";
    } else if (type === "warn") {
      banner.style.background = "rgba(245,158,11,0.14)";
      banner.style.border = "1px solid rgba(245,158,11,0.4)";
      banner.style.color = "#fcd34d";
    } else {
      banner.style.background = "rgba(16,185,129,0.14)";
      banner.style.border = "1px solid rgba(16,185,129,0.4)";
      banner.style.color = "#6ee7b7";
    }
    banner.innerHTML = `<span>${esc(message)}</span>`;
    if (type === "error") {
      const link = document.createElement("a");
      link.href = `/auth/sign-in/index.html?next=${encodeURIComponent(window.location.pathname)}`;
      link.textContent = "Sign In";
      link.style.cssText = "color:#fff;text-decoration:underline;white-space:nowrap;font-weight:600;";
      banner.appendChild(link);
    }
  }

  async function apiFetch(path, options) {
    const opts = Object.assign({}, options || {});
    const headers = Object.assign({}, opts.headers || {});
    const token = getToken();
    if (token && !headers["Authorization"]) {
      headers["Authorization"] = `Bearer ${token}`;
    }
    if (opts.body && typeof opts.body === "string" && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    opts.headers = headers;
    opts.credentials = "same-origin";

    const url = path.startsWith("/api") ? path : `/api${path.startsWith("/") ? "" : "/"}${path}`;
    const res = await fetch(url, opts);
    if (res.status === 401 && token) {
      setToken("");
      showGlobalBanner("error", "Your session expired or is invalid. Please sign in again.");
      refreshSidebarSession(null);
    }
    return res;
  }

  async function logout(redirectToSignIn) {
    try {
      await fetch("/api/logout", {
        method: "POST",
        headers: getToken() ? { Authorization: `Bearer ${getToken()}` } : {},
      });
    } catch (e) {}
    setToken("");
    refreshSidebarSession(null);
    if (redirectToSignIn) {
      window.location.href = "/auth/sign-in/index.html";
    }
  }

  const NAV_GROUPS = [
    {
      title: "Engine",
      links: [
        ["/app/overview/index.html", "Overview"],
        ["/app/decisions/simulate-decision/index.html", "Simulate Decision"],
        ["/app/decisions/past-predictions/index.html", "Past Predictions"],
        ["/app/decisions/prediction-accuracy/index.html", "ML Evaluation"],
        ["/app/ask-twin/index.html", "Ask Alter"],
      ],
    },
    {
      title: "Routine & Goals",
      links: [
        ["/app/adaptive-routine/todays-plan/index.html", "Today's Plan"],
        ["/app/adaptive-routine/recommendations/index.html", "Recommendations"],
        ["/app/adaptive-routine/schedule/index.html", "Schedule & Reminders"],
        ["/app/goals/active-goals/index.html", "Goals"],
        ["/app/goals/create-goal/index.html", "Create Goal"],
        ["/app/adaptive-routine/habits/index.html", "Habits & Distractions"],
        ["/app/adaptive-routine/distractions/index.html", "Risk Windows"],
      ],
    },
    {
      title: "Memory & Graph",
      links: [
        ["/app/memory/all-memories/index.html", "Search & All Memories"],
        ["/app/memory/recent/index.html", "Recent Memories"],
        ["/app/memory/semantic/index.html", "Semantic"],
        ["/app/memory/episodic/index.html", "Episodic"],
        ["/app/memory/behavioral/index.html", "Behavioral"],
        ["/app/memory/add-memory/index.html", "Add Memory"],
        ["/app/knowledge/knowledge-graph/index.html", "Knowledge Graph"],
        ["/app/knowledge/connections/index.html", "Connections"],
        ["/app/knowledge/topics/index.html", "Topics"],
        ["/app/timeline/index.html", "Timeline"],
      ],
    },
    {
      title: "Insights & Twin",
      links: [
        ["/app/my-twin/identity/index.html", "Twin Identity"],
        ["/app/my-twin/personality/index.html", "Twin Personality"],
        ["/app/my-twin/preferences/index.html", "Twin Preferences"],
        ["/app/my-twin/goals/index.html", "Twin Goals"],
        ["/app/my-twin/interests/index.html", "Twin Interests"],
        ["/app/insights/preferences/index.html", "Learned Preferences"],
        ["/app/insights/behavioral-patterns/index.html", "Behavioral Patterns"],
        ["/app/insights/productivity/index.html", "Productivity"],
        ["/app/insights/trends/index.html", "Behavioral Trends"],
        ["/app/insights/changes-over-time/index.html", "Changes Over Time"],
      ],
    },
    {
      title: "System",
      links: [
        ["/app/settings/account/index.html", "Account & Calendar"],
        ["/app/settings/profile/index.html", "Settings & Privacy"],
        ["/app/settings/memory-controls/index.html", "Memory Controls"],
        ["/app/settings/privacy/index.html", "Privacy & Isolation"],
        ["/app/settings/ai-preferences/index.html", "AI & Model Scope"],
        ["/app/settings/data/index.html", "Data Export & Reset"],
        ["/index.html", "Back to Site"],
      ],
    },
  ];

  function buildSidebar() {
    const aside = document.querySelector("aside.sidebar");
    if (!aside) return;
    const currentPath = window.location.pathname;
    const groupsHtml = NAV_GROUPS.map((g) => {
      const linksHtml = g.links
        .map(([href, label]) => {
          const isActive =
            currentPath === href ||
            currentPath.replace(/index\.html$/, "") === href.replace(/index\.html$/, "");
          return `<a href="${href}" class="sidebar-link${isActive ? " active" : ""}">${esc(label)}</a>`;
        })
        .join("");
      return `<div class="sidebar-nav-group"><div class="sidebar-nav-title">${esc(g.title)}</div>${linksHtml}</div>`;
    }).join("");

    aside.innerHTML = `
      <div class="sidebar-mobile-header">
        <div class="sidebar-logo">ALTER APP</div>
        <button id="alter-sidebar-toggle" type="button" class="sidebar-toggle-btn" aria-expanded="false">Menu</button>
      </div>
      <div class="sidebar-logo">ALTER APP</div>
      <div id="alter-session-card" style="padding:10px 12px;margin-bottom:14px;border-radius:8px;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.08);font-size:12px;">
        <div style="color:#a1a1aa;">Checking session...</div>
      </div>
      <nav class="sidebar-nav">${groupsHtml}</nav>
    `;

    const toggleBtn = document.getElementById("alter-sidebar-toggle");
    if (toggleBtn) {
      toggleBtn.addEventListener("click", () => {
        const isOpen = aside.classList.toggle("sidebar-open");
        toggleBtn.setAttribute("aria-expanded", String(isOpen));
        toggleBtn.textContent = isOpen ? "Close" : "Menu";
      });
    }
    aside.querySelectorAll(".sidebar-link").forEach((lnk) => {
      lnk.addEventListener("click", () => {
        aside.classList.remove("sidebar-open");
        if (toggleBtn) {
          toggleBtn.setAttribute("aria-expanded", "false");
          toggleBtn.textContent = "Menu";
        }
      });
    });
  }

  function refreshSidebarSession(me) {
    const card = document.getElementById("alter-session-card");
    if (!card) return;
    if (me && me.email) {
      const adminPill = me.is_admin
        ? `<span style="display:inline-block;margin-left:4px;padding:1px 6px;border-radius:999px;font-size:10px;background:rgba(99,102,241,0.22);color:#c7d2fe;">Admin</span>`
        : "";
      card.innerHTML = `
        <div style="color:#6ee7b7;font-weight:600;margin-bottom:4px;">Signed In${adminPill}</div>
        <div style="color:#e4e4e7;word-break:break-all;margin-bottom:8px;">${esc(me.email)}</div>
        <button id="alter-nav-logout-btn" type="button" class="app-btn app-btn-secondary" style="width:100%;padding:5px 8px;font-size:11px;">Sign Out</button>
      `;
      const btn = document.getElementById("alter-nav-logout-btn");
      if (btn) btn.addEventListener("click", () => logout(true));
    } else {
      card.innerHTML = `
        <div style="color:#fcd34d;font-weight:600;margin-bottom:6px;">Guest View (Shared Baseline)</div>
        <div style="display:flex;gap:6px;">
          <a href="/auth/sign-in/index.html?next=${encodeURIComponent(window.location.pathname)}" class="app-btn" style="flex:1;text-align:center;padding:5px 8px;font-size:11px;text-decoration:none;">Sign In</a>
          <a href="/auth/sign-up/index.html" class="app-btn app-btn-secondary" style="flex:1;text-align:center;padding:5px 8px;font-size:11px;text-decoration:none;">Sign Up</a>
        </div>
      `;
    }
  }

  async function refreshSession() {
    const token = getToken();
    if (!token) {
      refreshSidebarSession(null);
      window.alterCurrentUser = null;
      return null;
    }
    try {
      const res = await fetch("/api/me", {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!res.ok) {
        setToken("");
        window.alterCurrentUser = null;
        refreshSidebarSession(null);
        return null;
      }
      const me = await res.json();
      window.alterCurrentUser = me;
      refreshSidebarSession(me);
      return me;
    } catch (e) {
      refreshSidebarSession(null);
      return null;
    }
  }

  async function initSession() {
    buildSidebar();
    return refreshSession();
  }

  window.AlterApp = {
    esc,
    getToken,
    setToken,
    apiFetch,
    logout,
    refreshSession,
    showBanner: showGlobalBanner,
    ready: initSession(),
  };
})();
