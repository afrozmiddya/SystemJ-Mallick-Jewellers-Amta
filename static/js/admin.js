/* SystemJ · Admin Dashboard Controller (CSP-strict, XSS-safe DOM rendering) */
(function () {
  "use strict";

  const cfgEl = document.getElementById("admin-config");
  if (!cfgEl) return;
  const CFG = JSON.parse(cfgEl.textContent);

  let data = CFG.initial;
  let currentFilter = "all";
  let searchQuery = "";
  let toastTimer = null;

  function el(id) {
    return document.getElementById(id);
  }

  const promoSearch = el("promo-search");
  if (promoSearch) {
    const messages = document.querySelectorAll(".promo-list article");
    promoSearch.addEventListener("input", () => {
      const term = promoSearch.value.trim().toLowerCase().normalize();
      let count = 0;
      for (const row of messages) {
        row.hidden = !row.textContent.toLowerCase().normalize().includes(term);
        if (!row.hidden) count++;
      }
      el("promo-count").textContent = count + " of " + messages.length + " messages";
    });
  }

  function showToast(msg) {
    const t = el("toast");
    t.textContent = msg;
    t.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      t.hidden = true;
    }, 2800);
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function renderPowerAndQr() {
    const active = Boolean(data.active);
    const hasUrl = Boolean(CFG.customer_url);

    const pill = el("status-pill");
    pill.classList.toggle("is-on", active);
    pill.classList.toggle("is-off", !active);
    el("status-text").textContent = active
      ? "ACTIVE · Accepting Scans"
      : "PAUSED · Closed to Customers";

    el("status-updated").textContent = data.updated_at
      ? `Last updated: ${formatTime(data.updated_at)} · Campaign: ${data.campaign_id}`
      : `Campaign: ${data.campaign_id}`;

    const btn = el("power-toggle-btn");
    btn.dataset.next = active ? "off" : "on";
    btn.textContent = active ? "Turn OFF System" : "Turn ON System";
    btn.classList.toggle("adm-btn-danger", active);
    btn.classList.toggle("adm-btn-primary", !active);

    const qrFrame = el("qr-frame");
    qrFrame.innerHTML = "";
    if (active && hasUrl) {
      const img = document.createElement("img");
      img.id = "qr-img";
      img.src = `/admin/qr.png?v=${encodeURIComponent(data.updated_at || "1")}`;
      img.alt = "Mallick Jewellers Customer Review QR";
      qrFrame.appendChild(img);
    } else {
      const ph = document.createElement("div");
      ph.className = "qr-placeholder";
      ph.textContent = hasUrl
        ? "Turn ON the system to display the printable QR code."
        : "Set PUBLIC_URL to a permanent HTTPS domain to generate the printable QR.";
      qrFrame.appendChild(ph);
    }

    el("download-png-btn").hidden = !(active && hasUrl);
    el("download-svg-btn").hidden = !(active && hasUrl);
    el("exhausted-banner").hidden = !data.exhausted;
  }

  function renderMetrics() {
    const s = data.stats;
    el("m-preview").textContent = String(s.preview_requests);
    el("m-issued").textContent = String(s.drafts_issued);
    el("m-remaining").textContent = String(s.remaining_drafts);
    el("m-total-hint").textContent = s.total_inventory ? `of ${s.total_inventory} total` : "Customers write their own reviews";
    el("m-copies").textContent = String(s.clipboard_success);
    el("m-redirects").textContent = String(s.redirects);

    const totalLang = s.lang_en + s.lang_bn;
    el("m-lang-total").textContent = String(totalLang);
    const enPct = totalLang > 0 ? Math.round((s.lang_en / totalLang) * 100) : 50;
    const bnPct = totalLang > 0 ? 100 - enPct : 50;
    el("lang-bar-en").style.width = `${totalLang > 0 ? enPct : 0}%`;
    el("lang-bar-bn").style.width = `${totalLang > 0 ? bnPct : 0}%`;
    el("lang-en-label").textContent = `EN: ${s.lang_en}`;
    el("lang-bn-label").textContent = `BN: ${s.lang_bn}`;
  }

  function renderInventory() {
    const tbody = el("inv-tbody");
    tbody.innerHTML = "";
    const q = searchQuery.trim().toLowerCase();

    const filtered = (data.inventory || []).filter((item) => {
      if (currentFilter === "available" && item.status !== "available") return false;
      if (currentFilter === "issued" && item.status !== "issued") return false;
      if (currentFilter === "custom" && item.source !== "custom") return false;
      if (q) {
        return (
          String(item.id).toLowerCase().includes(q) ||
          (item.text || "").toLowerCase().includes(q) ||
          (item.en || "").toLowerCase().includes(q) ||
          (item.bn || "").toLowerCase().includes(q)
        );
      }
      return true;
    });

    if (filtered.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.textContent = data.stats.total_inventory ? "No matching starter entries found." : "No starters configured. Customers can write in their own words.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const item of filtered) {
      const tr = document.createElement("tr");

      const tdId = document.createElement("td");
      tdId.className = "inv-id";
      tdId.textContent = item.id;
      tr.appendChild(tdId);

      const tdText = document.createElement("td");
      if (item.en && item.bn) {
        const enDiv = document.createElement("div");
        enDiv.textContent = item.en;
        const bnDiv = document.createElement("div");
        bnDiv.className = "inv-bn";
        bnDiv.textContent = item.bn;
        tdText.appendChild(enDiv);
        tdText.appendChild(bnDiv);
      } else {
        const txtDiv = document.createElement("div");
        txtDiv.textContent = item.text || item.bn || item.en || "";
        tdText.appendChild(txtDiv);
      }
      tr.appendChild(tdText);

      const tdStatus = document.createElement("td");
      const stBadge = document.createElement("span");
      stBadge.className = `badge ${item.status === "available" ? "badge-available" : "badge-issued"}`;
      stBadge.textContent = item.status === "available" ? "Available" : (item.status === "issued" ? "Issued" : "Duplicate");
      tdStatus.appendChild(stBadge);
      if (item.entry_lang === "en" || item.entry_lang === "bn") {
        const langBadge = document.createElement("span");
        langBadge.className = "badge badge-custom";
        langBadge.textContent = item.entry_lang.toUpperCase();
        tdStatus.appendChild(langBadge);
      }
      if (item.source === "custom") {
        const srcBadge = document.createElement("span");
        srcBadge.className = "badge badge-custom";
        srcBadge.textContent = "Custom";
        tdStatus.appendChild(srcBadge);
      }
      tr.appendChild(tdStatus);

      const tdAct = document.createElement("td");
      if (item.source === "custom" && item.status !== "issued") {
        const del = document.createElement("button");
        del.type = "button";
        del.className = "adm-btn adm-btn-danger adm-btn-sm";
        del.textContent = "Delete";
        del.addEventListener("click", () => deleteStarter(item.id));
        tdAct.appendChild(del);
      } else {
        tdAct.textContent = "—";
      }
      tr.appendChild(tdAct);

      tbody.appendChild(tr);
    }
  }

  function renderActivity() {
    const list = el("activity-list");
    list.innerHTML = "";
    const items = data.activity || [];
    if (items.length === 0) {
      const li = document.createElement("li");
      li.className = "activity-item";
      li.textContent = "No activity recorded yet.";
      list.appendChild(li);
      return;
    }

    const labels = {
      system_on: "System turned ON",
      system_off: "System turned OFF",
      draft_issued: "Draft issued",
      copy_success: "Clipboard copy succeeded",
      redirect: "Google redirect",
      lang_switch: "Language switched",
      inventory_exhausted: "Inventory exhausted",
      starter_added: "Starter added",
      starter_removed: "Starter removed",
      admin_logout: "Admin signed out",
    };

    for (const ev of items) {
      const li = document.createElement("li");
      li.className = "activity-item";

      const left = document.createElement("div");
      const title = document.createElement("div");
      title.className = "activity-detail";
      title.textContent = labels[ev.event] || ev.event;
      const meta = document.createElement("div");
      meta.className = "activity-ts";
      meta.textContent = [ev.detail, ev.lang ? ev.lang.toUpperCase() : ""].filter(Boolean).join(" · ");
      left.appendChild(title);
      left.appendChild(meta);

      const right = document.createElement("span");
      right.className = "activity-ts";
      right.textContent = formatTime(ev.ts);

      li.appendChild(left);
      li.appendChild(right);
      list.appendChild(li);
    }
  }

  function renderAll() {
    renderPowerAndQr();
    renderMetrics();
    renderInventory();
    renderActivity();
  }

  async function refreshDashboard(notify = false) {
    try {
      const resp = await fetch("/admin/api/dashboard", { credentials: "same-origin" });
      if (resp.status === 401) {
        window.location.assign("/admin/login");
        return;
      }
      if (!resp.ok) throw new Error("refresh failed");
      data = await resp.json();
      renderAll();
      if (notify) showToast("Dashboard updated.");
    } catch (_err) {
      if (notify) showToast("Could not refresh right now.");
    }
  }

  async function togglePower() {
    const btn = el("power-toggle-btn");
    const next = btn.dataset.next;
    btn.disabled = true;
    try {
      const resp = await fetch("/admin/api/power", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": CFG.csrf,
        },
        body: JSON.stringify({ power: next }),
        credentials: "same-origin",
      });
      if (resp.status === 401) {
        window.location.assign("/admin/login");
        return;
      }
      if (!resp.ok) throw new Error("power failed");
      await refreshDashboard(false);
      showToast(next === "on" ? "System is now ACTIVE." : "System is now PAUSED.");
    } catch (_err) {
      showToast("Failed to update system status.");
    } finally {
      btn.disabled = false;
    }
  }

  async function deleteStarter(entryId) {
    try {
      const resp = await fetch(`/admin/api/starters/${encodeURIComponent(entryId)}`, {
        method: "DELETE",
        headers: { "X-CSRF-Token": CFG.csrf },
        credentials: "same-origin",
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(body.message || "Could not delete entry.");
        return;
      }
      await refreshDashboard(false);
      showToast(`Removed starter ${entryId}.`);
    } catch (_err) {
      showToast("Delete request failed.");
    }
  }

  el("power-toggle-btn").addEventListener("click", togglePower);
  el("refresh-btn").addEventListener("click", () => refreshDashboard(true));

  el("copy-url-btn").addEventListener("click", () => {
    const url = CFG.customer_url;
    if (!url) return;
    const input = el("customer-url-input");
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(url).then(
        () => showToast("Customer URL copied."),
        () => {
          input.select();
          showToast("Select and copy the URL manually.");
        }
      );
    } else {
      input.select();
      showToast("Select and copy the URL manually.");
    }
  });

  el("add-starter-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const msg = el("add-msg");
    msg.textContent = "";
    msg.classList.remove("is-ok", "is-err");

    const en = el("new-en").value.trim();
    const bn = el("new-bn").value.trim();
    const id = el("new-id").value.trim();

    try {
      const resp = await fetch("/admin/api/starters", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": CFG.csrf,
        },
        body: JSON.stringify({ id, en, bn }),
        credentials: "same-origin",
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        msg.textContent = body.message || "Could not add starter.";
        msg.classList.add("is-err");
        return;
      }
      el("new-en").value = "";
      el("new-bn").value = "";
      el("new-id").value = "";
      msg.textContent = `Added ${body.entry.id}.`;
      msg.classList.add("is-ok");
      await refreshDashboard(false);
    } catch (_err) {
      msg.textContent = "Network error while adding starter.";
      msg.classList.add("is-err");
    }
  });

  for (const pill of document.querySelectorAll(".filter-pill")) {
    pill.addEventListener("click", () => {
      currentFilter = pill.dataset.filter || "all";
      for (const p of document.querySelectorAll(".filter-pill")) {
        p.classList.toggle("is-active", p === pill);
      }
      renderInventory();
    });
  }

  el("inv-search").addEventListener("input", (event) => {
    searchQuery = event.target.value;
    renderInventory();
  });

  renderAll();
})();
