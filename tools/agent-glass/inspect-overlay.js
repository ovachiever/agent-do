/* agent-do glass — Closed-Shadow-DOM Live HUD, 4-Tier React 18/19 V3 SourceMap VLQ Resolver, & Token-Snapped DOM Scrubber */
(function () {
  "use strict";

  const BINDING_NAME = "__agentDoCanvasEmit";
  const HOST_TAG = "agent-do-canvas";
  const TWEAK_ATTR = "data-agent-do-tweaks";
  const FREEZE_ATTR = "data-agent-do-freeze";
  const IGNORE_ATTR = "data-agent-do-ignore";
  const RESERVE_ATTR = "data-agent-do-reserve";
  const CURSOR_ATTR = "data-agent-do-cursor";
  const VLQ_CHARS =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  const VLQ_LOOKUP = Object.create(null);
  for (let i = 0; i < VLQ_CHARS.length; i += 1) {
    VLQ_LOOKUP[VLQ_CHARS.charCodeAt(i)] = i;
  }

  const incomingConfig =
    (typeof window !== "undefined" && window.__AGENT_DO_CANVAS_CONFIG) || {};
  if (
    typeof window !== "undefined" &&
    window.__AGENT_DO_CANVAS__ &&
    window.__AGENT_DO_CANVAS__.mounted
  ) {
    window.__AGENT_DO_CANVAS__.updateConfig(incomingConfig);
    return window.__AGENT_DO_CANVAS__;
  }

  const sourceMapCache = new Map();
  const sourceMapInflight = new Map();
  const tweakRecords = new Map();
  const originalParentOrder = new WeakMap();

  const state = {
    config: normalizeConfig(incomingConfig),
    mode: "interact",
    frozen: false,
    pausedAnimations: [],
    hoveredEl: null,
    // The selection is page elements, or a dragged region with the elements inside it.
    selected: [],
    region: null,
    drag: null,
    tokens: null,
    protoRoutes: [],
    activeProto: null,
    emittedCount: 0,
    lastEvent: null,
    suppressClickUntil: 0,
    live: { state: "idle", message: "", canUndo: false },
    collapsed: false,
    tab: "chat",
    menu: null,
    tokensOpen: false,
    replyThread: null,
    returnFocus: null,
    pending: null,
    progress: null,
    controls: {
      model: "neon",
      harness: "auto",
      effort: "auto",
      effort_explicit: false,
    },
    blade: {
      chat_items: [],
      active_edit_count: 0,
      transactions: [],
      checkpoints: [],
      original: { available: false },
      capabilities: { passive: false },
    },
  };

  const BLADE_WIDTH = 320;
  const HANDLE_WIDTH = 24;
  const RESCAN_MS = 250;
  const COLLAPSED_KEY = "agent-do-glass-collapsed";
  const DRAG_DEADZONE_PX = 6;
  const CLICK_SUPPRESS_MS = 280;
  const LIVE_STATUS_LABELS = {
    idle: "Ready",
    applying: "Working\u2026",
    saved: "Saved \u2713",
    error: "Error",
  };
  const COMPOSER_PLACEHOLDER = "Ask a question or describe a live edit\u2026";
  const TARGET_HINT = "Whole page \u00b7 Hold \u2325 to click or \u2325-drag an area";
  const QUICK_START = [
    ["Target", "Hold \u2325 to click any element or \u2325-drag an area (leave empty for the whole page)."],
    ["Ask", "Inspect layout, audit UX, or question copy in context."],
    ["Edit live", "Rewrite copy, restyle tokens, or restructure layout live in source code. Undo any edit in History."],
  ];
  const SHORTCUT_PREFIX =
    typeof navigator !== "undefined" &&
    /mac|iphone|ipad/i.test(navigator.platform || "")
      ? "\u2318"
      : "Ctrl ";
  const MODELS = {
    neon: "Neon",
    carbon: "Carbon",
    opus: "Opus 5.5",
    sonnet: "Sonnet 5.5",
    astra: "Astra",
    sol: "Sol",
  };
  const EFFORTS = {
    auto: "Auto",
    low: "Low",
    medium: "Medium",
    high: "High",
    xhigh: "XHigh",
    max: "Max",
  };
  const ROUTES = {
    auto: "Auto",
    claude: "Claude",
    agy: "Agy",
    codex: "Codex",
    api: "API",
  };
  adoptControls(controlsFromConfig(incomingConfig));

  /* An effort in the config is one the user asked for on the command line. */
  function controlsFromConfig(cfg) {
    return {
      model: cfg.model,
      harness: cfg.harness,
      ...(cfg.effort ? { effort: cfg.effort, effort_explicit: true } : {}),
    };
  }

  const LANDMARK_SELECTOR =
    'header, nav, main, aside, section, form, table, footer, dialog, [role="tablist"], [role="dialog"]';
  const UNRENDERED_TAGS = /^(?:script|style|noscript|template|link|meta)$/;

  function normalizeConfig(raw) {
    const cfg = raw && typeof raw === "object" ? raw : {};
    return {
      bindingName:
        typeof cfg.bindingName === "string" && cfg.bindingName
          ? cfg.bindingName
          : BINDING_NAME,
      sprites: cfg.sprites && typeof cfg.sprites === "object" ? { ...cfg.sprites } : {},
      tokens:
        cfg.tokens && typeof cfg.tokens === "object" ? { ...cfg.tokens } : {},
      primitives:
        cfg.primitives && typeof cfg.primitives === "object"
          ? { ...cfg.primitives }
          : {},
      protoRoutes: Array.isArray(cfg.protoRoutes)
        ? cfg.protoRoutes.slice()
        : [],
      sourceMaps:
        cfg.sourceMaps && typeof cfg.sourceMaps === "object"
          ? { ...cfg.sourceMaps }
          : {},
      repoRoot: typeof cfg.repoRoot === "string" ? cfg.repoRoot : "",
      showProtoBar: Boolean(cfg.showProtoBar),
      liveEdit: Boolean(cfg.liveEdit),
      watch: Boolean(cfg.watch),
    };
  }

  /* 1. Base64-VLQ V3 SourceMap decoder (zero external deps, <1ms cached) */

  function decodeBase64Utf8(b64) {
    const cleaned = String(b64 || "").replace(/\s+/g, "");
    const binary = atob(cleaned);
    if (typeof TextDecoder !== "undefined") {
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i += 1) {
        bytes[i] = binary.charCodeAt(i);
      }
      return new TextDecoder("utf-8").decode(bytes);
    }
    return decodeURIComponent(escape(binary));
  }

  function decodeDataUrlJson(dataUrl) {
    if (typeof dataUrl !== "string" || !dataUrl.startsWith("data:")) {
      return null;
    }
    const commaIdx = dataUrl.indexOf(",");
    if (commaIdx < 0) {
      return null;
    }
    const header = dataUrl.slice(5, commaIdx).toLowerCase();
    const body = dataUrl.slice(commaIdx + 1);
    try {
      const jsonText = header.includes(";base64")
        ? decodeBase64Utf8(body)
        : decodeURIComponent(body);
      return JSON.parse(jsonText);
    } catch (_err) {
      return null;
    }
  }

  function decodeVlqSegment(str, startIndex, outValues) {
    let idx = startIndex;
    const len = str.length;
    outValues.length = 0;
    while (idx < len) {
      const ch = str.charCodeAt(idx);
      if (ch === 44 || ch === 59) {
        break;
      }
      let vlq = 0;
      let shift = 0;
      let continuation = true;
      while (continuation) {
        if (idx >= len) {
          throw new Error("Truncated VLQ segment");
        }
        const digit = VLQ_LOOKUP[str.charCodeAt(idx)];
        if (digit === undefined) {
          throw new Error("Invalid Base64-VLQ character");
        }
        idx += 1;
        continuation = (digit & 32) !== 0;
        vlq |= (digit & 31) << shift;
        shift += 5;
      }
      const isNegative = (vlq & 1) === 1;
      const magnitude = vlq >>> 1;
      outValues.push(isNegative ? -magnitude : magnitude);
    }
    return idx;
  }

  function compileSingleV3Map(rawMap) {
    if (
      !rawMap ||
      typeof rawMap !== "object" ||
      typeof rawMap.mappings !== "string"
    ) {
      return null;
    }
    const sources = Array.isArray(rawMap.sources) ? rawMap.sources : [];
    const names = Array.isArray(rawMap.names) ? rawMap.names : [];
    const sourceRoot =
      typeof rawMap.sourceRoot === "string" ? rawMap.sourceRoot : "";
    const mappings = rawMap.mappings;
    const lines = [];
    let currentLine = [];
    let genCol = 0;
    let sourceIdx = 0;
    let origLine = 0;
    let origCol = 0;
    let nameIdx = 0;
    const fields = [];

    let idx = 0;
    const len = mappings.length;
    while (idx <= len) {
      if (idx === len || mappings.charCodeAt(idx) === 59) {
        lines.push(currentLine);
        currentLine = [];
        genCol = 0;
        idx += 1;
        continue;
      }
      if (mappings.charCodeAt(idx) === 44) {
        idx += 1;
        continue;
      }
      idx = decodeVlqSegment(mappings, idx, fields);
      if (fields.length >= 1) {
        genCol += fields[0];
        if (fields.length >= 4) {
          sourceIdx += fields[1];
          origLine += fields[2];
          origCol += fields[3];
          let segNameIdx = -1;
          if (fields.length >= 5) {
            nameIdx += fields[4];
            segNameIdx = nameIdx;
          }
          currentLine.push([genCol, sourceIdx, origLine, origCol, segNameIdx]);
        } else {
          currentLine.push([genCol]);
        }
      }
    }

    for (let l = 0; l < lines.length; l += 1) {
      if (lines[l].length > 1) {
        lines[l].sort(function (a, b) {
          return a[0] - b[0];
        });
      }
    }

    return {
      kind: "v3",
      sourceRoot,
      sources,
      names,
      lines,
    };
  }

  function compileSourceMap(rawMap) {
    if (!rawMap || typeof rawMap !== "object") {
      return null;
    }
    if (Array.isArray(rawMap.sections)) {
      const sections = [];
      for (let i = 0; i < rawMap.sections.length; i += 1) {
        const sec = rawMap.sections[i];
        if (!sec || !sec.offset || !sec.map) {
          continue;
        }
        const compiled = compileSingleV3Map(sec.map);
        if (compiled) {
          sections.push({
            lineOffset: Number(sec.offset.line) || 0,
            columnOffset: Number(sec.offset.column) || 0,
            map: compiled,
          });
        }
      }
      return { kind: "indexed", sections };
    }
    return compileSingleV3Map(rawMap);
  }

  function stripBundlerLayerPrefixes(pathText) {
    let out = String(pathText || "");
    let prev = null;
    while (prev !== out) {
      prev = out;
      out = out.replace(/^(?:\([^)]+\)\/)+/, "");
      while (out.startsWith("./")) {
        out = out.slice(2);
      }
    }
    return out;
  }

  function cleanSourcePath(sourcePath, sourceRoot) {
    let joined = String(sourcePath || "").trim();
    if (!joined) {
      return "";
    }
    if (
      sourceRoot &&
      !/^(https?:|webpack-internal:|webpack:|turbopack:|vite:|file:|about:|rsc:|\/)/i.test(
        joined,
      )
    ) {
      const rootClean = String(sourceRoot).replace(/\/+$/, "");
      joined = rootClean
        ? rootClean + "/" + joined.replace(/^\/+/, "")
        : joined;
    }
    for (let pass = 0; pass < 4; pass += 1) {
      const prev = joined;
      joined = joined
        .replace(/^(?:about|rsc):\/\/React\/[^/]+\//i, "")
        .replace(/^webpack-internal:\/\/\/(\.\/)?/i, "")
        .replace(/^turbopack:\/\/\/(\.\/)?/i, "")
        .replace(/^webpack:\/\/[^/]*\//i, "")
        .replace(/^vite:\/\/[^/]*\//i, "")
        .replace(/^file:\/\//i, "")
        .replace(/^https?:\/\/[^/]+\/@fs\//i, "/")
        .replace(/^https?:\/\/[^/]+\//i, "")
        .replace(/^\/@fs\//, "/");
      joined = stripBundlerLayerPrefixes(joined);
      if (joined === prev) {
        break;
      }
    }

    const repoRoot = state.config.repoRoot
      ? state.config.repoRoot.replace(/\/+$/, "")
      : "";
    if (repoRoot && joined.startsWith(repoRoot + "/")) {
      joined = joined.slice(repoRoot.length + 1);
    }
    joined = stripBundlerLayerPrefixes(joined);
    while (joined.startsWith("../")) {
      joined = stripBundlerLayerPrefixes(joined.slice(3));
    }
    const srcMatch = joined.match(
      /(?:^|\/)(src\/.+|app\/.+|pages\/.+|components\/.+)$/,
    );
    if (srcMatch && joined.startsWith("/")) {
      joined = srcMatch[1];
    }
    return joined;
  }

  function lookupInSingleMap(compiled, line1Based, col1Based) {
    const targetLine0 = Math.max(0, Number(line1Based) - 1);
    const targetCol0 = Math.max(0, Number(col1Based || 1) - 1);
    if (!compiled || targetLine0 >= compiled.lines.length) {
      return null;
    }
    const segments = compiled.lines[targetLine0];
    if (!segments || segments.length === 0) {
      return null;
    }
    let lo = 0;
    let hi = segments.length - 1;
    let bestIdx = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >>> 1;
      if (segments[mid][0] <= targetCol0) {
        bestIdx = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    let chosen = bestIdx >= 0 ? segments[bestIdx] : segments[0];
    if (chosen.length < 4) {
      for (let i = Math.max(0, bestIdx); i < segments.length; i += 1) {
        if (segments[i].length >= 4) {
          chosen = segments[i];
          break;
        }
      }
    }
    if (!chosen || chosen.length < 4) {
      return null;
    }
    const rawFile = compiled.sources[chosen[1]];
    if (!rawFile) {
      return null;
    }
    const file = cleanSourcePath(rawFile, compiled.sourceRoot);
    const line = chosen[2] + 1;
    const column = chosen[3] + 1;
    const symbolName =
      chosen[4] >= 0 ? compiled.names[chosen[4]] || null : null;
    return {
      file,
      line,
      column,
      name: symbolName,
      formatted: file + ":" + line + ":" + column,
    };
  }

  function decodeSourceMapPosition(rawOrCompiledMap, line1Based, col1Based) {
    const compiled =
      rawOrCompiledMap &&
      (rawOrCompiledMap.kind === "v3" || rawOrCompiledMap.kind === "indexed")
        ? rawOrCompiledMap
        : compileSourceMap(rawOrCompiledMap);
    if (!compiled) {
      return null;
    }
    if (compiled.kind === "indexed") {
      const targetLine0 = Math.max(0, Number(line1Based) - 1);
      const targetCol0 = Math.max(0, Number(col1Based || 1) - 1);
      let active = null;
      for (let i = 0; i < compiled.sections.length; i += 1) {
        const sec = compiled.sections[i];
        if (
          sec.lineOffset < targetLine0 ||
          (sec.lineOffset === targetLine0 && sec.columnOffset <= targetCol0)
        ) {
          active = sec;
        } else {
          break;
        }
      }
      if (!active) {
        return null;
      }
      const adjLine1 = targetLine0 - active.lineOffset + 1;
      const adjCol1 =
        (targetLine0 === active.lineOffset
          ? targetCol0 - active.columnOffset
          : targetCol0) + 1;
      return lookupInSingleMap(active.map, adjLine1, adjCol1);
    }
    return lookupInSingleMap(compiled, line1Based, col1Based);
  }

  function extractSourceMappingRef(codeText) {
    if (typeof codeText !== "string" || !codeText) {
      return null;
    }
    const regex = /\/\/[#@]\s*sourceMappingURL=([^\s'"]+)/g;
    let match = null;
    let lastUrl = null;
    while ((match = regex.exec(codeText)) !== null) {
      lastUrl = match[1].trim();
    }
    return lastUrl;
  }

  function extractSourceUrlComment(codeText) {
    if (typeof codeText !== "string" || !codeText) {
      return null;
    }
    const match = codeText.match(/\/\/[#@]\s*sourceURL=([^\s'"]+)/);
    return match ? match[1].trim() : null;
  }

  function findInlineDomSourceMap(scriptUrl) {
    const preloaded =
      (typeof window !== "undefined" && window.__AGENT_DO_SOURCEMAPS__) || {};
    const directRaw =
      preloaded[scriptUrl] || state.config.sourceMaps[scriptUrl];
    if (directRaw) {
      const compiled = compileSourceMap(
        typeof directRaw === "string" ? JSON.parse(directRaw) : directRaw,
      );
      if (compiled) {
        sourceMapCache.set(scriptUrl, compiled);
        return compiled;
      }
    }
    if (typeof document === "undefined") {
      return null;
    }
    const docUrlNoHash = String(window.location.href || "").split("#")[0];
    const targetNoHash = String(scriptUrl || "").split("#")[0];
    const scripts = document.querySelectorAll("script");
    let fallbackInlineCompiled = null;
    for (let i = 0; i < scripts.length; i += 1) {
      const s = scripts[i];
      if (s.hasAttribute(IGNORE_ATTR)) {
        continue;
      }
      const text = s.textContent || "";
      if (!text || text.indexOf("sourceMappingURL=") === -1) {
        continue;
      }
      const mapRef = extractSourceMappingRef(text);
      if (!mapRef || !mapRef.startsWith("data:")) {
        continue;
      }
      const declaredUrl = extractSourceUrlComment(text);
      let resolvedDeclared = declaredUrl || "";
      if (declaredUrl) {
        try {
          resolvedDeclared = new URL(declaredUrl, window.location.href).href;
        } catch (_err) {
          resolvedDeclared = declaredUrl;
        }
      }
      const parsedJson = decodeDataUrlJson(mapRef);
      const compiled = compileSourceMap(parsedJson);
      if (!compiled) {
        continue;
      }
      if (
        (declaredUrl &&
          (declaredUrl === scriptUrl || resolvedDeclared === scriptUrl)) ||
        (!declaredUrl &&
          (targetNoHash === docUrlNoHash || targetNoHash === "<anonymous>"))
      ) {
        sourceMapCache.set(scriptUrl, compiled);
        return compiled;
      }
      if (!fallbackInlineCompiled) {
        fallbackInlineCompiled = compiled;
      }
    }
    if (
      fallbackInlineCompiled &&
      (targetNoHash === docUrlNoHash || !scriptUrl)
    ) {
      sourceMapCache.set(scriptUrl, fallbackInlineCompiled);
      return fallbackInlineCompiled;
    }
    return null;
  }

  async function fetchAndCompileSourceMap(scriptUrl, frame) {
    if (!scriptUrl) {
      return null;
    }
    if (sourceMapCache.has(scriptUrl)) {
      return sourceMapCache.get(scriptUrl);
    }
    const inlineCompiled = findInlineDomSourceMap(scriptUrl);
    if (inlineCompiled) {
      return inlineCompiled;
    }
    if (sourceMapInflight.has(scriptUrl)) {
      return await sourceMapInflight.get(scriptUrl);
    }

    const promise = (async function () {
      const isNextJs = Boolean(
        (typeof window !== "undefined" &&
          (window.__NEXT_DATA__ || window.next)) ||
          String(scriptUrl).includes("/_next/"),
      );
      if (isNextJs && frame && typeof fetch === "function") {
        try {
          const params = new URLSearchParams({
            file: scriptUrl,
            methodName: frame.fnName || "<unknown>",
            lineNumber: String(frame.line),
            column: String(frame.column || 1),
            isServer: "false",
          });
          const nextResp = await fetch(
            "/__nextjs_original-stack-frame?" + params.toString(),
            {
              credentials: "same-origin",
            },
          );
          if (nextResp && nextResp.ok) {
            const nextData = await nextResp.json();
            const origFrame =
              nextData && (nextData.originalStackFrame || nextData);
            if (origFrame && origFrame.file) {
              return {
                kind: "nextjs-frame",
                directFrame: {
                  key: scriptUrl + ":" + frame.line + ":" + frame.column,
                  file: cleanSourcePath(origFrame.file, ""),
                  line: Number(origFrame.lineNumber || origFrame.line || 1),
                  column: Number(origFrame.column || 1),
                },
              };
            }
          }
        } catch (_err) {
          /* CSP or non-Next dev server: fall through cleanly to V3 SourceMap */
        }
      }

      if (typeof fetch !== "function" || !/^https?:/i.test(scriptUrl)) {
        sourceMapCache.set(scriptUrl, null);
        return null;
      }

      try {
        const scriptResp = await fetch(scriptUrl, {
          credentials: "same-origin",
        });
        if (!scriptResp || !scriptResp.ok) {
          sourceMapCache.set(scriptUrl, null);
          return null;
        }
        const headerMap =
          scriptResp.headers &&
          (scriptResp.headers.get("SourceMap") ||
            scriptResp.headers.get("X-SourceMap"));
        const codeText = await scriptResp.text();
        const mapRef = headerMap || extractSourceMappingRef(codeText);
        if (!mapRef) {
          sourceMapCache.set(scriptUrl, null);
          return null;
        }
        let rawMap = null;
        if (mapRef.startsWith("data:")) {
          rawMap = decodeDataUrlJson(mapRef);
        } else {
          const mapUrl = new URL(mapRef, scriptUrl).href;
          const mapResp = await fetch(mapUrl, { credentials: "same-origin" });
          if (mapResp && mapResp.ok) {
            rawMap = await mapResp.json();
          }
        }
        const compiled = compileSourceMap(rawMap);
        sourceMapCache.set(scriptUrl, compiled);
        return compiled;
      } catch (_err) {
        sourceMapCache.set(scriptUrl, null);
        return null;
      }
    })();

    sourceMapInflight.set(scriptUrl, promise);
    try {
      return await promise;
    } finally {
      sourceMapInflight.delete(scriptUrl);
    }
  }

  /* 2. 4-tier source & Code-Connect resolver (Svelte/Vue -> React 18/19 -> CSS -> DESIGN.md) */

  const INTERNAL_REACT_FRAME_RE =
    /(?:react-stack-top-frame|react[-_.]jsx[-_.]dev[-_.]runtime|react[-_.]jsx[-_.]runtime|react-dom(?:\.development|\.client)?|node_modules\/react(?:-dom)?\/|jsxDEV|createFiberFrom|renderWithHooks|beginWork)/i;

  const BUNDLER_RUNTIME_FRAME_RE =
    /_next\/static\/chunks\/(?:webpack|main|polyfills|framework|app-pages-internals)|__webpack_require__|options\.factory|react-server-dom|\[turbopack\]|\/@vite\/|node_modules\//i;

  function parseStackFrames(stackInput) {
    const rawStack =
      typeof stackInput === "string"
        ? stackInput
        : stackInput && typeof stackInput.stack === "string"
          ? stackInput.stack
          : "";
    if (!rawStack) {
      return [];
    }
    const frames = [];
    const lines = rawStack.split(/\r?\n/);
    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i].trim();
      if (!line || /^Error(?::|$)/.test(line)) {
        continue;
      }
      let fnName = "";
      let locationPart = "";

      const v8Paren = line.match(/^at\s+(.+?)\s+\((.+):(\d+):(\d+)\)$/);
      if (v8Paren) {
        fnName = v8Paren[1].trim();
        locationPart = v8Paren[2];
        frames.push({
          fnName,
          url: locationPart,
          line: parseInt(v8Paren[3], 10),
          column: parseInt(v8Paren[4], 10),
          raw: line,
        });
        continue;
      }

      const v8Bare = line.match(/^at\s+(.+):(\d+):(\d+)$/);
      if (v8Bare) {
        frames.push({
          fnName: "",
          url: v8Bare[1].trim(),
          line: parseInt(v8Bare[2], 10),
          column: parseInt(v8Bare[3], 10),
          raw: line,
        });
        continue;
      }

      const gecko = line.match(/^(.*?)@(.+):(\d+):(\d+)$/);
      if (gecko) {
        frames.push({
          fnName: gecko[1].trim(),
          url: gecko[2].trim(),
          line: parseInt(gecko[3], 10),
          column: parseInt(gecko[4], 10),
          raw: line,
        });
      }
    }
    return frames;
  }

  function isBundlerRuntimeFrame(frame) {
    if (!frame) {
      return false;
    }
    return (
      BUNDLER_RUNTIME_FRAME_RE.test(frame.url || "") ||
      BUNDLER_RUNTIME_FRAME_RE.test(frame.fnName || "")
    );
  }

  function selectAuthoringReactFrame(frames) {
    for (let i = 0; i < frames.length; i += 1) {
      const frame = frames[i];
      if (
        !frame.url ||
        frame.url.startsWith("node:") ||
        frame.url.includes("inspect-overlay")
      ) {
        continue;
      }
      if (isBundlerRuntimeFrame(frame)) {
        continue;
      }
      if (
        INTERNAL_REACT_FRAME_RE.test(frame.fnName) ||
        INTERNAL_REACT_FRAME_RE.test(frame.url)
      ) {
        continue;
      }
      return frame;
    }
    for (let j = 0; j < frames.length; j += 1) {
      if (frames[j] && !isBundlerRuntimeFrame(frames[j])) {
        return frames[j];
      }
    }
    return null;
  }

  function resolveFrameSync(frame) {
    if (!frame) {
      return null;
    }
    let compiled = sourceMapCache.has(frame.url)
      ? sourceMapCache.get(frame.url)
      : findInlineDomSourceMap(frame.url);
    if (compiled && compiled.kind === "nextjs-frame" && compiled.directFrame) {
      const df = compiled.directFrame;
      return {
        file: df.file,
        line: df.line,
        column: df.column,
        formatted: df.file + ":" + df.line + ":" + df.column,
        mapped: true,
      };
    }
    if (compiled) {
      const decoded = decodeSourceMapPosition(
        compiled,
        frame.line,
        frame.column,
      );
      if (decoded) {
        return { ...decoded, mapped: true };
      }
    }
    if (/\.(tsx|jsx|ts|vue|svelte)$/i.test(frame.url.split("?")[0])) {
      const clean = cleanSourcePath(frame.url.split("?")[0], "");
      return {
        file: clean,
        line: frame.line,
        column: frame.column,
        formatted: clean + ":" + frame.line + ":" + frame.column,
        mapped: false,
      };
    }
    return null;
  }

  async function resolveFrameAsync(frame) {
    if (!frame) {
      return null;
    }
    const syncHit = resolveFrameSync(frame);
    if (syncHit && syncHit.mapped) {
      return syncHit;
    }
    const compiled = await fetchAndCompileSourceMap(frame.url, frame);
    if (compiled && compiled.kind === "nextjs-frame" && compiled.directFrame) {
      const df = compiled.directFrame;
      return {
        file: df.file,
        line: df.line,
        column: df.column,
        formatted: df.file + ":" + df.line + ":" + df.column,
        mapped: true,
      };
    }
    if (compiled) {
      const decoded = decodeSourceMapPosition(
        compiled,
        frame.line,
        frame.column,
      );
      if (decoded) {
        return { ...decoded, mapped: true };
      }
    }
    if (syncHit) {
      return syncHit;
    }
    const fallbackFile = cleanSourcePath(frame.url.split("?")[0], "");
    if (!fallbackFile) {
      return null;
    }
    return {
      file: fallbackFile,
      line: frame.line,
      column: frame.column,
      formatted: fallbackFile + ":" + frame.line + ":" + frame.column,
      mapped: false,
    };
  }

  function findReactFiber(el) {
    let node = el;
    while (node && node !== document.documentElement) {
      const keys = Object.getOwnPropertyNames(node);
      for (let i = 0; i < keys.length; i += 1) {
        const key = keys[i];
        if (
          key.startsWith("__reactFiber$") ||
          key.startsWith("__reactInternalInstance$")
        ) {
          return node[key];
        }
      }
      node = node.parentElement;
    }
    return null;
  }

  function getFiberComponentName(fiber) {
    if (!fiber) {
      return null;
    }
    const type = fiber.type || fiber.elementType;
    if (!type || typeof type === "string") {
      return null;
    }
    if (typeof type === "function") {
      return type.displayName || type.name || null;
    }
    if (typeof type === "object") {
      if (typeof type.displayName === "string" && type.displayName) {
        return type.displayName;
      }
      if (type.render && (type.render.displayName || type.render.name)) {
        return type.render.displayName || type.render.name;
      }
      if (type.type && (type.type.displayName || type.type.name)) {
        return type.type.displayName || type.type.name;
      }
    }
    return null;
  }

  function inspectReactChain(el) {
    const fiber = findReactFiber(el);
    if (!fiber) {
      return null;
    }
    const names = [];
    let debugSource = null;
    let debugStack = null;

    let ownerCursor = fiber;
    let guard = 0;
    const useOwnerChain = Boolean(fiber._debugOwner);
    while (ownerCursor && guard < 120) {
      guard += 1;
      if (
        !debugSource &&
        ownerCursor._debugSource &&
        ownerCursor._debugSource.fileName
      ) {
        debugSource = ownerCursor._debugSource;
      }
      if (!debugStack && ownerCursor._debugStack) {
        debugStack = ownerCursor._debugStack;
      }
      const compName = getFiberComponentName(ownerCursor);
      if (
        compName &&
        !/^(Fragment|Suspense|StrictMode|Profiler|Context\.Provider|Provider|Consumer)$/.test(
          compName,
        ) &&
        names[names.length - 1] !== compName
      ) {
        names.push(compName);
      }
      ownerCursor = useOwnerChain
        ? ownerCursor._debugOwner || ownerCursor.return
        : ownerCursor.return;
    }

    if (!debugSource && !debugStack) {
      let returnCursor = fiber;
      let rGuard = 0;
      while (returnCursor && rGuard < 120) {
        rGuard += 1;
        if (
          !debugSource &&
          returnCursor._debugSource &&
          returnCursor._debugSource.fileName
        ) {
          debugSource = returnCursor._debugSource;
          break;
        }
        if (!debugStack && returnCursor._debugStack) {
          debugStack = returnCursor._debugStack;
          break;
        }
        returnCursor = returnCursor.return;
      }
    }

    names.reverse();
    const reactComponents = names
      .map(function (n) {
        return "<" + n + ">";
      })
      .join(" ");
    return {
      fiber,
      componentNames: names,
      reactComponents,
      debugSource,
      debugStack,
    };
  }

  function resolveTier1CompilerMeta(el) {
    let node = el;
    while (node && node.nodeType === 1 && node !== document.documentElement) {
      const explicitSource =
        node.getAttribute("data-source") ||
        (node.dataset && node.dataset.source);
      if (explicitSource) {
        return {
          tier: 1,
          framework: "data-source",
          sourceFile: cleanSourcePath(explicitSource, ""),
          components: "",
        };
      }
      const astroFile = node.getAttribute("data-astro-source-file");
      if (astroFile) {
        const astroLoc = node.getAttribute("data-astro-source-loc") || "1:1";
        const clean = cleanSourcePath(astroFile, "");
        return {
          tier: 1,
          framework: "astro",
          sourceFile: clean + ":" + astroLoc,
          components:
            "<" +
            clean
              .split("/")
              .pop()
              .replace(/\.astro$/i, "") +
            ">",
        };
      }
      if (
        node.__svelte_meta &&
        node.__svelte_meta.loc &&
        node.__svelte_meta.loc.file
      ) {
        const loc = node.__svelte_meta.loc;
        const clean = cleanSourcePath(loc.file, "");
        const line = Number(loc.line) || 1;
        const col = loc.column !== undefined ? Number(loc.column) + 1 : 1;
        const compName = clean
          .split("/")
          .pop()
          .replace(/\.svelte$/i, "");
        return {
          tier: 1,
          framework: "svelte",
          sourceFile: clean + ":" + line + ":" + col,
          components: compName ? "<" + compName + ">" : "",
        };
      }
      const vueComp =
        node.__vueParentComponent || (node.__vnode && node.__vnode.component);
      if (vueComp) {
        const vueNames = [];
        let vueFile = "";
        let curr = vueComp;
        let guard = 0;
        while (curr && guard < 60) {
          guard += 1;
          const vType = curr.type || {};
          const vName =
            vType.name ||
            vType.__name ||
            (vType.__file
              ? vType.__file
                  .split("/")
                  .pop()
                  .replace(/\.vue$/i, "")
              : "");
          if (vName && vueNames[vueNames.length - 1] !== vName) {
            vueNames.push(vName);
          }
          if (!vueFile && vType.__file) {
            vueFile = cleanSourcePath(vType.__file, "");
          }
          curr = curr.parent;
        }
        if (vueFile) {
          vueNames.reverse();
          return {
            tier: 1,
            framework: "vue",
            sourceFile: vueFile,
            components: vueNames
              .map(function (n) {
                return "<" + n + ">";
              })
              .join(" "),
          };
        }
      }
      node = node.parentElement;
    }
    return null;
  }

  function extractVarDeclarationsFromCssText(
    cssText,
    activeTokens,
    varsInRule,
  ) {
    if (!cssText || !cssText.includes("var(--")) {
      return;
    }
    const declRe =
      /(?:^|;)\s*([a-z-]+)\s*:\s*([^;]*var\(--[^;]+?)(?:\s*!important)?\s*(?=;|$)/gi;
    let match = null;
    while ((match = declRe.exec(cssText)) !== null) {
      const prop = match[1].trim().toLowerCase();
      const val = match[2].trim();
      if (prop && val) {
        activeTokens[prop] = val;
        if (varsInRule) {
          varsInRule.push({ property: prop, value: val });
        }
      }
    }
  }

  function walkCssRules(ruleList, sheetHref, el, matchedRules, activeTokens) {
    if (!ruleList) {
      return;
    }
    for (let i = 0; i < ruleList.length; i += 1) {
      const rule = ruleList[i];
      if (!rule) {
        continue;
      }
      if (rule.type === 1 && rule.selectorText) {
        let matches = false;
        try {
          matches = el.matches(rule.selectorText);
        } catch (_err) {
          matches = false;
        }
        if (matches) {
          const cssText = rule.style ? rule.style.cssText : "";
          const varsInRule = [];
          extractVarDeclarationsFromCssText(cssText, activeTokens, varsInRule);
          if (rule.style) {
            for (let p = 0; p < rule.style.length; p += 1) {
              const prop = rule.style[p];
              const val = rule.style.getPropertyValue(prop).trim();
              if (val.includes("var(--") && !activeTokens[prop]) {
                activeTokens[prop] = val;
                varsInRule.push({ property: prop, value: val });
              }
            }
          }
          matchedRules.push({
            selector: rule.selectorText,
            stylesheet: sheetHref,
            tokens: varsInRule,
            cssText: cssText.slice(0, 240),
          });
        }
      } else if (rule.type === 4 && rule.cssRules) {
        let mediaOk = true;
        if (rule.conditionText && typeof window.matchMedia === "function") {
          try {
            mediaOk = window.matchMedia(rule.conditionText).matches;
          } catch (_err) {
            mediaOk = true;
          }
        }
        if (mediaOk) {
          walkCssRules(
            rule.cssRules,
            sheetHref,
            el,
            matchedRules,
            activeTokens,
          );
        }
      } else if (rule.cssRules) {
        walkCssRules(rule.cssRules, sheetHref, el, matchedRules, activeTokens);
      }
    }
  }

  function resolveTier3Stylesheets(el) {
    const matchedRules = [];
    const activeTokens = {};
    if (!el || typeof document === "undefined" || !document.styleSheets) {
      return { matchedRules, activeTokens, primaryStylesheet: null };
    }
    const inlineStyle = el.getAttribute("style") || "";
    if (inlineStyle.includes("var(--")) {
      extractVarDeclarationsFromCssText(inlineStyle, activeTokens, null);
    }
    const sheets = document.styleSheets;
    for (let s = 0; s < sheets.length; s += 1) {
      const sheet = sheets[s];
      const owner = sheet.ownerNode;
      if (
        owner &&
        owner.nodeType === 1 &&
        (owner.hasAttribute(IGNORE_ATTR) || owner.hasAttribute(TWEAK_ATTR))
      ) {
        continue;
      }
      let rules = null;
      try {
        rules = sheet.cssRules;
      } catch (_err) {
        continue;
      }
      const href = sheet.href
        ? cleanSourcePath(sheet.href.split("?")[0], "")
        : "<inline-style>";
      walkCssRules(rules, href, el, matchedRules, activeTokens);
    }
    let primaryStylesheet = null;
    for (let i = matchedRules.length - 1; i >= 0; i -= 1) {
      if (
        matchedRules[i].stylesheet &&
        matchedRules[i].stylesheet !== "<inline-style>"
      ) {
        primaryStylesheet = matchedRules[i].stylesheet;
        break;
      }
    }
    return { matchedRules, activeTokens, primaryStylesheet };
  }

  function resolveTier4CodeConnect(el, componentNames) {
    const primitives = state.config.primitives || {};
    const keys = Object.keys(primitives);
    if (keys.length === 0) {
      return null;
    }
    const extractImport = function (entry) {
      if (typeof entry === "string") {
        return entry;
      }
      if (entry && typeof entry === "object") {
        return entry.import || entry.snippet || entry.path || null;
      }
      return null;
    };
    if (Array.isArray(componentNames)) {
      for (let i = componentNames.length - 1; i >= 0; i -= 1) {
        const comp = componentNames[i];
        if (primitives[comp]) {
          return extractImport(primitives[comp]);
        }
        const ciKey = keys.find(function (k) {
          return k.toLowerCase() === comp.toLowerCase();
        });
        if (ciKey) {
          return extractImport(primitives[ciKey]);
        }
      }
    }
    if (el && el.nodeType === 1) {
      for (let i = 0; i < keys.length; i += 1) {
        const key = keys[i];
        const entry = primitives[key];
        const selector =
          entry && typeof entry === "object" && entry.selector
            ? entry.selector
            : /^[.#\[]/.test(key) || /^[a-z]+(\.[a-z0-9_-]+)?$/i.test(key)
              ? key
              : null;
        if (selector) {
          try {
            if (el.matches(selector)) {
              return extractImport(entry);
            }
          } catch (_err) {
            /* ignore non-selector primitive key */
          }
        }
      }
    }
    return null;
  }

  function formatDebugSource(ds) {
    const clean = cleanSourcePath(ds.fileName, "");
    const line = Number(ds.lineNumber) || 1;
    const col = Number(ds.columnNumber) || 1;
    return clean + ":" + line + ":" + col;
  }

  function resolveElementSync(el) {
    if (!el || el.nodeType !== 1) {
      return null;
    }
    const tier1 = resolveTier1CompilerMeta(el);
    const reactInfo = inspectReactChain(el);
    const tier3 = resolveTier3Stylesheets(el);

    let sourceFile = tier1 ? tier1.sourceFile : null;
    let sourceTier = tier1 ? "tier1:" + tier1.framework : null;
    let reactComponents =
      (reactInfo && reactInfo.reactComponents) ||
      (tier1 && tier1.components) ||
      "";
    const componentNames = (reactInfo && reactInfo.componentNames) || [];

    if (!sourceFile && reactInfo) {
      if (reactInfo.debugSource) {
        sourceFile = formatDebugSource(reactInfo.debugSource);
        sourceTier = "tier2:react-debug-source";
      } else if (reactInfo.debugStack) {
        const frames = parseStackFrames(reactInfo.debugStack);
        const frame = selectAuthoringReactFrame(frames);
        const resolved = resolveFrameSync(frame);
        if (resolved) {
          sourceFile = resolved.formatted;
          sourceTier = "tier2:react19-debug-stack-vlq";
        }
      }
    }

    if (!sourceFile && tier3.primaryStylesheet) {
      sourceFile = tier3.primaryStylesheet;
      sourceTier = "tier3:stylesheet";
    }

    const primitive = resolveTier4CodeConnect(el, componentNames);

    return {
      sourceFile: sourceFile || null,
      sourceTier: sourceTier || "dom-only",
      reactComponents,
      componentNames,
      activeTokens: tier3.activeTokens,
      matchedRules: tier3.matchedRules.slice(-6),
      primitive,
    };
  }

  /* Source, components and primitive only: no stylesheet walk, so it is cheap enough for every node. */
  async function resolveElementSource(el) {
    const tier1 = resolveTier1CompilerMeta(el);
    const reactInfo = inspectReactChain(el);
    let sourceFile = tier1 ? tier1.sourceFile : null;
    let sourceTier = tier1 ? "tier1:" + tier1.framework : null;
    const componentNames = (reactInfo && reactInfo.componentNames) || [];

    if (!sourceFile && reactInfo) {
      if (reactInfo.debugSource) {
        sourceFile = formatDebugSource(reactInfo.debugSource);
        sourceTier = "tier2:react-debug-source";
      } else if (reactInfo.debugStack) {
        const frames = parseStackFrames(reactInfo.debugStack);
        const resolved = await resolveFrameAsync(
          selectAuthoringReactFrame(frames),
        );
        if (resolved) {
          sourceFile = resolved.formatted;
          sourceTier = resolved.mapped
            ? "tier2:react19-debug-stack-vlq"
            : "tier2:react19-debug-stack";
        }
      }
    }

    return {
      sourceFile: sourceFile || null,
      sourceTier,
      reactComponents:
        (reactInfo && reactInfo.reactComponents) ||
        (tier1 && tier1.components) ||
        "",
      componentNames,
      primitive: resolveTier4CodeConnect(el, componentNames),
    };
  }

  async function resolveElement(el) {
    if (!el || el.nodeType !== 1) {
      return null;
    }
    const source = await resolveElementSource(el);
    const tier3 = resolveTier3Stylesheets(el);
    if (!source.sourceFile && tier3.primaryStylesheet) {
      source.sourceFile = tier3.primaryStylesheet;
      source.sourceTier = "tier3:stylesheet";
    }
    return {
      ...source,
      sourceTier: source.sourceTier || "dom-only",
      activeTokens: tier3.activeTokens,
      matchedRules: tier3.matchedRules.slice(-6),
    };
  }

  /* 3. Token harvest & token-snapped live DOM scrubber */

  let measureProbeEl = null;

  function ensureMeasureProbe() {
    if (measureProbeEl && measureProbeEl.isConnected) {
      return measureProbeEl;
    }
    if (!document.body) {
      return null;
    }
    measureProbeEl = document.createElement("div");
    measureProbeEl.setAttribute(IGNORE_ATTR, "true");
    measureProbeEl.style.cssText =
      "position:fixed;left:-9999px;top:-9999px;visibility:hidden;pointer-events:none;contain:strict;width:0;height:0;";
    document.body.appendChild(measureProbeEl);
    return measureProbeEl;
  }

  function resolveCssLengthToPx(rawVal) {
    const str = String(rawVal || "").trim();
    if (!str) {
      return null;
    }
    if (/^-?\d+(?:\.\d+)?px$/i.test(str)) {
      return parseFloat(str);
    }
    if (str === "0") {
      return 0;
    }
    if (/^-?\d+(?:\.\d+)?rem$/i.test(str)) {
      const rootFont =
        parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
      return parseFloat(str) * rootFont;
    }
    const probe = ensureMeasureProbe();
    if (!probe) {
      return null;
    }
    probe.style.paddingLeft = "";
    probe.style.paddingLeft = str;
    if (!probe.style.paddingLeft) {
      return null;
    }
    const px = parseFloat(getComputedStyle(probe).paddingLeft);
    return Number.isFinite(px) ? px : null;
  }

  function resolveCssColorRgb(rawVal) {
    const str = String(rawVal || "").trim();
    if (!str) {
      return null;
    }
    const probe = ensureMeasureProbe();
    if (!probe) {
      return null;
    }
    probe.style.color = "";
    probe.style.color = str;
    if (!probe.style.color) {
      return null;
    }
    const computed = getComputedStyle(probe).color;
    const nums = computed.match(/[\d.]+/g);
    if (!nums || nums.length < 3) {
      return null;
    }
    return {
      computed,
      r: parseFloat(nums[0]),
      g: parseFloat(nums[1]),
      b: parseFloat(nums[2]),
    };
  }

  function classifyTokenName(name) {
    const lower = name.toLowerCase();
    if (/^--(space|spacing|gap|pad|padding|inset|gutter)(-|$)/.test(lower)) {
      return "space";
    }
    if (/^--(text|font-size|type-size|fs)(-|$)/.test(lower)) {
      return "text";
    }
    if (/^--(leading|line-height|lh)(-|$)/.test(lower)) {
      return "leading";
    }
    if (/^--(radius|rounded|corner)(-|$)/.test(lower)) {
      return "radius";
    }
    if (
      /^--(color|surface|ink|bg|fg|accent|border|brand|primary|secondary|muted|canvas|paper)(-|$)/.test(
        lower,
      )
    ) {
      return "color";
    }
    return "other";
  }

  function harvestSheetCustomProps(ruleList, rawMap) {
    if (!ruleList) {
      return;
    }
    for (let r = 0; r < ruleList.length; r += 1) {
      const rule = ruleList[r];
      if (!rule) {
        continue;
      }
      if (
        rule.style &&
        (!rule.selectorText ||
          rule.selectorText === ":root" ||
          rule.selectorText === ":root, :host" ||
          rule.selectorText === ":host" ||
          rule.selectorText === "html")
      ) {
        for (let p = 0; p < rule.style.length; p += 1) {
          const prop = rule.style[p];
          if (prop.startsWith("--")) {
            rawMap[prop] = rule.style.getPropertyValue(prop).trim();
          }
        }
      }
      if (rule.cssRules) {
        harvestSheetCustomProps(rule.cssRules, rawMap);
      }
    }
  }

  function harvestTokens(forceRefresh) {
    if (state.tokens && !forceRefresh) {
      return state.tokens;
    }
    const rawMap = Object.create(null);
    const cfgTokens = state.config.tokens || {};
    const cfgKeys = Object.keys(cfgTokens);
    for (let i = 0; i < cfgKeys.length; i += 1) {
      const k = cfgKeys[i];
      const normKey = k.startsWith("--") ? k : "--" + k;
      rawMap[normKey] = String(cfgTokens[k]).trim();
    }

    if (typeof document !== "undefined" && document.documentElement) {
      if (document.styleSheets) {
        for (let s = 0; s < document.styleSheets.length; s += 1) {
          const sheet = document.styleSheets[s];
          const owner = sheet.ownerNode;
          if (
            owner &&
            owner.nodeType === 1 &&
            (owner.hasAttribute(IGNORE_ATTR) || owner.hasAttribute(TWEAK_ATTR))
          ) {
            continue;
          }
          let rules = null;
          try {
            rules = sheet.cssRules;
          } catch (_err) {
            continue;
          }
          if (!rules) {
            continue;
          }
          harvestSheetCustomProps(rules, rawMap);
        }
      }

      const rootComputed = getComputedStyle(document.documentElement);
      for (let i = 0; i < rootComputed.length; i += 1) {
        const prop = rootComputed[i];
        if (prop.startsWith("--") && !rawMap[prop]) {
          const val = rootComputed.getPropertyValue(prop).trim();
          if (val) {
            rawMap[prop] = val;
          }
        }
      }
    }

    const scales = {
      space: [],
      text: [],
      leading: [],
      radius: [],
      color: [],
      alignItems: ["flex-start", "center", "flex-end", "stretch", "baseline"],
      justifyContent: [
        "flex-start",
        "center",
        "flex-end",
        "space-between",
        "space-around",
        "space-evenly",
      ],
      rawMap,
    };

    const rootComputed =
      typeof document !== "undefined" && document.documentElement
        ? getComputedStyle(document.documentElement)
        : null;

    const names = Object.keys(rawMap);
    for (let i = 0; i < names.length; i += 1) {
      const token = names[i];
      const authored = rawMap[token];
      const resolvedRaw =
        (rootComputed && rootComputed.getPropertyValue(token).trim()) ||
        authored;
      const bucket = classifyTokenName(token);

      if (bucket === "space" || bucket === "text" || bucket === "radius") {
        const px = resolveCssLengthToPx(resolvedRaw);
        if (px !== null && px >= 0) {
          scales[bucket].push({
            token,
            cssVar: "var(" + token + ")",
            raw: resolvedRaw,
            px,
          });
        }
      } else if (bucket === "leading") {
        const num = parseFloat(resolvedRaw);
        const px =
          resolvedRaw.endsWith("px") || resolvedRaw.endsWith("rem")
            ? resolveCssLengthToPx(resolvedRaw)
            : null;
        if (Number.isFinite(num)) {
          scales.leading.push({
            token,
            cssVar: "var(" + token + ")",
            raw: resolvedRaw,
            numeric: num,
            px,
          });
        }
      } else if (bucket === "color") {
        const rgb = resolveCssColorRgb(resolvedRaw);
        scales.color.push({
          token,
          cssVar: "var(" + token + ")",
          raw: resolvedRaw,
          rgb,
        });
      }
    }

    const byPx = function (a, b) {
      return a.px - b.px;
    };
    scales.space.sort(byPx);
    scales.text.sort(byPx);
    scales.radius.sort(byPx);
    scales.leading.sort(function (a, b) {
      return a.numeric - b.numeric;
    });

    state.tokens = scales;
    return scales;
  }

  function tokenToTailwind(property, tokenName, discreteValue) {
    const prop = property.toLowerCase();
    if (prop === "align-items") {
      const map = {
        "flex-start": "items-start",
        center: "items-center",
        "flex-end": "items-end",
        stretch: "items-stretch",
        baseline: "items-baseline",
      };
      return map[discreteValue] || "items-[" + discreteValue + "]";
    }
    if (prop === "justify-content") {
      const map = {
        "flex-start": "justify-start",
        center: "justify-center",
        "flex-end": "justify-end",
        "space-between": "justify-between",
        "space-around": "justify-around",
        "space-evenly": "justify-evenly",
      };
      return map[discreteValue] || "justify-[" + discreteValue + "]";
    }
    if (prop === "white-space") {
      return discreteValue === "nowrap"
        ? "whitespace-nowrap"
        : "whitespace-" + (discreteValue || "normal");
    }
    if (prop === "min-width" && discreteValue) {
      const minMap = {
        auto: "min-w-auto",
        "max-content": "min-w-max",
        "min-content": "min-w-min",
        "0px": "min-w-0",
      };
      return minMap[discreteValue] || "min-w-[" + discreteValue + "]";
    }
    if (!tokenName) {
      return "";
    }
    const suffix = tokenName.replace(
      /^--(space|spacing|gap|pad|padding|text|font-size|leading|line-height|radius|rounded|color)-/,
      "",
    );
    if (prop === "gap" || prop === "row-gap" || prop === "column-gap") {
      const prefix =
        prop === "row-gap"
          ? "gap-y-"
          : prop === "column-gap"
            ? "gap-x-"
            : "gap-";
      return prefix + suffix;
    }
    if (prop === "padding") return "p-" + suffix;
    if (prop === "padding-inline") return "px-" + suffix;
    if (prop === "padding-block") return "py-" + suffix;
    if (prop === "padding-top") return "pt-" + suffix;
    if (prop === "padding-right") return "pr-" + suffix;
    if (prop === "padding-bottom") return "pb-" + suffix;
    if (prop === "padding-left") return "pl-" + suffix;
    if (prop === "font-size") return "text-" + suffix;
    if (prop === "line-height") return "leading-" + suffix;
    if (prop === "border-radius") return "rounded-" + suffix;
    if (prop === "color") return "text-" + suffix.replace(/^color-/, "");
    if (prop === "background-color")
      return "bg-" + suffix.replace(/^color-/, "");
    if (prop === "min-width") return "min-w-" + suffix;
    return prop + "-" + suffix;
  }

  function snapValueToToken(property, desiredInput, el) {
    const scales = harvestTokens(false);
    const prop = property.toLowerCase();

    if (prop === "align-items" || prop === "justify-content") {
      const legal =
        prop === "align-items" ? scales.alignItems : scales.justifyContent;
      const str = String(desiredInput || "").trim();
      const chosen = legal.includes(str) ? str : legal[0];
      return {
        property: prop,
        token: chosen,
        cssValue: chosen,
        resolvedValue: chosen,
        tailwind: tokenToTailwind(prop, null, chosen),
      };
    }

    if (prop === "white-space") {
      const wsLegal = ["normal", "nowrap"];
      const wsStr = String(desiredInput || "")
        .trim()
        .toLowerCase();
      const wsChosen = wsLegal.includes(wsStr) ? wsStr : wsLegal[0];
      return {
        property: prop,
        token: wsChosen,
        cssValue: wsChosen,
        resolvedValue: wsChosen,
        tailwind: tokenToTailwind(prop, null, wsChosen),
      };
    }

    if (prop === "min-width") {
      const mwStr = String(desiredInput === undefined ? "" : desiredInput)
        .trim()
        .toLowerCase();
      const mwKeywords = {
        auto: "auto",
        "max-content": "max-content",
        "min-content": "min-content",
        0: "0px",
        "0px": "0px",
      };
      if (Object.prototype.hasOwnProperty.call(mwKeywords, mwStr)) {
        const kw = mwKeywords[mwStr];
        return {
          property: prop,
          token: kw,
          cssValue: kw,
          resolvedValue: kw,
          px: kw === "0px" ? 0 : undefined,
          tailwind: tokenToTailwind(prop, null, kw),
        };
      }
    }

    if (prop === "color" || prop === "background-color") {
      if (
        typeof desiredInput === "string" &&
        desiredInput.startsWith("--") &&
        scales.rawMap[desiredInput]
      ) {
        return {
          property: prop,
          token: desiredInput,
          cssValue: "var(" + desiredInput + ")",
          resolvedValue: scales.rawMap[desiredInput],
          tailwind: tokenToTailwind(prop, desiredInput),
        };
      }
      if (
        typeof desiredInput === "string" &&
        desiredInput.startsWith("var(--")
      ) {
        const extracted = desiredInput.slice(4, -1).trim();
        if (scales.rawMap[extracted]) {
          return {
            property: prop,
            token: extracted,
            cssValue: "var(" + extracted + ")",
            resolvedValue: scales.rawMap[extracted],
            tailwind: tokenToTailwind(prop, extracted),
          };
        }
      }
      const targetRgb = resolveCssColorRgb(desiredInput);
      if (targetRgb && scales.color.length > 0) {
        let best = scales.color[0];
        let bestDist = Infinity;
        for (let i = 0; i < scales.color.length; i += 1) {
          const cand = scales.color[i];
          if (!cand.rgb) continue;
          const dr = cand.rgb.r - targetRgb.r;
          const dg = cand.rgb.g - targetRgb.g;
          const db = cand.rgb.b - targetRgb.b;
          const dist = dr * dr + dg * dg + db * db;
          if (dist < bestDist) {
            bestDist = dist;
            best = cand;
          }
        }
        return {
          property: prop,
          token: best.token,
          cssValue: best.cssVar,
          resolvedValue: best.raw,
          tailwind: tokenToTailwind(prop, best.token),
        };
      }
      if (scales.color.length > 0) {
        const first = scales.color[0];
        return {
          property: prop,
          token: first.token,
          cssValue: first.cssVar,
          resolvedValue: first.raw,
          tailwind: tokenToTailwind(prop, first.token),
        };
      }
      return null;
    }

    if (prop === "line-height") {
      const scale = scales.leading;
      if (scale.length === 0) {
        return null;
      }
      if (typeof desiredInput === "string" && desiredInput.startsWith("--")) {
        const exact = scale.find(function (s) {
          return s.token === desiredInput;
        });
        if (exact) {
          return {
            property: prop,
            token: exact.token,
            cssValue: exact.cssVar,
            resolvedValue: exact.raw,
            tailwind: tokenToTailwind(prop, exact.token),
          };
        }
      }
      const rawNum =
        typeof desiredInput === "number"
          ? desiredInput
          : parseFloat(String(desiredInput));
      const fontSize = el
        ? parseFloat(getComputedStyle(el).fontSize) || 16
        : 16;
      const isPxInput =
        typeof desiredInput === "string" && /px$/i.test(desiredInput.trim());
      let best = scale[0];
      let bestDelta = Infinity;
      for (let i = 0; i < scale.length; i += 1) {
        const cand = scale[i];
        const candPx = cand.px !== null ? cand.px : cand.numeric * fontSize;
        const targetComparable = isPxInput
          ? rawNum
          : cand.px !== null && rawNum < 5
            ? rawNum * fontSize
            : rawNum;
        const candComparable =
          isPxInput || (cand.px !== null && rawNum >= 5)
            ? candPx
            : cand.numeric;
        const delta = Math.abs(candComparable - targetComparable);
        if (delta < bestDelta) {
          bestDelta = delta;
          best = cand;
        }
      }
      return {
        property: prop,
        token: best.token,
        cssValue: best.cssVar,
        resolvedValue: best.raw,
        tailwind: tokenToTailwind(prop, best.token),
      };
    }

    let bucket = "space";
    if (prop === "font-size") {
      bucket = "text";
    } else if (prop === "border-radius") {
      bucket = "radius";
    }
    const scale =
      scales[bucket] && scales[bucket].length > 0
        ? scales[bucket]
        : scales.space;
    if (!scale || scale.length === 0) {
      return null;
    }

    if (
      typeof desiredInput === "string" &&
      desiredInput.startsWith("--") &&
      scales.rawMap[desiredInput]
    ) {
      const exact = scale.find(function (s) {
        return s.token === desiredInput;
      });
      if (exact) {
        return {
          property: prop,
          token: exact.token,
          cssValue: exact.cssVar,
          resolvedValue: exact.px + "px",
          px: exact.px,
          tailwind: tokenToTailwind(prop, exact.token),
        };
      }
    }

    const desiredPx =
      typeof desiredInput === "number"
        ? desiredInput
        : (resolveCssLengthToPx(desiredInput) ??
          parseFloat(String(desiredInput)));
    if (!Number.isFinite(desiredPx)) {
      return null;
    }

    let best = scale[0];
    let bestDist = Math.abs(best.px - desiredPx);
    for (let i = 1; i < scale.length; i += 1) {
      const dist = Math.abs(scale[i].px - desiredPx);
      if (dist < bestDist) {
        bestDist = dist;
        best = scale[i];
      }
    }
    return {
      property: prop,
      token: best.token,
      cssValue: best.cssVar,
      resolvedValue: best.px + "px",
      px: best.px,
      tailwind: tokenToTailwind(prop, best.token),
    };
  }

  function ensureTweakStyleSheet() {
    let styleEl = document.querySelector("style[" + TWEAK_ATTR + "]");
    if (!styleEl) {
      styleEl = document.createElement("style");
      styleEl.setAttribute(TWEAK_ATTR, "true");
      styleEl.setAttribute(IGNORE_ATTR, "true");
      (document.head || document.documentElement).appendChild(styleEl);
    }
    return styleEl;
  }

  function renderTweakStyleSheet() {
    const styleEl = ensureTweakStyleSheet();
    const blocks = [];
    tweakRecords.forEach(function (propMap, selector) {
      const decls = [];
      propMap.forEach(function (entry) {
        decls.push("  " + entry.property + ": " + entry.to + " !important;");
      });
      if (decls.length > 0) {
        blocks.push(selector + " {\n" + decls.join("\n") + "\n}");
      }
    });
    styleEl.textContent = blocks.join("\n");
  }

  function applyTokenScrub(el, property, desiredValue, options) {
    const opts = options || {};
    if (!el || el.nodeType !== 1) {
      return null;
    }
    harvestTokens(true);
    const prop = property.toLowerCase();
    const selector = buildElementPath(el);
    let selectorMap = tweakRecords.get(selector);
    if (!selectorMap) {
      selectorMap = new Map();
      tweakRecords.set(selector, selectorMap);
    }

    const existing = selectorMap.get(prop);
    let baselineFrom = existing ? existing.from : null;
    let baselineFromValue = existing ? existing.fromValue : null;
    if (!baselineFrom) {
      const syncMeta = resolveElementSync(el);
      const authoredToken =
        syncMeta && syncMeta.activeTokens && syncMeta.activeTokens[prop];
      const computedBefore = getComputedStyle(el).getPropertyValue(prop).trim();
      baselineFrom = authoredToken || computedBefore || "initial";
      baselineFromValue = computedBefore || baselineFrom;
    }

    const snapped = snapValueToToken(prop, desiredValue, el);
    if (!snapped) {
      return null;
    }

    const diffEntry = {
      property: prop,
      from: baselineFrom,
      fromValue: baselineFromValue,
      to: snapped.cssValue,
      toValue: snapped.resolvedValue,
      token: snapped.token,
      tailwind: snapped.tailwind,
    };
    selectorMap.set(prop, diffEntry);
    renderTweakStyleSheet();

    if (opts.emit !== false) {
      emitTokenTweakPacket(el, [diffEntry]);
    }
    return diffEntry;
  }

  function getActiveTokenDiffsForElement(el) {
    const selector = buildElementPath(el);
    const selectorMap = tweakRecords.get(selector);
    if (!selectorMap) {
      return [];
    }
    return Array.from(selectorMap.values());
  }

  /* 4. Forensic AFS packet builder & binding transport */

  function cssEscapeIdent(ident) {
    if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
      return CSS.escape(ident);
    }
    return String(ident).replace(/([^a-zA-Z0-9_-])/g, "\\$1");
  }

  function buildElementLabel(el) {
    if (!el || el.nodeType !== 1) {
      return "";
    }
    const tag = el.tagName.toLowerCase();
    const id = el.id ? "#" + cssEscapeIdent(el.id) : "";
    const classes = Array.from(el.classList || [])
      .slice(0, 3)
      .map(function (c) {
        return "." + cssEscapeIdent(c);
      })
      .join("");
    return tag + id + classes;
  }

  function buildElementPath(el) {
    if (!el || el.nodeType !== 1) {
      return "";
    }
    if (el.id) {
      const byId = "#" + cssEscapeIdent(el.id);
      try {
        if (document.querySelectorAll(byId).length === 1) {
          return byId;
        }
      } catch (_err) {
        /* continue building full path */
      }
    }
    const parts = [];
    let curr = el;
    let depth = 0;
    while (
      curr &&
      curr.nodeType === 1 &&
      curr !== document.documentElement &&
      depth < 8
    ) {
      depth += 1;
      const tag = curr.tagName.toLowerCase();
      if (tag === "body") {
        parts.unshift("body");
        break;
      }
      let seg = tag;
      if (curr.id) {
        seg += "#" + cssEscapeIdent(curr.id);
        parts.unshift(seg);
        break;
      }
      const clsList = Array.from(curr.classList || [])
        .filter(function (c) {
          return c && !c.startsWith("__");
        })
        .slice(0, 2);
      if (clsList.length > 0) {
        seg += clsList
          .map(function (c) {
            return "." + cssEscapeIdent(c);
          })
          .join("");
      }
      const parent = curr.parentElement;
      if (parent) {
        const sameSiblings = Array.from(parent.children).filter(function (sib) {
          return sib.tagName === curr.tagName;
        });
        if (sameSiblings.length > 1) {
          let uniqueWithSeg = false;
          try {
            uniqueWithSeg =
              parent.querySelectorAll(":scope > " + seg).length === 1;
          } catch (_err) {
            uniqueWithSeg = false;
          }
          if (!uniqueWithSeg) {
            const nth = Array.from(parent.children).indexOf(curr) + 1;
            seg += ":nth-child(" + nth + ")";
          }
        }
      }
      parts.unshift(seg);
      curr = parent;
    }
    return parts.join(" > ");
  }

  function extractComputedStyleSnapshot(el) {
    const cs = getComputedStyle(el);
    return {
      display: cs.display,
      position: cs.position,
      flexDirection: cs.flexDirection,
      alignItems: cs.alignItems,
      justifyContent: cs.justifyContent,
      gap: cs.gap,
      padding: cs.padding,
      margin: cs.margin,
      fontFamily: cs.fontFamily,
      fontSize: cs.fontSize,
      fontWeight: cs.fontWeight,
      lineHeight: cs.lineHeight,
      letterSpacing: cs.letterSpacing,
      color: cs.color,
      backgroundColor: cs.backgroundColor,
      borderRadius: cs.borderRadius,
      border: cs.border,
    };
  }

  function extractAccessibilitySnapshot(el) {
    const implicitRoles = {
      button: "button",
      a: el.hasAttribute("href") ? "link" : "generic",
      input: "textbox",
      select: "combobox",
      textarea: "textbox",
      nav: "navigation",
      main: "main",
      header: "banner",
      footer: "contentinfo",
      aside: "complementary",
      form: "form",
      table: "table",
      dialog: "dialog",
      section: "region",
      img: "img",
      h1: "heading",
      h2: "heading",
      h3: "heading",
    };
    const tag = el.tagName.toLowerCase();
    return {
      role: el.getAttribute("role") || implicitRoles[tag] || "generic",
      ariaLabel: el.getAttribute("aria-label") || null,
      name: (
        el.getAttribute("aria-label") ||
        el.innerText ||
        el.getAttribute("alt") ||
        ""
      )
        .trim()
        .slice(0, 120),
    };
  }

  function roundBox(rect) {
    return {
      x: Math.round(rect.x * 100) / 100,
      y: Math.round(rect.y * 100) / 100,
      width: Math.round(rect.width * 100) / 100,
      height: Math.round(rect.height * 100) / 100,
    };
  }

  async function buildForensicElementRecord(el) {
    const rect = el.getBoundingClientRect();
    const resolved = await resolveElement(el);
    const textSample = (el.innerText || el.textContent || "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 160);
    return {
      element: buildElementLabel(el),
      elementPath: buildElementPath(el),
      sourceFile: resolved ? resolved.sourceFile : null,
      sourceTier: resolved ? resolved.sourceTier : "dom-only",
      reactComponents: resolved ? resolved.reactComponents : "",
      primitive: resolved ? resolved.primitive : null,
      activeTokens: resolved ? resolved.activeTokens : {},
      matchedRules: resolved ? resolved.matchedRules : [],
      boundingBox: roundBox(rect),
      cssClasses: Array.from(el.classList || []),
      computedStyles: extractComputedStyleSnapshot(el),
      accessibility: extractAccessibilitySnapshot(el),
      nearbyText: textSample,
      tokenDiff: getActiveTokenDiffsForElement(el),
    };
  }

  async function emitPacket(packet) {
    const enriched = {
      schema: "agent-do.design.canvas.v2",
      verbosity: "Forensic",
      url: window.location.href,
      pathname: window.location.pathname,
      viewport: {
        width: pageWidth(),
        height: window.innerHeight,
        display: pageWidth() + "x" + window.innerHeight,
      },
      animationsFrozen: state.frozen,
      activeProto: state.activeProto,
      ...packet,
      ...modelFields(),
    };
    state.emittedCount += 1;
    state.lastEvent = enriched;
    const fn = window[state.config.bindingName] || window[BINDING_NAME];
    if (typeof fn === "function") {
      await fn(enriched);
    }
    return enriched;
  }

  async function emitTokenTweakPacket(el, diffs) {
    const record = await buildForensicElementRecord(el);
    return await emitPacket({
      kind: "token_tweak",
      captureMode: "token_scrub",
      ...record,
      tokenDiff: diffs,
    });
  }

  /* 5. Forensic capture & evolutionary prototype route switcher */

  function detectProtoRoutes() {
    const routeSet = new Set(state.config.protoRoutes || []);
    const pathname = window.location.pathname || "/";
    const match = pathname.match(/^(.*\/proto-)(\d+)(\/.*)?$/);
    let activeNum = null;
    if (match) {
      const prefix = match[1];
      activeNum = parseInt(match[2], 10);
      const suffix = match[3] || "";
      const count = Math.max(3, activeNum);
      for (let i = 1; i <= count; i += 1) {
        routeSet.add(prefix + i + suffix);
      }
    }
    if (typeof document !== "undefined") {
      const anchors = document.querySelectorAll('a[href*="/proto-"]');
      for (let i = 0; i < anchors.length; i += 1) {
        const href = anchors[i].getAttribute("href") || "";
        try {
          const parsed = new URL(href, window.location.origin);
          if (
            parsed.origin === window.location.origin &&
            /\/proto-\d+\b/.test(parsed.pathname)
          ) {
            routeSet.add(parsed.pathname);
          }
        } catch (_err) {
          /* ignore malformed href */
        }
      }
    }
    const sorted = Array.from(routeSet).sort(function (a, b) {
      const na = parseInt((a.match(/\/proto-(\d+)/) || [])[1] || "0", 10);
      const nb = parseInt((b.match(/\/proto-(\d+)/) || [])[1] || "0", 10);
      return na - nb;
    });
    state.protoRoutes = sorted;
    state.activeProto = activeNum;
    return sorted;
  }

  function navigateWithViewTransition(route) {
    const go = function () {
      if (window.location.pathname !== route) {
        window.location.assign(route);
      }
    };
    if (typeof document.startViewTransition === "function") {
      try {
        document.startViewTransition(go);
        return;
      } catch (_err) {
        /* fallback to standard navigation */
      }
    }
    go();
  }

  async function triggerProtoAction(action, targetProto) {
    detectProtoRoutes();
    const protoNum = targetProto || state.activeProto || 1;
    const activeRoute =
      state.protoRoutes.find(function (r) {
        return new RegExp("/proto-" + protoNum + "(?:$|/)").test(r);
      }) || window.location.pathname;
    return await emitPacket({
      kind: "proto_action",
      proto_action: action,
      activeProto: protoNum,
      activeRoute,
      routes: state.protoRoutes.slice(),
    });
  }

  function toggleAnimationFreeze(explicitState) {
    const nextFrozen =
      typeof explicitState === "boolean" ? explicitState : !state.frozen;
    state.frozen = nextFrozen;
    const summaries = [];

    if (nextFrozen) {
      let freezeStyle = document.querySelector("style[" + FREEZE_ATTR + "]");
      if (!freezeStyle) {
        freezeStyle = document.createElement("style");
        freezeStyle.setAttribute(FREEZE_ATTR, "true");
        freezeStyle.setAttribute(IGNORE_ATTR, "true");
        freezeStyle.textContent =
          "*:not(" +
          HOST_TAG +
          "), *:not(" +
          HOST_TAG +
          ")::before, *:not(" +
          HOST_TAG +
          ")::after { animation-play-state: paused !important; }";
        (document.head || document.documentElement).appendChild(freezeStyle);
      }
      state.pausedAnimations = [];
      if (typeof document.getAnimations === "function") {
        const anims = document.getAnimations({ subtree: true });
        for (let i = 0; i < anims.length; i += 1) {
          const anim = anims[i];
          const target = anim.effect && anim.effect.target;
          if (target && target.closest && target.closest(HOST_TAG)) {
            continue;
          }
          try {
            anim.pause();
            state.pausedAnimations.push(anim);
            summaries.push({
              id:
                anim.id ||
                anim.animationName ||
                anim.transitionProperty ||
                "animation-" + i,
              currentTime:
                typeof anim.currentTime === "number"
                  ? Math.round(anim.currentTime)
                  : null,
              target:
                target && target.nodeType === 1
                  ? buildElementPath(target)
                  : null,
            });
          } catch (_err) {
            /* ignore finished animation */
          }
        }
      }
    } else {
      const freezeStyle = document.querySelector("style[" + FREEZE_ATTR + "]");
      if (freezeStyle) {
        freezeStyle.remove();
      }
      for (let i = 0; i < state.pausedAnimations.length; i += 1) {
        try {
          state.pausedAnimations[i].play();
        } catch (_err) {
          /* ignore */
        }
      }
      state.pausedAnimations = [];
    }

    renderHud();
    emitPacket({
      kind: "animation_freeze",
      captureMode: "animation_freeze",
      frozen: state.frozen,
      pausedCount: summaries.length,
      animations: summaries,
    });
    return {
      frozen: state.frozen,
      pausedCount: summaries.length,
      animations: summaries,
    };
  }

  function computeBoundingUnion(boxes) {
    if (!boxes || boxes.length === 0) {
      return { x: 0, y: 0, width: 0, height: 0 };
    }
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (let i = 0; i < boxes.length; i += 1) {
      const b = boxes[i];
      if (b.x < minX) minX = b.x;
      if (b.y < minY) minY = b.y;
      if (b.x + b.width > maxX) maxX = b.x + b.width;
      if (b.y + b.height > maxY) maxY = b.y + b.height;
    }
    return {
      x: Math.round(minX * 100) / 100,
      y: Math.round(minY * 100) / 100,
      width: Math.round((maxX - minX) * 100) / 100,
      height: Math.round((maxY - minY) * 100) / 100,
    };
  }

  function isHudOrIgnoredElement(el) {
    if (!el || el.nodeType !== 1) {
      return true;
    }
    if (el.tagName.toLowerCase() === HOST_TAG) {
      return true;
    }
    if (el.closest && el.closest("[" + IGNORE_ATTR + "]")) {
      return true;
    }
    return false;
  }

  function findIntersectingElements(region) {
    const rx1 = Math.min(region.x1, region.x2);
    const ry1 = Math.min(region.y1, region.y2);
    const rx2 = Math.max(region.x1, region.x2);
    const ry2 = Math.max(region.y1, region.y2);
    const rw = rx2 - rx1;
    const rh = ry2 - ry1;
    if (rw < 4 || rh < 4) {
      return [];
    }
    const regionArea = rw * rh;
    const all = document.body ? document.body.querySelectorAll("*") : [];
    const hits = [];
    for (let i = 0; i < all.length; i += 1) {
      const el = all[i];
      if (isHudOrIgnoredElement(el)) {
        continue;
      }
      const tag = el.tagName.toLowerCase();
      if (
        tag === "script" ||
        tag === "style" ||
        tag === "noscript" ||
        (tag === "svg" && el.ownerSVGElement)
      ) {
        continue;
      }
      const cs = getComputedStyle(el);
      if (
        cs.display === "none" ||
        cs.visibility === "hidden" ||
        parseFloat(cs.opacity) === 0
      ) {
        continue;
      }
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) {
        continue;
      }
      const ix1 = Math.max(rx1, rect.left);
      const iy1 = Math.max(ry1, rect.top);
      const ix2 = Math.min(rx2, rect.right);
      const iy2 = Math.min(ry2, rect.bottom);
      if (ix2 > ix1 && iy2 > iy1) {
        const elArea = rect.width * rect.height;
        if (elArea <= regionArea * 6 || el.children.length === 0) {
          hits.push(el);
        }
      }
    }
    const pruned = hits.filter(function (el) {
      return !hits.some(function (other) {
        return other !== el && el.contains(other) && el.children.length === 1;
      });
    });
    return (pruned.length > 0 ? pruned : hits).slice(0, 24);
  }

  function computeElementCharOffsets(hostEl, textNode, startOffset, endOffset) {
    let charCursor = 0;
    let elemStart = 0;
    let elemEnd = 0;
    let found = false;
    const walker = document.createTreeWalker(
      hostEl,
      NodeFilter.SHOW_TEXT,
      null,
    );
    let current = walker.nextNode();
    while (current) {
      const len = (current.nodeValue || "").length;
      if (current === textNode) {
        elemStart = charCursor + startOffset;
        elemEnd = charCursor + endOffset;
        found = true;
        break;
      }
      charCursor += len;
      current = walker.nextNode();
    }
    if (!found) {
      const full = hostEl.textContent || "";
      const sub = (textNode.nodeValue || "").slice(startOffset, endOffset);
      const idx = sub ? full.indexOf(sub) : 0;
      elemStart = Math.max(0, idx);
      elemEnd = elemStart + sub.length;
    }
    return [elemStart, elemEnd];
  }

  async function annotateElement(el, comment) {
    if (!el || el.nodeType !== 1) {
      return null;
    }
    const record = await buildForensicElementRecord(el);
    return await emitPacket({
      kind: "annotation",
      captureMode: "click",
      comment: String(comment || "").trim(),
      ...record,
    });
  }

  async function selectTextRange(nodeOrEl, startOffset, endOffset, comment) {
    let textNode = nodeOrEl;
    if (textNode && textNode.nodeType === 1) {
      const walker = document.createTreeWalker(
        textNode,
        NodeFilter.SHOW_TEXT,
        null,
      );
      textNode = walker.nextNode();
    }
    if (!textNode || textNode.nodeType !== 3) {
      return null;
    }
    const hostEl = textNode.parentElement;
    if (!hostEl) {
      return null;
    }
    const rawText = textNode.nodeValue || "";
    const s = Math.max(0, Math.min(rawText.length, Number(startOffset) || 0));
    const e = Math.max(
      s,
      Math.min(rawText.length, Number(endOffset) || rawText.length),
    );
    const quote = rawText.slice(s, e);
    const [elementCharStart, elementCharEnd] = computeElementCharOffsets(
      hostEl,
      textNode,
      s,
      e,
    );
    const fullHostText = hostEl.textContent || "";
    const ctxStart = Math.max(0, elementCharStart - 32);
    const ctxEnd = Math.min(fullHostText.length, elementCharEnd + 32);
    const record = await buildForensicElementRecord(hostEl);

    return await emitPacket({
      kind: "annotation",
      captureMode: "text_range",
      comment: String(comment || "").trim(),
      ...record,
      textRange: {
        quote,
        startOffset: s,
        endOffset: e,
        elementCharStart,
        elementCharEnd,
        surroundingText: fullHostText.slice(ctxStart, ctxEnd),
      },
    });
  }

  async function marqueeSelect(rectInput, comment) {
    const region = {
      x1: Number(rectInput.x ?? rectInput.x1 ?? 0),
      y1: Number(rectInput.y ?? rectInput.y1 ?? 0),
      x2: Number(rectInput.x2 ?? (rectInput.x ?? 0) + (rectInput.width ?? 0)),
      y2: Number(rectInput.y2 ?? (rectInput.y ?? 0) + (rectInput.height ?? 0)),
    };
    const matchedEls = findIntersectingElements(region);
    const records = [];
    for (let i = 0; i < matchedEls.length; i += 1) {
      records.push(await buildForensicElementRecord(matchedEls[i]));
    }
    const boundingUnion = computeBoundingUnion(
      records.map(function (r) {
        return r.boundingBox;
      }),
    );
    const primary = records[0] || {};
    return await emitPacket({
      kind: "annotation",
      captureMode: "marquee",
      comment: String(comment || "").trim(),
      region: {
        x: Math.min(region.x1, region.x2),
        y: Math.min(region.y1, region.y2),
        width: Math.abs(region.x2 - region.x1),
        height: Math.abs(region.y2 - region.y1),
      },
      boundingUnion,
      elementCount: records.length,
      element: primary.element || null,
      elementPath: primary.elementPath || null,
      sourceFile: primary.sourceFile || null,
      reactComponents: primary.reactComponents || "",
      elements: records,
    });
  }

  async function multiSelectCapture(elements, comment) {
    const valid = Array.from(elements || []).filter(function (el) {
      return el && el.nodeType === 1 && !isHudOrIgnoredElement(el);
    });
    const records = [];
    for (let i = 0; i < valid.length; i += 1) {
      records.push(await buildForensicElementRecord(valid[i]));
    }
    const boundingUnion = computeBoundingUnion(
      records.map(function (r) {
        return r.boundingBox;
      }),
    );
    const primary = records[0] || {};
    return await emitPacket({
      kind: "annotation",
      captureMode: "multi_select",
      comment: String(comment || "").trim(),
      elementCount: records.length,
      boundingUnion,
      element: primary.element || null,
      elementPath: primary.elementPath || null,
      sourceFile: primary.sourceFile || null,
      reactComponents: primary.reactComponents || "",
      elements: records,
    });
  }

  async function reorderChild(childEl, toIndex, comment) {
    if (!childEl || !childEl.parentElement) {
      return null;
    }
    const parent = childEl.parentElement;
    if (!originalParentOrder.has(parent)) {
      originalParentOrder.set(parent, Array.from(parent.children));
    }
    const siblingsBefore = Array.from(parent.children);
    const fromIndex = siblingsBefore.indexOf(childEl);
    if (fromIndex < 0) {
      return null;
    }
    const beforeOrder = siblingsBefore.map(buildElementLabel);
    const clampedTo = Math.max(
      0,
      Math.min(siblingsBefore.length - 1, Number(toIndex)),
    );
    if (clampedTo !== fromIndex) {
      const remaining = siblingsBefore.filter(function (c) {
        return c !== childEl;
      });
      const refNode = remaining[clampedTo] || null;
      parent.insertBefore(childEl, refNode);
    }
    const afterOrder = Array.from(parent.children).map(buildElementLabel);
    const parentRecord = await buildForensicElementRecord(parent);
    const movedSelector = buildElementPath(childEl);

    return await emitPacket({
      kind: "layout_reorder",
      captureMode: "layout_reorder",
      comment: String(comment || "").trim(),
      ...parentRecord,
      orderDiff: {
        containerSelector: parentRecord.elementPath,
        containerSourceFile: parentRecord.sourceFile,
        movedElement: buildElementLabel(childEl),
        movedSelector,
        fromIndex,
        toIndex: clampedTo,
        beforeOrder,
        afterOrder,
      },
    });
  }

  /* 6. Whole-page blueprint & prompts */

  /* `display: none` needs no check of its own: those nodes measure 0x0. */
  function isRendered(el) {
    const rect = el.getBoundingClientRect();
    return (
      rect.width > 0 &&
      rect.height > 0 &&
      getComputedStyle(el).visibility !== "hidden"
    );
  }

  function skipsSubtree(el) {
    return (
      isHudOrIgnoredElement(el) ||
      UNRENDERED_TAGS.test(el.tagName.toLowerCase()) ||
      Boolean(el.ownerSVGElement)
    );
  }

  function collectRenderedElements() {
    const out = [];
    if (!document.body) {
      return out;
    }
    const walker = document.createTreeWalker(
      document.body,
      NodeFilter.SHOW_ELEMENT,
      {
        acceptNode: function (el) {
          return skipsSubtree(el)
            ? NodeFilter.FILTER_REJECT
            : NodeFilter.FILTER_ACCEPT;
        },
      },
    );
    let el = walker.nextNode();
    while (el) {
      // A 0x0 wrapper can still hold visible children, so only the node itself is skipped.
      if (isRendered(el)) {
        out.push(el);
      }
      el = walker.nextNode();
    }
    return out;
  }

  /* The blocks a reader sees: children of the first container that actually branches. */
  function layoutChildren(container, rendered) {
    let children = [];
    let current = container;
    while (current) {
      children = Array.from(current.children).filter(function (child) {
        return rendered.has(child);
      });
      current = children.length === 1 ? children[0] : null;
    }
    return children;
  }

  function landmarkHeading(el) {
    const labelledBy = el.getAttribute("aria-labelledby");
    const labelText = labelledBy
      ? labelledBy
          .split(/\s+/)
          .map(function (id) {
            const ref = document.getElementById(id);
            return ref ? ref.textContent : "";
          })
          .join(" ")
      : "";
    const heading = el.querySelector("h1, h2, h3, h4, h5, h6, legend, caption");
    return (
      el.getAttribute("aria-label") ||
      labelText.trim() ||
      (heading && heading.textContent) ||
      ""
    )
      .replace(/\s+/g, " ")
      .trim();
  }

  function attachedElements() {
    return state.selected.filter(function (el) {
      return el.isConnected;
    });
  }

  async function collectPageBlueprint(attached) {
    const selected = Array.isArray(attached) ? attached : attachedElements();
    const elements = collectRenderedElements();
    const rendered = new Set(elements);
    const groups = new Map();

    const record = function (el, resolved) {
      const file = resolved.sourceFile
        ? resolved.sourceFile.replace(/:\d+(?::\d+)?$/, "")
        : null;
      // Without a source, the innermost component name is still enough to find the file.
      const key = file || resolved.reactComponents.split(" ").pop();
      if (!key) {
        return;
      }
      const rect = el.getBoundingClientRect();
      const area = rect.width * rect.height;
      let group = groups.get(key);
      if (!group) {
        group = { file, count: 0, area: -1, el, resolved, primitive: null };
        groups.set(key, group);
      }
      group.count += 1;
      group.primitive = group.primitive || resolved.primitive;
      if (area > group.area) {
        group.area = area;
        group.el = el;
        group.resolved = resolved;
      }
    };

    for (let i = 0; i < elements.length; i += 1) {
      record(elements[i], await resolveElementSource(elements[i]));
    }

    const main = elements.find(function (el) {
      return el.matches('main, [role="main"]');
    });
    const blocks = new Set(layoutChildren(document.body, rendered));
    if (main) {
      layoutChildren(main, rendered).forEach(function (el) {
        blocks.add(el);
      });
    }
    const landmarkEls = elements.filter(function (el) {
      return blocks.has(el) || el.matches(LANDMARK_SELECTOR);
    });
    const landmarks = [];
    for (let i = 0; i < landmarkEls.length; i += 1) {
      const el = landmarkEls[i];
      const resolved = await resolveElement(el);
      if (resolved.sourceTier === "tier3:stylesheet") {
        record(el, resolved);
      }
      const cs = getComputedStyle(el);
      landmarks.push({
        tag: el.tagName.toLowerCase(),
        role: extractAccessibilitySnapshot(el).role,
        elementPath: buildElementPath(el),
        sourceFile: resolved.sourceFile,
        reactComponents: resolved.reactComponents,
        boundingBox: roundBox(el.getBoundingClientRect()),
        display: cs.display,
        gridTemplateColumns: cs.gridTemplateColumns,
        flexDirection: cs.flexDirection,
        gap: cs.gap,
        headingOrLabel: landmarkHeading(el),
      });
    }

    const selectedElements = [];
    for (let i = 0; i < selected.length; i += 1) {
      selectedElements.push(await buildForensicElementRecord(selected[i]));
    }

    return {
      pathname: window.location.pathname,
      url: window.location.href,
      title: document.title,
      viewport: { width: pageWidth(), height: window.innerHeight },
      sourceFiles: Array.from(groups.values())
        .sort(function (a, b) {
          return b.count - a.count || b.area - a.area;
        })
        .map(function (group) {
          return {
            sourceFile: group.file,
            reactComponents: group.resolved.reactComponents,
            primitive: group.primitive,
            sampleSelector: buildElementPath(group.el),
            elementCount: group.count,
          };
        }),
      landmarks,
      selectedElements,
    };
  }

  /* A question, an edit or an Apply: one packet with the page, the selection and the words. */
  async function submitPrompt(text, options) {
    const opts = options || {};
    const prompt = String(text || "").trim();
    if (!prompt || state.live.state === "applying") {
      return null;
    }
    const attached = attachedElements();
    const label = selectionLabel();
    const region = state.region;
    const turn = {
      id:
        Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8),
      prompt,
      status: "reading",
      error: "",
    };
    state.pending = turn;
    clearSelection();
    if (isConnected()) {
      optimisticProgress();
      setLiveStatus({ state: "applying", message: "Reading the page" });
    }
    renderBlade();
    try {
      const blueprint = await collectPageBlueprint(attached);
      const records = blueprint.selectedElements;
      const packet = await emitPacket({
        kind: "interact",
        captureMode: region
          ? "marquee"
          : ["page_prompt", "click"][records.length] || "multi_select",
        ...(records[0] || {}),
        ...blueprint,
        ...(label ? { selectionLabel: label } : {}),
        ...(region ? { region: regionInViewport(region) } : {}),
        turnId: turn.id,
        prompt,
        comment: prompt,
        ...opts,
      });
      if (turn.status === "reading") {
        turn.status = "sent";
        renderBlade();
      }
      return packet;
    } catch (err) {
      setLiveStatus({
        state: "error",
        message: (err && err.message) || "The page could not be read",
        turnId: turn.id,
      });
      throw err;
    }
  }

  /* 7. Closed Shadow-DOM companion blade & pointing loop */

  let hostEl = null;
  let shadowRootRef = null;
  let els = null;

  const HUD_CSS = [
    ":host { all: initial; position: fixed !important; inset: 0 !important; pointer-events: none !important; z-index: 2147483646 !important; font-family: -apple-system, BlinkMacSystemFont, system-ui, sans-serif !important; color: #f1f5f9 !important; color-scheme: dark; }",
    "*, *::before, *::after { box-sizing: border-box; }",
    "[hidden] { display: none !important; }",
    ".hover-box, .select-box, .marquee-box { position: fixed; pointer-events: none; border-radius: 4px; display: none; }",
    ".hover-box { border: 2px solid #22d3ee; }",
    ".select-box { border: 2px solid #22d3ee; background: rgba(34, 211, 238, 0.1); }",
    ".marquee-box { border: 2px dashed #22d3ee; background: rgba(34, 211, 238, 0.1); }",
    ".hover-tag { position: fixed; display: none; gap: 6px; align-items: center; max-width: 60vw; overflow: hidden; white-space: nowrap; pointer-events: none; background: #0d1017; border: 1px solid rgba(34, 211, 238, 0.45); border-radius: 4px; padding: 3px 7px; font-size: 11px; line-height: 1.35; }",
    ".hover-tag .comp { color: #67e8f9; font-weight: 600; }",
    ".hover-tag .dims { color: #94a3b8; }",
    ".hover-tag .tok { color: #fcd34d; }",
    ".proto-bar { position: fixed; bottom: 14px; transform: translateX(-50%); display: flex; align-items: center; gap: 4px; pointer-events: auto; background: rgba(12, 15, 22, 0.94); border: 1px solid rgba(148, 163, 184, 0.24); border-radius: 8px; padding: 4px 6px; }",
    ".sep { width: 1px; height: 15px; background: rgba(148, 163, 184, 0.22); margin: 0 2px; }",
    ".blade { position: fixed; top: 0; right: 0; bottom: 0; display: flex; flex-direction: column; gap: 8px; padding: 0 12px 12px; pointer-events: auto; background: rgba(8, 19, 36, 0.62); -webkit-backdrop-filter: blur(28px) saturate(1.45); backdrop-filter: blur(28px) saturate(1.45); border-left: 1px solid rgba(125, 211, 252, 0.22); font-size: 13px; line-height: 1.45; }",
    ".masthead { flex: none; display: flex; align-items: center; gap: 7px; height: 46px; margin: 0 -12px; padding: 0 8px 0 12px; background: linear-gradient(180deg, #09172a, #102a4c); border-top: 1px solid rgba(56, 189, 248, 0.45); border-bottom: 1px solid rgba(125, 211, 252, 0.18); }",
    ".mark { flex: none; width: 17px; height: 17px; fill: #38bdf8; }",
    ".brand { white-space: nowrap; font-size: 11.5px; font-weight: 500; color: #94a3b8; } .brand b { font-size: 13px; font-weight: 700; color: #38bdf8; }",
    ".masthead .pill { border-radius: 999px; color: #e0f2fe; background: rgba(56, 189, 248, 0.14); border-color: rgba(125, 211, 252, 0.32); }",
    ".nav { flex: none; height: 36px; background: rgba(8, 20, 38, 0.78); border-radius: 8px; }",
    ".handle { position: fixed; top: 50%; right: 0; transform: translateY(-50%); height: 72px; padding: 0; pointer-events: auto; border-radius: 10px 0 0 10px; border-right: 0; background: rgba(8, 17, 31, 0.95); }",
    ".row { display: flex; align-items: center; gap: 6px; }",
    ".grow { flex: 1; min-width: 0; }",
    "button { appearance: none; border: 1px solid rgba(148, 163, 184, 0.28); background: rgba(148, 163, 184, 0.12); color: #e2e8f0; font: inherit; font-size: 12px; font-weight: 500; line-height: 1.3; padding: 4px 9px; border-radius: 6px; cursor: pointer; white-space: nowrap; }",
    "button:hover:not(:disabled) { background: rgba(148, 163, 184, 0.24); }",
    "button:disabled { opacity: 0.42; cursor: not-allowed; }",
    "button:focus-visible, textarea:focus-visible, select:focus-visible { outline: 2px solid #22d3ee; outline-offset: 1px; }",
    "button.bare { border-color: transparent; background: transparent; padding: 4px 7px; }",
    'button.cyan, button[aria-pressed="true"], button[data-active="true"] { color: #67e8f9; border-color: rgba(34, 211, 238, 0.5); }',
    'button[aria-pressed="true"], button[data-active="true"] { background: rgba(34, 211, 238, 0.18); }',
    ".tabs { display: flex; padding: 2px; gap: 2px; border-radius: 8px; background: rgba(148, 163, 184, 0.14); }",
    '.tabs button { border-color: transparent; background: transparent; } .tabs button[aria-selected="true"] { background: rgba(148, 163, 184, 0.34); color: #fff; }',
    ".menu { position: absolute; top: 50px; left: 12px; right: 12px; z-index: 1; max-height: calc(100% - 62px); overflow-y: auto; display: flex; flex-direction: column; padding: 5px; border-radius: 9px; background: #171b26; border: 1px solid rgba(148, 163, 184, 0.3); box-shadow: 0 14px 36px rgba(0, 0, 0, 0.5); }",
    ".menu button { display: flex; justify-content: space-between; text-align: left; border-color: transparent; background: transparent; padding: 6px 8px; }",
    ".menu .nested { display: flex; flex-direction: column; padding-left: 14px; } .menu hr { width: 100%; margin: 4px 0; border: 0; border-top: 1px solid rgba(148, 163, 184, 0.2); }",
    ".stream { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; display: flex; flex-direction: column; gap: 10px; }",
    ".stream > * { flex: none; overflow-wrap: anywhere; } .stream p { margin: 0; white-space: pre-wrap; }",
    ".progress-card { align-self: stretch; padding: 10px; border: 1px solid #407ac177; border-radius: 10px; background: rgba(16, 43, 78, 0.82); backdrop-filter: blur(18px); color: #dceeff; }",
    ".progress-time { margin-left: auto; font-variant-numeric: tabular-nums; white-space: nowrap; color: #9cceff; }",
    ".progress-steps { list-style: none; margin: 8px 0; padding: 0; } .progress-steps li { display: flex; align-items: center; gap: 7px; margin: 4px 0; color: #a9c3de; } .progress-steps li[data-state=active] { color: #e3f6ff; }",
    ".progress-dot { display: inline-block; width: 10px; height: 10px; flex: 0 0 10px; line-height: 10px; } .progress-dot.spinning { border: 1px solid #70dfff55; border-top-color: #70dfff; border-radius: 50%; animation: glass-spin 0.9s linear infinite; }",
    ".progress-thought { color: #b3d4f2; font-size: 11px; line-height: 1.4; overflow-wrap: anywhere; }",
    ".boss-battle { position: relative; height: 68px; overflow: hidden; border-radius: 6px; background: #091c36 center / cover; } .boss-battle canvas { width: 100%; height: 68px; image-rendering: crisp-edges; image-rendering: pixelated; }",
    ".boss-name { position: absolute; left: 8px; top: 3px; font: bold 9px ui-monospace, monospace; color: #b9ddff; text-shadow: 0 1px 2px #091c36; }",
    ".boss-hp { position: absolute; left: 8px; right: 8px; bottom: 3px; height: 3px; background: #38bdf82e; } .boss-hp-fill { height: 100%; background: #38bdf8; box-shadow: 0 0 4px #38bdf8; } .boss-hp::after { content: ''; position: absolute; inset: 0; background: repeating-linear-gradient(to right, transparent 0, transparent calc(5% - 2px), #091c36 calc(5% - 2px), #091c36 5%); }",
    "@keyframes glass-spin { to { transform: rotate(360deg); } }",
    "@media (prefers-reduced-motion: reduce) { .progress-dot.spinning { animation: none; } }",
    ".card { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; padding: 8px 10px; border-radius: 8px; background: rgba(15, 34, 61, 0.82); border: 1px solid rgba(125, 211, 252, 0.20); }",
    ".answer { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; background: rgba(9, 22, 40, 0.80); border: 1px solid rgba(125, 211, 252, 0.18); border-radius: 8px; padding: 8px 10px; }",
    ".receipt { background: rgba(8, 34, 28, 0.82); border: 1px solid rgba(52, 211, 153, 0.36); } .receipt .summary { color: #86efac; }",
    ".checkpoint { background: rgba(36, 27, 11, 0.82); border: 1px solid rgba(251, 191, 36, 0.35); } .checkpoint .summary { color: #fcd34d; }",
    ".muted { color: #a8b8cc; font-size: 11px; } .error { color: #fda4af; }",
    ".glass-mechanics { align-self: stretch; color: #b8c7da; font-size: 12px; background: rgba(125,211,252,.05); border-radius: 6px; padding: 6px 8px; } .glass-mechanics summary { cursor: pointer; } .glass-mechanics p { white-space: pre-wrap; margin: 6px 0 0; }",
    ".original { padding-top: 8px; border-top: 1px solid rgba(148, 163, 184, 0.24); }",
    ".guide { display: flex; flex-direction: column; gap: 10px; padding: 12px; border-radius: 10px; background: rgba(9, 23, 42, 0.90); border: 1px solid rgba(125, 211, 252, 0.22); }",
    ".guide p { font-size: 12px; color: #cbd5e1; } .guide b { display: block; font-weight: 600; color: #38bdf8; }",
    ".chip { min-height: 26px; color: #94a3b8; font-size: 11.5px; }",
    ".chip.active { padding: 0 2px 0 9px; border-radius: 7px; font-weight: 500; color: #7dd3fc; background: rgba(12, 37, 66, 0.90); border: 1px solid rgba(56, 189, 248, 0.48); }",
    ".chip .grow { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }",
    ".tokens { display: grid; grid-template-columns: 96px 1fr; gap: 4px 6px; align-items: center; max-height: 34vh; overflow-y: auto; font-size: 11px; color: #94a3b8; }",
    ".tokens select { width: 100%; min-width: 0; background: #171b26; color: #e2e8f0; border: 1px solid rgba(148, 163, 184, 0.28); border-radius: 4px; padding: 3px 5px; font: inherit; }",
    ".footer-dock { flex: none; display: flex; flex-direction: column; gap: 8px; padding: 8px; border-radius: 8px; background: rgba(8, 20, 38, 0.78); border: 1px solid rgba(125, 211, 252, 0.18); }",
    ".composer { align-items: flex-end; }",
    "textarea { flex: 1; min-width: 0; resize: none; max-height: 40vh; background: rgba(6, 13, 24, 0.90); color: #f8fafc; border: 1px solid rgba(148, 163, 184, 0.34); border-radius: 8px; padding: 7px 9px; font: inherit; }",
    "textarea::placeholder { color: #a8b8cc; }",
    ".status { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }",
    '.status[data-state="error"] { color: #fda4af; }',
  ].join("\n");

  function h(tag, props) {
    const el = document.createElement(tag);
    const attrs = props || {};
    Object.keys(attrs).forEach(function (key) {
      const value = attrs[key];
      if (key === "text") {
        el.textContent = value;
      } else if (key === "class") {
        el.className = value;
      } else if (key === "hidden" || key === "disabled") {
        el[key] = Boolean(value);
      } else if (value !== undefined && value !== null) {
        el.setAttribute(key, String(value));
      }
    });
    for (let i = 2; i < arguments.length; i += 1) {
      if (arguments[i]) {
        el.appendChild(arguments[i]);
      }
    }
    return el;
  }

  /* `name` is how tests and getHudButtonRect find a control inside the closed root. */
  function button(name, text, onClick, props) {
    const el = h("button", { type: "button", text, "data-hud": name, ...props });
    el.addEventListener("click", onClick);
    return el;
  }

  /* Reserved space. The page is narrowed, and whatever hangs off the viewport edge is moved. */

  const viewportAnchored = new Map();
  let reserveObserver = null;
  let reserveTimer = 0;

  /* Below this the page could not keep a phone's width beside the blade, so the blade floats. */
  function hasRoomToDock() {
    return window.innerWidth >= BLADE_WIDTH * 2;
  }

  function reservedWidth() {
    return els && !state.collapsed && hasRoomToDock() ? BLADE_WIDTH : 0;
  }

  function pageWidth() {
    return window.innerWidth - reservedWidth();
  }

  function isViewportAnchored(el) {
    const position = getComputedStyle(el).position;
    if (position === "fixed") {
      return true;
    }
    const parent = position === "absolute" ? el.offsetParent : null;
    return (
      parent !== null &&
      parent === document.body &&
      getComputedStyle(document.body).position === "static"
    );
  }

  function clearOfBlade(el) {
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.right <= pageWidth()) {
      return;
    }
    const right = parseFloat(getComputedStyle(el).right) || 0;
    const wanted = { right: right + BLADE_WIDTH + "px" };
    if (rect.left - BLADE_WIDTH >= 0) {
      wanted.left = "auto";
    } else {
      wanted.width = Math.max(0, rect.width - BLADE_WIDTH) + "px";
    }
    const saved = {};
    Object.keys(wanted).forEach(function (prop) {
      saved[prop] = [
        el.style.getPropertyValue(prop),
        el.style.getPropertyPriority(prop),
      ];
      el.style.setProperty(prop, wanted[prop], "important");
    });
    viewportAnchored.set(el, saved);
  }

  function releaseAnchored() {
    viewportAnchored.forEach(function (saved, el) {
      Object.keys(saved).forEach(function (prop) {
        el.style.setProperty(prop, saved[prop][0], saved[prop][1]);
      });
    });
    viewportAnchored.clear();
  }

  function scanAnchored() {
    if (!document.body || !reservedWidth()) {
      return;
    }
    const all = document.body.querySelectorAll("*");
    for (let i = 0; i < all.length; i += 1) {
      if (!viewportAnchored.has(all[i]) && isViewportAnchored(all[i])) {
        clearOfBlade(all[i]);
      }
    }
    // Our own writes are not page changes.
    reserveObserver.takeRecords();
  }

  function reserveSpace() {
    releaseAnchored();
    const width = reservedWidth();
    let style = document.querySelector("style[" + RESERVE_ATTR + "]");
    if (!width) {
      if (style) {
        style.remove();
      }
      if (reserveObserver) {
        reserveObserver.disconnect();
      }
      return;
    }
    if (!style) {
      style = h("style", { [RESERVE_ATTR]: "true", [IGNORE_ATTR]: "true" });
      (document.head || document.documentElement).appendChild(style);
    }
    style.textContent =
      "html { width: auto !important; margin-right: " + width + "px !important; }";
    if (!reserveObserver) {
      // Menus, dialogs and toasts arrive later. The first change is handled before it paints;
      // after that, one scan per beat keeps busy pages cheap.
      let again = false;
      const rescan = function () {
        if (reserveTimer) {
          again = true;
          return;
        }
        scanAnchored();
        reserveTimer = setTimeout(function () {
          reserveTimer = 0;
          if (again) {
            again = false;
            rescan();
          }
        }, RESCAN_MS);
      };
      reserveObserver = new MutationObserver(rescan);
    }
    scanAnchored();
    reserveObserver.observe(document.documentElement, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["class", "style", "hidden", "open"],
    });
  }

  function setCollapsed(next) {
    const collapsed = Boolean(next);
    if (collapsed && bladeHasFocus()) {
      returnFocus();
    }
    state.collapsed = collapsed;
    state.menu = null;
    try {
      // A saved edit can reload the page; the blade comes back the way it was left.
      window.sessionStorage.setItem(COLLAPSED_KEY, collapsed ? "1" : "");
    } catch (_err) {
      /* storage is blocked on this page */
    }
    reserveSpace();
    renderHud();
    return getBladeState();
  }

  function initiallyCollapsed() {
    let saved = null;
    try {
      saved = window.sessionStorage.getItem(COLLAPSED_KEY);
    } catch (_err) {
      /* storage is blocked on this page */
    }
    return saved === null ? !hasRoomToDock() : saved === "1";
  }

  /* Pointing overlays */

  function positionBox(boxEl, rect) {
    if (!rect || rect.width <= 0 || rect.height <= 0) {
      boxEl.style.display = "none";
      return;
    }
    boxEl.style.display = "block";
    boxEl.style.left = Math.round(rect.left) + "px";
    boxEl.style.top = Math.round(rect.top) + "px";
    boxEl.style.width = Math.round(rect.width) + "px";
    boxEl.style.height = Math.round(rect.height) + "px";
  }

  function componentLabel(el) {
    const meta = resolveElementSync(el);
    const component =
      meta && meta.reactComponents
        ? meta.reactComponents.trim().split(/\s+/).pop() + " "
        : "";
    return component + buildElementLabel(el);
  }

  function updateHoverOverlay(el) {
    if (!els) return;
    if (!el || isHudOrIgnoredElement(el)) {
      els.hoverBox.style.display = "none";
      els.hoverTag.style.display = "none";
      return;
    }
    const rect = el.getBoundingClientRect();
    positionBox(els.hoverBox, rect);

    const meta = resolveElementSync(el);
    const tokens = (meta && meta.activeTokens) || {};
    const firstToken = Object.keys(tokens)[0];
    els.hoverComp.textContent = componentLabel(el);
    els.hoverDims.textContent =
      Math.round(rect.width) + "\u00d7" + Math.round(rect.height);
    els.hoverTok.textContent = firstToken
      ? firstToken + ": " + tokens[firstToken]
      : "";
    els.hoverTag.style.display = "flex";
    const tag = els.hoverTag.getBoundingClientRect();
    const top =
      rect.top >= tag.height + 4 ? rect.top - tag.height - 4 : rect.bottom + 4;
    els.hoverTag.style.left =
      Math.round(Math.max(6, Math.min(pageWidth() - tag.width - 6, rect.left))) +
      "px";
    els.hoverTag.style.top =
      Math.round(Math.min(window.innerHeight - tag.height, top)) + "px";
  }

  /* Regions are kept in page coordinates so the outline scrolls with what it marks. */
  function regionInViewport(region) {
    return {
      x: region.x - window.scrollX,
      y: region.y - window.scrollY,
      width: region.width,
      height: region.height,
    };
  }

  function renderSelection() {
    if (!els) return;
    els.selection.textContent = "";
    const rects = state.region
      ? [regionInViewport(state.region)].map(function (r) {
          return new DOMRect(r.x, r.y, r.width, r.height);
        })
      : attachedElements().map(function (el) {
          return el.getBoundingClientRect();
        });
    rects.forEach(function (rect) {
      const box = h("div", { class: "select-box" });
      positionBox(box, rect);
      els.selection.appendChild(box);
    });
  }

  function selectionLabel() {
    const attached = attachedElements();
    if (state.region) {
      return (
        "Region " +
        Math.round(state.region.width) +
        "\u00d7" +
        Math.round(state.region.height)
      );
    }
    if (attached.length === 0) {
      return "";
    }
    return attached.length === 1
      ? componentLabel(attached[0])
      : attached.length + " elements";
  }

  function clearSelection() {
    state.selected = [];
    state.region = null;
    state.replyThread = null;
    state.tokensOpen = false;
    renderSelection();
  }

  /* A finished selection hands the page back and puts the caret where the words go. */
  function select(elements, region) {
    state.selected = elements;
    state.region = region || null;
    state.tokensOpen = false;
    setCanvasMode("interact");
    focusComposer();
    renderSelection();
  }

  function pickElement(target, additive) {
    if (!additive) {
      select([target]);
      return;
    }
    const at = state.selected.indexOf(target);
    const next = state.region ? [] : state.selected.slice();
    if (at >= 0) {
      next.splice(at, 1);
    } else {
      next.push(target);
    }
    // Shift keeps pointing, so the next click can add another element.
    const mode = state.mode;
    select(next);
    setCanvasMode(mode);
  }

  function setCanvasMode(nextMode) {
    state.mode = nextMode === "click" ? "click" : "interact";
    updateHoverOverlay(null);
    let cursor = document.querySelector("style[" + CURSOR_ATTR + "]");
    if (state.mode === "click" && !cursor) {
      cursor = h("style", {
        [CURSOR_ATTR]: "true",
        [IGNORE_ATTR]: "true",
        text: "* { cursor: crosshair !important; }",
      });
      (document.head || document.documentElement).appendChild(cursor);
    } else if (state.mode !== "click" && cursor) {
      cursor.remove();
    }
    renderHud();
    return state.mode;
  }

  /* Design-token controls for one selected element */

  function spaceTokenOptions(scales) {
    return scales.space.map(function (t) {
      return { label: t.token + " (" + t.px + "px)", val: t.token };
    });
  }

  function isTableCellOrFlexGridChild(el) {
    if (!el || el.nodeType !== 1) {
      return false;
    }
    const tag = el.tagName.toLowerCase();
    if (tag === "th" || tag === "td") {
      return true;
    }
    const role = (el.getAttribute("role") || "").toLowerCase();
    if (
      role === "columnheader" ||
      role === "rowheader" ||
      role === "cell" ||
      role === "gridcell"
    ) {
      return true;
    }
    const parent = el.parentElement;
    if (parent && parent.nodeType === 1) {
      return /flex|grid/.test(getComputedStyle(parent).display);
    }
    return false;
  }

  function buildScrubRows(el) {
    const scales = harvestTokens(true);
    const cs = getComputedStyle(el);
    const isFlexOrGrid = /flex|grid/.test(cs.display);
    const rows = [];
    if (isFlexOrGrid && el.children.length >= 2) {
      rows.push({
        prop: "gap",
        options: spaceTokenOptions(scales),
        current: cs.gap,
      });
    }
    rows.push({
      prop: "padding",
      options: spaceTokenOptions(scales),
      current: cs.padding,
    });
    rows.push({
      prop: "font-size",
      options: scales.text.map(function (t) {
        return { label: t.token + " (" + t.px + "px)", val: t.token };
      }),
      current: cs.fontSize,
    });
    rows.push({
      prop: "line-height",
      options: scales.leading.map(function (t) {
        return {
          label: t.token + " (" + t.raw + ")",
          val: t.token,
        };
      }),
      current: cs.lineHeight,
    });
    rows.push({
      prop: "color",
      options: scales.color.map(function (t) {
        return { label: t.token, val: t.token };
      }),
      current: cs.color,
    });
    rows.push({
      prop: "background-color",
      options: scales.color.map(function (t) {
        return { label: t.token, val: t.token };
      }),
      current: cs.backgroundColor,
    });
    if (isFlexOrGrid) {
      rows.push({
        prop: "align-items",
        options: scales.alignItems.map(function (v) {
          return { label: v, val: v };
        }),
        current: cs.alignItems,
      });
      rows.push({
        prop: "justify-content",
        options: scales.justifyContent.map(function (v) {
          return { label: v, val: v };
        }),
        current: cs.justifyContent,
      });
    }
    if (isTableCellOrFlexGridChild(el)) {
      rows.push({
        prop: "white-space",
        options: [
          { label: "normal", val: "normal" },
          { label: "nowrap", val: "nowrap" },
        ],
        current: cs.whiteSpace,
      });
      rows.push({
        prop: "min-width",
        options: [
          { label: "auto", val: "auto" },
          { label: "max-content", val: "max-content" },
          { label: "0px", val: "0px" },
        ].concat(spaceTokenOptions(scales)),
        current: cs.minWidth,
      });
    }
    return rows.filter(function (row) {
      return row.options && row.options.length > 0;
    });
  }

  function renderTokens() {
    const attached = attachedElements();
    const el =
      state.tab === "chat" && attached.length === 1 && !state.region
        ? attached[0]
        : null;
    els.tokensBtn.hidden = !el || !editable();
    els.tokensBtn.setAttribute("aria-expanded", String(state.tokensOpen));
    els.tokens.hidden = !el || !state.tokensOpen;
    els.tokens.textContent = "";
    if (els.tokens.hidden) {
      return;
    }
    buildScrubRows(el).forEach(function (row) {
      const select = h("select", { "aria-label": row.prop });
      select.appendChild(
        h("option", { value: "", text: String(row.current || "current") }),
      );
      row.options.forEach(function (option) {
        select.appendChild(h("option", { value: option.val, text: option.label }));
      });
      select.addEventListener("change", function () {
        if (select.value) {
          applyTokenScrub(el, row.prop, select.value, { emit: true });
          renderSelection();
        }
      });
      els.tokens.appendChild(h("span", { text: row.prop }));
      els.tokens.appendChild(select);
    });
  }

  /* Model, effort and route: one pill */

  function modelFields() {
    const c = state.controls;
    // An effort nobody chose is null, so each model keeps its own default.
    return {
      model: c.model,
      harness: c.harness,
      effort: c.effort_explicit ? c.effort : null,
    };
  }

  function adoptControls(raw) {
    const next = raw && typeof raw === "object" ? raw : {};
    const c = state.controls;
    if (MODELS[next.model]) c.model = next.model;
    if (ROUTES[next.harness]) c.harness = next.harness;
    if (EFFORTS[next.effort]) c.effort = next.effort;
    if (typeof next.effort_explicit === "boolean") {
      c.effort_explicit = next.effort_explicit;
    }
  }

  function chooseControl(group, key) {
    adoptControls(
      group === "effort" ? { effort: key, effort_explicit: true } : { [group]: key },
    );
    state.menu = null;
    renderBlade();
    // The coordinator validates the pair and answers with the state it accepted.
    return emitPacket({ kind: "model_controls" });
  }

  function renderMenu() {
    els.pill.textContent = MODELS[state.controls.model] + " \u2304";
    els.pill.setAttribute("aria-expanded", String(Boolean(state.menu)));
    els.menu.hidden = !state.menu;
    els.menu.textContent = "";
    if (!state.menu) {
      return;
    }
    const fill = function (parent, group, rows) {
      Object.keys(rows).forEach(function (key) {
        const on = state.controls[group] === key;
        const name = (group === "harness" ? "route" : group) + ":" + key;
        const item = button(name, rows[key], function () {
          chooseControl(group, key);
        });
        item.setAttribute("role", "menuitemradio");
        item.setAttribute("aria-checked", String(on));
        if (on) item.appendChild(h("span", { text: "\u2713" }));
        parent.appendChild(item);
      });
    };
    fill(els.menu, "model", MODELS);
    els.menu.appendChild(h("hr"));
    [
      ["effort", "Effort", EFFORTS],
      ["harness", "Route", ROUTES],
    ].forEach(function (entry) {
      const open = state.menu === entry[0];
      els.menu.appendChild(
        button(entry[1].toLowerCase(), entry[1], function () {
          state.menu = open ? "model" : entry[0];
          renderMenu();
        }, { "aria-expanded": open, "aria-haspopup": "menu" }),
      );
      els.menu.lastChild.appendChild(
        h("span", {
          class: "muted",
          text:
            entry[2][state.controls[entry[0]]] + (open ? " \u2304" : " \u203a"),
        }),
      );
      if (open) {
        const nested = h("div", { class: "nested", role: "menu" });
        fill(nested, entry[0], entry[2]);
        els.menu.appendChild(nested);
      }
    });
  }

  /* Blade rendering. The coordinator owns history; the blade draws what it is sent. */

  function isConnected() {
    return state.config.watch || state.config.liveEdit;
  }

  function editable() {
    const blade = state.blade;
    return !(blade.capabilities && blade.capabilities.passive);
  }

  function busy() {
    return state.live.state === "applying";
  }

  function control(kind, fields) {
    if (kind === "apply_thread" && isConnected()) optimisticProgress();
    if (isConnected()) {
      setLiveStatus({ state: "applying", message: "Updating" });
    }
    return emitPacket({ kind, ...fields });
  }

  function setBladeState(next) {
    if (next && Array.isArray(next.chat_items)) {
      state.blade = next;
      adoptControls(next.model_controls);
      if (Object.prototype.hasOwnProperty.call(next, "progress") &&
          (next.progress || (!progressCompletionTimer && !progressInteractive))) setProgress(next.progress);
      if (
        !next.chat_items.some(function (item) {
          return item.thread_id === state.replyThread;
        })
      ) {
        state.replyThread = null;
      }
    }
    renderBlade();
    return state.blade.chat_items.length;
  }

  function historyTitle() {
    const count = state.blade.active_edit_count;
    return count ? "History (" + count + ")" : "History";
  }

  function clockTime(iso) {
    const date = new Date(iso);
    return isNaN(date)
      ? ""
      : date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }

  function undoButton(txId) {
    return button("undo:" + txId, "Undo", function () {
      control("undo_entry", { tx_id: txId });
    }, { disabled: busy() || !editable() });
  }

  function revertButton(targetId, available) {
    return button("revert:" + targetId, "Revert", function () {
      control("revert_to", { target_id: targetId });
    }, { disabled: busy() || !editable() || !available });
  }

  const mechanicsToggles = new Map();

  function renderMechanics(item, turn) {
    if (!turn.mechanics || !turn.mechanics.trim()) return null;
    const key = JSON.stringify([item.thread_id, item.turn_index]);
    const details = h("details", { class: "glass-mechanics" },
      h("summary", { text: "How it works" }), h("p", { text: turn.mechanics }));
    details.dataset.turnKey = key;
    details.open = mechanicsToggles.has(key) ? mechanicsToggles.get(key) : Boolean(turn.mechanics_open);
    details.addEventListener("toggle", function () {
      if (details.isConnected) mechanicsToggles.set(key, details.open);
    });
    return details;
  }

  function renderThread(item, last) {
    const turn = item.turns[0];
    const id = item.thread_id;
    const answer = h(
      "div",
      { class: "answer" },
      h("p", { text: turn.answer }),
      renderMechanics(item, turn),
      turn.citations && turn.citations.length
        ? h("p", { class: "muted", text: turn.citations.join(" \u00b7 ") })
        : null,
    );
    if (last) {
      answer.appendChild(
        h(
          "div",
          { class: "row" },
          button("reply:" + id, "Reply", function () {
            clearSelection();
            state.replyThread = id;
            focusComposer();
          }),
          button("dismiss:" + id, "\u00d7", function () {
            control("delete_thread", { threadId: id });
          }, { class: "bare", "aria-label": "Dismiss thread", disabled: busy() }),
        ),
      );
    }
    return [h("p", { class: "card", text: turn.question }), answer];
  }

  function renderReceipt(item) {
    const asked = item.anchor_label || "";
    return h(
      "div",
      { class: "card receipt" },
      asked && asked !== item.summary
        ? h("p", { class: "muted", text: asked })
        : null,
      h("p", { class: "summary", text: "\u270e " + item.summary }),
      item.can_undo
        ? undoButton(item.tx_id)
        : h("span", { class: "muted", text: "Undone" }),
    );
  }

  let progressTimer = null;
  let progressCompletionTimer = null;
  let progressInteractive = false;
  let progressReceived = 0;
  let progressCard = null;

  function optimisticProgress() {
    if (state.progress && state.progress.active) return;
    setProgress({ active: true, elapsed_ms: 0, boss_mode: false, boss_hp: 1,
      boss_name: "Layout Golem", thought: "",
      steps: [
        { id: "locate", label: "Reading selection and context", state: "active" },
        { id: "think", label: "Analyzing request", state: "pending" },
      ] });
  }

  function setProgress(snapshot) {
    const wasActive = Boolean(state.progress);
    const failed = snapshot && (snapshot.failed || (snapshot.steps || []).some(step => step.state === "failed"));
    const completed = snapshot && snapshot.active === false && snapshot.boss_mode === true && !failed;
    // Only a live interactive turn owns a completion hold. Direct API snapshots
    // retain their synchronous clear contract.
    if (completed && progressCompletionTimer) return state.progress;
    clearTimeout(progressCompletionTimer);
    progressCompletionTimer = null;
    const hold = completed && (progressInteractive || state.live.state === "applying");
    progressInteractive = Boolean(snapshot && snapshot.active &&
      (state.live.state === "applying" || (progressInteractive && state.progress && state.progress.active)));
    state.progress = snapshot && (snapshot.active === true || hold) ? snapshot : null;
    progressReceived = performance.now();
    if (hold) progressCompletionTimer = setTimeout(() => setProgress(null), 1250);
    if (!state.progress) {
      clearInterval(progressTimer);
      progressTimer = null;
      if (progressCard) progressCard.remove();
      progressCard = null;
    } else if (!progressTimer) {
      progressTimer = setInterval(function () {
        if (!hostEl || !hostEl.isConnected) {
          setProgress(null);
          return;
        }
        renderProgress();
      }, 120);
    }
    if (wasActive !== Boolean(state.progress)) renderBlade();
    else renderProgress();
    return state.progress;
  }

  // The shared packer emits non-interlaced 8-bit RGBA PNG strips. Decode their
  // bytes without image URLs so the host's img-src policy stays fully enforced.
  async function spriteCanvas(dataURL, key) {
    if (typeof dataURL !== "string" || !dataURL.startsWith("data:image/png;base64,")) {
      throw new Error("Invalid sprite: " + key);
    }
    const bytes = Uint8Array.from(atob(dataURL.slice(22)), function (c) { return c.charCodeAt(0); });
    const data = new DataView(bytes.buffer);
    if (bytes.length < 33 || data.getUint32(0) !== 0x89504e47 || data.getUint32(4) !== 0x0d0a1a0a) {
      throw new Error("Invalid PNG: " + key);
    }
    const width = data.getUint32(16), height = data.getUint32(20);
    if (data.getUint32(8) !== 13 || data.getUint32(12) !== 0x49484452 ||
        width !== (key.endsWith("-bg") ? 560 : 256) || height !== (key.endsWith("-bg") ? 112 : 64) ||
        bytes[24] !== 8 || bytes[25] !== 6 || bytes[26] || bytes[27] || bytes[28]) {
      throw new Error("Unsupported sprite PNG layout: " + key);
    }
    const chunks = [];
    let ended = false;
    for (let offset = 8; offset + 12 <= bytes.length;) {
      const length = data.getUint32(offset), type = data.getUint32(offset + 4);
      if (length > bytes.length - offset - 12) throw new Error("Truncated PNG: " + key);
      if (type === 0x49444154) chunks.push(bytes.slice(offset + 8, offset + 8 + length));
      offset += length + 12;
      if (type === 0x49454e44) { ended = true; break; }
    }
    if (!ended || !chunks.length) throw new Error("Incomplete PNG: " + key);
    const stream = new Blob(chunks).stream().pipeThrough(new DecompressionStream("deflate"));
    const raw = new Uint8Array(await new Response(stream).arrayBuffer());
    const stride = width * 4;
    if (raw.length !== (stride + 1) * height) throw new Error("Invalid sprite pixels: " + key);
    const pixels = new Uint8ClampedArray(width * height * 4);
    for (let y = 0; y < height; y += 1) {
      const filter = raw[y * (stride + 1)];
      if (filter > 4) throw new Error("Invalid PNG filter: " + key);
      for (let x = 0; x < stride; x += 1) {
        const index = y * stride + x;
        const left = x >= 4 ? pixels[index - 4] : 0;
        const up = y > 0 ? pixels[index - stride] : 0;
        const corner = x >= 4 && y > 0 ? pixels[index - stride - 4] : 0;
        let predictor = 0;
        if (filter === 1) predictor = left;
        if (filter === 2) predictor = up;
        if (filter === 3) predictor = Math.floor((left + up) / 2);
        if (filter === 4) {
          const p = left + up - corner;
          const a = Math.abs(p - left), b = Math.abs(p - up), c = Math.abs(p - corner);
          predictor = a <= b && a <= c ? left : b <= c ? up : corner;
        }
        pixels[index] = (raw[y * (stride + 1) + x + 1] + predictor) & 255;
      }
    }
    const canvas = document.createElement("canvas");
    canvas.width = width; canvas.height = height;
    canvas.getContext("2d").putImageData(new ImageData(pixels, width, height), 0, 0);
    return canvas;
  }

  const spriteAtlases = new WeakMap();
  function bossBanner() {
    const banner = h("div", { class: "boss-battle", role: "img" });
    banner.append(h("canvas", { class: "boss-arena", "aria-hidden": "true" }),
      h("span", { class: "boss-name" }),
      h("div", { class: "boss-hp" }, h("div", { class: "boss-hp-fill" })));
    return banner;
  }

  function drawBoss(boss, scene, phase, travel, victory, recoil) {
    const sources = state.config.sprites;
    if (boss.spriteSources !== sources) {
      boss.spriteSources = sources;
      boss.spriteAtlas = null;
      boss.dataset.loaded = "false";
      if (!spriteAtlases.has(sources)) {
        spriteAtlases.set(sources, Promise.all(Object.entries(sources).map(async function ([name, url]) {
          return [name, await spriteCanvas(url, name)];
        })).then(function (entries) { return Object.fromEntries(entries); }));
      }
      spriteAtlases.get(sources).then(function (atlas) {
        if (boss.spriteSources !== sources) return;
        boss.spriteAtlas = atlas;
        boss.dataset.loaded = String(Object.keys(atlas).length);
        if (boss.isConnected) renderProgress();
      }).catch(function () {
        if (boss.spriteSources !== sources) return;
        boss.dataset.loaded = "error";
        boss.setAttribute("aria-label", "Arena unavailable");
        boss.querySelector(".boss-name").textContent = "ARENA UNAVAILABLE";
      });
    }
    const canvas = boss.querySelector("canvas");
    const width = Math.max(1, Math.round(boss.clientWidth));
    if (canvas.width !== width || canvas.height !== 68) { canvas.width = width; canvas.height = 68; }
    const ctx = canvas.getContext("2d");
    ctx.imageSmoothingEnabled = false;
    ctx.clearRect(0, 0, width, 68);
    const atlas = boss.spriteAtlas;
    const heroFrame = victory ? 3 : [0, 0, 1, 2][phase % 4];
    const foeFrame = victory || recoil ? 3 : (scene.fill ? phase % 3 : [0, 1, 0, 2][phase % 4]);
    boss.dataset.heroFrame = String(heroFrame);
    boss.dataset.foeFrame = String(foeFrame);
    boss.dataset.travel = String(travel);
    if (!atlas) return;
    const background = atlas[scene.backdrop];
    if (background) {
      const scale = Math.max(width / 560, 68 / 112);
      ctx.drawImage(background, (width - 560 * scale) / 2, (68 - 112 * scale) / 2, 560 * scale, 112 * scale);
    }
    function sprite(name, frame, x, y, size, alpha) {
      if (!atlas[name]) return;
      ctx.globalAlpha = alpha;
      ctx.drawImage(atlas[name], frame * 64, 0, 64, 64, x, y, size, size);
      ctx.globalAlpha = 1;
    }
    sprite(scene.actor, heroFrame, 8, 16, 48, 1);
    if (!victory) sprite(scene.mote, phase % 4, 48 + Math.max(0, width - 138) * travel, 24, 34, 1);
    sprite(scene.prop, foeFrame, width - 58 + (recoil ? 3 : 0), 15, 50, victory && !scene.fill ? 0.28 : 1);
  }

  function renderProgress() {
    const p = state.progress;
    if (!p || !els) return;
    const elapsed = Math.max(0, Number(p.elapsed_ms) || 0) + (p.active ? performance.now() - progressReceived : 0);
    if (!progressCard) {
      progressCard = h("div", { class: "progress-card", role: "status", "aria-live": "polite" },
        h("ul", { class: "progress-steps" }), h("p", { class: "progress-thought" }));
    }
    if (state.tab === "chat" && progressCard.parentNode !== els.stream) els.stream.appendChild(progressCard);
    const steps = Array.isArray(p.steps) ? p.steps : [];
    const activeIndex = steps.findIndex(function (step) { return step.state === "active"; });
    const timedIndex = activeIndex < 0 ? steps.length - 1 : activeIndex;
    let thoughtText = String(p.thought || "").replace(/\s+/g, " ").trim().slice(0, 240);
    if (steps.some(function (step) { return step.label === thoughtText; })) thoughtText = "";
    const thought = progressCard.querySelector(".progress-thought");
    if (thought.textContent !== thoughtText) thought.textContent = thoughtText;
    thought.hidden = !thoughtText;
    const list = progressCard.querySelector(".progress-steps");
    const signature = JSON.stringify(steps);
    if (list.dataset.steps !== signature) {
      list.textContent = "";
      steps.forEach(function (step, index) {
        const item = h("li", { "data-state": step.state },
          h("span", { class: "progress-dot" + (step.state === "active" ? " spinning" : ""),
            text: step.state === "done" ? "✓" : step.state === "active" ? "" : "○", "aria-hidden": "true" }),
          h("span", { text: step.label }));
        if (index === timedIndex) item.appendChild(h("span", { class: "progress-time", "aria-live": "off" }));
        list.appendChild(item);
      });
      list.dataset.steps = signature;
    }
    const timer = list.querySelector(".progress-time");
    if (timer) timer.textContent = (elapsed / 1000).toFixed(1) + "s";
    let boss = progressCard.querySelector(".boss-battle");
    if (p.boss_mode === true || elapsed >= 11000) {
      if (!boss) { boss = bossBanner(); progressCard.prepend(boss); }
      const name = p.boss_name || "Layout Golem";
      const hp = Math.max(0, Math.min(1, Number.isFinite(p.boss_hp) ? p.boss_hp : 1));
      const fill = p.gauge_mode === "fill";
      const victory = !p.failed && !steps.some(step => step.state === "failed") &&
        (p.active === false || (fill ? hp >= 1 : hp <= 0) || (steps.length > 0 && steps.every(function (step) { return step.state === "done"; })));
      const key = p.prop_asset || "boss-" + (["hydra", "wyrm", "lich", "specter"].find(function (kind) {
        return name.toLowerCase().includes(kind);
      }) || "golem");
      const scene = {fill, prop: key, backdrop: p.backdrop_asset || "arena-bg",
        actor: p.actor_asset || "prism-hero", mote: p.mote_asset || "prism-slash"};
      const now = performance.now();
      if (!fill && boss.dataset.gaugeMode === "drain" && boss.dataset.key === key && hp < Number(boss.dataset.hp)) boss.recoilUntil = now + 360;
      else if (fill || boss.dataset.key !== key || boss.dataset.gaugeMode !== "drain") boss.recoilUntil = 0;
      boss.dataset.key = key;
      boss.dataset.gaugeMode = fill ? "fill" : "drain";
      boss.dataset.family = p.scene_family || "battle";
      boss.dataset.hp = String(hp);
      boss.dataset.victory = String(victory);
      boss.setAttribute("aria-label", (p.scene_family || "battle") + ": " + name + (victory ? ". " + (p.scene_completion || "VICTORY!") : ". Working on your request."));
      const nameplate = boss.querySelector(".boss-name");
      const title = victory ? (p.scene_completion || "VICTORY!") : name.toUpperCase();
      if (nameplate.textContent !== title) nameplate.textContent = title;
      const gauge = victory ? (fill ? 1 : 0) : hp;
      boss.querySelector(".boss-hp-fill").style.width = (gauge * 100) + "%";
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const phase = reduced ? 0 : Math.floor(now / 120);
      drawBoss(boss, scene, phase, reduced ? 0.5 : (now % 1200) / 1200,
        victory, !victory && !reduced && now < boss.recoilUntil);
      if (boss.dataset.loaded === "error") boss.querySelector(".boss-name").textContent = "ARENA UNAVAILABLE";
    } else if (boss) { boss.remove(); }
  }

  function renderChat() {
    const items = state.blade.chat_items;
    items.forEach(function (item, index) {
      if (item.kind === "edit_receipt") {
        els.stream.appendChild(renderReceipt(item));
        return;
      }
      // Reply, dismiss and Apply act on the whole thread, so only its last turn has them.
      const last = !items.slice(index + 1).some(function (later) {
        return later.thread_id === item.thread_id;
      });
      renderThread(item, last).forEach(function (el) {
        els.stream.appendChild(el);
      });
    });
    const pending = state.pending;
    if (pending) {
      els.stream.appendChild(h("p", { class: "card", text: pending.prompt }));
      if (pending.error || !state.progress) {
        els.stream.appendChild(
          h("p", {
            class: pending.error ? "answer error" : "answer muted",
            text: pending.error || (pending.status === "sent" && !isConnected() ? "Sent" : "Working\u2026"),
          }),
        );
      }
    } else if (items.length === 0 && !state.progress) {
      const guide = h("div", { class: "guide" });
      QUICK_START.forEach(function (row) {
        guide.appendChild(
          h("p", {}, h("b", { text: row[0] }), h("span", { text: row[1] })),
        );
      });
      els.stream.appendChild(guide);
    }
  }

  function renderHistory() {
    const blade = state.blade;
    const rows = blade.transactions
      .filter(function (tx) {
        return tx.status === "active";
      })
      .concat(blade.checkpoints)
      .sort(function (a, b) {
        return a.created_at < b.created_at ? 1 : -1;
      });
    rows.forEach(function (row) {
      const time = clockTime(row.created_at);
      const checkpoint = row.checkpoint_id;
      els.stream.appendChild(
        h(
          "div",
          { class: checkpoint ? "card checkpoint" : "card" },
          h("p", {
            class: "summary",
            text: checkpoint
              ? ["\u2605 Checkpoint " + row.number, row.label, time]
                  .filter(Boolean)
                  .join(" \u00b7 ")
              : row.summary,
          }),
          h(
            "div",
            { class: "row" },
            checkpoint ? revertButton(checkpoint, true) : undoButton(row.tx_id),
            checkpoint ? null : h("span", { class: "muted", text: time }),
          ),
        ),
      );
    });
    if (rows.length === 0) {
      els.stream.appendChild(
        h("p", { class: "answer muted", text: "Edits and checkpoints appear here." }),
      );
    }
    const original = blade.original || {};
    els.original.textContent = "";
    els.original.appendChild(
      h("span", { class: "grow", text: "\u25ce Original (Before Glass)" }),
    );
    els.original.appendChild(
      revertButton("original", original.available && !original.is_current),
    );
  }

  function sendDisabled() {
    return !els.composer.value.trim() || busy();
  }

  function renderComposer() {
    const label = selectionLabel();
    const active = Boolean(label || state.replyThread);
    els.chip.hidden = state.tab !== "chat";
    els.chip.classList.toggle("active", active);
    els.chipClear.hidden = !active;
    els.chipLabel.textContent = label
      ? "Selection: " + label
      : active
        ? "Replying to this thread"
        : TARGET_HINT;
    els.chipLabel.title = els.chipLabel.textContent;
    els.composerRow.hidden = state.tab !== "chat";
    els.pointer.setAttribute("aria-pressed", String(state.mode === "click"));
    els.send.disabled = sendDisabled();
    renderTokens();
  }

  function renderBlade() {
    if (!els) return;
    const chat = state.tab === "chat";
    els.blade.hidden = state.collapsed;
    els.handle.hidden = !state.collapsed;
    els.chatTab.setAttribute("aria-selected", String(chat));
    els.historyTab.setAttribute("aria-selected", String(!chat));
    els.historyTab.textContent = historyTitle();
    els.newChat.hidden = !chat;
    els.newChat.disabled = busy();
    els.checkpoint.hidden = chat;
    els.checkpoint.disabled = busy();
    els.original.hidden = chat;
    renderMenu();
    const stream = els.stream;
    const atEnd =
      stream.scrollTop + stream.clientHeight >= stream.scrollHeight - 1;
    const offset = stream.scrollTop;
    stream.querySelectorAll(".glass-mechanics").forEach(function (details) {
      mechanicsToggles.set(details.dataset.turnKey, details.open);
    });
    stream.textContent = "";
    if (chat) {
      renderChat();
      renderProgress();
    } else {
      renderHistory();
    }
    renderComposer();
    stream.scrollTop = chat && atEnd ? stream.scrollHeight : offset;
    renderLiveStatus();
  }

  function setTab(tab) {
    state.tab = tab;
    state.menu = null;
    renderBlade();
  }

  function sizeComposer() {
    const input = els.composer;
    input.style.height = "auto";
    const borders = input.offsetHeight - input.clientHeight;
    input.style.height = input.scrollHeight + borders + "px";
  }

  function sendDraft() {
    if (sendDisabled()) {
      return;
    }
    const prompt = els.composer.value;
    const thread = state.replyThread;
    els.composer.value = "";
    sizeComposer();
    submitPrompt(prompt, thread ? { threadId: thread } : {}).catch(function () {
      /* the stream already shows the failure */
    });
  }

  /* Focus and keys */

  function bladeHasFocus() {
    return Boolean(
      els && !state.collapsed && els.blade.contains(shadowRootRef.activeElement),
    );
  }

  function focusComposer() {
    if (!els) {
      return getBladeState();
    }
    if (!bladeHasFocus()) {
      state.returnFocus = document.activeElement;
    }
    state.tab = "chat";
    if (state.collapsed) {
      setCollapsed(false);
    } else {
      renderBlade();
    }
    sizeComposer();
    els.composer.focus({ preventScroll: true });
    return getBladeState();
  }

  function returnFocus() {
    const returnTo = state.returnFocus;
    state.returnFocus = null;
    if (shadowRootRef.activeElement) {
      shadowRootRef.activeElement.blur();
    }
    if (
      returnTo &&
      returnTo !== hostEl &&
      returnTo !== document.body &&
      returnTo.isConnected
    ) {
      returnTo.focus({ preventScroll: true });
    }
  }

  /* The whole-page prompt: no selection, no thread. Pressed again it hands focus back. */
  function askWholePage() {
    const whole = !selectionLabel() && !state.replyThread;
    if (whole && shadowRootRef.activeElement === els.composer) {
      returnFocus();
      return;
    }
    clearSelection();
    focusComposer();
  }

  /* Keydowns the blade consumed; their keyup must not reach the page either. */
  const swallowedKeys = new Set();

  function swallowKey(ev) {
    swallowedKeys.add(ev.code);
    ev.stopImmediatePropagation();
  }

  /* Escape backs out one step at a time. False means there was nothing of ours to close. */
  function backOut() {
    if (state.menu) {
      state.menu = null;
      renderMenu();
    } else if (state.drag || state.mode === "click") {
      cancelDrag();
      setCanvasMode("interact");
    } else if (selectionLabel() || state.replyThread) {
      clearSelection();
      renderBlade();
    } else if (bladeHasFocus()) {
      returnFocus();
    } else {
      return false;
    }
    return true;
  }

  function handleKeydown(ev) {
    swallowedKeys.delete(ev.code);
    const command = (ev.metaKey || ev.ctrlKey) && !ev.altKey && !ev.shiftKey;
    const key = String(ev.key).toLowerCase();
    if (els && command && (key === "k" || key === "\\")) {
      ev.preventDefault();
      swallowKey(ev);
      if (!ev.repeat) {
        if (key === "k") {
          askWholePage();
        } else {
          setCollapsed(!state.collapsed);
        }
      }
      return;
    }
    if (ev.key === "Escape" && backOut()) {
      ev.preventDefault();
      swallowKey(ev);
      return;
    }
    if (bladeHasFocus()) {
      // Stopped at the window, so no page listener below ever sees the keystroke.
      swallowKey(ev);
      if (
        ev.key === "Enter" &&
        !ev.shiftKey &&
        !ev.isComposing &&
        shadowRootRef.activeElement === els.composer
      ) {
        ev.preventDefault();
        sendDraft();
      }
      return;
    }
    if (
      ev.code === "Space" &&
      ev.shiftKey &&
      !eventHitsHud(ev) &&
      !isTypingContext(document.activeElement)
    ) {
      ev.preventDefault();
      toggleAnimationFreeze();
    }
  }

  /* Prototype routes */

  function renderHud() {
    if (!els) return;
    const routes = detectProtoRoutes();
    els.protoBar.hidden = routes.length === 0 && !state.config.showProtoBar;
    els.protoBar.style.left = pageWidth() / 2 + "px";
    els.protoBar.textContent = "";
    if (!els.protoBar.hidden) {
      const shown =
        routes.length > 0 ? routes : ["/proto-1", "/proto-2", "/proto-3"];
      shown.forEach(function (route, i) {
        const match = route.match(/\/proto-(\d+)/);
        const number = match ? parseInt(match[1], 10) : i + 1;
        els.protoBar.appendChild(
          button("proto:" + number, "Proto " + number, function () {
            navigateWithViewTransition(route);
          }, {
            "data-active":
              window.location.pathname === route || state.activeProto === number,
          }),
        );
      });
      els.protoBar.appendChild(h("div", { class: "sep" }));
      els.protoBar.appendChild(
        button("branch", "Branch Winner", function () {
          triggerProtoAction("branch");
        }),
      );
      els.protoBar.appendChild(
        button("lock", "Lock Winner", function () {
          triggerProtoAction("lock");
        }),
      );
    }
    renderBlade();
  }

  function eventHitsHud(ev) {
    return Boolean(
      hostEl && (ev.target === hostEl || ev.composedPath().includes(hostEl)),
    );
  }

  function elementAtPointIgnoringHud(clientX, clientY) {
    return (
      document.elementsFromPoint(clientX, clientY).find(function (el) {
        return !isHudOrIgnoredElement(el);
      }) || null
    );
  }

  function isTypingContext(el) {
    return Boolean(
      el &&
        el.nodeType === 1 &&
        (/^(?:INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable),
    );
  }

  /* Live status */

  function getLiveSnapshot() {
    return {
      state: state.live.state,
      label: LIVE_STATUS_LABELS[state.live.state],
      message: state.live.message,
      canUndo: Boolean(state.live.canUndo),
    };
  }

  function renderLiveStatus() {
    if (!els) return;
    const label = LIVE_STATUS_LABELS[state.live.state];
    const message = state.live.message;
    els.status.setAttribute("data-state", state.live.state);
    els.status.textContent =
      state.live.state === "error"
        ? label + ": " + message
        : state.live.state === "saved" && message
          ? message + " \u2713"
          : message || label;
    els.status.title = message;
  }

  function setLiveStatus(status) {
    const opts = status && typeof status === "object" ? status : {};
    if (Object.prototype.hasOwnProperty.call(LIVE_STATUS_LABELS, opts.state)) {
      state.live.state = opts.state;
    }
    state.live.message =
      opts.message === undefined || opts.message === null
        ? ""
        : String(opts.message);
    if (typeof opts.canUndo === "boolean") {
      state.live.canUndo = opts.canUndo;
    }
    if (state.live.state === "error" || (state.live.state !== "applying" && !progressCompletionTimer && !progressInteractive)) setProgress(null);
    settlePending(opts.turnId);
    renderBlade();
    return getLiveSnapshot();
  }

  /* The answer or receipt replaces the pending prompt; a failure stays where it was asked. */
  function settlePending(turnId) {
    if (!turnId || !state.pending || state.pending.id !== turnId) {
      return;
    }
    if (state.live.state === "error") {
      state.pending.error = state.live.message;
    } else if (state.live.state !== "applying") {
      state.pending = null;
    }
  }

  function clearTweaksForSelector(selectorInput) {
    const selectors = Array.isArray(selectorInput)
      ? selectorInput
      : [selectorInput];
    let removed = 0;
    for (let i = 0; i < selectors.length; i += 1) {
      const selector = selectors[i] ? String(selectors[i]) : "";
      if (!selector) {
        continue;
      }
      if (tweakRecords.delete(selector)) {
        removed += 1;
      }
      try {
        const el = document.querySelector(selector);
        if (el) {
          const livePath = buildElementPath(el);
          if (livePath !== selector && tweakRecords.delete(livePath)) {
            removed += 1;
          }
        }
      } catch (_err) {
        /* selector not queryable; exact-key removal already attempted */
      }
    }
    if (removed > 0 || document.querySelector("style[" + TWEAK_ATTR + "]")) {
      renderTweakStyleSheet();
    }
    return removed;
  }

  function onLiveApplied(info) {
    const opts = info && typeof info === "object" ? info : {};
    const cleared = opts.clearSelector
      ? clearTweaksForSelector(opts.clearSelector)
      : 0;
    const files = Array.isArray(opts.files) ? opts.files.map(String) : null;
    const file = files ? files.join(", ") : opts.file ? String(opts.file) : "";
    const snapshot = setLiveStatus({
      state: "saved",
      message: [file, opts.summary].filter(Boolean).join(": "),
      canUndo: typeof opts.canUndo === "boolean" ? opts.canUndo : true,
      turnId: opts.turnId,
    });
    snapshot.clearedRules = cleared;
    return snapshot;
  }

  /* What a person looking at the blade would see. */
  function getBladeState() {
    return {
      collapsed: state.collapsed,
      reserved: reservedWidth(),
      brand: els ? els.brand.textContent : "",
      tab: state.tab,
      tabs: els ? [els.chatTab.textContent, els.historyTab.textContent] : [],
      historyTitle: historyTitle(),
      focused: bladeHasFocus(),
      draft: els ? els.composer.value : "",
      sendDisabled: els ? sendDisabled() : true,
      placeholder: els ? els.composer.placeholder : "",
      target: els && !els.chip.hidden ? els.chipLabel.textContent : "",
      selection: selectionLabel(),
      selected: attachedElements().map(buildElementPath),
      replyThread: state.replyThread,
      pill: els ? els.pill.textContent : "",
      controls: { ...state.controls },
      pending: state.pending ? { ...state.pending } : null,
      progress: state.progress ? { ...state.progress } : null,
      bossVisible: Boolean(progressCard && progressCard.isConnected && progressCard.querySelector(".boss-battle")),
      status: els ? els.status.textContent : "",
      stream: els
        ? Array.from(els.stream.children).map(function (el) {
            return el.textContent;
          })
        : [],
      actions: els
        ? Array.from(els.stream.querySelectorAll("[data-hud]")).map(
            function (el) {
              return el.getAttribute("data-hud");
            },
          )
        : [],
    };
  }

  function getHudButtonRect(name) {
    const target = els
      ? Array.from(shadowRootRef.querySelectorAll("[data-hud]")).find(
          function (el) {
            return el.getAttribute("data-hud") === String(name);
          },
        )
      : null;
    const r = target ? target.getBoundingClientRect() : null;
    if (!r || r.width === 0) {
      return null;
    }
    return {
      x: r.left,
      y: r.top,
      width: r.width,
      height: r.height,
      cx: Math.round(r.left + r.width / 2),
      cy: Math.round(r.top + r.height / 2),
      disabled: Boolean(target.disabled),
    };
  }

  /* Pointing: hold Option, or press the crosshair, then click an element or drag a region. */

  let dragSelectLock = null;

  function beginDragSelectLock() {
    const rootStyle = document.documentElement.style;
    dragSelectLock = [rootStyle.userSelect, rootStyle.webkitUserSelect];
    rootStyle.userSelect = "none";
    rootStyle.webkitUserSelect = "none";
    const selection = window.getSelection();
    if (selection && !selection.isCollapsed) {
      selection.removeAllRanges();
    }
  }

  function endDragSelectLock() {
    if (dragSelectLock) {
      const rootStyle = document.documentElement.style;
      rootStyle.userSelect = dragSelectLock[0];
      rootStyle.webkitUserSelect = dragSelectLock[1];
      dragSelectLock = null;
    }
  }

  function dragRect() {
    const d = state.drag;
    return new DOMRect(
      Math.min(d.x1, d.x2),
      Math.min(d.y1, d.y2),
      Math.abs(d.x2 - d.x1),
      Math.abs(d.y2 - d.y1),
    );
  }

  function cancelDrag() {
    state.drag = null;
    endDragSelectLock();
    if (els) {
      els.marqueeBox.style.display = "none";
    }
  }

  function isPointing(ev) {
    return Boolean(els) && (ev.altKey || state.mode === "click");
  }

  function handlePointerMove(ev) {
    if (state.drag) {
      const drag = state.drag;
      drag.x2 = ev.clientX;
      drag.y2 = ev.clientY;
      if (
        !drag.active &&
        Math.hypot(drag.x2 - drag.x1, drag.y2 - drag.y1) >= DRAG_DEADZONE_PX
      ) {
        drag.active = true;
        beginDragSelectLock();
        updateHoverOverlay(null);
      }
      if (drag.active) {
        ev.preventDefault();
        positionBox(els.marqueeBox, dragRect());
      }
      return;
    }
    const target =
      isPointing(ev) && !eventHitsHud(ev)
        ? elementAtPointIgnoringHud(ev.clientX, ev.clientY)
        : null;
    if (target !== state.hoveredEl) {
      state.hoveredEl = target;
      updateHoverOverlay(target);
    }
  }

  function handlePointerUp(ev) {
    if (!state.drag) {
      return;
    }
    ev.preventDefault();
    ev.stopPropagation();
    const active = state.drag.active;
    const rect = dragRect();
    cancelDrag();
    if (!active) {
      // Not a drag: the click that follows picks the element.
      return;
    }
    state.suppressClickUntil = Date.now() + CLICK_SUPPRESS_MS;
    const elements = findIntersectingElements({
      x1: rect.left,
      y1: rect.top,
      x2: rect.right,
      y2: rect.bottom,
    });
    select(elements, {
      x: rect.left + window.scrollX,
      y: rect.top + window.scrollY,
      width: rect.width,
      height: rect.height,
    });
  }

  function handleClick(ev) {
    if (eventHitsHud(ev)) {
      return;
    }
    const suppressed = Date.now() < state.suppressClickUntil;
    state.suppressClickUntil = 0;
    if (!suppressed && !isPointing(ev)) {
      return;
    }
    ev.preventDefault();
    ev.stopPropagation();
    const target = suppressed
      ? null
      : elementAtPointIgnoringHud(ev.clientX, ev.clientY);
    if (target) {
      pickElement(target, ev.shiftKey);
    }
  }

  function bindGlobalEvents() {
    const on = function (type, handler) {
      window.addEventListener(type, handler, true);
    };
    on("pointermove", handlePointerMove);
    on("pointerdown", function (ev) {
      if (eventHitsHud(ev) || ev.button !== 0 || !isPointing(ev)) {
        return;
      }
      // Also keeps the page from getting the mousedown that would follow.
      ev.preventDefault();
      ev.stopPropagation();
      state.drag = {
        x1: ev.clientX,
        y1: ev.clientY,
        x2: ev.clientX,
        y2: ev.clientY,
        active: false,
      };
    });
    on("pointerup", handlePointerUp);
    on("pointercancel", cancelDrag);
    on("click", handleClick);
    on("keydown", handleKeydown);
    on("keypress", function (ev) {
      if (bladeHasFocus()) {
        ev.stopImmediatePropagation();
      }
    });
    on("keyup", function (ev) {
      if (swallowedKeys.delete(ev.code) || bladeHasFocus()) {
        ev.stopImmediatePropagation();
      }
      if (ev.key === "Alt" && state.mode === "interact") {
        state.hoveredEl = null;
        updateHoverOverlay(null);
      }
    });
    on("scroll", function () {
      updateHoverOverlay(null);
      renderSelection();
    });
    window.addEventListener("resize", function () {
      if (els) {
        reserveSpace();
        renderHud();
        renderSelection();
      }
    });
    window.addEventListener("popstate", renderHud);
    window.addEventListener("hashchange", renderHud);
  }

  /* Three stacked sheets of glass, the front one brightest. */
  function prismMark() {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "mark");
    svg.setAttribute("viewBox", "0 0 18 18");
    svg.setAttribute("aria-hidden", "true");
    [[8, 0.4], [4.5, 0.7], [1, 1]].forEach(function (sheet) {
      const path = document.createElementNS(ns, "path");
      path.setAttribute("d", "M9 " + sheet[0] + "l8 4.5-8 4.5-8-4.5z");
      path.setAttribute("opacity", String(sheet[1]));
      svg.appendChild(path);
    });
    return svg;
  }

  function buildBlade() {
    const chatTab = button("chat", "Ask & Edit", function () {
      setTab("chat");
    }, { role: "tab" });
    const historyTab = button("history", "History", function () {
      setTab("history");
    }, { role: "tab" });
    const pill = button("model", "", function () {
      state.menu = state.menu ? null : "model";
      renderMenu();
    }, { class: "pill", "aria-haspopup": "menu", title: "Model, effort and route" });
    const newChat = button("new-chat", "+ New", function () {
      clearSelection();
      state.pending = null;
      control("new_chat");
    }, { title: "Clear this conversation. Edits and checkpoints stay." });
    const menu = h("div", { class: "menu", role: "menu", hidden: true });
    const checkpoint = button("checkpoint", "+ Save", function () {
      control("save_checkpoint");
    }, { "aria-label": "Save Checkpoint", title: "Save Checkpoint" });
    const stream = h("div", { class: "stream" });
    const original = h("div", { class: "row original" });
    const chipLabel = h("span", { class: "grow" });
    const tokensBtn = button("tokens", "Tokens", function () {
      state.tokensOpen = !state.tokensOpen;
      renderTokens();
    });
    const chipClear = button("selection-clear", "\u00d7", function () {
      clearSelection();
      renderBlade();
    }, { class: "bare", "aria-label": "Clear selection" });
    const chip = h("div", { class: "row chip" }, chipLabel, tokensBtn, chipClear);
    const tokens = h("div", { class: "tokens", hidden: true });
    const pointer = button("pointer", "\u2295", function () {
      setCanvasMode(state.mode === "click" ? "interact" : "click");
    }, {
      "aria-label": "Point at an element or drag a region",
      title: "Point at an element or drag a region (hold Option)",
    });
    const composer = h("textarea", {
      rows: 1,
      placeholder: COMPOSER_PLACEHOLDER,
      "aria-label": "Ask a question or describe a live edit",
      "data-hud": "composer",
    });
    composer.addEventListener("input", function () {
      sizeComposer();
      els.send.disabled = sendDisabled();
    });
    const send = button("send", "\u2191", sendDraft, { "aria-label": "Send" });
    const composerRow = h("div", { class: "row composer" }, pointer, composer, send);
    const status = h("div", { class: "muted status", role: "status" });
    const brand = h("span", { class: "brand", text: "agent-do " }, h("b", { text: "glass" }));
    const blade = h(
      "aside",
      { class: "blade", "aria-label": "Glass", style: "width: " + BLADE_WIDTH + "px" },
      h(
        "div",
        { class: "masthead" },
        prismMark(),
        brand,
        h("span", { class: "grow" }),
        pill,
        button("collapse", "\u203a", function () {
          setCollapsed(true);
        }, { class: "bare", "aria-label": "Collapse Glass", title: "Collapse (" + SHORTCUT_PREFIX + "\\)" }),
      ),
      h(
        "div",
        { class: "row nav" },
        h("div", { class: "tabs", role: "tablist" }, chatTab, historyTab),
        h("span", { class: "grow" }),
        newChat,
        checkpoint,
      ),
      menu,
      stream,
      h("div", { class: "footer-dock" }, original, chip, tokens, composerRow, status),
    );
    const handle = button("expand", "\u2039", function () {
      setCollapsed(false);
    }, {
      class: "handle",
      style: "width: " + HANDLE_WIDTH + "px",
      "aria-label": "Expand Glass",
      title: "Expand (" + SHORTCUT_PREFIX + "\\)",
    });
    return {
      blade, brand, handle, chatTab, historyTab, pill, newChat, menu, checkpoint, stream,
      original, chip, chipLabel, chipClear, tokensBtn, tokens, pointer, composer, composerRow,
      send, status,
    };
  }

  function mountHud() {
    if (hostEl && hostEl.isConnected) {
      renderHud();
      return;
    }
    if (!document.documentElement) {
      document.addEventListener("DOMContentLoaded", mountHud, { once: true });
      return;
    }
    document.querySelectorAll(HOST_TAG).forEach(function (stale) {
      stale.remove();
    });

    hostEl = h(HOST_TAG, { [IGNORE_ATTR]: "true" });
    shadowRootRef = hostEl.attachShadow({ mode: "closed" });
    shadowRootRef.appendChild(h("style", { text: HUD_CSS }));
    // The page's "click outside" and focus-trap handlers must not react to the blade.
    ["pointerdown", "mousedown", "pointerup", "mouseup", "click", "input", "focusin", "focusout"].forEach(
      function (type) {
        shadowRootRef.addEventListener(type, function (ev) {
          ev.stopPropagation();
        });
      },
    );

    const hoverComp = h("span", { class: "comp" });
    const hoverDims = h("span", { class: "dims" });
    const hoverTok = h("span", { class: "tok" });
    els = {
      hoverComp,
      hoverDims,
      hoverTok,
      hoverBox: h("div", { class: "hover-box" }),
      selection: h("div"),
      marqueeBox: h("div", { class: "marquee-box" }),
      hoverTag: h("div", { class: "hover-tag" }, hoverComp, hoverDims, hoverTok),
      protoBar: h("div", { class: "proto-bar" }),
      ...buildBlade(),
    };
    [els.hoverBox, els.selection, els.marqueeBox, els.hoverTag, els.protoBar, els.blade, els.handle].forEach(
      function (el) {
        shadowRootRef.appendChild(el);
      },
    );
    document.documentElement.appendChild(hostEl);
    state.collapsed = initiallyCollapsed();
    reserveSpace();
    renderHud();
    sizeComposer();
    if (state.config.watch) {
      // A reload empties the blade; the coordinator still has the conversation.
      emitPacket({ kind: "request_state" });
    }
  }

  bindGlobalEvents();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountHud, { once: true });
  } else {
    mountHud();
  }

  const controller = {
    mounted: true,
    updateConfig: function (nextCfg) {
      const cfg = nextCfg && typeof nextCfg === "object" ? nextCfg : {};
      const normalized = normalizeConfig(cfg);
      ["liveEdit", "watch", "sprites"].forEach(function (key) {
        if (!Object.prototype.hasOwnProperty.call(cfg, key)) {
          normalized[key] = state.config[key];
        }
      });
      state.config = {
        ...state.config,
        ...normalized,
        tokens: { ...state.config.tokens, ...normalized.tokens },
        primitives: { ...state.config.primitives, ...normalized.primitives },
        sourceMaps: { ...state.config.sourceMaps, ...normalized.sourceMaps },
        protoRoutes:
          normalized.protoRoutes.length > 0
            ? normalized.protoRoutes
            : state.config.protoRoutes,
      };
      adoptControls(controlsFromConfig(cfg));
      state.tokens = null;
      mountHud();
      return controller.getState();
    },
    getState: function () {
      detectProtoRoutes();
      return {
        mounted: Boolean(hostEl && hostEl.isConnected),
        shadowClosed: Boolean(hostEl && hostEl.shadowRoot === null),
        mode: state.mode,
        frozen: state.frozen,
        protoRoutes: state.protoRoutes.slice(),
        activeProto: state.activeProto,
        emittedCount: state.emittedCount,
        lastEvent: state.lastEvent,
        liveEdit: Boolean(state.config.liveEdit),
        live: getLiveSnapshot(),
        hoverTarget: state.hoveredEl ? buildElementPath(state.hoveredEl) : null,
      };
    },
    getBladeState,
    setBladeState,
    setProgress,
    setCollapsed,
    focusComposer,
    submitPrompt,
    collectPageBlueprint: function () {
      return collectPageBlueprint();
    },
    setMode: setCanvasMode,
    setLiveStatus,
    onLiveApplied,
    getHudButtonRect,
    scrubRowsFor: function (target) {
      const el =
        typeof target === "string" ? document.querySelector(target) : target;
      if (!el || el.nodeType !== 1) {
        return [];
      }
      return buildScrubRows(el).map(function (row) {
        return row.prop;
      });
    },
    selectAuthoringReactFrame: function (framesOrStack) {
      const frames = Array.isArray(framesOrStack)
        ? framesOrStack
        : parseStackFrames(framesOrStack);
      return selectAuthoringReactFrame(frames);
    },
    cleanSourcePath: cleanSourcePath,
    harvestTokens: function () {
      return harvestTokens(true);
    },
    decodeSourceMapPosition,
    parseStackFrames,
    resolveElementSync,
    resolveElement,
    scrubProperty: function (target, property, desiredValue, options) {
      const el =
        typeof target === "string" ? document.querySelector(target) : target;
      return applyTokenScrub(el, property, desiredValue, options);
    },
    annotateElement: function (target, comment) {
      const el =
        typeof target === "string" ? document.querySelector(target) : target;
      return annotateElement(el, comment);
    },
    selectTextRange: function (target, startOffset, endOffset, comment) {
      const node =
        typeof target === "string" ? document.querySelector(target) : target;
      return selectTextRange(node, startOffset, endOffset, comment);
    },
    marqueeSelect,
    multiSelect: function (targets, comment) {
      const resolved = Array.from(targets || []).map(function (t) {
        return typeof t === "string" ? document.querySelector(t) : t;
      });
      return multiSelectCapture(resolved, comment);
    },
    toggleFreeze: toggleAnimationFreeze,
    reorderChild: function (target, toIndex, comment) {
      const el =
        typeof target === "string" ? document.querySelector(target) : target;
      return reorderChild(el, toIndex, comment);
    },
    triggerProtoAction,
  };

  Object.defineProperty(window, "__AGENT_DO_CANVAS__", {
    value: controller,
    configurable: true,
    enumerable: false,
    writable: false,
  });

  return controller;
})();
