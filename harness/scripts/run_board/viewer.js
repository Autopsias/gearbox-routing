/* Shared graceful in-page slide-over drawer for Run Board (plans, documents, COS brief, visuals & videos). */
(function () {
  "use strict";
  var backdrop = null, lastFocus = null, activeExternal = null;

  function el(tag, cls, text, kids) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text !== null && text !== undefined) { node.textContent = text; }
    (kids || []).forEach(function (k) { if (k) { node.append(k); } });
    return node;
  }

  function close() {
    if (!backdrop) { return; }
    var target = backdrop;
    backdrop = null;
    activeExternal = null;
    target.classList.remove("open");
    document.body.style.overflow = "";
    setTimeout(function () { target.remove(); }, 180);
    if (lastFocus && typeof lastFocus.focus === "function") {
      lastFocus.focus({ preventScroll: true });
    }
    lastFocus = null;
  }

  function onKey(e) {
    if (e.key === "Escape" && backdrop) {
      e.preventDefault();
      close();
    }
  }
  document.addEventListener("keydown", onKey);

  function renderMarkdown(text) {
    var wrap = el("article", "drawer-doc");
    if (window.message && typeof window.message.blocks === "function") {
      window.message.blocks(text).forEach(function (node) { wrap.append(node); });
      return wrap;
    }
    var pre = el("pre", "", text);
    wrap.append(pre);
    return wrap;
  }

  function open(opts) {
    if (backdrop) { backdrop.remove(); backdrop = null; }
    lastFocus = document.activeElement;
    activeExternal = opts.onExternal || null;

    var title = el("h2", "drawer-title", opts.title || "Preview");
    title.id = "viewer-drawer-title";
    var kind = el("span", "drawer-kind", opts.kindLabel || "Preview");
    var meta = el("div", "drawer-meta", null, [kind, title]);

    var expandBtn = el("button", "drawer-btn", "Expand");
    expandBtn.type = "button";
    expandBtn.setAttribute("aria-pressed", "false");

    var extBtn = null;
    if (activeExternal) {
      extBtn = el("button", "drawer-btn", opts.externalLabel || "Open externally");
      extBtn.type = "button";
      extBtn.addEventListener("click", function () {
        extBtn.disabled = true;
        Promise.resolve(activeExternal()).finally(function () { extBtn.disabled = false; });
      });
    }

    var closeBtn = el("button", "drawer-btn drawer-close", "\u00d7");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Close preview");
    closeBtn.addEventListener("click", close);

    var actions = el("div", "drawer-actions", null, [extBtn, expandBtn, closeBtn]);
    var head = el("header", "drawer-head", null, [meta, actions]);
    var body = el("div", "drawer-body");
    var drawer = el("section", "drawer", null, [head, body]);
    drawer.setAttribute("role", "dialog");
    drawer.setAttribute("aria-modal", "true");
    drawer.setAttribute("aria-labelledby", title.id);

    expandBtn.addEventListener("click", function () {
      var wide = drawer.classList.toggle("wide");
      expandBtn.textContent = wide ? "Compact" : "Expand";
      expandBtn.setAttribute("aria-pressed", String(wide));
    });

    backdrop = el("div", "drawer-backdrop", null, [drawer]);
    backdrop.addEventListener("click", function (e) { if (e.target === backdrop) { close(); } });
    document.body.append(backdrop);
    document.body.style.overflow = "hidden";
    requestAnimationFrame(function () { if (backdrop) { backdrop.classList.add("open"); } });
    closeBtn.focus({ preventScroll: true });

    var media = opts.media || "iframe";
    if (media === "image") {
      var img = document.createElement("img");
      img.src = opts.url;
      img.alt = opts.title || "Image preview";
      body.append(el("div", "drawer-media", null, [img]));
    } else if (media === "video") {
      var video = document.createElement("video");
      video.src = opts.url;
      video.controls = true;
      video.playsInline = true;
      body.append(el("div", "drawer-media", null, [video]));
    } else if (media === "markdown") {
      body.append(el("p", "drawer-state", "Loading document\u2026"));
      fetch(opts.url, { cache: "no-store" })
        .then(function (r) {
          if (!r.ok) { throw new Error("Could not load this document (" + r.status + ")."); }
          return r.text();
        })
        .then(function (text) {
          body.replaceChildren(renderMarkdown(text));
        })
        .catch(function (err) {
          body.replaceChildren(el("p", "drawer-state bad", err.message));
        });
    } else if (media === "pdf") {
      var obj = document.createElement("object");
      obj.className = "drawer-frame";
      obj.type = "application/pdf";
      obj.data = opts.url;
      obj.setAttribute("aria-label", opts.title || "PDF preview");
      obj.append(el("p", "drawer-state", "PDF preview is unavailable in this browser. Use Open externally."));
      body.append(obj);
    } else {
      var frame = document.createElement("iframe");
      frame.className = "drawer-frame";
      frame.setAttribute("sandbox", opts.sandbox === "" ? "" : "allow-scripts");
      frame.title = opts.title || "Document preview";
      frame.src = opts.url;
      body.append(frame);
    }
  }

  window.viewer = { open: open, close: close };
})();
