(function () {
  "use strict";

  const root = document.getElementById("pdfAnnotatorRoot");
  if (!root) return;

  const config = {
    viewerMode: root.dataset.viewerMode || "pdf",
    pdfUrl: root.dataset.pdfUrl,
    annotationsApiUrl: root.dataset.annotationsApiUrl,
    annotationDetailBaseUrl: root.dataset.annotationDetailBaseUrl,
    canCreateInternal: root.dataset.canCreateInternal === "true",
    canPin: root.dataset.canPin === "true",
    csrfToken: root.dataset.csrfToken,
  };

  const viewportEl = document.getElementById("pdfScrollViewport");
  const pagesContainer = document.getElementById("pdfPagesContainer");
  const loadingStateEl = document.getElementById("pdfLoadingState");
  const fallbackFrameWrap = document.getElementById("pdfFallbackWrap");

  const prevPageBtn = document.getElementById("pdfPrevPage");
  const nextPageBtn = document.getElementById("pdfNextPage");
  const pageInput = document.getElementById("pdfPageInput");
  const pageCountEl = document.getElementById("pdfPageCount");
  const zoomOutBtn = document.getElementById("pdfZoomOut");
  const zoomInBtn = document.getElementById("pdfZoomIn");
  const zoomLabelEl = document.getElementById("pdfZoomLabel");
  const autoHighlightBtn = document.getElementById("pdfAutoHighlightBtn");
  const pinModeBtn = document.getElementById("pdfPinModeBtn");
  const viewerShell = root.querySelector(".pdf-viewer-shell");

  const popoverEl = document.getElementById("pdfAnnotPopover");
  const popoverQuoteEl = document.getElementById("pdfPopoverQuote");
  const popoverCommentEl = document.getElementById("pdfPopoverComment");
  const popoverInternalWrap = document.getElementById("pdfPopoverInternalWrap");
  const popoverInternalEl = document.getElementById("pdfPopoverInternal");
  const popoverSaveBtn = document.getElementById("pdfPopoverSaveBtn");
  const popoverCancelBtn = document.getElementById("pdfPopoverCancelBtn");
  const popoverErrorEl = document.getElementById("pdfPopoverError");

  const sidebarListEl = document.getElementById("pdfAnnotationsList");
  const sidebarTabCountEl = document.getElementById("pdfAnnotationsTabCount");

  let pdfDoc = null;
  let currentScale = 1.2;
  let currentPage = 1;
  let totalPages = 0;
  let annotations = [];
  let activeAnnotationId = null;
  let renderGeneration = 0;
  let pendingDraft = null;
  let pageObserver = null;
  let autoHighlight = false;
  let pinMode = false;
  let activeColor = "yellow";

  function clamp(val, min, max) {
    return Math.max(min, Math.min(max, val));
  }

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str == null ? "" : String(str);
    return div.innerHTML;
  }

  function getCookie(name) {
    const match = document.cookie.match(new RegExp("(^|;\\s*)" + name + "=([^;]*)"));
    return match ? decodeURIComponent(match[2]) : "";
  }

  async function apiFetch(url, options) {
    const opts = Object.assign({ credentials: "same-origin" }, options || {});
    const liveCsrf = getCookie("csrftoken") || config.csrfToken;
    opts.headers = Object.assign(
      { "Content-Type": "application/json", "X-CSRFToken": liveCsrf },
      opts.headers || {}
    );
    const resp = await fetch(url, opts);
    let data = {};
    try {
      data = await resp.json();
    } catch (_) {
      data = {};
    }
    if (!resp.ok) throw new Error(data.error || "Request failed");
    return data;
  }

  function mergeLineRects(rects) {
    if (!rects.length) return [];
    const sorted = rects.slice().sort(function (a, b) {
      return Math.abs(a.y - b.y) > 0.005 ? a.y - b.y : a.x - b.x;
    });
    const merged = [Object.assign({}, sorted[0])];
    for (let i = 1; i < sorted.length; i++) {
      const curr = sorted[i];
      const prev = merged[merged.length - 1];
      const minH = Math.min(prev.h, curr.h);
      const maxH = Math.max(prev.h, curr.h);
      const sameLine =
        Math.abs(curr.y - prev.y) < minH * 0.45 &&
        maxH < minH * 1.65;
      if (sameLine && curr.x <= prev.x + prev.w + 0.01) {
        const right = Math.max(prev.x + prev.w, curr.x + curr.w);
        const top = Math.min(prev.y, curr.y);
        const bottom = Math.max(prev.y + prev.h, curr.y + curr.h);
        prev.x = Math.min(prev.x, curr.x);
        prev.y = top;
        prev.w = right - prev.x;
        prev.h = bottom - top;
      } else {
        merged.push(Object.assign({}, curr));
      }
    }
    return merged.map(function (r) {
      return {
        x: Number(r.x.toFixed(5)),
        y: Number(r.y.toFixed(5)),
        w: Number(r.w.toFixed(5)),
        h: Number(r.h.toFixed(5)),
      };
    });
  }

  // Walk leaf text nodes inside the Range so highlights hug exact words without grabbing whole blocks
  function extractPreciseRects(range, pageWrap) {
    const pageRect = pageWrap.getBoundingClientRect();
    const normRects = [];
    const rootNode =
      range.commonAncestorContainer.nodeType === 3
        ? range.commonAncestorContainer.parentNode
        : range.commonAncestorContainer;

    const textNodes = [];
    if (range.startContainer === range.endContainer && range.startContainer.nodeType === 3) {
      textNodes.push(range.startContainer);
    } else if (rootNode) {
      const walker = document.createTreeWalker(rootNode, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        if (!pageWrap.contains(node)) continue;
        if (!node.nodeValue || !node.nodeValue.trim()) continue;
        try {
          if (range.intersectsNode(node)) textNodes.push(node);
        } catch (_) {
          // skip detached node
        }
      }
    }

    textNodes.forEach(function (node) {
      const len = node.nodeValue.length;
      const start = node === range.startContainer ? clamp(range.startOffset, 0, len) : 0;
      const end = node === range.endContainer ? clamp(range.endOffset, 0, len) : len;
      if (end <= start) return;
      if (!node.nodeValue.slice(start, end).trim()) return;

      const sub = document.createRange();
      sub.setStart(node, start);
      sub.setEnd(node, end);

      Array.from(sub.getClientRects()).forEach(function (r) {
        if (r.width < 2 || r.height < 2) return;
        if (r.right < pageRect.left || r.left > pageRect.right) return;
        if (r.bottom < pageRect.top || r.top > pageRect.bottom) return;
        const x = clamp((r.left - pageRect.left) / pageRect.width, 0, 1);
        const y = clamp((r.top - pageRect.top) / pageRect.height, 0, 1);
        const w = clamp(r.width / pageRect.width, 0, 1 - x);
        const h = clamp(r.height / pageRect.height, 0, 1 - y);
        // Ignore oversized container rects (>10% of page height)
        if (w > 0.002 && h > 0.002 && h < 0.1) {
          normRects.push({ x: x, y: y, w: w, h: h });
        }
      });
    });

    return mergeLineRects(normRects);
  }

  async function initPdfViewer() {
    if (config.viewerMode === "docx-html") {
      totalPages = 1;
      currentPage = 1;
      if (loadingStateEl) loadingStateEl.style.display = "none";
      await loadAnnotations();
      return;
    }

    if (typeof window.pdfjsLib === "undefined") {
      showFallback();
      await loadAnnotations();
      return;
    }

    window.pdfjsLib.GlobalWorkerOptions.workerSrc =
      "https://cdn.jsdelivr.net/npm/pdfjs-dist@3.11.174/build/pdf.worker.min.js";

    // Fetch and show all highlighted & pinned comments immediately without waiting for every PDF page to render
    const annotationsReady = loadAnnotations();

    try {
      pdfDoc = await window.pdfjsLib.getDocument({ url: config.pdfUrl, withCredentials: true }).promise;
      totalPages = pdfDoc.numPages;
      pageCountEl.textContent = "/ " + totalPages;
      pageInput.max = String(totalPages);
      pageInput.value = "1";

      const page1 = await pdfDoc.getPage(1);
      const baseVp = page1.getViewport({ scale: 1 });
      currentScale = clamp((viewportEl.clientWidth - 36) / baseVp.width, 0.65, 1.85);
      zoomLabelEl.textContent = Math.round(currentScale * 100) + "%";

      loadingStateEl.style.display = "none";
      await Promise.all([annotationsReady, renderAllPages()]);
      renderAllPageAnnotations();
    } catch (err) {
      console.error("PDF load error:", err);
      showFallback();
      await annotationsReady;
    }
  }

  function showFallback() {
    loadingStateEl.style.display = "none";
    pagesContainer.style.display = "none";
    fallbackFrameWrap.style.display = "block";
  }

  async function renderAllPages() {
    if (!pdfDoc) return;
    const gen = ++renderGeneration;
    pagesContainer.innerHTML = "";
    if (pageObserver) pageObserver.disconnect();

    const dpr = Math.min(window.devicePixelRatio || 1, 2);

    for (let pageNum = 1; pageNum <= totalPages; pageNum++) {
      if (gen !== renderGeneration) return;
      const page = await pdfDoc.getPage(pageNum);
      if (gen !== renderGeneration) return;
      const viewport = page.getViewport({ scale: currentScale });

      const wrap = document.createElement("div");
      wrap.className = "pdf-page-wrap";
      wrap.dataset.pageNumber = String(pageNum);
      wrap.style.width = viewport.width + "px";
      wrap.style.height = viewport.height + "px";

      const canvas = document.createElement("canvas");
      canvas.className = "pdf-page-canvas";
      canvas.width = Math.floor(viewport.width * dpr);
      canvas.height = Math.floor(viewport.height * dpr);
      canvas.style.width = viewport.width + "px";
      canvas.style.height = viewport.height + "px";

      const annotLayer = document.createElement("div");
      annotLayer.className = "pdf-annotation-layer";

      const textLayer = document.createElement("div");
      textLayer.className = "textLayer";
      textLayer.style.setProperty("--scale-factor", String(currentScale));

      const pinLayer = document.createElement("div");
      pinLayer.className = "pdf-pin-layer";

      wrap.appendChild(canvas);
      wrap.appendChild(annotLayer);
      wrap.appendChild(textLayer);
      wrap.appendChild(pinLayer);
      pagesContainer.appendChild(wrap);

      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      await page.render({ canvasContext: ctx, viewport: viewport }).promise;
      if (gen !== renderGeneration) return;

      try {
        const textContent = await page.getTextContent();
        if (gen !== renderGeneration) return;
        const task = window.pdfjsLib.renderTextLayer({
          textContentSource: textContent,
          container: textLayer,
          viewport: viewport,
          textDivs: [],
        });
        if (task && task.promise) await task.promise;
      } catch (_) {
        // Non-selectable/scanned page
      }

      renderPageAnnotations(pageNum);
    }

    if ("IntersectionObserver" in window) {
      pageObserver = new IntersectionObserver(
        function (entries) {
          entries.forEach(function (entry) {
            if (entry.isIntersecting && entry.intersectionRatio >= 0.4) {
              const p = parseInt(entry.target.dataset.pageNumber, 10);
              if (!isNaN(p)) {
                currentPage = p;
                pageInput.value = String(p);
              }
            }
          });
        },
        { root: viewportEl, threshold: 0.4 }
      );
      pagesContainer.querySelectorAll(".pdf-page-wrap").forEach(function (el) {
        pageObserver.observe(el);
      });
    }
  }

  function scrollToPage(pageNum) {
    const p = clamp(pageNum, 1, totalPages || 1);
    const wrap = pagesContainer.querySelector('.pdf-page-wrap[data-page-number="' + p + '"]');
    if (wrap) {
      wrap.scrollIntoView({ behavior: "smooth", block: "start" });
      currentPage = p;
      pageInput.value = String(p);
    }
  }

  async function loadAnnotations() {
    try {
      const data = await apiFetch(config.annotationsApiUrl, { method: "GET" });
      annotations = data.annotations || [];
      renderAllPageAnnotations();
      renderSidebar();
    } catch (err) {
      console.error("Failed to load highlights:", err);
    }
  }

  function renderAllPageAnnotations() {
    pagesContainer.querySelectorAll(".pdf-page-wrap").forEach(function (wrap) {
      renderPageAnnotations(parseInt(wrap.dataset.pageNumber, 10));
    });
  }

  function findTextLayerRects(wrap, quoteText) {
    if (!quoteText) return [];
    const textLayer = wrap.querySelector(".textLayer");
    if (!textLayer) return [];
    const normQuery = quoteText.replace(/\s+/g, " ").trim().toLowerCase();
    if (normQuery.length < 3) return [];

    const spans = Array.from(textLayer.querySelectorAll("span")).filter(function (s) {
      return s.textContent && s.textContent.trim().length > 0;
    });
    if (!spans.length) return [];

    let full = "";
    const meta = [];
    spans.forEach(function (span) {
      const part = span.textContent.replace(/\s+/g, " ");
      if (full.length > 0 && !full.endsWith(" ") && !part.startsWith(" ")) {
        full += " ";
      }
      const start = full.length;
      full += part;
      meta.push({ span: span, start: start, end: full.length });
    });

    const fullLower = full.toLowerCase();
    let idx = fullLower.indexOf(normQuery);
    let matchLen = normQuery.length;
    if (idx === -1 && normQuery.length > 30) {
      const prefix = normQuery.slice(0, 30);
      idx = fullLower.indexOf(prefix);
      matchLen = prefix.length;
    }
    if (idx === -1) return [];

    const matchEnd = idx + matchLen;
    const wrapRect = wrap.getBoundingClientRect();
    if (!wrapRect.width || !wrapRect.height) return [];

    const rects = [];
    meta.forEach(function (m) {
      if (m.end <= idx || m.start >= matchEnd) return;
      const r = m.span.getBoundingClientRect();
      if (r.width < 1 || r.height < 1) return;
      rects.push({
        x: clamp((r.left - wrapRect.left) / wrapRect.width, 0, 1),
        y: clamp((r.top - wrapRect.top) / wrapRect.height, 0, 1),
        w: clamp(r.width / wrapRect.width, 0, 1),
        h: clamp(r.height / wrapRect.height, 0, 1),
      });
    });
    return rects;
  }

  function renderPageAnnotations(pageNum) {
    const wrap = pagesContainer.querySelector('.pdf-page-wrap[data-page-number="' + pageNum + '"]');
    if (!wrap) return;
    const annotLayer = wrap.querySelector(".pdf-annotation-layer");
    let pinLayer = wrap.querySelector(".pdf-pin-layer");
    if (!pinLayer) {
      pinLayer = document.createElement("div");
      pinLayer.className = "pdf-pin-layer";
      wrap.appendChild(pinLayer);
    }
    if (!annotLayer) return;
    annotLayer.innerHTML = "";
    pinLayer.innerHTML = "";

    annotations
      .filter(function (a) {
        return a.page_number === pageNum;
      })
      .forEach(function (ann) {
        const idxNum = annotations.indexOf(ann) + 1;
        if (ann.annotation_type === "pin") {
          const pt = (ann.rects && ann.rects[0]) || { x: 0.5, y: 0.5 };
          const pin = document.createElement("button");
          pin.type = "button";
          pin.className =
            "pdf-pin-marker color-" +
            ann.color +
            (ann.id === activeAnnotationId ? " is-active" : "") +
            (ann.is_resolved ? " is-resolved" : "");
          pin.style.left = pt.x * 100 + "%";
          pin.style.top = pt.y * 100 + "%";
          pin.textContent = String(idxNum);
          pin.title = ann.author_label + ": " + (ann.body || "Pinned comment");
          pin.addEventListener("click", function (ev) {
            ev.stopPropagation();
            selectAnnotation(ann.id, { scrollPdf: false, scrollSidebar: true });
          });
          pinLayer.appendChild(pin);
          return;
        }

        let rectsToDraw = ann.rects && ann.rects.length ? ann.rects : [];
        if (!rectsToDraw.length && ann.is_imported_from_previous_review && ann.selected_text) {
          rectsToDraw = findTextLayerRects(wrap, ann.selected_text);
          ann._computedRects = rectsToDraw;
        }

        rectsToDraw.forEach(function (r) {
          const div = document.createElement("div");
          div.className =
            "pdf-hl-rect color-" +
            ann.color +
            (ann.id === activeAnnotationId ? " is-active" : "") +
            (ann.is_resolved ? " is-resolved" : "");
          div.style.left = r.x * 100 + "%";
          div.style.top = r.y * 100 + "%";
          div.style.width = Math.max(r.w * 100, 1.2) + "%";
          div.style.height = Math.max(r.h * 100, 1.2) + "%";
          annotLayer.appendChild(div);
        });
      });
  }

  function selectAnnotation(annId, opts) {
    const options = Object.assign({ scrollPdf: true, scrollSidebar: true }, opts || {});
    activeAnnotationId = annId;
    renderAllPageAnnotations();
    renderSidebar();

    const ann = annotations.find(function (a) {
      return a.id === annId;
    });
    if (!ann) return;

    if (options.scrollPdf) {
      const wrap = pagesContainer.querySelector('.pdf-page-wrap[data-page-number="' + ann.page_number + '"]');
      if (wrap) {
        const firstRect =
          (ann.rects && ann.rects[0]) || (ann._computedRects && ann._computedRects[0]) || { y: 0 };
        viewportEl.scrollTo({
          top: Math.max(0, wrap.offsetTop + firstRect.y * wrap.offsetHeight - 100),
          behavior: "smooth",
        });
        currentPage = ann.page_number;
        pageInput.value = String(ann.page_number);
      }
    }

    if (options.scrollSidebar) {
      const tabBtn = document.querySelector('[data-bs-target="#tab-comments"]');
      if (tabBtn && window.bootstrap && window.bootstrap.Tab) {
        window.bootstrap.Tab.getOrCreateInstance(tabBtn).show();
      }
      const card = sidebarListEl.querySelector('.annot-card[data-annotation-id="' + annId + '"]');
      if (card) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  // Selection -> Popover
  function closePopover() {
    popoverEl.classList.remove("open");
    popoverErrorEl.textContent = "";
    pendingDraft = null;
  }

  function openPopoverAt(clientX, clientY, draft) {
    pendingDraft = draft;
    const isPin = draft.annotationType === "pin";

    if (isPin) {
      popoverQuoteEl.style.display = "block";
      popoverQuoteEl.textContent = "Pinned comment on Page " + draft.pageNumber;
      popoverCommentEl.placeholder = "Write a comment for this spot and press Enter...";
      popoverSaveBtn.textContent = "Post Comment";
    } else {
      popoverQuoteEl.style.display = "-webkit-box";
      popoverQuoteEl.textContent = "“" + draft.selectedText + "”";
      popoverCommentEl.placeholder = "Add a comment (optional) and press Enter...";
      popoverSaveBtn.textContent = "Highlight";
    }

    popoverCommentEl.value = "";
    popoverErrorEl.textContent = "";
    if (popoverInternalEl) popoverInternalEl.checked = false;
    if (popoverInternalWrap) {
      popoverInternalWrap.style.display = config.canCreateInternal ? "block" : "none";
    }
    popoverEl.querySelectorAll(".color-swatch-btn").forEach(function (btn) {
      btn.classList.toggle("selected", btn.dataset.color === draft.color);
    });

    popoverEl.classList.add("open");
    const popW = popoverEl.offsetWidth || 290;
    const popH = popoverEl.offsetHeight || 190;
    const left = clamp(clientX - popW / 2, 12, window.innerWidth - popW - 12);
    let top = clientY - popH - 12;
    if (top < 12) top = Math.min(window.innerHeight - popH - 12, clientY + 14);
    popoverEl.style.left = left + "px";
    popoverEl.style.top = top + "px";
    if (window.innerWidth >= 576) {
      setTimeout(function () {
        popoverCommentEl.focus();
      }, 20);
    }
  }

  function handleTextSelection() {
    if (pinMode) return;
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) return;

    const range = sel.getRangeAt(0);
    const startEl =
      range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
    const pageWrap = startEl ? startEl.closest(".pdf-page-wrap") : null;
    if (!pageWrap || !pagesContainer.contains(pageWrap)) return;

    const selectedText = sel.toString().replace(/\s+/g, " ").trim();
    if (selectedText.length < 2) return;

    const merged = extractPreciseRects(range, pageWrap);
    if (!merged.length) return;

    const draft = {
      annotationType: "highlight",
      pageNumber: parseInt(pageWrap.dataset.pageNumber, 10),
      rects: merged,
      selectedText: selectedText,
      color: activeColor,
    };

    if (autoHighlight) {
      pendingDraft = draft;
      popoverCommentEl.value = "";
      if (popoverInternalEl) popoverInternalEl.checked = false;
      saveDraft();
      return;
    }

    const bound = range.getBoundingClientRect();
    openPopoverAt(bound.left + bound.width / 2, bound.top, draft);
  }

  document.addEventListener("mouseup", function (ev) {
    if (pinMode || popoverEl.contains(ev.target)) return;
    setTimeout(handleTextSelection, 15);
  });
  pagesContainer.addEventListener("touchend", function () {
    if (!pinMode) setTimeout(handleTextSelection, 220);
  });
  let touchSelTimer = null;
  document.addEventListener("selectionchange", function () {
    if (pinMode || window.innerWidth >= 992) return;
    clearTimeout(touchSelTimer);
    touchSelTimer = setTimeout(function () {
      if (!popoverEl.classList.contains("open")) {
        handleTextSelection();
      }
    }, 350);
  });

  function setPinMode(enabled) {
    pinMode = enabled && config.canPin;
    if (pinMode && autoHighlight) {
      autoHighlight = false;
      if (autoHighlightBtn) {
        autoHighlightBtn.textContent = "Auto-Highlight: Off";
        autoHighlightBtn.classList.remove("btn-warning");
        autoHighlightBtn.classList.add("btn-outline-warning");
      }
      if (viewerShell) viewerShell.classList.remove("auto-highlight-on");
    }
    if (viewerShell) viewerShell.classList.toggle("pin-mode-on", pinMode);
    if (pinModeBtn) {
      pinModeBtn.textContent = pinMode ? "Pin Comment: On" : "Pin Comment";
      pinModeBtn.classList.toggle("btn-dark", pinMode);
      pinModeBtn.classList.toggle("btn-outline-dark", !pinMode);
    }
  }

  if (autoHighlightBtn) {
    autoHighlightBtn.addEventListener("click", function () {
      if (pinMode) setPinMode(false);
      autoHighlight = !autoHighlight;
      autoHighlightBtn.textContent = autoHighlight ? "Auto-Highlight: On" : "Auto-Highlight: Off";
      autoHighlightBtn.classList.toggle("btn-warning", autoHighlight);
      autoHighlightBtn.classList.toggle("btn-outline-warning", !autoHighlight);
      if (viewerShell) viewerShell.classList.toggle("auto-highlight-on", autoHighlight);
    });
  }

  if (pinModeBtn && config.canPin) {
    pinModeBtn.addEventListener("click", function () {
      setPinMode(!pinMode);
    });
  }

  // Silently capture the nearest text phrase around a Pin Comment click for accurate DOCX export anchoring
  function findNearestTextSnippet(pageWrap, clientX, clientY) {
    const candidates = pageWrap.querySelectorAll(
      ".textLayer span, .doc-html-body p, .doc-html-body li, .doc-html-body td, .doc-html-body th, .doc-html-body h1, .doc-html-body h2, .doc-html-body h3, .doc-html-body h4, .doc-html-body blockquote"
    );
    let bestEl = null;
    let bestDist = Infinity;
    let bestRect = null;

    candidates.forEach(function (el) {
      const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (txt.length < 2) return;
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) return;
      const dx = clientX < r.left ? r.left - clientX : clientX > r.right ? clientX - r.right : 0;
      const dy = clientY < r.top ? r.top - clientY : clientY > r.bottom ? clientY - r.bottom : 0;
      const dist = Math.hypot(dx, dy);
      if (dist < bestDist) {
        bestDist = dist;
        bestEl = el;
        bestRect = r;
      }
    });

    if (!bestEl || bestDist > 160) return "";

    // For PDF.js spans (often split per phrase/word), gather nearby spans on the same visual line
    if (bestEl.matches(".textLayer span") && bestRect) {
      const linePieces = [];
      pageWrap.querySelectorAll(".textLayer span").forEach(function (sp) {
        const txt = (sp.textContent || "").replace(/\s+/g, " ").trim();
        if (!txt) return;
        const r = sp.getBoundingClientRect();
        if (Math.abs(r.top - bestRect.top) < Math.max(bestRect.height, 10) * 0.9) {
          linePieces.push({ left: r.left, text: txt });
        }
      });
      linePieces.sort(function (a, b) {
        return a.left - b.left;
      });
      return linePieces
        .map(function (p) {
          return p.text;
        })
        .join(" ")
        .trim()
        .slice(0, 200);
    }

    return (bestEl.textContent || "").replace(/\s+/g, " ").trim().slice(0, 200);
  }

  // Click on page: either drop a Pin Comment (Pin Mode) or jump to clicked highlight
  pagesContainer.addEventListener("click", function (ev) {
    const pageWrap = ev.target.closest(".pdf-page-wrap");
    if (!pageWrap) return;

    const pageNumber = parseInt(pageWrap.dataset.pageNumber, 10);
    const pageRect = pageWrap.getBoundingClientRect();
    const normX = clamp((ev.clientX - pageRect.left) / pageRect.width, 0.02, 0.98);
    const normY = clamp((ev.clientY - pageRect.top) / pageRect.height, 0.02, 0.98);

    if (pinMode && config.canPin) {
      const nearestText = findNearestTextSnippet(pageWrap, ev.clientX, ev.clientY);
      openPopoverAt(ev.clientX, ev.clientY, {
        annotationType: "pin",
        pageNumber: pageNumber,
        rects: [{ x: Number(normX.toFixed(5)), y: Number(normY.toFixed(5)), w: 0, h: 0 }],
        selectedText: nearestText,
        color: activeColor,
      });
      return;
    }

    const sel = window.getSelection();
    if (sel && !sel.isCollapsed) return;

    const hit = annotations.find(function (ann) {
      return (
        ann.page_number === pageNumber &&
        ann.annotation_type !== "pin" &&
        (ann.rects || []).some(function (r) {
          return normX >= r.x && normX <= r.x + r.w && normY >= r.y && normY <= r.y + r.h;
        })
      );
    });
    if (hit) selectAnnotation(hit.id, { scrollPdf: false, scrollSidebar: true });
  });

  popoverEl.querySelectorAll(".color-swatch-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      activeColor = btn.dataset.color;
      if (pendingDraft) pendingDraft.color = activeColor;
      popoverEl.querySelectorAll(".color-swatch-btn").forEach(function (b) {
        b.classList.toggle("selected", b === btn);
      });
    });
  });

  async function saveDraft() {
    if (!pendingDraft) return;
    const isPin = pendingDraft.annotationType === "pin";
    const body = popoverCommentEl.value.trim();
    if (isPin && !body) {
      popoverErrorEl.textContent = "Please write a comment for this spot.";
      popoverCommentEl.focus();
      return;
    }
    popoverSaveBtn.disabled = true;
    popoverErrorEl.textContent = "";
    try {
      const data = await apiFetch(config.annotationsApiUrl, {
        method: "POST",
        body: JSON.stringify({
          annotation_type: pendingDraft.annotationType || "highlight",
          color: pendingDraft.color,
          page_number: pendingDraft.pageNumber,
          rects: pendingDraft.rects,
          selected_text: pendingDraft.selectedText,
          body: body,
          is_internal: config.canCreateInternal && popoverInternalEl ? popoverInternalEl.checked : false,
        }),
      });
      annotations.push(data.annotation);
      annotations.sort(function (a, b) {
        return a.page_number !== b.page_number ? a.page_number - b.page_number : a.id - b.id;
      });
      const sel = window.getSelection();
      if (sel) sel.removeAllRanges();
      closePopover();
      selectAnnotation(data.annotation.id, { scrollPdf: false, scrollSidebar: true });
    } catch (err) {
      popoverErrorEl.textContent = err.message || "Could not save annotation.";
    } finally {
      popoverSaveBtn.disabled = false;
    }
  }

  popoverSaveBtn.addEventListener("click", saveDraft);
  popoverCancelBtn.addEventListener("click", closePopover);
  popoverCommentEl.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") {
      ev.preventDefault();
      saveDraft();
    }
  });

  // Sidebar rendering (Highlighted Comments first, then Pinned Comments)
  function buildAnnotationCard(ann) {
    const card = document.createElement("div");
    card.className =
      "annot-card color-" +
      ann.color +
      (ann.id === activeAnnotationId ? " is-active" : "") +
      (ann.is_resolved ? " is-resolved" : "") +
      (ann.is_internal ? " is-internal" : "");
    card.dataset.annotationId = String(ann.id);

    const quote =
      ann.selected_text && ann.selected_text.length > 160
        ? ann.selected_text.slice(0, 157) + "..."
        : ann.selected_text;

    const repliesHtml =
      ann.replies && ann.replies.length
        ? '<div class="annot-reply-list">' +
          ann.replies
            .map(function (r) {
              return (
                '<div class="annot-reply-item">' +
                '<div class="d-flex justify-content-between">' +
                '<strong style="font-size:0.73rem;">' + escapeHtml(r.author_label) + "</strong>" +
                '<span class="text-muted" style="font-size:0.68rem;">' + escapeHtml(r.created_at) + "</span>" +
                "</div>" +
                "<div>" + escapeHtml(r.body).replace(/\n/g, "<br>") + "</div>" +
                "</div>"
              );
            })
            .join("") +
          "</div>"
        : "";

    card.innerHTML =
      '<div class="d-flex justify-content-between align-items-start gap-1 mb-1 flex-wrap">' +
      '  <div class="d-flex flex-wrap align-items-center gap-1">' +
      '    <span class="fw-semibold small">' +
      (ann.annotation_type === "pin" ? '<span class="badge rounded-pill text-bg-dark me-1" style="font-size:0.65rem;">#' + (annotations.indexOf(ann) + 1) + "</span>" : "") +
      escapeHtml(ann.author_label) +
      "</span>" +
      (ann.is_imported_from_previous_review
        ? '<span class="badge text-bg-info-subtle text-info-emphasis border border-info-subtle" style="font-size:0.65rem;">Extracted from previous review</span>'
        : "") +
      "  </div>" +
      '  <div class="d-flex gap-1">' +
      '    <span class="badge text-bg-light border" style="font-size:0.68rem;">p. ' + ann.page_number + "</span>" +
      (ann.is_internal ? '<span class="badge text-bg-warning" style="font-size:0.68rem;">Faculty</span>' : "") +
      (ann.is_resolved ? '<span class="badge text-bg-success" style="font-size:0.68rem;">Resolved</span>' : "") +
      "  </div>" +
      "</div>" +
      (quote ? '<div class="annot-quote">&ldquo;' + escapeHtml(quote) + "&rdquo;</div>" : "") +
      (ann.body
        ? '<div class="small mb-1">' + escapeHtml(ann.body).replace(/\n/g, "<br>") + "</div>"
        : "") +
      '<div class="d-flex justify-content-between align-items-center mt-1">' +
      '  <span class="text-muted" style="font-size:0.7rem;">' + escapeHtml(ann.created_at) + "</span>" +
      '  <div class="d-flex gap-1">' +
      '    <button type="button" class="btn btn-link btn-sm p-0 px-1 text-decoration-none" data-action="reply" style="font-size:0.74rem;">Reply</button>' +
      '    <button type="button" class="btn btn-link btn-sm p-0 px-1 text-decoration-none ' +
      (ann.is_resolved ? "text-secondary" : "text-success") +
      '" data-action="resolve" style="font-size:0.74rem;">' +
      (ann.is_resolved ? "Reopen" : "Resolve") + "</button>" +
      (ann.can_delete
        ? '<button type="button" class="btn btn-link btn-sm p-0 px-1 text-decoration-none text-danger" data-action="delete" style="font-size:0.74rem;">Delete</button>'
        : "") +
      "  </div>" +
      "</div>" +
      repliesHtml +
      '<div class="annot-inline-form mt-2" style="display:none;"></div>';

    card.addEventListener("click", function (ev) {
      if (ev.target.closest("button") || ev.target.closest("textarea") || ev.target.closest("form")) return;
      selectAnnotation(ann.id, { scrollPdf: true, scrollSidebar: false });
    });

    card.querySelectorAll("[data-action]").forEach(function (btn) {
      btn.addEventListener("click", async function (ev) {
        ev.stopPropagation();
        const action = btn.dataset.action;
        const detailUrl = config.annotationDetailBaseUrl + ann.id + "/";
        if (action === "resolve") {
          const data = await apiFetch(detailUrl, {
            method: "PATCH",
            body: JSON.stringify({ is_resolved: !ann.is_resolved }),
          });
          replaceAnnotation(data.annotation);
        } else if (action === "delete") {
          if (!window.confirm("Delete this highlight?")) return;
          await apiFetch(detailUrl, { method: "DELETE" });
          annotations = annotations.filter(function (a) {
            return a.id !== ann.id;
          });
          renderAllPageAnnotations();
          renderSidebar();
        } else if (action === "reply") {
          showReplyForm(card, ann);
        }
      });
    });

    return card;
  }

  function renderSidebar() {
    if (sidebarTabCountEl) sidebarTabCountEl.textContent = String(annotations.length);

    if (!annotations.length) {
      sidebarListEl.innerHTML =
        '<p class="text-muted small text-center py-3 mb-0 border rounded bg-light">' +
        "Select any text in the document to highlight and add a comment.</p>";
      return;
    }

    const highlighted = annotations.filter(function (a) {
      return a.annotation_type !== "pin";
    });
    const pinned = annotations.filter(function (a) {
      return a.annotation_type === "pin";
    });

    sidebarListEl.innerHTML = "";

    if (highlighted.length) {
      const hHeading = document.createElement("div");
      hHeading.className = "text-muted fw-semibold";
      hHeading.style.fontSize = "0.72rem";
      hHeading.textContent = "Highlighted (" + highlighted.length + ")";
      sidebarListEl.appendChild(hHeading);
      highlighted.forEach(function (ann) {
        sidebarListEl.appendChild(buildAnnotationCard(ann));
      });
    }

    if (pinned.length) {
      const pHeading = document.createElement("div");
      pHeading.className = "text-muted fw-semibold" + (highlighted.length ? " mt-2 pt-1 border-top" : "");
      pHeading.style.fontSize = "0.72rem";
      pHeading.textContent = "Pinned (" + pinned.length + ")";
      sidebarListEl.appendChild(pHeading);
      pinned.forEach(function (ann) {
        sidebarListEl.appendChild(buildAnnotationCard(ann));
      });
    }
  }

  function replyDraftKey(annId) {
    return "setubandha_reply_draft_" + annId;
  }

  function showReplyForm(card, ann) {
    const slot = card.querySelector(".annot-inline-form");
    if (!slot) return;
    slot.style.display = "block";
    slot.innerHTML =
      '<form class="d-flex flex-column gap-1">' +
      '  <textarea class="form-control form-control-sm" rows="2" placeholder="Write a reply..." required></textarea>' +
      '  <div class="d-flex justify-content-end gap-1">' +
      '    <button type="button" class="btn btn-outline-secondary btn-sm py-0 px-2">Cancel</button>' +
      '    <button type="submit" class="btn btn-primary btn-sm py-0 px-2">Reply</button>' +
      "  </div>" +
      "</form>";
    const ta = slot.querySelector("textarea");
    try {
      const savedDraft = localStorage.getItem(replyDraftKey(ann.id));
      if (savedDraft) ta.value = savedDraft;
    } catch (_) {}
    ta.addEventListener("input", function () {
      try {
        if (ta.value.trim()) localStorage.setItem(replyDraftKey(ann.id), ta.value);
        else localStorage.removeItem(replyDraftKey(ann.id));
      } catch (_) {}
    });
    ta.focus();
    slot.querySelector("button[type=button]").addEventListener("click", function () {
      try {
        localStorage.removeItem(replyDraftKey(ann.id));
      } catch (_) {}
      slot.style.display = "none";
      slot.innerHTML = "";
    });
    slot.querySelector("form").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const body = ta.value.trim();
      if (!body) return;
      const data = await apiFetch(config.annotationDetailBaseUrl + ann.id + "/replies/", {
        method: "POST",
        body: JSON.stringify({ body: body }),
      });
      try {
        localStorage.removeItem(replyDraftKey(ann.id));
      } catch (_) {}
      replaceAnnotation(data.annotation);
    });
  }

  function replaceAnnotation(updated) {
    const idx = annotations.findIndex(function (a) {
      return a.id === updated.id;
    });
    if (idx >= 0) annotations[idx] = updated;
    renderAllPageAnnotations();
    renderSidebar();
  }

  // Minimal toolbar listeners (present in PDF mode)
  if (prevPageBtn) {
    prevPageBtn.addEventListener("click", function () {
      scrollToPage(currentPage - 1);
    });
  }
  if (nextPageBtn) {
    nextPageBtn.addEventListener("click", function () {
      scrollToPage(currentPage + 1);
    });
  }
  if (pageInput) {
    pageInput.addEventListener("change", function () {
      const p = parseInt(pageInput.value, 10);
      if (!isNaN(p)) scrollToPage(p);
    });
  }
  if (zoomOutBtn) {
    zoomOutBtn.addEventListener("click", function () {
      currentScale = clamp(currentScale - 0.15, 0.6, 2.2);
      if (zoomLabelEl) zoomLabelEl.textContent = Math.round(currentScale * 100) + "%";
      renderAllPages();
    });
  }
  if (zoomInBtn) {
    zoomInBtn.addEventListener("click", function () {
      currentScale = clamp(currentScale + 0.15, 0.6, 2.2);
      if (zoomLabelEl) zoomLabelEl.textContent = Math.round(currentScale * 100) + "%";
      renderAllPages();
    });
  }

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") {
      if (popoverEl.classList.contains("open")) closePopover();
      else if (pinMode) setPinMode(false);
    }
  });
  document.addEventListener("mousedown", function (ev) {
    if (popoverEl.classList.contains("open") && !popoverEl.contains(ev.target) && !pagesContainer.contains(ev.target)) {
      closePopover();
    }
  });

  initPdfViewer();
})();
