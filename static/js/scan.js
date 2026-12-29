/* SystemJ · Customer Review Preview (no frameworks, zero external deps) */
(function () {
  "use strict";

  const cfgEl = document.getElementById("page-config");
  if (!cfgEl) return;
  const CFG = JSON.parse(cfgEl.textContent);

  const STORAGE_REQ = "systemj_req_id_v1";
  const STORAGE_DRAFT = "systemj_draft_v1";
  const STORAGE_LANG = "systemj_lang_v1";
  const STORAGE_EDITED = "systemj_edited_v1";

  const COPY = {
    en: {
      toggle: "বাংলা",
      heading: "Share your review",
      sub: "Edit freely to share your own experience before posting on Google.",
      label: "Editable review draft",
      placeholder: "Write your experience in your own words…",
      loading: "Preparing your editable starter…",
      copy: "Copy & Continue",
      copying: "Copying…",
      direct: "Open Google directly",
      continueGoogle: "Continue to Google",
      steps: "On Google: paste your words, choose your stars, and tap Post.",
      profile: "If the review box doesn’t open, view Google profile",
      empty:
        "All starter notes have been used. Write your own words here or open Google directly.",
      unavailable:
        "A starter could not be loaded right now. Write freely here or open Google directly.",
      copyFail:
        "Could not copy automatically. Your text is selected above — press & hold (or Ctrl+C / Cmd+C) to copy it, then tap Continue to Google below.",
    },
    bn: {
      toggle: "English",
      heading: "আপনার রিভিউ লিখুন",
      sub: "Google-এ পোস্ট করার আগে আপনার নিজের অভিজ্ঞতা অনুযায়ী লেখাটি পরিবর্তন করুন।",
      label: "সম্পাদনাযোগ্য রিভিউ খসড়া",
      placeholder: "আপনার নিজের ভাষায় অভিজ্ঞতা লিখুন…",
      loading: "আপনার জন্য একটি খসড়া আনা হচ্ছে…",
      copy: "কপি করে এগিয়ে যান",
      copying: "কপি হচ্ছে…",
      direct: "সরাসরি Google খুলুন",
      continueGoogle: "Google-এ এগিয়ে যান",
      steps: "Google-এ লেখাটি পেস্ট করুন, স্টার বেছে নিয়ে Post চাপুন।",
      profile: "রিভিউ বক্স না খুললে আমাদের Google প্রোফাইল দেখুন",
      empty:
        "সব খসড়া ব্যবহৃত হয়েছে। এখানে নিজের ভাষায় লিখুন অথবা সরাসরি Google খুলুন।",
      unavailable:
        "এই মুহূর্তে খসড়া আনা যায়নি। এখানে নিজের ভাষায় লিখুন অথবা সরাসরি Google খুলুন।",
      copyFail:
        "স্বয়ংক্রিয়ভাবে কপি হয়নি। ওপরের লেখাটি সিলেক্ট করা আছে — চাপ দিয়ে ধরে (বা Ctrl+C / Cmd+C) কপি করুন, তারপর নিচের বাটনে ট্যাপ করে Google খুলুন।",
    },
  };

  function el(id) {
    return document.getElementById(id);
  }

  function detectLang() {
    try {
      const saved = window.sessionStorage.getItem(STORAGE_LANG);
      if (saved === "en" || saved === "bn") return saved;
    } catch (_err) {
      // ignore
    }
    const langs = Array.isArray(navigator.languages) && navigator.languages.length
      ? navigator.languages
      : [navigator.language || ""];
    for (const l of langs) {
      if (typeof l === "string" && l.toLowerCase().startsWith("bn")) return "bn";
    }
    return "en";
  }

  function uuidV4() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    if (window.crypto && typeof window.crypto.getRandomValues === "function") {
      window.crypto.getRandomValues(bytes);
    } else {
      for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
    }
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }

  function getRequestId() {
    try {
      let id = window.sessionStorage.getItem(STORAGE_REQ);
      if (!id) {
        id = uuidV4();
        window.sessionStorage.setItem(STORAGE_REQ, id);
      }
      return id;
    } catch (_err) {
      return uuidV4();
    }
  }

  let lang = detectLang();
  let draftPair = null; // { id, en, bn }
  let editedText = null;
  let copyFailed = false;
  let noticeKind = ""; // "" | "empty" | "unavailable" | "copyFail"
  const reqId = getRequestId();

  function saveDraftState() {
    try {
      if (draftPair) {
        window.sessionStorage.setItem(STORAGE_DRAFT, JSON.stringify(draftPair));
      }
      if (editedText !== null) {
        window.sessionStorage.setItem(STORAGE_EDITED, editedText);
      } else {
        window.sessionStorage.removeItem(STORAGE_EDITED);
      }
      window.sessionStorage.setItem(STORAGE_LANG, lang);
    } catch (_err) {
      // ignore storage errors
    }
  }

  function loadCachedDraft() {
    try {
      const raw = window.sessionStorage.getItem(STORAGE_DRAFT);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (
          parsed &&
          (typeof parsed.text === "string" ||
            (typeof parsed.en === "string" && typeof parsed.bn === "string"))
        ) {
          draftPair = parsed;
        }
      }
      const savedEdit = window.sessionStorage.getItem(STORAGE_EDITED);
      if (typeof savedEdit === "string") {
        editedText = savedEdit;
      }
    } catch (_err) {
      // ignore
    }
  }

  function sendEvent(type) {
    try {
      fetch("/api/event", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: reqId, type, lang }),
        credentials: "same-origin",
        keepalive: true,
      }).catch(() => {});
    } catch (_err) {
      // non-blocking telemetry
    }
  }

  function updateDirectHref() {
    const direct = el("direct-link");
    if (!direct) return;
    const params = new URLSearchParams({ rid: reqId, lang });
    direct.setAttribute("href", `/go?${params.toString()}`);
  }

  function renderHeader() {
    const t = COPY[lang];
    document.documentElement.lang = lang;
    el("brand-name").textContent = CFG.business[lang];
    el("brand-branch").textContent = CFG.branch[lang];
    el("lang-toggle").textContent = t.toggle;
  }

  function renderActive() {
    const t = COPY[lang];
    const field = el("draft-text");
    const copyBtn = el("copy-btn");
    const banner = el("notice-banner");

    el("category-tag").textContent = CFG.category[lang];
    el("page-title").textContent = t.heading;
    el("page-sub").textContent = t.sub;
    el("draft-label").textContent = t.label;
    el("loading-text").textContent = t.loading;
    el("paste-steps").textContent = t.steps;
    el("profile-link").textContent = t.profile;
    el("direct-link").textContent = copyFailed ? t.continueGoogle : t.direct;
    field.placeholder = t.placeholder;
    copyBtn.textContent = t.copy;

    updateDirectHref();

    const defaultDraftText = draftPair
      ? (draftPair.en && draftPair.bn ? draftPair[lang] : (draftPair.text || draftPair.bn || draftPair.en || ""))
      : "";
    const valueToShow = editedText !== null ? editedText : defaultDraftText;
    if (field.value !== valueToShow) {
      field.value = valueToShow;
    }

    copyBtn.disabled = field.disabled || !field.value.trim();

    if (noticeKind && t[noticeKind]) {
      banner.hidden = false;
      banner.textContent = t[noticeKind];
      banner.classList.remove("is-info", "is-error");
      if (noticeKind === "empty") banner.classList.add("is-info");
      if (noticeKind === "copyFail") banner.classList.add("is-error");
    } else {
      banner.hidden = true;
      banner.textContent = "";
    }
  }

  function bindPaused() {
    renderHeader();
    el("lang-toggle").addEventListener("click", () => {
      lang = lang === "bn" ? "en" : "bn";
      saveDraftState();
      renderHeader();
    });
  }

  if (!CFG.active) {
    bindPaused();
    return;
  }

  async function initPreview() {
    loadCachedDraft();
    renderHeader();
    renderActive();

    const field = el("draft-text");
    const loadingRow = el("loading-row");

    if (draftPair) {
      field.disabled = false;
      loadingRow.hidden = true;
      renderActive();
      return;
    }

    try {
      const resp = await fetch("/api/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ id: reqId, lang }),
        credentials: "same-origin",
      });

      if (resp.status === 410) {
        window.location.reload();
        return;
      }
      if (!resp.ok) {
        noticeKind = "unavailable";
      } else {
        const data = await resp.json();
        if (data && data.empty) {
          noticeKind = "empty";
        } else if (
          data &&
          (typeof data.text === "string" ||
            (typeof data.en === "string" && typeof data.bn === "string"))
        ) {
          draftPair = {
            id: data.id,
            text: typeof data.text === "string" ? data.text : "",
            en: typeof data.en === "string" ? data.en : "",
            bn: typeof data.bn === "string" ? data.bn : "",
          };
          saveDraftState();
        } else {
          noticeKind = "unavailable";
        }
      }
    } catch (_err) {
      noticeKind = "unavailable";
    }

    field.disabled = false;
    loadingRow.hidden = true;
    renderActive();
  }

  el("lang-toggle").addEventListener("click", () => {
    lang = lang === "bn" ? "en" : "bn";
    // Preserve custom user edits; if unedited, switch starter seamlessly to the other language (same ID).
    if (draftPair && editedText === null) {
      copyFailed = false;
      if (noticeKind === "copyFail") noticeKind = "";
    }
    saveDraftState();
    sendEvent("lang_switch");
    renderHeader();
    renderActive();
  });

  el("draft-text").addEventListener("input", (event) => {
    const val = event.target.value;
    const baseText = draftPair
      ? (draftPair.en && draftPair.bn ? draftPair[lang] : (draftPair.text || draftPair.bn || draftPair.en || ""))
      : "";
    if (draftPair && val === baseText) {
      editedText = null;
    } else {
      editedText = val;
    }
    saveDraftState();
    el("copy-btn").disabled = !val.trim();
  });

  el("copy-btn").addEventListener("click", () => {
    const field = el("draft-text");
    const copyBtn = el("copy-btn");
    const text = field.value.trim();
    if (!text) return;

    const handleFail = () => {
      copyFailed = true;
      noticeKind = "copyFail";
      copyBtn.disabled = false;
      renderActive();
      field.focus();
      field.select();
      try {
        field.setSelectionRange(0, field.value.length);
      } catch (_rangeErr) {
        // ignore
      }
    };

    if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
      handleFail();
      return;
    }

    copyBtn.disabled = true;
    copyBtn.textContent = COPY[lang].copying;

    let promise;
    try {
      promise = navigator.clipboard.writeText(text);
    } catch (_syncErr) {
      handleFail();
      return;
    }

    promise.then(
      () => {
        copyFailed = false;
        sendEvent("copy_success");
        const params = new URLSearchParams({ rid: reqId, lang });
        window.location.assign(`/go?${params.toString()}`);
      },
      () => {
        handleFail();
      }
    );
  });

  window.addEventListener("pageshow", (event) => {
    if (event.persisted) window.location.reload();
  });

  initPreview();
})();
