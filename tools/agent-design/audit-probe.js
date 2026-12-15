/* 63-rule rendered DOM physics, template-cliche, token-lock, backdrop-contrast, and RGBA
 * depth-plate integrity detector. Evaluated inside the rendered page via agent-do browse.
 * Space-indented only: zero raw tab characters, zero backticks, and zero bash-expandable
 * dollar identifiers so agent-browse build_eval_cmd heredoc transport is lossless. */
async function runDesignAuditProbe(config = {}) {
  await document.fonts.ready;
  await new Promise(requestAnimationFrame);

  const CLICHE_RULE_IDS = [
    "ai-color-palette",
    "gradient-text",
    "dark-glow",
    "radial-halo",
    "radial-spotlight-glow",
    "icon-tile-stack",
    "pulsing-dot",
    "blinking-cursor",
    "marquee",
    "cream-palette",
    "italic-word-in-h1",
    "hero-eyebrow-chip",
    "kicker-above-heading",
    "nested-cards",
    "static-card-grid",
    "numbered-section-labels",
    "thin-border-wide-shadow",
    "repeating-stripes-gradient",
    "dot-grid-background",
    "side-tab",
    "border-accent-on-rounded",
    "overused-font",
    "flat-type-hierarchy",
    "monotonous-spacing",
    "bounce-easing",
    "transition-all",
    "motion-duration-bounds",
    "scroll-fade-spam",
    "emoji-as-icon",
  ];

  const QUALITY_RULE_IDS = [
    "design-system-color",
    "design-system-font",
    "design-system-radius",
    "design-system-font-size",
    "horizontal-overflow",
    "clipped-overflow-container",
    "text-occlusion",
    "first-viewport-column-overflow",
    "hero-fold-visibility",
    "max-container-uncapped",
    "edge-flush-cards",
    "body-text-viewport-edge",
    "tap-target-undersized",
    "unstable-100vh",
    "straggler",
    "mid-phrase-wrap",
    "unbalanced-heading",
    "line-length",
    "tight-leading",
    "skipped-heading",
    "heading-rhythm",
    "justified-text",
    "tiny-text",
    "all-caps-body",
    "extreme-negative-tracking",
    "duplicate-sentences",
    "low-contrast",
    "backdrop-contrast",
    "broken-image",
    "gray-placeholder-box",
    "uncredited-external-media",
    "content-hidden-at-rest",
    "depth-stage-seam-or-crop",
    "foreground-plate-text-occlusion",
  ];

  const TOTAL_RULES = CLICHE_RULE_IDS.length + QUALITY_RULE_IDS.length;
  // Diagnostic CSS snippet preview cap: keeps JSON defect payloads compact without truncating CSS function names.
  const DIAGNOSTIC_PREVIEW_CHARS = 80;
  const pixel = 1 / (window.devicePixelRatio || 1);
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const norm = (s) =>
    String(s || "")
      .replace(/\s+/gu, " ")
      .trim();
  const clamp01 = (v) => Math.max(0, Math.min(1, v));

  const rectObj = (r) => ({
    x: Math.round(r.x * 100) / 100,
    y: Math.round(r.y * 100) / 100,
    width: Math.round(r.width * 100) / 100,
    height: Math.round(r.height * 100) / 100,
    left: Math.round(r.left * 100) / 100,
    right: Math.round(r.right * 100) / 100,
    top: Math.round(r.top * 100) / 100,
    bottom: Math.round(r.bottom * 100) / 100,
  });

  const IGNORED_SELECTOR = [
    "script",
    "style",
    "noscript",
    "template",
    "head",
    "svg defs",
    "svg title",
    "svg desc",
    "[data-agent-do-ignore]",
    "agent-do-canvas",
    "next-route-announcer",
    "[data-nextjs-toast]",
    "[id^='__next-build']",
  ].join(",");

  const hostParent = (node) => {
    if (!node) return null;
    if (node.parentElement) return node.parentElement;
    const root = node.getRootNode && node.getRootNode();
    return root && root.host ? root.host : null;
  };

  const isIgnored = (el) => {
    for (let cur = el; cur; cur = hostParent(cur)) {
      if (cur.nodeType === 1 && cur.matches && cur.matches(IGNORED_SELECTOR)) {
        return true;
      }
    }
    return false;
  };

  const isDisplayed = (el) => {
    for (let cur = el; cur; cur = hostParent(cur)) {
      if (cur.nodeType !== 1) continue;
      if (cur.hidden) return false;
      const st = getComputedStyle(cur);
      if (st.display === "none") return false;
      if (cur.matches && cur.matches("details:not([open])")) {
        const summary = [...cur.children].find(
          (c) => c.localName === "summary",
        );
        if (!summary || !summary.contains(el)) return false;
      }
    }
    return true;
  };

  const isVisible = (el) => {
    if (!isDisplayed(el)) return false;
    for (let cur = el; cur; cur = hostParent(cur)) {
      if (cur.nodeType !== 1) continue;
      const st = getComputedStyle(cur);
      if (
        st.visibility === "hidden" ||
        st.visibility === "collapse" ||
        Number(st.opacity) === 0
      ) {
        return false;
      }
    }
    return true;
  };

  const isSrOnly = (el, st) => {
    const r = el.getBoundingClientRect();
    if (
      r.width <= 2 &&
      r.height <= 2 &&
      (st.overflow === "hidden" || st.clip !== "auto" || st.clipPath !== "none")
    ) {
      return true;
    }
    const cls = typeof el.className === "string" ? el.className : "";
    return /\b(sr-only|visually-hidden)\b/i.test(cls);
  };

  const selectorFor = (el) => {
    if (!el || el.nodeType !== 1) return "body";
    if (el === document.documentElement) return "html";
    if (el === document.body) return "body";
    if (el.id) return "#" + CSS.escape(el.id);
    const parts = [];
    let cur = el;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      const tag = cur.localName || "div";
      const parent = cur.parentElement;
      if (!parent) {
        const root = cur.getRootNode && cur.getRootNode();
        parts.unshift(tag);
        if (root && root.host) {
          cur = root.host;
          continue;
        }
        break;
      }
      const sameTag = [...parent.children].filter((c) => c.localName === tag);
      if (sameTag.length > 1) {
        parts.unshift(tag + ":nth-of-type(" + (sameTag.indexOf(cur) + 1) + ")");
      } else {
        parts.unshift(tag);
      }
      if (parent.id) {
        parts.unshift("#" + CSS.escape(parent.id));
        return parts.join(" > ");
      }
      cur = parent;
    }
    return ["body", ...parts].join(" > ");
  };

  /* Color engine: analytical sRGB / Hex / HSL / OKLab / OKLCH + 1x1 canvas fallback */
  const colorCanvas = document.createElement("canvas");
  colorCanvas.width = 1;
  colorCanvas.height = 1;
  const colorCtx = colorCanvas.getContext("2d", { willReadFrequently: true });
  const colorCache = new Map();

  const linearToSrgbByte = (c) => {
    const cl = clamp01(c);
    const s =
      cl <= 0.0031308 ? 12.92 * cl : 1.055 * Math.pow(cl, 1 / 2.4) - 0.055;
    return Math.round(clamp01(s) * 255);
  };

  const oklabToRgba = (L, a, b, alpha) => {
    const l_ = L + 0.3963377774 * a + 0.2158037573 * b;
    const m_ = L - 0.1055613458 * a - 0.0638541728 * b;
    const s_ = L - 0.0894841775 * a - 1.291485548 * b;
    const l = l_ * l_ * l_;
    const m = m_ * m_ * m_;
    const s = s_ * s_ * s_;
    const rLin = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s;
    const gLin = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s;
    const bLin = -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s;
    return [
      linearToSrgbByte(rLin),
      linearToSrgbByte(gLin),
      linearToSrgbByte(bLin),
      clamp01(alpha),
    ];
  };

  const parseAngleDeg = (raw) => {
    const s = raw.trim().toLowerCase();
    const n = parseFloat(s);
    if (!Number.isFinite(n)) return 0;
    if (s.endsWith("rad")) return (n * 180) / Math.PI;
    if (s.endsWith("turn")) return n * 360;
    if (s.endsWith("grad")) return n * 0.9;
    return n;
  };

  const parseAlpha = (raw) => {
    if (!raw) return 1;
    const s = raw.trim();
    if (s.endsWith("%")) return clamp01(parseFloat(s) / 100);
    const n = parseFloat(s);
    return Number.isFinite(n) ? clamp01(n) : 1;
  };

  const parseColor = (raw) => {
    if (!raw || typeof raw !== "string") return null;
    const key = raw.trim();
    if (!key || key === "transparent" || key === "none") return [0, 0, 0, 0];
    if (colorCache.has(key)) return colorCache.get(key);

    let out = null;
    const hexMatch = key.match(/^#([0-9a-f]{3,8})$/i);
    if (hexMatch) {
      const h = hexMatch[1];
      if (h.length === 3 || h.length === 4) {
        const r = parseInt(h[0] + h[0], 16);
        const g = parseInt(h[1] + h[1], 16);
        const b = parseInt(h[2] + h[2], 16);
        const a = h.length === 4 ? parseInt(h[3] + h[3], 16) / 255 : 1;
        out = [r, g, b, a];
      } else if (h.length === 6 || h.length === 8) {
        const r = parseInt(h.slice(0, 2), 16);
        const g = parseInt(h.slice(2, 4), 16);
        const b = parseInt(h.slice(4, 6), 16);
        const a = h.length === 8 ? parseInt(h.slice(6, 8), 16) / 255 : 1;
        out = [r, g, b, a];
      }
    }

    if (!out) {
      const rgbMatch = key.match(/^rgba?\(([^)]+)\)$/i);
      if (rgbMatch) {
        const body = rgbMatch[1].trim();
        const slashParts = body.split("/");
        const channels = slashParts[0]
          .trim()
          .split(/[\s,]+/)
          .filter(Boolean);
        if (channels.length >= 3) {
          const toByte = (v) =>
            v.endsWith("%")
              ? Math.round(clamp01(parseFloat(v) / 100) * 255)
              : Math.round(Math.max(0, Math.min(255, parseFloat(v))));
          const a =
            slashParts.length > 1
              ? parseAlpha(slashParts[1])
              : channels.length >= 4
                ? parseAlpha(channels[3])
                : 1;
          out = [
            toByte(channels[0]),
            toByte(channels[1]),
            toByte(channels[2]),
            a,
          ];
        }
      }
    }

    if (!out) {
      const oklchMatch = key.match(/^oklch\(([^)]+)\)$/i);
      if (oklchMatch) {
        const slashParts = oklchMatch[1].split("/");
        const parts = slashParts[0].trim().split(/\s+/).filter(Boolean);
        if (parts.length >= 3) {
          const L = parts[0].endsWith("%")
            ? parseFloat(parts[0]) / 100
            : parseFloat(parts[0]);
          const C = parts[1].endsWith("%")
            ? (parseFloat(parts[1]) / 100) * 0.4
            : parseFloat(parts[1]);
          const H = (parseAngleDeg(parts[2]) * Math.PI) / 180;
          const a = slashParts.length > 1 ? parseAlpha(slashParts[1]) : 1;
          out = oklabToRgba(L, C * Math.cos(H), C * Math.sin(H), a);
        }
      }
    }

    if (!out) {
      const oklabMatch = key.match(/^oklab\(([^)]+)\)$/i);
      if (oklabMatch) {
        const slashParts = oklabMatch[1].split("/");
        const parts = slashParts[0].trim().split(/\s+/).filter(Boolean);
        if (parts.length >= 3) {
          const L = parts[0].endsWith("%")
            ? parseFloat(parts[0]) / 100
            : parseFloat(parts[0]);
          const aVal = parts[1].endsWith("%")
            ? (parseFloat(parts[1]) / 100) * 0.4
            : parseFloat(parts[1]);
          const bVal = parts[2].endsWith("%")
            ? (parseFloat(parts[2]) / 100) * 0.4
            : parseFloat(parts[2]);
          const alpha = slashParts.length > 1 ? parseAlpha(slashParts[1]) : 1;
          out = oklabToRgba(L, aVal, bVal, alpha);
        }
      }
    }

    if (!out && colorCtx) {
      try {
        colorCtx.clearRect(0, 0, 1, 1);
        colorCtx.fillStyle = "#000000";
        colorCtx.fillStyle = key;
        colorCtx.fillRect(0, 0, 1, 1);
        const d = colorCtx.getImageData(0, 0, 1, 1).data;
        const a = d[3] / 255;
        out = a > 0 ? [d[0], d[1], d[2], a] : [0, 0, 0, 0];
      } catch (_err) {
        out = null;
      }
    }

    colorCache.set(key, out);
    return out;
  };

  const blendOver = (fg, bg) => {
    const fa = clamp01(fg[3]);
    const ba = clamp01(bg[3]);
    const oa = fa + ba * (1 - fa);
    if (oa <= 0) return [255, 255, 255, 0];
    return [
      (fg[0] * fa + bg[0] * ba * (1 - fa)) / oa,
      (fg[1] * fa + bg[1] * ba * (1 - fa)) / oa,
      (fg[2] * fa + bg[2] * ba * (1 - fa)) / oa,
      oa,
    ];
  };

  const relLum = (rgb) => {
    const chan = (v) => {
      const s = clamp01(v / 255);
      return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    };
    return (
      0.2126 * chan(rgb[0]) + 0.7152 * chan(rgb[1]) + 0.0722 * chan(rgb[2])
    );
  };

  const contrastRatio = (c1, c2) => {
    const l1 = relLum(c1);
    const l2 = relLum(c2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };

  const rgbToHsl = (rgb) => {
    const r = rgb[0] / 255;
    const g = rgb[1] / 255;
    const b = rgb[2] / 255;
    const max = Math.max(r, g, b);
    const min = Math.min(r, g, b);
    const l = (max + min) / 2;
    if (max === min) return [0, 0, l];
    const d = max - min;
    const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    let h = 0;
    if (max === r) h = (g - b) / d + (g < b ? 6 : 0);
    else if (max === g) h = (b - r) / d + 2;
    else h = (r - g) / d + 4;
    return [h * 60, s, l];
  };

  const colorDistSq = (a, b) => {
    const dr = a[0] - b[0];
    const dg = a[1] - b[1];
    const db = a[2] - b[2];
    return dr * dr + dg * dg + db * db;
  };

  const compositedBgFor = (el) => {
    const layers = [];
    let hasComplexBackdrop = false;
    let backdropNode = null;
    for (let cur = el; cur; cur = hostParent(cur)) {
      if (cur.nodeType !== 1) continue;
      const st = getComputedStyle(cur);
      if (st.backgroundImage && st.backgroundImage !== "none") {
        hasComplexBackdrop = true;
        if (!backdropNode) backdropNode = cur;
      }
      const parsed = parseColor(st.backgroundColor);
      if (parsed && parsed[3] > 0) {
        const op = Number(st.opacity);
        const effAlpha = parsed[3] * (Number.isFinite(op) ? op : 1);
        layers.push([parsed[0], parsed[1], parsed[2], effAlpha]);
        if (effAlpha >= 0.995) break;
      }
    }
    let acc = [255, 255, 255, 1];
    for (let i = layers.length - 1; i >= 0; i--) {
      acc = blendOver(layers[i], acc);
    }
    return { rgb: acc, hasComplexBackdrop, backdropNode };
  };

  /* 4-Tier In-Page Source & Component Resolver (React 16-18, React 19 _debugStack, Vue, Svelte, Astro) */
  const cleanSourcePath = (rawFile, line, col) => {
    if (!rawFile) return null;
    let f = String(rawFile).trim();
    f = f.replace(/^webpack-internal:\/\/\/(\([^)]+\)\/)?/, "");
    f = f.replace(/^vite:\/\/\/?/, "");
    try {
      if (/^https?:\/\//i.test(f)) {
        const u = new URL(f);
        f = u.pathname.replace(/^\/@fs\//, "/").replace(/^\//, "");
      }
    } catch (_e) {
      /* keep raw */
    }
    f = f.split("?")[0].split("#")[0];
    if (line) {
      return col ? f + ":" + line + ":" + col : f + ":" + line;
    }
    return f;
  };

  const REACT_FIBER_PREFIX = "__reactFiber\u0024";
  const resolveSourceInfo = (el) => {
    let source = null;
    const components = [];
    for (let cur = el; cur && cur.nodeType === 1; cur = hostParent(cur)) {
      if (!source) {
        if (cur.dataset && cur.dataset.source) {
          source = cur.dataset.source;
        } else if (cur.dataset && cur.dataset.astroSourceFile) {
          const loc = cur.dataset.astroSourceLoc || "";
          source = cur.dataset.astroSourceFile + (loc ? ":" + loc : "");
        } else if (cur.__svelte_meta && cur.__svelte_meta.loc) {
          const loc = cur.__svelte_meta.loc;
          source = cleanSourcePath(loc.file, loc.line, loc.column);
        } else if (cur.__vueParentComponent && cur.__vueParentComponent.type) {
          const vf = cur.__vueParentComponent.type.__file;
          const vn =
            cur.__vueParentComponent.type.name ||
            cur.__vueParentComponent.type.__name;
          if (vn && !components.includes("<" + vn + ">"))
            components.push("<" + vn + ">");
          if (vf) source = cleanSourcePath(vf);
        }
      }

      const keys = Object.keys(cur);
      const fiberKey = keys.find((k) => k.startsWith(REACT_FIBER_PREFIX));
      if (fiberKey) {
        let fiber = cur[fiberKey];
        let hops = 0;
        // Bound fiber climb so deeply nested virtualized trees remain <2ms
        const MAX_FIBER_HOPS = 40;
        while (fiber && hops < MAX_FIBER_HOPS) {
          hops++;
          const t = fiber.type || fiber.elementType;
          if (typeof t === "function" || (t && typeof t === "object")) {
            const name =
              t.displayName ||
              t.name ||
              (t.render && (t.render.displayName || t.render.name));
            if (
              name &&
              !/^(Fragment|Suspense|StrictMode|Profiler)$/.test(name)
            ) {
              const tag = "<" + name + ">";
              if (!components.includes(tag)) components.unshift(tag);
            }
          }
          if (!source && fiber._debugSource && fiber._debugSource.fileName) {
            source = cleanSourcePath(
              fiber._debugSource.fileName,
              fiber._debugSource.lineNumber,
              fiber._debugSource.columnNumber,
            );
          }
          if (!source && fiber._debugStack) {
            const stackText =
              typeof fiber._debugStack === "string"
                ? fiber._debugStack
                : fiber._debugStack &&
                    typeof fiber._debugStack.stack === "string"
                  ? fiber._debugStack.stack
                  : "";
            if (stackText) {
              for (const rawLine of stackText.split("\n")) {
                if (
                  /node_modules|react-dom|react\.development|scheduler/i.test(
                    rawLine,
                  )
                )
                  continue;
                const m = rawLine.match(
                  /\(?((?:https?:\/\/[^/\s()]+\/|\/|[A-Za-z0-9_.-]+\/)[^():\s]+\.(?:tsx|jsx|ts|js|vue|svelte|astro)):(\d+)(?::(\d+))?\)?/i,
                );
                if (m) {
                  source = cleanSourcePath(m[1], m[2], m[3]);
                  break;
                }
              }
            }
          }
          fiber = fiber.return;
        }
        break;
      }
      if (source && components.length) break;
    }
    return {
      source: source || null,
      component: components.length ? components.join(" > ") : null,
    };
  };

  /* Walk DOM + open ShadowRoots collecting all non-ignored elements and text nodes */
  const allElements = [];
  const visibleElements = [];
  const textNodes = [];

  const walkTree = (root) => {
    if (!root) return;
    const children = root.childNodes ? [...root.childNodes] : [];
    for (const node of children) {
      if (node.nodeType === 1) {
        if (isIgnored(node)) continue;
        allElements.push(node);
        if (isVisible(node)) {
          visibleElements.push(node);
        }
        if (node.shadowRoot) {
          walkTree(node.shadowRoot);
        }
        walkTree(node);
      } else if (node.nodeType === 3) {
        const parent = hostParent(node);
        if (parent && !isIgnored(parent) && isVisible(parent)) {
          if (node.textContent && /\S/u.test(node.textContent)) {
            textNodes.push({ node, el: parent });
          }
        }
      }
    }
  };
  if (document.body) {
    allElements.push(document.body);
    if (isVisible(document.body)) visibleElements.push(document.body);
    walkTree(document.body);
  }

  /* Parse optional DESIGN.md token lock passed from design_audit.py */
  const rawTokens = config.designTokens || null;
  const approvedColors = [];
  const approvedFonts = new Set();
  const approvedRadii = [];
  const approvedFontSizes = [];
  let minClampFontPx = Infinity;
  let maxClampFontPx = 0;

  if (rawTokens && typeof rawTokens === "object") {
    for (const c of rawTokens.colors || []) {
      const parsed = parseColor(String(c));
      if (parsed && parsed[3] > 0) approvedColors.push(parsed);
    }
    for (const f of rawTokens.fonts || []) {
      const clean = String(f)
        .replace(/["']/g, "")
        .split(",")[0]
        .trim()
        .toLowerCase();
      if (clean) approvedFonts.add(clean);
    }
    for (const r of rawTokens.radii || []) {
      const s = String(r).trim().toLowerCase();
      if (s.endsWith("rem") || s.endsWith("em"))
        approvedRadii.push(parseFloat(s) * 16);
      else if (s.endsWith("px") || /^\d+(\.\d+)?$/.test(s))
        approvedRadii.push(parseFloat(s));
    }
    for (const fs of rawTokens.fontSizes || []) {
      const s = String(fs).trim().toLowerCase();
      const clampMatch = s.match(/clamp\(\s*([^,]+),\s*[^,]+,\s*([^)]+)\)/);
      if (clampMatch) {
        const toPx = (v) =>
          v.trim().endsWith("rem") ? parseFloat(v) * 16 : parseFloat(v);
        const lo = toPx(clampMatch[1]);
        const hi = toPx(clampMatch[2]);
        if (Number.isFinite(lo)) minClampFontPx = Math.min(minClampFontPx, lo);
        if (Number.isFinite(hi)) maxClampFontPx = Math.max(maxClampFontPx, hi);
      } else if (s.endsWith("rem") || s.endsWith("em")) {
        approvedFontSizes.push(parseFloat(s) * 16);
      } else if (s.endsWith("px")) {
        approvedFontSizes.push(parseFloat(s));
      }
    }
  }

  const isApprovedColor = (rgb, tolSq = 324) => {
    if (!approvedColors.length) return false;
    return approvedColors.some((ac) => colorDistSq(rgb, ac) <= tolSq);
  };

  /* Defect accumulator with deterministic per-(rule_id, selector) deduplication */
  const defects = [];
  const defectKeys = new Set();
  const addDefect = (d) => {
    const sel = d.selector || "body";
    const key = d.rule_id + "::" + sel;
    if (defectKeys.has(key)) return;
    defectKeys.add(key);
    defects.push({
      rule_id: d.rule_id,
      category: d.category,
      severity: d.severity || "error",
      selector: sel,
      source: d.source || null,
      component: d.component || null,
      rect: d.rect || null,
      measured: d.measured || {},
      message: d.message,
      fix_hint: d.fix_hint,
    });
  };

  const emitForEl = (
    el,
    ruleId,
    category,
    severity,
    measured,
    message,
    fixHint,
  ) => {
    const info = resolveSourceInfo(el);
    addDefect({
      rule_id: ruleId,
      category,
      severity,
      selector: selectorFor(el),
      source: info.source,
      component: info.component,
      rect: rectObj(el.getBoundingClientRect()),
      measured,
      message,
      fix_hint: fixHint,
    });
  };

  /* Build element_index for Pass 3 pixel-to-source fusion */
  const elementIndex = [];
  const sourceCache = new WeakMap();
  const getSourceCached = (el) => {
    if (!sourceCache.has(el)) sourceCache.set(el, resolveSourceInfo(el));
    return sourceCache.get(el);
  };

  for (const el of visibleElements) {
    if (!(el instanceof Element)) continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    const st = getComputedStyle(el);
    if (isSrOnly(el, st)) continue;
    const info = getSourceCached(el);
    elementIndex.push({
      selector: selectorFor(el),
      tag: el.localName,
      rect: rectObj(r),
      source: info.source,
      component: info.component,
      computedStyles: {
        display: st.display,
        color: st.color,
        backgroundColor: st.backgroundColor,
        fontFamily: st.fontFamily,
        fontSize: st.fontSize,
        fontWeight: st.fontWeight,
        lineHeight: st.lineHeight,
        letterSpacing: st.letterSpacing,
        padding: st.padding,
        gap: st.gap,
        borderRadius: st.borderRadius,
      },
    });
  }

  /* Intentional disclosure clamps ([data-polish-clamp] + [aria-expanded="false"]) */
  const clamps = new Map();
  const expandControls = visibleElements.filter(
    (el) =>
      el.matches &&
      el.matches('button,[role="button"],input[type="button"]') &&
      el.getAttribute("aria-expanded") === "false" &&
      !el.matches(":disabled"),
  );
  for (const el of visibleElements) {
    if (!el.hasAttribute || !el.hasAttribute("data-polish-clamp")) continue;
    const st = getComputedStyle(el);
    if (!["hidden", "clip"].includes(st.overflowY)) continue;
    const ctrl = expandControls.find((c) => {
      if (c.hasAttribute("aria-controls")) {
        return (
          el.id && c.getAttribute("aria-controls").split(/\s+/u).includes(el.id)
        );
      }
      const p = el.parentElement;
      return p && p.contains(c);
    });
    if (ctrl) clamps.set(el, ctrl);
  }

  const paddingBounds = (el) => {
    const b = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return {
      left: b.left + (parseFloat(s.borderLeftWidth) || 0),
      right: b.right - (parseFloat(s.borderRightWidth) || 0),
      top: b.top + (parseFloat(s.borderTopWidth) || 0),
      bottom: b.bottom - (parseFloat(s.borderBottomWidth) || 0),
    };
  };

  const ownerBlock = (el) => {
    if (el.closest && el.closest("svg text")) return el.closest("svg text");
    for (let p = el; p && p !== document.body; p = hostParent(p)) {
      if (p.nodeType !== 1) continue;
      if (
        p.matches &&
        p.matches(
          "button,a,label,legend,figcaption,summary,[data-polish-phrase]",
        )
      ) {
        return p;
      }
      const d = getComputedStyle(p).display;
      if (!["inline", "contents"].includes(d)) return p;
    }
    return document.body;
  };

  /* Group rendered text words & line-boxes via Range.getClientRects() */
  const groups = new Map();
  const range = document.createRange();
  for (const item of textNodes) {
    const { node, el } = item;
    const st = getComputedStyle(el);
    if (isSrOnly(el, st)) continue;
    range.selectNodeContents(node);
    const nodeBoxes = [...range.getClientRects()].filter(
      (b) => b.width > 0 && b.height > 0,
    );
    if (!nodeBoxes.length) continue;

    /* Detect gradient-text before skipping transparent text fill */
    const bgClip = st.webkitBackgroundClip || st.backgroundClip || "";
    const fillTransparent =
      st.webkitTextFillColor === "transparent" ||
      /rgba\([^)]*,\s*0(?:\.0+)?\s*\)$/u.test(st.color) ||
      (parseColor(st.color) || [0, 0, 0, 1])[3] === 0;
    if (
      bgClip === "text" &&
      fillTransparent &&
      /gradient/i.test(st.backgroundImage || "")
    ) {
      emitForEl(
        el,
        "gradient-text",
        "template-cliche",
        "error",
        {
          backgroundImage: st.backgroundImage.slice(
            0,
            DIAGNOSTIC_PREVIEW_CHARS,
          ),
          backgroundClip: bgClip,
        },
        "Gradient-clipped display text is a generic landing-page cliche.",
        "Remove background-clip: text and set solid high-contrast ink from DESIGN.md (--color-on-surface or --color-primary).",
      );
    }

    const block = ownerBlock(el);
    if (!groups.has(block)) {
      groups.set(block, { el: block, nodes: [], words: [], text: "" });
    }
    const g = groups.get(block);
    g.nodes.push(node);
    g.text += (g.text ? " " : "") + node.textContent;

    for (const m of node.textContent.matchAll(/\S+/gu)) {
      range.setStart(node, m.index);
      range.setEnd(node, m.index + m[0].length);
      for (const box of range.getClientRects()) {
        if (box.width > 0 && box.height > 0) {
          g.words.push({ text: m[0], el, ...rectObj(box) });
        }
      }
    }
  }

  const blockRuns = [];
  const sentenceGroups = new Map();
  const segmenter =
    typeof Intl !== "undefined" && Intl.Segmenter
      ? new Intl.Segmenter(document.documentElement.lang || "en", {
          granularity: "sentence",
        })
      : null;

  for (const g of groups.values()) {
    const lines = [];
    for (const word of g.words) {
      let line = lines.find(
        (l) =>
          Math.min(l.bottom, word.bottom) - Math.max(l.top, word.top) >
          Math.min(l.bottom - l.top, word.height) * 0.35,
      );
      if (!line) {
        line = {
          top: word.top,
          bottom: word.bottom,
          left: word.left,
          right: word.right,
          words: [],
        };
        lines.push(line);
      }
      line.words.push(word);
      line.top = Math.min(line.top, word.top);
      line.bottom = Math.max(line.bottom, word.bottom);
      line.left = Math.min(line.left, word.left);
      line.right = Math.max(line.right, word.right);
    }
    lines.sort((a, b) => a.top - b.top);
    const st = getComputedStyle(g.el);
    const fontSize = parseFloat(st.fontSize) || 16;
    const rawLh = parseFloat(st.lineHeight);
    const lineHeight = Number.isFinite(rawLh) ? rawLh : fontSize * 1.2;
    const text = norm(g.text);
    blockRuns.push({
      el: g.el,
      selector: selectorFor(g.el),
      text,
      words: g.words,
      lines,
      fontSize,
      lineHeight,
      rect: rectObj(g.el.getBoundingClientRect()),
    });

    if (segmenter && text.length >= 16) {
      for (const seg of segmenter.segment(text)) {
        const s = norm(seg.segment);
        if (s.split(" ").length >= 4 && /[.!?]["')\]\u201d\u2019]?$/u.test(s)) {
          if (!sentenceGroups.has(s)) sentenceGroups.set(s, []);
          sentenceGroups.get(s).push(g.el);
        }
      }
    }
  }

  /* Stylesheet rule scan for unstable-100vh, transition-all, bounce-easing, motion-duration-bounds */
  const inspectStylesheets = () => {
    let sawUnstable100vh = false;
    let hasDvhOverride = false;
    for (const sheet of [...document.styleSheets]) {
      let rules;
      try {
        rules = sheet.cssRules;
      } catch (_e) {
        continue;
      }
      if (!rules) continue;
      for (const rule of [...rules]) {
        const cssText = rule.cssText || "";
        if (/\b100dvh\b|\b100svh\b/i.test(cssText)) hasDvhOverride = true;
        if (
          /(?:min-height|height)\s*:\s*100vh\b/i.test(cssText) &&
          !/100[ds]vh/i.test(cssText)
        ) {
          sawUnstable100vh = true;
        }
      }
    }
    for (const el of allElements) {
      const inlineStyle = el.getAttribute && el.getAttribute("style");
      if (
        inlineStyle &&
        /(?:min-height|height)\s*:\s*100vh\b/i.test(inlineStyle) &&
        !/100[ds]vh/i.test(inlineStyle)
      ) {
        sawUnstable100vh = true;
      }
    }
    if (sawUnstable100vh && !hasDvhOverride) {
      emitForEl(
        document.documentElement,
        "unstable-100vh",
        "quality",
        "warning",
        { unit: "100vh" },
        "100vh causes mobile dynamic browser toolbar clipping and jumpiness.",
        "Replace 100vh with 100dvh (or min-height: 100svh) so mobile address bars never clip bottom controls.",
      );
    }
  };
  inspectStylesheets();

  /* Helper: card visual classification for nested-cards & static-card-grid */
  const INTERACTIVE_DESC_SEL =
    'a[href],button,input,select,textarea,summary,[draggable="true"],[role="button"],[role="tab"],[role="option"],[role="switch"],[role="link"],[tabindex]:not([tabindex="-1"])';

  const isInteractiveContainer = (el) => {
    if (!el || el.nodeType !== 1) return false;
    if (el.matches(INTERACTIVE_DESC_SEL)) return true;
    if (
      typeof el.onclick === "function" ||
      el.hasAttribute("onclick") ||
      el.hasAttribute("data-interactive")
    ) {
      return true;
    }
    return Boolean(el.querySelector(INTERACTIVE_DESC_SEL));
  };

  const isCardBox = (el) => {
    if (!el || !(el instanceof HTMLElement)) return false;
    if (
      el.matches(
        "html,body,main,header,footer,nav,button,a,input,select,textarea,table,tr,td,th",
      )
    ) {
      return false;
    }
    const r = el.getBoundingClientRect();
    if (r.width < 110 || r.height < 64 || r.width >= vw * 0.96) return false;
    const st = getComputedStyle(el);
    const radius = Math.max(
      parseFloat(st.borderTopLeftRadius) || 0,
      parseFloat(st.borderTopRightRadius) || 0,
    );
    if (radius < 6) return false;
    const pad = Math.max(
      parseFloat(st.paddingTop) || 0,
      parseFloat(st.paddingLeft) || 0,
    );
    if (pad < 12) return false;
    const bw = Math.max(
      parseFloat(st.borderTopWidth) || 0,
      parseFloat(st.borderLeftWidth) || 0,
    );
    const hasBorder =
      bw >= 0.5 &&
      st.borderTopStyle !== "none" &&
      (parseColor(st.borderTopColor) || [0, 0, 0, 0])[3] > 0.04;
    const hasShadow = st.boxShadow && st.boxShadow !== "none";
    const bg = parseColor(st.backgroundColor);
    const parentBg = el.parentElement
      ? compositedBgFor(el.parentElement).rgb
      : [255, 255, 255, 1];
    const hasTint = Boolean(
      bg && bg[3] > 0.1 && colorDistSq(blendOver(bg, parentBg), parentBg) > 36,
    );
    return hasBorder || hasShadow || hasTint;
  };

  /* Helper: parse CSS box-shadow metrics */
  const parseShadows = (boxShadow) => {
    if (!boxShadow || boxShadow === "none") return [];
    const parts = [];
    let depth = 0;
    let cur = "";
    for (const ch of boxShadow) {
      if (ch === "(") depth++;
      else if (ch === ")") depth--;
      if (ch === "," && depth === 0) {
        parts.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    if (cur.trim()) parts.push(cur.trim());
    return parts.map((s) => {
      const colorMatch = s.match(
        /(?:rgba?|oklch|oklab|hsla?|color)\([^)]+\)|#[0-9a-f]{3,8}/i,
      );
      const color = colorMatch ? parseColor(colorMatch[0]) : null;
      const rest = colorMatch ? s.replace(colorMatch[0], " ") : s;
      const nums = (rest.match(/-?\d+(?:\.\d+)?px/gi) || []).map((v) =>
        parseFloat(v),
      );
      return {
        offsetX: nums[0] || 0,
        offsetY: nums[1] || 0,
        blur: nums[2] || 0,
        spread: nums[3] || 0,
        color,
        inset: /\binset\b/i.test(s),
      };
    });
  };

  /* 29 template-cliche rules */
  const pageBg = document.body
    ? compositedBgFor(document.body).rgb
    : [255, 255, 255, 1];
  const pageHsl = rgbToHsl(pageBg);
  const isCreamGround =
    pageBg[0] >= 245 &&
    pageBg[1] >= 241 &&
    pageBg[2] >= 232 &&
    pageBg[0] > pageBg[1] &&
    pageBg[1] > pageBg[2] - 1 &&
    pageBg[0] - pageBg[2] >= 5;

  let sawTerracottaAccent = false;
  let terracottaEl = null;
  const kickers = [];
  const numberedLabels = [];
  const thinBorderWideShadows = [];

  const OVERUSED_DISPLAY_FONTS = new Set([
    "inter",
    "roboto",
    "arial",
    "space grotesk",
    "plus jakarta sans",
    "outfit",
    "poppins",
    "montserrat",
  ]);
  const AI_ITALIC_SERIFS = new Set([
    "instrument serif",
    "playfair display",
    "cormorant",
    "cormorant garamond",
  ]);

  const EMOJI_ONLY_RE = /^[\p{Extended_Pictographic}\uFE0F\u200D\s]{1,8}$/u;
  const LEADING_EMOJI_RE = /^[\p{Extended_Pictographic}]/u;

  for (const el of visibleElements) {
    if (!(el instanceof Element)) continue;
    const st = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    const bg = parseColor(st.backgroundColor);
    const fg = parseColor(st.color);
    const bgImg = st.backgroundImage || "";

    /* 1. ai-color-palette (unapproved purple/violet/indigo 250..305 deg primary/gradient) */
    const checkPurple = (rgb, where) => {
      if (!rgb || rgb[3] < 0.2 || isApprovedColor(rgb)) return;
      const [h, s, l] = rgbToHsl(rgb);
      if (h >= 250 && h <= 305 && s >= 0.35 && l >= 0.2 && l <= 0.8) {
        if (
          where === "gradient" ||
          el.matches("button,a,h1,h2,header,[role='button']") ||
          (r.width >= 120 && r.height >= 36)
        ) {
          emitForEl(
            el,
            "ai-color-palette",
            "template-cliche",
            "error",
            {
              hue_deg: Math.round(h),
              saturation: Math.round(s * 100) / 100,
              surface: where,
            },
            "Unapproved purple/indigo (250-305 deg) primary or gradient surface is the canonical AI SaaS tell.",
            "Replace violet/indigo accent with the intentional material palette locked in DESIGN.md.",
          );
        }
      }
    };
    if (bg && bg[3] >= 0.25) checkPurple(bg, "background");
    if (/gradient/i.test(bgImg)) {
      const gradColors =
        bgImg.match(/(?:rgba?|oklch|oklab|hsla?)\([^)]+\)|#[0-9a-f]{3,8}/gi) ||
        [];
      for (const gc of gradColors) checkPurple(parseColor(gc), "gradient");
    }

    /* Track terracotta accent for unapproved warm-cream palette detection */
    for (const candidate of [bg, fg, parseColor(st.borderTopColor)]) {
      if (!candidate || candidate[3] < 0.3) continue;
      const [h, s, l] = rgbToHsl(candidate);
      if (h >= 6 && h <= 36 && s >= 0.34 && l >= 0.28 && l <= 0.72) {
        sawTerracottaAccent = true;
        if (!terracottaEl) terracottaEl = el;
      }
    }

    /* 3. dark-glow & 17. thin-border-wide-shadow */
    const shadows = parseShadows(st.boxShadow);
    for (const sh of shadows) {
      if (sh.inset || !sh.color) continue;
      const [, shSat] = rgbToHsl(sh.color);
      if (
        sh.blur >= 24 &&
        shSat >= 0.35 &&
        sh.color[3] >= 0.22 &&
        pageHsl[2] < 0.26
      ) {
        emitForEl(
          el,
          "dark-glow",
          "template-cliche",
          "error",
          { blur_px: sh.blur, saturation: Math.round(shSat * 100) / 100 },
          "Chromatic neon glow shadow on dark ground is a generic dark-mode cliche.",
          "Remove glowing colored box-shadow; separate surfaces with 1px --color-rule hairlines or subtle OKLCH lightness shifts.",
        );
      }
      const bw = parseFloat(st.borderTopWidth) || 0;
      if (
        bw > 0 &&
        bw <= 1.5 &&
        sh.blur >= 28 &&
        sh.color[3] > 0 &&
        sh.color[3] <= 0.16 &&
        pageHsl[2] > 0.7
      ) {
        thinBorderWideShadows.push(el);
      }
    }

    /* 4. radial-halo (blurred decorative blob orb) */
    const filterStr = st.filter || "";
    const blurMatch = filterStr.match(/blur\((\d+(?:\.\d+)?)px\)/i);
    if (
      blurMatch &&
      parseFloat(blurMatch[1]) >= 20 &&
      ["absolute", "fixed"].includes(st.position) &&
      norm(el.textContent).length === 0
    ) {
      emitForEl(
        el,
        "radial-halo",
        "template-cliche",
        "error",
        {
          filter: filterStr,
          width: Math.round(r.width),
          height: Math.round(r.height),
        },
        "Blurred ambient background blob/orb is a stock AI hero decoration.",
        "Delete decorative blur orb; use physical stock tint, 1px rules, or a real composable asset.",
      );
    }

    /* 5. radial-spotlight-glow */
    if (
      /radial-gradient/i.test(bgImg) &&
      r.width >= vw * 0.5 &&
      r.height >= 160
    ) {
      emitForEl(
        el,
        "radial-spotlight-glow",
        "template-cliche",
        "error",
        { backgroundImage: bgImg.slice(0, DIAGNOSTIC_PREVIEW_CHARS) },
        "Large radial-gradient spotlight wash across hero/section background is an AI template tell.",
        "Replace radial spotlight gradient with flat material surface stock or subtle SVG feTurbulence paper grain.",
      );
    }

    /* 18. repeating-stripes-gradient & 19. dot-grid-background */
    if (/repeating-linear-gradient/i.test(bgImg)) {
      emitForEl(
        el,
        "repeating-stripes-gradient",
        "template-cliche",
        "warning",
        { backgroundImage: bgImg.slice(0, DIAGNOSTIC_PREVIEW_CHARS) },
        "Repeating diagonal stripe background fill is a stock wireframe template cliche.",
        "Replace repeating-linear-gradient fill with clean surface tokens or structural hairline dividers.",
      );
    }
    if (
      /(?:linear-gradient|radial-gradient)/i.test(bgImg) &&
      st.backgroundSize &&
      st.backgroundSize !== "auto"
    ) {
      const bgSizes = (st.backgroundSize.match(/\d+(?:\.\d+)?px/gi) || []).map(
        (v) => parseFloat(v),
      );
      if (
        bgSizes.length >= 2 &&
        bgSizes[0] >= 8 &&
        bgSizes[0] <= 64 &&
        bgSizes[1] >= 8 &&
        bgSizes[1] <= 64 &&
        r.width >= vw * 0.5
      ) {
        emitForEl(
          el,
          "dot-grid-background",
          "template-cliche",
          "error",
          { backgroundSize: st.backgroundSize },
          "Tiled CSS dot-matrix / graph-paper background grid is an overused developer-landing cliche.",
          "Remove repeating grid background-image and let real typographic grid alignment carry the structure.",
        );
      }
    }

    /* 7. pulsing-dot, 8. blinking-cursor, 9. marquee */
    if (el.localName === "marquee") {
      emitForEl(
        el,
        "marquee",
        "template-cliche",
        "error",
        { tag: "marquee" },
        "Auto-scrolling marquee ticker creates gratuitous motion clutter.",
        "Render a static, aligned index or specification row instead of an infinite ticker.",
      );
    }
    const animName = (st.animationName || "").toLowerCase();
    const animIter = (st.animationIterationCount || "").toLowerCase();
    const animDur = parseFloat(st.animationDuration) || 0;
    if (
      animName &&
      animName !== "none" &&
      animDur > 0 &&
      animIter.includes("infinite")
    ) {
      if (
        r.width >= 4 &&
        r.width <= 18 &&
        r.height >= 4 &&
        r.height <= 18 &&
        norm(el.textContent).length === 0
      ) {
        emitForEl(
          el,
          "pulsing-dot",
          "template-cliche",
          "error",
          {
            animationName: animName,
            size: [Math.round(r.width), Math.round(r.height)],
          },
          "Infinite pulsing status dot in a hero/eyebrow badge is a stock AI SaaS ornament.",
          "Remove the animated status dot; state concrete live system facts in plain text if relevant.",
        );
      } else if (
        /blink|cursor|caret/i.test(animName) ||
        ((r.width <= 5 ||
          norm(el.textContent) === "|" ||
          norm(el.textContent) === "_") &&
          /steps/i.test(st.animationTimingFunction || ""))
      ) {
        emitForEl(
          el,
          "blinking-cursor",
          "template-cliche",
          "warning",
          { animationName: animName },
          "Fake blinking typewriter cursor is decorative terminal theater.",
          "Remove fake blinking cursor animation.",
        );
      } else if (
        /marquee|ticker|scroll-x|slide-left/i.test(animName) &&
        r.width >= vw * 0.6
      ) {
        emitForEl(
          el,
          "marquee",
          "template-cliche",
          "error",
          { animationName: animName },
          "Infinite horizontal marquee animation distracts from primary reading hierarchy.",
          "Replace infinite ticker strip with a static grid or hairlined ledger.",
        );
      }
    }

    /* 14. nested-cards */
    if (isCardBox(el) && !isInteractiveContainer(el)) {
      let ancestorCard = null;
      for (
        let p = el.parentElement;
        p && p !== document.body;
        p = p.parentElement
      ) {
        if (isCardBox(p)) {
          ancestorCard = p;
          break;
        }
      }
      if (ancestorCard) {
        emitForEl(
          el,
          "nested-cards",
          "template-cliche",
          "error",
          { parent_card: selectorFor(ancestorCard) },
          "Boxed card nested inside another boxed card (card_depth >= 2) creates Russian-doll container clutter.",
          "Flatten inner box: use 1px --color-rule dividers, whitespace, or typographic subheads instead of card-in-card.",
        );
      }
    }

    /* 15. static-card-grid & 6. icon-tile-stack */
    if (el.children && el.children.length >= 3) {
      const visKids = [...el.children].filter((c) => isVisible(c));
      const staticCards = visKids.filter(
        (c) => isCardBox(c) && !isInteractiveContainer(c),
      );
      if (staticCards.length >= 3) {
        emitForEl(
          el,
          "static-card-grid",
          "template-cliche",
          "error",
          { static_card_count: staticCards.length },
          "3+ sibling non-interactive boxed cards violate DESIGN.md craft.cards_policy (cards are for interactive objects only).",
          "Unbox static feature blocks: replace rounded borders/fills with a 12-col or 70/30 grid separated by 1px --color-rule hairlines.",
        );
      }
      const iconTileKids = visKids.filter((c) => {
        const heading = c.querySelector("h2,h3,h4");
        if (!heading) return false;
        const hRect = heading.getBoundingClientRect();
        return [...c.querySelectorAll("div,span")].some((box) => {
          if (box.contains(heading)) return false;
          const br = box.getBoundingClientRect();
          const bst = getComputedStyle(box);
          const rad = parseFloat(bst.borderTopLeftRadius) || 0;
          const bbg = parseColor(bst.backgroundColor);
          const hasIcon =
            Boolean(box.querySelector("svg,img,i")) ||
            EMOJI_ONLY_RE.test(norm(box.textContent));
          return (
            hasIcon &&
            br.width >= 24 &&
            br.width <= 68 &&
            br.height >= 24 &&
            br.height <= 68 &&
            rad >= 6 &&
            br.bottom <= hRect.top + 8 &&
            ((bbg && bbg[3] > 0.05) ||
              (parseFloat(bst.borderTopWidth) || 0) > 0)
          );
        });
      });
      if (iconTileKids.length >= 3) {
        emitForEl(
          el,
          "icon-tile-stack",
          "template-cliche",
          "error",
          { count: iconTileKids.length },
          "3+ repeated rounded icon tiles stacked above headings is a generic feature-grid cliche.",
          "Remove decorative icon squares; lead directly with strong typographic headings, tabular numerals, or 1px hairlines.",
        );
      }
    }

    /* 20. side-tab & 21. border-accent-on-rounded */
    const rad = Math.max(
      parseFloat(st.borderTopLeftRadius) || 0,
      parseFloat(st.borderBottomLeftRadius) || 0,
    );
    const blw = parseFloat(st.borderLeftWidth) || 0;
    const btw = parseFloat(st.borderTopWidth) || 0;
    const brw = parseFloat(st.borderRightWidth) || 0;
    const bbw = parseFloat(st.borderBottomWidth) || 0;
    if (
      blw >= 3 &&
      rad >= 4 &&
      blw > btw + 1.5 &&
      st.borderLeftStyle !== "none"
    ) {
      emitForEl(
        el,
        "side-tab",
        "template-cliche",
        "error",
        { borderLeftWidth: blw, borderRadius: rad },
        "Thick left accent border on a rounded container is a signature LLM callout-box cliche.",
        "Use either a sharp 0px-radius editorial rule or a uniform 1px border, never a thick side-tab on a rounded card.",
      );
    } else if (
      rad >= 6 &&
      (btw >= 3 || bbw >= 3 || brw >= 3) &&
      Math.max(btw, bbw, brw) - Math.min(btw, bbw, brw, blw) >= 2
    ) {
      emitForEl(
        el,
        "border-accent-on-rounded",
        "template-cliche",
        "warning",
        { borders: [btw, brw, bbw, blw], borderRadius: rad },
        "Single-side thick colored accent border on a rounded card looks machine-templated.",
        "Use a uniform 1px border (--color-rule) or unboxed hairline rule.",
      );
    }

    /* 25. bounce-easing, 26. transition-all, 27. motion-duration-bounds */
    const tProps = (st.transitionProperty || "")
      .split(",")
      .map((s) => s.trim().toLowerCase());
    const tDurs = (st.transitionDuration || "").split(",").map((s) => {
      const v = s.trim().toLowerCase();
      return v.endsWith("ms") ? parseFloat(v) : (parseFloat(v) || 0) * 1000;
    });
    const tTimings = (st.transitionTimingFunction || "")
      .split(/\)\s*,/)
      .map((s) => (s.includes("(") && !s.endsWith(")") ? s + ")" : s.trim()));
    const maxDur = tDurs.length ? Math.max(...tDurs) : 0;

    if (maxDur > 0 && tProps.includes("all")) {
      emitForEl(
        el,
        "transition-all",
        "template-cliche",
        "error",
        { transitionProperty: st.transitionProperty, duration_ms: maxDur },
        "transition-property: all animates layout geometry unintentionally and violates DESIGN.md craft.motion_budget.",
        "Specify exact composited/paint properties (e.g. transition: background-color 160ms cubic-bezier(0.2, 0, 0, 1), color 160ms).",
      );
    }
    if (maxDur > 0 && (maxDur > 240 || maxDur < 80)) {
      const isDepthStage = Boolean(
        el.closest('[data-asset-kind="depth-stage"],.nb-depth-stage'),
      );
      if (!isDepthStage) {
        emitForEl(
          el,
          "motion-duration-bounds",
          "template-cliche",
          "error",
          { duration_ms: Math.round(maxDur), bounds_ms: [80, 240] },
          "UI state transition duration (" +
            Math.round(maxDur) +
            "ms) falls outside DESIGN.md craft.motion_budget's 80-240ms crisp response window.",
          "Set UI state transition duration between 150ms and 220ms (never sluggish 300-600ms transitions).",
        );
      }
    }
    for (const tf of tTimings) {
      const cb = tf.match(
        /cubic-bezier\(\s*(-?\d*\.?\d+)\s*,\s*(-?\d*\.?\d+)\s*,\s*(-?\d*\.?\d+)\s*,\s*(-?\d*\.?\d+)\s*\)/i,
      );
      if (cb) {
        const y1 = parseFloat(cb[2]);
        const y2 = parseFloat(cb[4]);
        if ((y1 < 0 || y2 > 1.05) && el.getAttribute("draggable") !== "true") {
          emitForEl(
            el,
            "bounce-easing",
            "template-cliche",
            "warning",
            { timingFunction: tf },
            "Overshoot/spring cubic-bezier easing on a non-draggable element violates DESIGN.md craft.motion_budget.",
            "Reserve spring overshoot for direct pointer drag/dismiss gestures; use cubic-bezier(0.2, 0, 0, 1) for UI states.",
          );
        }
      }
    }

    /* Collect micro-kickers & numbered section labels & emoji icons */
    const directText = norm(el.textContent);
    if (directText && el.children.length === 0) {
      if (
        /^0[1-9]\s*(?:\/|—|-|\||·|\.)\s*\S+/u.test(directText) ||
        /^0[1-9]$/u.test(directText)
      ) {
        numberedLabels.push(el);
      }
      const fs = parseFloat(st.fontSize) || 16;
      const ls = parseFloat(st.letterSpacing) || 0;
      const isUpper =
        st.textTransform === "uppercase" ||
        (directText.length >= 4 &&
          /^[A-Z0-9\s/&·.-]+$/.test(directText) &&
          /[A-Z]{3}/.test(directText));
      if (fs <= 14 && isUpper && ls >= 0.5 && directText.length <= 42) {
        const nextHeading =
          (el.nextElementSibling &&
            el.nextElementSibling.matches("h1,h2,h3") &&
            el.nextElementSibling) ||
          (el.parentElement &&
            el.parentElement.nextElementSibling &&
            el.parentElement.nextElementSibling.matches("h1,h2,h3") &&
            el.parentElement.nextElementSibling);
        if (nextHeading) kickers.push(el);
      }
      if (
        (EMOJI_ONLY_RE.test(directText) && !el.closest("p,li,blockquote")) ||
        (el.matches("h1,h2,h3,button,a") && LEADING_EMOJI_RE.test(directText))
      ) {
        emitForEl(
          el,
          "emoji-as-icon",
          "template-cliche",
          "error",
          { text: directText.slice(0, DIAGNOSTIC_PREVIEW_CHARS) },
          "Unicode emoji used as UI icon or heading ornament reads as uncrafted placeholder chrome.",
          "Replace emoji with crisp vector SVG iconography ('agent-do design asset svg --pure-vector') or clean typography.",
        );
      }
    }
  }

  /* 28. scroll-fade-spam (scan all displayed elements once O(N), including opacity:0 pre-scroll wrappers; allow depth-stage plates) */
  for (const el of allElements) {
    if (!(el instanceof Element) || !isDisplayed(el)) continue;
    if (el.closest('[data-asset-kind="depth-stage"],.nb-depth-stage')) continue;
    const st = getComputedStyle(el);
    const animTimeline = st.animationTimeline || "";
    if (
      el.hasAttribute("data-aos") ||
      el.hasAttribute("data-scroll-reveal") ||
      /\b(view|scroll)\s*\(/i.test(animTimeline)
    ) {
      emitForEl(
        el,
        "scroll-fade-spam",
        "template-cliche",
        "error",
        { animationTimeline: animTimeline || "scroll-reveal-attr" },
        "Scroll-triggered reveal wrapper violates DESIGN.md craft.motion_budget (scroll fade-ins are forbidden outside depth-stage plates).",
        "Render content visible at rest (opacity: 1, transform: none) and remove scroll-reveal attributes/timelines.",
      );
    }
  }

  /* 10. cream-palette (only approved if DESIGN.md explicitly locked a warm cream token, never by proximity to #FFFFFF) */
  const hasApprovedWarmCream = approvedColors.some(
    (ac) =>
      ac[0] >= 244 &&
      ac[0] > ac[1] &&
      ac[1] >= ac[2] &&
      ac[0] - ac[2] >= 4 &&
      colorDistSq(pageBg, ac) <= 64,
  );
  if (isCreamGround && sawTerracottaAccent && !hasApprovedWarmCream) {
    emitForEl(
      terracottaEl || document.body,
      "cream-palette",
      "template-cliche",
      "error",
      { page_rgb: pageBg.slice(0, 3) },
      "Unapproved warm cream (#FAF8F5) + terracotta combination bypasses DESIGN.md surface and primary tokens.",
      "Run 'agent-do design init' to deal an orthogonal human material archetype and lock its DESIGN.md tokens.",
    );
  }

  /* 11. italic-word-in-h1 (covers 1-2 italic words inside roman H1/H2 + unapproved italic-serif-display H1) & 12. hero-eyebrow-chip & 22. overused-font */
  const h1List = visibleElements.filter((e) => e.localName === "h1");
  const h1AndH2 = visibleElements.filter(
    (e) => e.localName === "h1" || e.localName === "h2",
  );
  const approvedCopy = String(config.designCopy || "");

  for (const h of h1AndH2) {
    const hSt = getComputedStyle(h);
    const totalWords = norm(h.textContent).split(" ").filter(Boolean);
    if (!h.hasAttribute("data-authored-emphasis")) {
      const italicNodes = [...h.querySelectorAll("em,i,span")].filter((n) => {
        if (n.hasAttribute("data-authored-emphasis")) return false;
        return getComputedStyle(n).fontStyle === "italic";
      });
      if (
        italicNodes.length >= 1 &&
        italicNodes.length <= 2 &&
        hSt.fontStyle !== "italic" &&
        totalWords.length >= 3
      ) {
        const emWords = italicNodes.flatMap((n) =>
          norm(n.textContent).split(" ").filter(Boolean),
        );
        const phrase = italicNodes.map((n) => norm(n.textContent)).join(" ");
        const inCopy = phrase && approvedCopy.includes("*" + phrase + "*");
        if (emWords.length >= 1 && emWords.length <= 2 && !inCopy) {
          emitForEl(
            h,
            "italic-word-in-h1",
            "template-cliche",
            "error",
            {
              alias: "italic-serif-display",
              italic_words: emWords,
              heading_words: totalWords.length,
            },
            "Single italic emphasis word inside a roman display heading is a stock editorial heading cliche.",
            "Set the entire display heading in one confident voice/weight, or mark genuine user-authored emphasis in DESIGN.md.",
          );
        }
      }
    }
    if (h.localName === "h1") {
      const primaryFont = hSt.fontFamily
        .replace(/["']/g, "")
        .split(",")[0]
        .trim()
        .toLowerCase();
      if (
        hSt.fontStyle === "italic" &&
        AI_ITALIC_SERIFS.has(primaryFont) &&
        !approvedFonts.has(primaryFont)
      ) {
        emitForEl(
          h,
          "italic-word-in-h1",
          "template-cliche",
          "error",
          { alias: "italic-serif-display", fontFamily: primaryFont },
          "Unapproved all-italic display serif H1 bypasses DESIGN.md display typography tokens.",
          "Lock an intentional variable display pairing in DESIGN.md via 'agent-do design init'.",
        );
      }
      if (
        OVERUSED_DISPLAY_FONTS.has(primaryFont) &&
        !approvedFonts.has(primaryFont)
      ) {
        emitForEl(
          h,
          "overused-font",
          "template-cliche",
          "error",
          { fontFamily: primaryFont },
          "Display H1 uses overused default typeface '" +
            primaryFont +
            "' without a DESIGN.md lock.",
          "Choose a distinctive human display face with optical sizing (opsz) in DESIGN.md.",
        );
      }

      /* 12. hero-eyebrow-chip (pill/chip badge directly above H1) */
      const hRect = h.getBoundingClientRect();
      const prevCandidates = [];
      if (h.previousElementSibling)
        prevCandidates.push(h.previousElementSibling);
      if (h.parentElement) {
        for (const sib of h.parentElement.children) {
          if (sib === h) break;
          prevCandidates.push(sib);
        }
      }
      for (const cand of prevCandidates) {
        if (!isVisible(cand)) continue;
        const target =
          cand.children.length === 1 &&
          getComputedStyle(cand).display.includes("flex")
            ? cand.firstElementChild
            : cand;
        if (!target) continue;
        const cr = target.getBoundingClientRect();
        const cst = getComputedStyle(target);
        const crad = parseFloat(cst.borderTopLeftRadius) || 0;
        const cbg = parseColor(cst.backgroundColor);
        const cbw = parseFloat(cst.borderTopWidth) || 0;
        const ctext = norm(target.textContent);
        if (
          ctext.length >= 2 &&
          ctext.length <= 48 &&
          cr.height <= 42 &&
          cr.bottom <= hRect.top + 8 &&
          hRect.top - cr.bottom <= 48 &&
          crad >= 10 &&
          ((cbg && cbg[3] > 0.06) || (cbw > 0 && cst.borderTopStyle !== "none"))
        ) {
          emitForEl(
            target,
            "hero-eyebrow-chip",
            "template-cliche",
            "error",
            { text: ctext, borderRadius: crad },
            "Rounded pill/chip eyebrow badge perched directly above H1 is a stock hero template cliche.",
            "Remove the pill badge above H1; open directly with the headline or a plain hairlined dateline/index.",
          );
          break;
        }
      }
    }
  }

  /* 13. kicker-above-heading */
  if (kickers.length >= 3) {
    emitForEl(
      kickers[0],
      "kicker-above-heading",
      "template-cliche",
      "warning",
      { count: kickers.length },
      kickers.length +
        " tracked uppercase micro-kickers stacked above headings creates mechanical section monotony.",
      "Drop repetitive uppercase kickers above every section heading; let the H2 copy carry its own subject.",
    );
  }

  /* 16. numbered-section-labels */
  if (numberedLabels.length >= 2) {
    emitForEl(
      numberedLabels[0],
      "numbered-section-labels",
      "template-cliche",
      "warning",
      {
        count: numberedLabels.length,
        sample: norm(numberedLabels[0].textContent),
      },
      "Decorative '01 / 02' numbered section prefixes without an actual ledger/index table is a stock editorial cliche.",
      "Remove ornamental '01 /' prefixes unless rendering a genuine multi-row reference index.",
    );
  }

  /* 17. thin-border-wide-shadow */
  if (thinBorderWideShadows.length >= 2) {
    emitForEl(
      thinBorderWideShadows[0],
      "thin-border-wide-shadow",
      "template-cliche",
      "warning",
      { count: thinBorderWideShadows.length },
      "Repeated 1px border + wide diffuse drop-shadow containers create generic elevated-card monotony.",
      "Drop diffuse shadows in favor of flat paper/surface hierarchy and crisp 1px --color-rule hairlines.",
    );
  }

  /* 23. flat-type-hierarchy */
  const bodyParas = visibleElements.filter(
    (e) => e.localName === "p" && norm(e.textContent).length >= 30,
  );
  if (h1List.length && bodyParas.length) {
    const h1Size = Math.max(
      ...h1List.map((h) => parseFloat(getComputedStyle(h).fontSize) || 16),
    );
    const bodySizes = bodyParas
      .map((p) => parseFloat(getComputedStyle(p).fontSize) || 16)
      .sort((a, b) => a - b);
    const medBody = bodySizes[Math.floor(bodySizes.length / 2)];
    const minRatio = vw >= 1024 ? 2.0 : 1.55;
    if (medBody > 0 && h1Size / medBody < minRatio) {
      emitForEl(
        h1List[0],
        "flat-type-hierarchy",
        "template-cliche",
        "error",
        {
          h1_px: h1Size,
          body_px: medBody,
          ratio: Math.round((h1Size / medBody) * 100) / 100,
          required_ratio: minRatio,
        },
        "Display H1 to body scale ratio (" +
          (h1Size / medBody).toFixed(2) +
          "x) is too flat for clear focal hierarchy.",
        "Use clamp() display sizing in DESIGN.md so desktop H1 achieves >= 2.2x jump over body prose.",
      );
    }
  }

  /* 24. monotonous-spacing */
  const mainContainer = document.querySelector("main") || document.body;
  if (mainContainer) {
    const topSections = [...mainContainer.children].filter(
      (c) =>
        isVisible(c) &&
        c.matches("section,article,div") &&
        c.getBoundingClientRect().height >= 120,
    );
    if (topSections.length >= 4) {
      const heights = topSections.map((s) => s.getBoundingClientRect().height);
      const pads = topSections.map(
        (s) => parseFloat(getComputedStyle(s).paddingTop) || 0,
      );
      const avgH = heights.reduce((a, b) => a + b, 0) / heights.length;
      const maxDevH = Math.max(...heights.map((h) => Math.abs(h - avgH)));
      const maxDevP = Math.max(...pads) - Math.min(...pads);
      if (avgH > 0 && maxDevH / avgH < 0.08 && maxDevP <= 2) {
        emitForEl(
          topSections[0],
          "monotonous-spacing",
          "template-cliche",
          "warning",
          {
            section_count: topSections.length,
            heights: heights.map(Math.round),
          },
          "4+ consecutive sections share identical height and padding rhythm, producing mechanical template monotony.",
          "Vary section density and vertical cadence between primary focal stage, dense data rows, and quiet breathing room.",
        );
      }
    }
  }

  /* 34 quality & media rules */

  /* 1-4. DESIGN.md token lock rules (when config.designTokens is supplied) */
  if (rawTokens) {
    const GENERIC_FONTS = new Set([
      "serif",
      "sans-serif",
      "monospace",
      "system-ui",
      "ui-sans-serif",
      "ui-serif",
      "ui-monospace",
      "inherit",
    ]);
    for (const el of visibleElements) {
      if (!(el instanceof HTMLElement)) continue;
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) continue;
      const st = getComputedStyle(el);

      if (approvedColors.length) {
        const bg = parseColor(st.backgroundColor);
        if (bg && bg[3] >= 0.85 && !isApprovedColor(bg, 450)) {
          emitForEl(
            el,
            "design-system-color",
            "quality",
            "error",
            { property: "backgroundColor", computed: st.backgroundColor },
            "Computed background color drifts outside locked DESIGN.md color tokens.",
            "Bind background-color to a DESIGN.md CSS custom property (var(--color-*)).",
          );
        }
      }
      if (
        approvedFonts.size &&
        norm(el.textContent).length > 0 &&
        el.children.length === 0
      ) {
        const fam = st.fontFamily
          .replace(/["']/g, "")
          .split(",")[0]
          .trim()
          .toLowerCase();
        if (fam && !GENERIC_FONTS.has(fam) && !approvedFonts.has(fam)) {
          emitForEl(
            el,
            "design-system-font",
            "quality",
            "error",
            { computed_font: fam, approved: [...approvedFonts] },
            "Computed font-family '" +
              fam +
              "' is not declared in DESIGN.md typography tokens.",
            "Use var(--font-display), var(--font-body), or var(--font-mono) from DESIGN.md.",
          );
        }
      }
      if (approvedRadii.length) {
        const rad = parseFloat(st.borderTopLeftRadius) || 0;
        if (rad > 0.5 && rad < 900) {
          const matchesRad = approvedRadii.some(
            (ar) =>
              Math.abs(ar - rad) <= 2 ||
              (ar >= 999 && rad >= Math.min(r.width, r.height) * 0.45),
          );
          if (!matchesRad) {
            emitForEl(
              el,
              "design-system-radius",
              "quality",
              "warning",
              { computed_px: rad, approved_px: approvedRadii },
              "Computed border-radius (" +
                rad +
                "px) is not on the DESIGN.md rounded token scale.",
              "Snap border-radius to a declared DESIGN.md radius token.",
            );
          }
        }
      }
      if (
        (approvedFontSizes.length || maxClampFontPx > 0) &&
        norm(el.textContent).length > 0 &&
        el.children.length === 0
      ) {
        const fs = parseFloat(st.fontSize) || 0;
        if (fs > 0) {
          const inDiscrete = approvedFontSizes.some(
            (afs) => Math.abs(afs - fs) <= 1.5,
          );
          const inClamp =
            fs >=
              Math.min(
                minClampFontPx,
                ...(approvedFontSizes.length
                  ? approvedFontSizes
                  : [minClampFontPx]),
              ) -
                1.5 &&
            fs <=
              Math.max(
                maxClampFontPx,
                ...(approvedFontSizes.length
                  ? approvedFontSizes
                  : [maxClampFontPx]),
              ) +
                1.5;
          if (!inDiscrete && !inClamp) {
            emitForEl(
              el,
              "design-system-font-size",
              "quality",
              "warning",
              { computed_px: fs },
              "Computed font-size (" +
                fs +
                "px) falls outside DESIGN.md typography scale.",
              "Bind font-size to a declared DESIGN.md type role.",
            );
          }
        }
      }
    }
  }

  /* 5. horizontal-overflow */
  const docRoot = document.documentElement;
  if (docRoot.scrollWidth > docRoot.clientWidth + pixel + 0.5) {
    emitForEl(
      docRoot,
      "horizontal-overflow",
      "quality",
      "error",
      {
        scrollWidth: docRoot.scrollWidth,
        clientWidth: docRoot.clientWidth,
        viewport: vw,
      },
      "Document overflows horizontally (" +
        docRoot.scrollWidth +
        "px > " +
        docRoot.clientWidth +
        "px) at " +
        vw +
        "px viewport.",
      "Eliminate fixed min-widths/100vw bleed and ensure responsive grid tracks collapse cleanly at narrow widths.",
    );
  }

  /* 6. clipped-overflow-container (both container scroll overflow on hidden/clip AND word-level clipping) */
  for (const el of visibleElements) {
    if (!(el instanceof HTMLElement)) continue;
    if (el.closest('[data-asset-kind="depth-stage"],.nb-depth-stage')) continue;
    const st = getComputedStyle(el);
    if (
      ["hidden", "clip"].includes(st.overflowX) &&
      el.scrollWidth > el.clientWidth + pixel + 1
    ) {
      emitForEl(
        el,
        "clipped-overflow-container",
        "quality",
        "error",
        { axis: "x", scrollWidth: el.scrollWidth, clientWidth: el.clientWidth },
        "Container clips horizontal content (" +
          el.scrollWidth +
          "px inside " +
          el.clientWidth +
          "px overflow:" +
          st.overflowX +
          ").",
        "Allow content to wrap, widen container, or provide an intentional scrollport (overflow-x: auto).",
      );
    }
    if (
      ["hidden", "clip"].includes(st.overflowY) &&
      !clamps.has(el) &&
      el.scrollHeight > el.clientHeight + pixel + 1
    ) {
      emitForEl(
        el,
        "clipped-overflow-container",
        "quality",
        "error",
        {
          axis: "y",
          scrollHeight: el.scrollHeight,
          clientHeight: el.clientHeight,
        },
        "Container clips vertical content (" +
          el.scrollHeight +
          "px inside " +
          el.clientHeight +
          "px overflow:" +
          st.overflowY +
          ").",
        "Remove fixed height / overflow:hidden clipping so multi-line copy can expand naturally.",
      );
    }
  }

  /* 8. first-viewport-column-overflow, 9. hero-fold-visibility, 10. max-container-uncapped, 11. edge-flush-cards */
  for (const el of visibleElements) {
    if (!(el instanceof HTMLElement)) continue;
    const st = getComputedStyle(el);
    const r = el.getBoundingClientRect();

    if (
      ["flex", "grid", "inline-flex", "inline-grid"].includes(st.display) &&
      r.top < vh &&
      r.bottom > 0 &&
      el.children.length >= 2
    ) {
      const rowKids = [...el.children].filter(
        (c) => isVisible(c) && c.getBoundingClientRect().width > 0,
      );
      if (rowKids.length >= 2) {
        const kRects = rowKids.map((c) => c.getBoundingClientRect());
        const sameRow =
          Math.min(kRects[0].bottom, kRects[1].bottom) >
          Math.max(kRects[0].top, kRects[1].top) + 4;
        if (
          sameRow &&
          kRects.some((kr) => kr.right > r.right + 2 || kr.left < r.left - 2)
        ) {
          emitForEl(
            el,
            "first-viewport-column-overflow",
            "quality",
            "error",
            {
              container_right: Math.round(r.right),
              max_child_right: Math.round(
                Math.max(...kRects.map((k) => k.right)),
              ),
            },
            "Multi-column layout in first viewport overflows its parent column bounds.",
            "Add minmax(0, 1fr) / min-width: 0 on flex/grid children or stack columns cleanly at this breakpoint.",
          );
        }
      }
    }

    if (
      isCardBox(el) &&
      !el.hasAttribute("data-full-bleed") &&
      (r.left <= 2 || r.right >= vw - 2)
    ) {
      emitForEl(
        el,
        "edge-flush-cards",
        "quality",
        "warning",
        { left: Math.round(r.left), right: Math.round(r.right), viewport: vw },
        "Bordered card touches the raw viewport edge without outer page gutter.",
        "Add horizontal page padding (e.g. clamp(16px, 4vw, 48px)) around bordered containers.",
      );
    }
  }

  if (vw >= 1280 && vh >= 800 && h1List.length) {
    const heroH1 = h1List[0];
    const h1r = heroH1.getBoundingClientRect();
    const ctas = visibleElements.filter(
      (e) =>
        e.matches &&
        e.matches('button,a[href],[role="button"]') &&
        !e.closest("nav") &&
        e.getBoundingClientRect().height >= 32,
    );
    const primaryCta = ctas[0] || null;
    const h1Visible = h1r.top >= -4 && h1r.bottom <= vh;
    const ctaVisible =
      !primaryCta || primaryCta.getBoundingClientRect().bottom <= vh;
    if (!h1Visible || !ctaVisible) {
      emitForEl(
        !h1Visible ? heroH1 : primaryCta,
        "hero-fold-visibility",
        "quality",
        "warning",
        {
          h1_bottom: Math.round(h1r.bottom),
          cta_bottom: primaryCta
            ? Math.round(primaryCta.getBoundingClientRect().bottom)
            : null,
          viewport_height: vh,
        },
        "Primary H1 or hero action falls below the desktop first-viewport fold (" +
          vw +
          "x" +
          vh +
          ").",
        "Tighten excessive top hero padding so headline + primary action are immediately visible above the fold.",
      );
    }
  }

  if (vw >= 1600) {
    for (const el of visibleElements) {
      if (!(el instanceof HTMLElement)) continue;
      if (!el.matches("main,section,header")) continue;
      if (el.hasAttribute("data-full-bleed")) continue;
      const r = el.getBoundingClientRect();
      if (r.width > 1600) {
        const innerCapped = [
          ...el.querySelectorAll("div,section,article"),
        ].some(
          (child) =>
            child.getBoundingClientRect().width <= 1560 &&
            child.getBoundingClientRect().width >= 400,
        );
        if (!innerCapped && norm(el.textContent).length >= 80) {
          emitForEl(
            el,
            "max-container-uncapped",
            "quality",
            "warning",
            { rendered_width: Math.round(r.width), viewport: vw },
            "Content stretches uncapped across " +
              Math.round(r.width) +
              "px without a centered max-width container.",
            "Cap primary reading/grid containers (e.g. max-width: 1280px..1440px; margin-inline: auto).",
          );
        }
      }
    }
  }

  /* 13. tap-target-undersized (at <= 768px) */
  if (vw <= 768) {
    const tapTargets = [];
    for (const el of visibleElements) {
      if (!(el instanceof Element) || !el.matches) continue;
      if (
        !el.matches(
          'button,a[href],input,select,textarea,summary,[role="button"],[role="tab"],[role="switch"]',
        )
      )
        continue;
      if (
        el.localName === "a" &&
        el.closest("p,li,blockquote,figcaption") &&
        getComputedStyle(el).display === "inline"
      ) {
        continue;
      }
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) continue;
      tapTargets.push({ el, r });
      if (r.width < 44 - pixel || r.height < 44 - pixel) {
        emitForEl(
          el,
          "tap-target-undersized",
          "quality",
          "warning",
          {
            width: Math.round(r.width),
            height: Math.round(r.height),
            min_px: 44,
          },
          "Interactive control (" +
            Math.round(r.width) +
            "x" +
            Math.round(r.height) +
            "px) is smaller than 44x44px touch floor at " +
            vw +
            "px.",
          "Ensure interactive controls have min-height: 44px; min-width: 44px (or hit-area padding) on mobile/tablet.",
        );
      }
    }
    for (let i = 0; i < tapTargets.length; i++) {
      for (let j = i + 1; j < tapTargets.length; j++) {
        const a = tapTargets[i];
        const b = tapTargets[j];
        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
        const dx = Math.max(
          0,
          Math.max(a.r.left - b.r.right, b.r.left - a.r.right),
        );
        const dy = Math.max(
          0,
          Math.max(a.r.top - b.r.bottom, b.r.top - a.r.bottom),
        );
        const dist = Math.hypot(dx, dy);
        if (
          dist > 0 &&
          dist < 8 - pixel &&
          (a.r.width < 48 ||
            b.r.width < 48 ||
            a.r.height < 48 ||
            b.r.height < 48)
        ) {
          emitForEl(
            b.el,
            "tap-target-undersized",
            "quality",
            "warning",
            { gap_px: Math.round(dist * 10) / 10, neighbor: selectorFor(a.el) },
            "Adjacent touch controls sit only " +
              dist.toFixed(1) +
              "px apart (< 8px touch separation).",
            "Add at least 8px gap between adjacent interactive touch targets at <= 768px.",
          );
        }
      }
    }
  }

  /* 7. text-occlusion (non-ancestor visible text runs overlapping > 2px) */
  for (let i = 0; i < blockRuns.length; i++) {
    for (let j = i + 1; j < blockRuns.length; j++) {
      const A = blockRuns[i];
      const B = blockRuns[j];
      if (A.el.contains(B.el) || B.el.contains(A.el)) continue;
      const ix =
        Math.min(A.rect.right, B.rect.right) -
        Math.max(A.rect.left, B.rect.left);
      const iy =
        Math.min(A.rect.bottom, B.rect.bottom) -
        Math.max(A.rect.top, B.rect.top);
      if (ix <= 2 || iy <= 2) continue;
      /* Confirm actual word-box collision so staggered L-shaped inline blocks do not false-positive */
      let wordHit = false;
      for (const wa of A.words) {
        for (const wb of B.words) {
          if (
            Math.min(wa.right, wb.right) - Math.max(wa.left, wb.left) > 2 &&
            Math.min(wa.bottom, wb.bottom) - Math.max(wa.top, wb.top) > 2
          ) {
            wordHit = true;
            break;
          }
        }
        if (wordHit) break;
      }
      if (wordHit) {
        emitForEl(
          B.el,
          "text-occlusion",
          "quality",
          "error",
          {
            collides_with: A.selector,
            overlap_px: [Math.round(ix), Math.round(iy)],
          },
          "Rendered text collides with sibling/overlay text (" +
            A.selector +
            ").",
          "Fix positioning, line-height, or z-index stacking so text blocks never overlap.",
        );
      }
    }
  }

  /* Offscreen canvas helper for backdrop-contrast & foreground-plate-text-occlusion */
  const sampleImageAtRects = (imgEl, wordRects) => {
    const ir = imgEl.getBoundingClientRect();
    if (
      ir.width <= 0 ||
      ir.height <= 0 ||
      !imgEl.complete ||
      !imgEl.naturalWidth
    )
      return null;
    const cw = Math.max(1, Math.min(1024, Math.round(ir.width)));
    const ch = Math.max(1, Math.min(1024, Math.round(ir.height)));
    const sx = cw / ir.width;
    const sy = ch / ir.height;
    const c = document.createElement("canvas");
    c.width = cw;
    c.height = ch;
    const ctx = c.getContext("2d", { willReadFrequently: true });
    if (!ctx) return null;
    try {
      ctx.drawImage(imgEl, 0, 0, cw, ch);
      const samples = [];
      for (const wr of wordRects) {
        const x0 = Math.max(0, Math.floor((wr.left - ir.left) * sx));
        const y0 = Math.max(0, Math.floor((wr.top - ir.top) * sy));
        const x1 = Math.min(cw, Math.ceil((wr.right - ir.left) * sx));
        const y1 = Math.min(ch, Math.ceil((wr.bottom - ir.top) * sy));
        if (x1 <= x0 || y1 <= y0) continue;
        const data = ctx.getImageData(x0, y0, x1 - x0, y1 - y0).data;
        let maxAlpha = 0;
        let occludingPixels = 0;
        let totalPixels = 0;
        let rSum = 0;
        let gSum = 0;
        let bSum = 0;
        for (let p = 0; p < data.length; p += 4) {
          totalPixels++;
          const a = data[p + 3];
          if (a > maxAlpha) maxAlpha = a;
          if (a > 32) occludingPixels++;
          rSum += data[p];
          gSum += data[p + 1];
          bSum += data[p + 2];
        }
        samples.push({
          word: wr.text,
          maxAlpha,
          occludingPixels,
          totalPixels,
          avgRgb: totalPixels
            ? [
                rSum / totalPixels,
                gSum / totalPixels,
                bSum / totalPixels,
                maxAlpha / 255,
              ]
            : [0, 0, 0, 0],
        });
      }
      return samples;
    } catch (_tainted) {
      return null;
    }
  };

  /* Typography, Line-Box Physics (12 rules), Viewport-Edge & Contrast (low-contrast + backdrop-contrast) */
  const UNIT_RE =
    /^(?:\/mo|\/yr|\/month|\/year|mo|yr|ms|s|px|rem|kb|mb|gb|tb|hrs?|mins?|days?|%|am|pm|usd|eur)$/i;
  const NUM_START_RE = /^[\u0024\u20ac\u00a3]?\d[\d,.]*$/;

  for (const run of blockRuns) {
    const { el, lines, words, fontSize, lineHeight, text } = run;
    const st = getComputedStyle(el);
    const weight =
      parseInt(st.fontWeight, 10) || (st.fontWeight === "bold" ? 700 : 400);
    const isHeading = /^h[1-6]$/.test(el.localName);
    const isProse = el.matches && el.matches("p,li,blockquote,dd");

    /* 12. body-text-viewport-edge */
    const edgeFloor = vw <= 480 ? 12 : 8;
    const edgeWord = words.find(
      (w) =>
        w.left >= 0 &&
        w.right <= vw &&
        (w.left < edgeFloor - pixel || vw - w.right < edgeFloor - pixel),
    );
    if (edgeWord) {
      emitForEl(
        el,
        "body-text-viewport-edge",
        "quality",
        "error",
        {
          word: edgeWord.text,
          left_px: Math.round(edgeWord.left),
          right_gap_px: Math.round(vw - edgeWord.right),
          min_px: edgeFloor,
        },
        "Text sits closer than " +
          edgeFloor +
          "px to the viewport edge at " +
          vw +
          "px.",
        "Add horizontal container padding (>= 16px on mobile) so copy never crowds the screen bezel.",
      );
    }

    /* 15. straggler (1-word orphan last line on multi-line block) */
    if (lines.length > 1 && lines[lines.length - 1].words.length === 1) {
      const lastWord = lines[lines.length - 1].words[0].text;
      emitForEl(
        el,
        "straggler",
        "quality",
        "error",
        { orphan_word: lastWord, line_count: lines.length },
        "Single-word orphan '" +
          lastWord +
          "' dangles alone on line " +
          lines.length +
          ".",
        isHeading
          ? "Apply text-wrap: balance on headings or adjust max-width/measure."
          : "Apply text-wrap: pretty, tighten/widen measure slightly, or join final pair with a non-breaking space.",
      );
    }

    /* 16. mid-phrase-wrap (protected button/label/nav wrap + number+unit split + config.phrases) */
    const role =
      (el.dataset && (el.dataset.role || el.dataset.designRole)) || null;
    const protectedEl =
      (el.matches && el.matches("button,label,legend,[data-polish-phrase]")) ||
      Boolean(
        el.closest &&
          el.closest("nav") &&
          el.localName === "a" &&
          words.length <= 3,
      ) ||
      ["label", "figure", "caption", "action"].includes(role);
    if (protectedEl && lines.length > 1) {
      emitForEl(
        el,
        "mid-phrase-wrap",
        "quality",
        "error",
        { text, lines: lines.length },
        "Interactive label or protected UI phrase wraps awkwardly across " +
          lines.length +
          " lines.",
        "Add white-space: nowrap, widen control flex space, or shorten the action label.",
      );
    }
    if (lines.length > 1) {
      for (let li = 0; li < lines.length - 1; li++) {
        const endWord = lines[li].words[lines[li].words.length - 1];
        const nextWord = lines[li + 1].words[0];
        if (
          endWord &&
          nextWord &&
          NUM_START_RE.test(endWord.text) &&
          UNIT_RE.test(nextWord.text)
        ) {
          emitForEl(
            el,
            "mid-phrase-wrap",
            "quality",
            "error",
            { split_pair: endWord.text + " / " + nextWord.text },
            "Number and unit ('" +
              endWord.text +
              " " +
              nextWord.text +
              "') split across a line break.",
            "Join number and unit with a non-breaking space (&nbsp;) or white-space: nowrap span.",
          );
        }
      }
      for (const phrase of config.phrases || []) {
        const val = norm(typeof phrase === "string" ? phrase : phrase.text);
        if (!val || !text.includes(val)) continue;
        const toks = val.split(" ");
        const flat = lines.flatMap((ln, idx) =>
          ln.words.map((w) => ({ text: w.text, line: idx })),
        );
        for (let s = 0; s <= flat.length - toks.length; s++) {
          if (
            toks.every((t, k) => flat[s + k].text === t) &&
            flat[s].line !== flat[s + toks.length - 1].line
          ) {
            emitForEl(
              el,
              "mid-phrase-wrap",
              "quality",
              "error",
              { phrase: val },
              "Protected phrase '" + val + "' splits across lines.",
              "Wrap protected phrase in a white-space: nowrap span.",
            );
          }
        }
      }
    }

    /* 17. unbalanced-heading */
    if ((el.localName === "h1" || el.localName === "h2") && lines.length >= 2) {
      const firstW = lines[0].right - lines[0].left;
      const lastW =
        lines[lines.length - 1].right - lines[lines.length - 1].left;
      if (firstW > 40 && lastW / firstW < 0.25) {
        emitForEl(
          el,
          "unbalanced-heading",
          "quality",
          "warning",
          {
            first_line_px: Math.round(firstW),
            last_line_px: Math.round(lastW),
            ratio: Math.round((lastW / firstW) * 100) / 100,
          },
          "Multi-line display heading has a stub final line (< 25% of first line width).",
          "Add text-wrap: balance to H1/H2 headings.",
        );
      }
    }

    /* 18. line-length (> 75ch prose measure) */
    if (isProse && lines.length >= 1) {
      for (const ln of lines) {
        const chars =
          ln.words.reduce((acc, w) => acc + w.text.length, 0) +
          Math.max(0, ln.words.length - 1);
        const linePx = ln.right - ln.left;
        if (chars > 85 || linePx > fontSize * 44) {
          emitForEl(
            el,
            "line-length",
            "quality",
            "warning",
            { line_chars: chars, line_width_px: Math.round(linePx) },
            "Body prose measure (" +
              chars +
              " chars) exceeds comfortable 75ch reading width.",
            "Constrain prose blocks to max-width: 65ch (60-72ch optimal reading measure).",
          );
          break;
        }
      }
    }

    /* 19. tight-leading */
    if (isProse && lines.length >= 2 && lineHeight / fontSize < 1.35) {
      emitForEl(
        el,
        "tight-leading",
        "quality",
        "warning",
        {
          ratio: Math.round((lineHeight / fontSize) * 100) / 100,
          fontSize,
          lineHeight,
        },
        "Body paragraph leading (" +
          (lineHeight / fontSize).toFixed(2) +
          ") is tighter than 1.35.",
        "Set body prose line-height between 1.45 and 1.65.",
      );
    }

    /* 22. justified-text */
    if (st.textAlign === "justify" && st.hyphens !== "auto") {
      emitForEl(
        el,
        "justified-text",
        "quality",
        "warning",
        { textAlign: st.textAlign, hyphens: st.hyphens },
        "Justified text without automatic hyphenation produces uneven word-spacing rivers.",
        "Use left-aligned ragged-right copy or enable hyphens: auto with lang set on <html>.",
      );
    }

    /* 23. tiny-text */
    if (fontSize < 12 - 0.1 && !el.closest("sup,sub")) {
      emitForEl(
        el,
        "tiny-text",
        "quality",
        "error",
        { fontSize_px: fontSize },
        "Rendered text (" +
          fontSize +
          "px) falls below the 12px legibility floor.",
        "Increase microcopy/label font-size to at least 12px (0.75rem).",
      );
    }

    /* 24. all-caps-body */
    if (isProse && text.length >= 65) {
      const letters = text.replace(/[^A-Za-z]/g, "");
      const upperRatio = letters.length
        ? letters.replace(/[^A-Z]/g, "").length / letters.length
        : 0;
      if (st.textTransform === "uppercase" || upperRatio > 0.85) {
        emitForEl(
          el,
          "all-caps-body",
          "quality",
          "warning",
          { length: text.length },
          "Long body paragraph set in ALL CAPS severely degrades reading speed.",
          "Reserve uppercase for short datelines/table headers and set prose in sentence case.",
        );
      }
    }

    /* 25. extreme-negative-tracking */
    const lsPx = parseFloat(st.letterSpacing);
    if (Number.isFinite(lsPx) && fontSize > 0 && lsPx / fontSize < -0.055) {
      emitForEl(
        el,
        "extreme-negative-tracking",
        "quality",
        "warning",
        { tracking_em: Math.round((lsPx / fontSize) * 1000) / 1000 },
        "Extreme negative letter-spacing (" +
          (lsPx / fontSize).toFixed(3) +
          "em) causes glyph collisions.",
        "Keep display tracking between -0.02em and -0.045em (never tighter than -0.055em).",
      );
    }

    /* Word-level ancestor clipping check -> 6. clipped-overflow-container */
    for (const w of words) {
      let clippedBy = null;
      for (let p = el; p && p !== document.body; p = hostParent(p)) {
        if (!(p instanceof HTMLElement)) continue;
        const pst = getComputedStyle(p);
        const clipX = ["hidden", "clip"].includes(pst.overflowX);
        const clipY =
          ["hidden", "clip"].includes(pst.overflowY) && !clamps.has(p);
        if (!clipX && !clipY) continue;
        const pb = paddingBounds(p);
        if (
          (clipX &&
            (w.left < pb.left - pixel - 0.5 ||
              w.right > pb.right + pixel + 0.5)) ||
          (clipY &&
            (w.top < pb.top - pixel - 0.5 ||
              w.bottom > pb.bottom + pixel + 0.5))
        ) {
          clippedBy = p;
          break;
        }
      }
      if (clippedBy) {
        emitForEl(
          el,
          "clipped-overflow-container",
          "quality",
          "error",
          { word: w.text, clipped_by: selectorFor(clippedBy) },
          "Word '" +
            w.text +
            "' is clipped by ancestor " +
            selectorFor(clippedBy) +
            ".",
          "Widen or unclip ancestor container so rendered glyphs never slice off.",
        );
        break;
      }
    }

    /* 27. low-contrast & 28. backdrop-contrast */
    const fgParsed = parseColor(st.color);
    if (fgParsed && fgParsed[3] > 0.05) {
      const {
        rgb: bgRgb,
        hasComplexBackdrop,
        backdropNode,
      } = compositedBgFor(el);
      const effOp = Number(st.opacity);
      const fgBlend = blendOver(
        [
          fgParsed[0],
          fgParsed[1],
          fgParsed[2],
          fgParsed[3] * (Number.isFinite(effOp) ? effOp : 1),
        ],
        bgRgb,
      );
      const isLargeText =
        fontSize >= 24 || (fontSize >= 18.66 && weight >= 700);
      const minContrast = isLargeText ? 3.0 : 4.5;
      const ratio = contrastRatio(fgBlend, bgRgb);

      if (!hasComplexBackdrop && ratio < minContrast) {
        emitForEl(
          el,
          "low-contrast",
          "quality",
          "error",
          {
            contrast_ratio: Math.round(ratio * 100) / 100,
            required_ratio: minContrast,
            fg_rgb: fgBlend.slice(0, 3).map(Math.round),
            bg_rgb: bgRgb.slice(0, 3).map(Math.round),
          },
          "Text contrast ratio (" +
            ratio.toFixed(2) +
            ":1) fails WCAG AA (" +
            minContrast +
            ":1 required).",
          "Darken/lighten ink token (--color-on-surface / --color-muted) against surface ground to achieve >= " +
            minContrast +
            ":1.",
        );
      }

      if (hasComplexBackdrop && backdropNode) {
        const bst = getComputedStyle(backdropNode);
        const gradColors = (
          bst.backgroundImage.match(
            /(?:rgba?|oklch|oklab|hsla?)\([^)]+\)|#[0-9a-f]{3,8}/gi,
          ) || []
        )
          .map((c) => parseColor(c))
          .filter(Boolean);
        if (gradColors.length) {
          /* Rasterize gradient stops onto offscreen canvas to measure true worst-stop backdrop contrast */
          const gc = document.createElement("canvas");
          gc.width = 64;
          gc.height = 1;
          const gctx = gc.getContext("2d", { willReadFrequently: true });
          let worst = Infinity;
          if (gctx) {
            const lg = gctx.createLinearGradient(0, 0, 64, 0);
            gradColors.forEach((col, idx) => {
              const stop =
                gradColors.length === 1 ? 0 : idx / (gradColors.length - 1);
              const comp = blendOver(col, bgRgb);
              lg.addColorStop(
                stop,
                "rgb(" +
                  Math.round(comp[0]) +
                  "," +
                  Math.round(comp[1]) +
                  "," +
                  Math.round(comp[2]) +
                  ")",
              );
            });
            gctx.fillStyle = lg;
            gctx.fillRect(0, 0, 64, 1);
            const gd = gctx.getImageData(0, 0, 64, 1).data;
            for (let p = 0; p < gd.length; p += 16) {
              const sampleBg = [gd[p], gd[p + 1], gd[p + 2], 1];
              const sampleFg = blendOver(fgParsed, sampleBg);
              worst = Math.min(worst, contrastRatio(sampleFg, sampleBg));
            }
          }
          if (worst < minContrast) {
            emitForEl(
              el,
              "backdrop-contrast",
              "quality",
              "error",
              {
                worst_contrast_ratio: Math.round(worst * 100) / 100,
                required_ratio: minContrast,
              },
              "Text over gradient backdrop drops to " +
                worst.toFixed(2) +
                ":1 contrast (< " +
                minContrast +
                ":1).",
              "Add an opaque/scrim surface token behind text or adjust gradient stops to preserve WCAG contrast across every stop.",
            );
          }
        }
      }

      /* Also check if text sits visually over an overlapping background <img> */
      for (const img of visibleElements) {
        if (img.localName !== "img" || el.contains(img)) continue;
        if (
          (img.hasAttribute("data-depth-layer") &&
            img.getAttribute("data-depth-layer") === "fg") ||
          (img.hasAttribute("data-plate-role") &&
            img.getAttribute("data-plate-role") === "fg")
        )
          continue;
        if (img.classList && img.classList.contains("nb-plate-fg")) continue;
        const ir = img.getBoundingClientRect();
        const er = el.getBoundingClientRect();
        if (
          Math.min(ir.right, er.right) - Math.max(ir.left, er.left) > 8 &&
          Math.min(ir.bottom, er.bottom) - Math.max(ir.top, er.top) > 8 &&
          bgRgb[3] < 0.85
        ) {
          const samples = sampleImageAtRects(img, words.slice(0, 8));
          if (samples && samples.length) {
            let worstImgRatio = Infinity;
            for (const s of samples) {
              if (s.maxAlpha < 16) continue;
              const compBg = blendOver(s.avgRgb, bgRgb);
              const compFg = blendOver(fgParsed, compBg);
              worstImgRatio = Math.min(
                worstImgRatio,
                contrastRatio(compFg, compBg),
              );
            }
            if (worstImgRatio < minContrast) {
              emitForEl(
                el,
                "backdrop-contrast",
                "quality",
                "error",
                {
                  backdrop_contrast_ratio:
                    Math.round(worstImgRatio * 100) / 100,
                  required_ratio: minContrast,
                  media: selectorFor(img),
                },
                "Text overlaid on raster media drops to " +
                  worstImgRatio.toFixed(2) +
                  ":1 contrast (< " +
                  minContrast +
                  ":1).",
                "Apply a local tonal scrim (--surface-scrim) or reposition copy onto a quiet inpainted background zone.",
              );
            }
          }
        }
      }
    }
  }

  /* 20. skipped-heading & 21. heading-rhythm */
  const headings = visibleElements.filter((e) => /^h[1-6]$/.test(e.localName));
  let prevLevel = 0;
  for (const h of headings) {
    const level = parseInt(h.localName.slice(1), 10);
    if (prevLevel > 0 && level > prevLevel + 1) {
      emitForEl(
        h,
        "skipped-heading",
        "quality",
        "warning",
        { previous: "h" + prevLevel, current: "h" + level },
        "Heading hierarchy jumps from <h" +
          prevLevel +
          "> to <h" +
          level +
          ">, skipping intermediate level.",
        "Use sequential semantic heading levels (h1 -> h2 -> h3) and style visual size via CSS classes.",
      );
    }
    prevLevel = level;

    if (
      level >= 2 &&
      level <= 4 &&
      h.previousElementSibling &&
      h.nextElementSibling
    ) {
      const prevEl = h.previousElementSibling;
      const nextEl = h.nextElementSibling;
      if (
        isVisible(prevEl) &&
        isVisible(nextEl) &&
        prevEl.matches("p,ul,ol,div")
      ) {
        const hr = h.getBoundingClientRect();
        const pr = prevEl.getBoundingClientRect();
        const nr = nextEl.getBoundingClientRect();
        const topGap = hr.top - pr.bottom;
        const bottomGap = nr.top - hr.bottom;
        if (topGap > 2 && bottomGap > 12 && bottomGap > topGap * 1.45) {
          emitForEl(
            h,
            "heading-rhythm",
            "quality",
            "warning",
            {
              top_gap_px: Math.round(topGap),
              bottom_gap_px: Math.round(bottomGap),
            },
            "Heading sits closer to the preceding block (" +
              Math.round(topGap) +
              "px) than to the content it introduces (" +
              Math.round(bottomGap) +
              "px).",
            "Set margin-top >= 1.5x margin-bottom on section subheadings to preserve Gestalt grouping.",
          );
        }
      }
    }
  }

  /* 26. duplicate-sentences */
  for (const [sentence, els] of sentenceGroups.entries()) {
    if (els.length > 1) {
      emitForEl(
        els[1],
        "duplicate-sentences",
        "quality",
        "error",
        { sentence, occurrences: els.length },
        "Duplicate prose sentence rendered " + els.length + " times on page.",
        "Deduplicate repeated copy so every section advances distinct product information.",
      );
    }
  }

  /* 29. broken-image, 30. gray-placeholder-box, 31. uncredited-external-media */
  const PLACEHOLDER_URL_RE =
    /(?:placehold\.co|via\.placeholder\.com|placekitten\.com|picsum\.photos|dummyimage\.com|unsplash\.com\/random)/i;
  const hasCreditFooter = Boolean(
    document.querySelector(
      "[data-photo-credits],[data-asset-credits],.photo-credits,footer [data-credit-id]",
    ) ||
      /wikimedia|cc-by|cc0|photograph by|photo credit/i.test(
        document.querySelector("footer")?.textContent || "",
      ),
  );

  for (const el of visibleElements) {
    if (el.localName === "img") {
      const src = el.getAttribute("src") || "";
      if (PLACEHOLDER_URL_RE.test(src)) {
        emitForEl(
          el,
          "gray-placeholder-box",
          "quality",
          "error",
          { src },
          "Placeholder image service URL (" +
            src.slice(0, DIAGNOSTIC_PREVIEW_CHARS) +
            ") shipped in live DOM.",
          "Replace placeholder URL with real composable assets via 'agent-do design asset photo|svg|layers'.",
        );
      }
      if (!el.complete || el.naturalWidth === 0) {
        emitForEl(
          el,
          "broken-image",
          "quality",
          "error",
          { src, complete: el.complete, naturalWidth: el.naturalWidth },
          "Image failed to load (naturalWidth === 0).",
          "Fix broken asset path or generate the missing asset via 'agent-do design asset'.",
        );
      }
      const altPresent = el.hasAttribute("alt");
      const isExternalHttp =
        /^https?:\/\//i.test(src) && !src.startsWith(location.origin);
      const needsPhotoCredit =
        isExternalHttp ||
        /wikimedia|commons/i.test(src) ||
        el.hasAttribute("data-requires-credit");
      if (
        !altPresent ||
        (needsPhotoCredit &&
          !el.hasAttribute("data-credit-id") &&
          !hasCreditFooter)
      ) {
        emitForEl(
          el,
          "uncredited-external-media",
          "quality",
          !altPresent ? "error" : "warning",
          {
            src: src.slice(0, DIAGNOSTIC_PREVIEW_CHARS),
            has_alt: altPresent,
            has_credit: hasCreditFooter,
          },
          !altPresent
            ? "Image element is missing an alt attribute."
            : "External photography lacks Wikimedia/license credit metadata (data-credit-id or footer PhotoCredits).",
          "Import photography through 'agent-do design asset photo' and render <PhotoCredits /> with proper alt text.",
        );
      }
    } else if (el instanceof HTMLElement && el.matches("div,figure,aside")) {
      const r = el.getBoundingClientRect();
      const txt = norm(el.textContent);
      if (
        r.width >= 120 &&
        r.height >= 80 &&
        !el.querySelector("img,svg,canvas,video,iframe,input,table") &&
        (txt.length === 0 ||
          /^(?:image|photo|placeholder|screenshot|video|chart|diagram|media)(?:\s+placeholder|\s+here)?$/i.test(
            txt,
          ))
      ) {
        const bg = parseColor(getComputedStyle(el).backgroundColor);
        if (bg && bg[3] >= 0.4) {
          const [, s, l] = rgbToHsl(bg);
          if (
            s < 0.06 &&
            l >= 0.68 &&
            l <= 0.94 &&
            colorDistSq(bg, pageBg) > 64
          ) {
            emitForEl(
              el,
              "gray-placeholder-box",
              "quality",
              "error",
              {
                width: Math.round(r.width),
                height: Math.round(r.height),
                text: txt,
              },
              "Empty gray placeholder box rendered in place of real visual media or live product UI.",
              "Replace wireframe box with live HTML product UI or composable media from 'agent-do design asset'.",
            );
          }
        }
      }
    }
  }

  /* 32. content-hidden-at-rest (in-flow content invisible at rest due to dead scroll-reveal or opacity: 0) */
  for (const el of allElements) {
    if (!(el instanceof HTMLElement)) continue;
    if (!isDisplayed(el)) continue;
    if (el.matches("html,body,input,option")) continue;
    if (
      el.getAttribute("aria-hidden") === "true" ||
      el.hasAttribute("data-agent-do-ignore")
    )
      continue;
    if (
      el.closest(
        '[role="dialog"],[role="tooltip"],[role="menu"],[popover],details:not([open])',
      )
    )
      continue;
    const st = getComputedStyle(el);
    if (["fixed", "absolute"].includes(st.position)) continue;
    if (isSrOnly(el, st)) continue;
    const op = Number(st.opacity);
    const hidden = op === 0 || st.visibility === "hidden";
    if (!hidden) continue;
    const r = el.getBoundingClientRect();
    if (
      r.width >= 24 &&
      r.height >= 16 &&
      (norm(el.textContent).length > 0 || el.querySelector("img,svg"))
    ) {
      emitForEl(
        el,
        "content-hidden-at-rest",
        "quality",
        "error",
        {
          opacity: op,
          visibility: st.visibility,
          rect: [Math.round(r.width), Math.round(r.height)],
        },
        "In-flow content occupies " +
          Math.round(r.width) +
          "x" +
          Math.round(r.height) +
          "px while invisible at rest (opacity:0 / visibility:hidden).",
        "Remove dead scroll-reveal initial opacity:0 styles so all page sections render legible at rest.",
      );
    }
  }

  /* 33. depth-stage-seam-or-crop & 34. foreground-plate-text-occlusion */
  const depthStages = visibleElements.filter(
    (e) =>
      e.matches && e.matches('[data-asset-kind="depth-stage"],.nb-depth-stage'),
  );
  for (const stage of depthStages) {
    const sr = stage.getBoundingClientRect();
    const sst = getComputedStyle(stage);
    const maxShiftVar =
      parseFloat(sst.getPropertyValue("--max-shift")) ||
      parseFloat(stage.getAttribute("data-max-shift") || "0") ||
      0;
    const rawBleedProp = (sst.getPropertyValue("--bleed") || "").trim();
    let bleedVar =
      parseFloat(rawBleedProp) ||
      parseFloat(stage.getAttribute("data-bleed") || "0") ||
      0;
    if (!bleedVar && rawBleedProp.startsWith("calc(")) {
      const multMatch = rawBleedProp.match(/\*\s*([0-9]+(?:\.[0-9]+)?)/);
      const addMatch = rawBleedProp.match(/\+\s*([0-9]+(?:\.[0-9]+)?)px/);
      if (multMatch && maxShiftVar > 0) {
        bleedVar = maxShiftVar * parseFloat(multMatch[1]);
      } else if (addMatch && maxShiftVar > 0) {
        bleedVar = maxShiftVar + parseFloat(addMatch[1]);
      }
    }

    if (maxShiftVar > 0 && bleedVar < maxShiftVar) {
      emitForEl(
        stage,
        "depth-stage-seam-or-crop",
        "quality",
        "error",
        { bleed_px: bleedVar, max_shift_px: maxShiftVar },
        "Depth stage --bleed (" +
          bleedVar +
          "px) is smaller than --max-shift (" +
          maxShiftVar +
          "px), exposing parallax edge seams.",
        "Set --bleed > --max-shift (e.g. --bleed: 28px; --max-shift: 18px) with overflow: hidden on the stage.",
      );
    } else {
      const plates = [
        ...stage.querySelectorAll("img,[data-depth-layer]"),
      ].filter((p) => isVisible(p));
      for (const plate of plates) {
        if (maxShiftVar > 0) {
          const pr = plate.getBoundingClientRect();
          const leftBleed = sr.left - pr.left;
          const rightBleed = pr.right - sr.right;
          if (
            leftBleed < maxShiftVar - 2 &&
            rightBleed < maxShiftVar - 2 &&
            bleedVar === 0
          ) {
            emitForEl(
              plate,
              "depth-stage-seam-or-crop",
              "quality",
              "warning",
              {
                left_bleed_px: Math.round(leftBleed),
                right_bleed_px: Math.round(rightBleed),
                max_shift_px: maxShiftVar,
              },
              "Depth plate lacks overscan bleed margin for its declared parallax shift.",
              "Apply negative inset or scale overscan >= --max-shift on depth plates.",
            );
          }
        }
      }
    }

    const focalEl = stage.hasAttribute("data-focal-bbox")
      ? stage
      : stage.querySelector("[data-focal-bbox]");
    const focalRaw = focalEl ? focalEl.getAttribute("data-focal-bbox") : null;
    if (focalRaw && vw <= 480 && sr.width > 0) {
      try {
        const bbox = JSON.parse(focalRaw);
        if (Array.isArray(bbox) && bbox.length === 4) {
          const normScale = bbox.some((v) => v > 1) ? 1000 : 1;
          const fx0 = sr.left + (bbox[1] / normScale) * sr.width;
          const fx1 = sr.left + (bbox[3] / normScale) * sr.width;
          if (fx0 < -4 || fx1 > vw + 4) {
            emitForEl(
              stage,
              "depth-stage-seam-or-crop",
              "quality",
              "error",
              { focal_x: [Math.round(fx0), Math.round(fx1)], viewport: vw },
              "Depth stage focal subject (data-focal-bbox) is cropped outside the " +
                vw +
                "px mobile viewport.",
              "Anchor object-position / stage transform to data-focal-bbox center on narrow viewports.",
            );
          }
        }
      } catch (_e) {
        /* ignore malformed attribute */
      }
    }

    /* 34. foreground-plate-text-occlusion: offscreen <canvas> alpha > 32 overlap against overlaid hero H1/H2/CTA words */
    const fgPlates = [
      ...stage.querySelectorAll(
        'img[data-depth-layer="fg"],img[data-plate-role="fg"],img[data-plate="fg"],img[src*="-fg."],.nb-plate-fg,img.fg-plate,[data-depth-layer="fg"] img,[data-plate-role="fg"] img,[data-layer="fg"] img',
      ),
    ].filter((el) => el.localName === "img" && isVisible(el));

    if (fgPlates.length) {
      const heroTargets = blockRuns.filter(
        (run) =>
          run.el.matches &&
          (run.el.matches("h1,h2,button,a[href],[role='button']") ||
            Boolean(run.el.closest("h1,h2,button,a[href]"))),
      );
      for (const fgImg of fgPlates) {
        const ir = fgImg.getBoundingClientRect();
        for (const run of heroTargets) {
          const overlappingWords = run.words.filter(
            (w) =>
              Math.min(w.right, ir.right) - Math.max(w.left, ir.left) > 2 &&
              Math.min(w.bottom, ir.bottom) - Math.max(w.top, ir.top) > 2,
          );
          if (!overlappingWords.length) continue;
          const samples = sampleImageAtRects(fgImg, overlappingWords);
          if (!samples) continue;
          const occluded = samples.filter(
            (s) => s.maxAlpha > 32 && s.occludingPixels >= 2,
          );
          if (occluded.length) {
            emitForEl(
              run.el,
              "foreground-plate-text-occlusion",
              "quality",
              "error",
              {
                plate: selectorFor(fgImg),
                occluded_words: occluded.map((o) => o.word),
                max_alpha: Math.max(...occluded.map((o) => o.maxAlpha)),
              },
              "Foreground RGBA depth plate occludes hero copy/CTA words (" +
                occluded.map((o) => "'" + o.word + "'").join(", ") +
                ") with opaque pixels (alpha > 32).",
              "Shift headline/CTA grid column into the transparent sky/negative-space zone of the foreground cutout or stack foreground plate below hero text at narrow viewports.",
            );
          }
        }
      }
    }
  }

  /* Optional --bolder <selector> focal hierarchy check (structural salience with words ignored) */
  let bolderSkeleton = undefined;
  if (config.bolder && typeof config.bolder === "string") {
    const target = document.querySelector(config.bolder);
    if (!target) {
      bolderSkeleton = {
        selector: config.bolder,
        found: false,
        passed: false,
        conviction_gaps: [
          "Selector '" + config.bolder + "' matched no element in live DOM.",
        ],
      };
    } else {
      const tr = target.getBoundingClientRect();
      const targetBg = compositedBgFor(target).rgb;
      const prevSib = target.previousElementSibling;
      const nextSib = target.nextElementSibling;
      const neighborBg = prevSib
        ? compositedBgFor(prevSib).rgb
        : nextSib
          ? compositedBgFor(nextSib).rgb
          : pageBg;
      const surfaceContrast = contrastRatio(targetBg, neighborBg);

      const targetRuns = blockRuns.filter((r) => target.contains(r.el));
      const fontSizes = targetRuns.map((r) => r.fontSize).sort((a, b) => a - b);
      const maxFs = fontSizes.length ? fontSizes[fontSizes.length - 1] : 16;
      const medFs = fontSizes.length
        ? fontSizes[Math.floor(fontSizes.length / 2)]
        : 16;
      const scaleJump = medFs > 0 ? maxFs / medFs : 1;

      const secArea = Math.max(1, tr.width * tr.height);
      const contentArea = targetRuns.reduce(
        (sum, r) => sum + r.rect.width * r.rect.height,
        0,
      );
      const whitespaceRatio = clamp01(1 - contentArea / secArea);

      const childAreas = [...target.children]
        .filter((c) => isVisible(c))
        .map((c) => {
          const cr = c.getBoundingClientRect();
          return cr.width * cr.height;
        })
        .sort((a, b) => b - a);
      const focalDominance =
        childAreas.length >= 2 && childAreas[1] > 0
          ? childAreas[0] / childAreas[1]
          : 2.0;

      const gaps = [];
      if (scaleJump < 2.5 && surfaceContrast < 1.18) {
        gaps.push(
          "Focal hierarchy flat: display-to-body scale jump is only " +
            scaleJump.toFixed(2) +
            "x (< 2.5x) and section surface blends into neighbors (" +
            surfaceContrast.toFixed(2) +
            ":1).",
        );
      }
      if (whitespaceRatio < 0.28) {
        gaps.push(
          "Cramped density: whitespace ratio is " +
            Math.round(whitespaceRatio * 100) +
            "% (< 28% breathing room).",
        );
      }
      if (childAreas.length >= 3 && focalDominance < 1.35) {
        gaps.push(
          "Equal-weight blocks: top children compete at " +
            focalDominance.toFixed(2) +
            "x area ratio with no primary focal anchor.",
        );
      }

      bolderSkeleton = {
        selector: config.bolder,
        found: true,
        passed: gaps.length === 0,
        metrics: {
          scale_jump: Math.round(scaleJump * 100) / 100,
          surface_contrast: Math.round(surfaceContrast * 100) / 100,
          whitespace_ratio: Math.round(whitespaceRatio * 100) / 100,
          focal_dominance: Math.round(focalDominance * 100) / 100,
        },
        conviction_gaps: gaps,
        recommendation:
          gaps.length === 0
            ? "Section passes the focal hierarchy check with clear spatial and typographic authority."
            : "Scope is sovereign: amplify ONLY '" +
              config.bolder +
              "' using existing DESIGN.md tokens — commit to one bold move (>= 2.5x display jump, asymmetric 70/30 focal split, or committed DESIGN.md surface field shift) without adding new colors or fonts.",
      };
    }
  }

  const errorCount = defects.filter((d) => d.severity === "error").length;
  const warningCount = defects.filter((d) => d.severity === "warning").length;
  const clicheCount = defects.filter(
    (d) => d.category === "template-cliche",
  ).length;
  const qualityCount = defects.filter((d) => d.category === "quality").length;

  const result = {
    clean: errorCount === 0,
    rules_checked: TOTAL_RULES,
    viewport: {
      width: vw,
      height: vh,
      device_pixel_ratio: window.devicePixelRatio || 1,
    },
    summary: {
      total_defects: defects.length,
      error_count: errorCount,
      warning_count: warningCount,
      cliche_count: clicheCount,
      quality_count: qualityCount,
      elements_indexed: elementIndex.length,
      text_blocks_measured: blockRuns.length,
    },
    defects,
    element_index: elementIndex,
  };
  if (bolderSkeleton !== undefined) {
    result.bolder_skeleton = bolderSkeleton;
  }
  return result;
}
