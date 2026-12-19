/* agent-do glass — Closed-Shadow-DOM Live HUD, 4-Tier React 18/19 V3 SourceMap VLQ Resolver, & Token-Snapped DOM Scrubber */
(function () {
  "use strict";

  const BINDING_NAME = "__agentDoCanvasEmit";
  const HOST_TAG = "agent-do-canvas";
  const TWEAK_ATTR = "data-agent-do-tweaks";
  const FREEZE_ATTR = "data-agent-do-freeze";
  const IGNORE_ATTR = "data-agent-do-ignore";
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
    selectedEl: null,
    multiSelected: [],
    pendingCapture: null,
    marquee: null,
    altScrub: null,
    reorderDrag: null,
    tokens: null,
    protoRoutes: [],
    activeProto: null,
    emittedCount: 0,
    lastEvent: null,
    suppressClickUntil: 0,
    lastScrubPill: "",
    live: { state: "idle", message: "", canUndo: false },
    pageChatOpen: false,
    pageChatHistory: [],
    pageChatReturnFocus: null,
    pageModel: incomingConfig.model || "opus",
    harness: incomingConfig.harness || "auto",
    effort: incomingConfig.effort || null,
    changeDrawerOpen: false,
    changeHistory: {
      changes: [],
      activeCount: 0,
      totalCount: 0,
      canReset: false,
    },
  };

  const CANVAS_MODES = [
    "interact",
    "click",
    "text",
    "marquee",
    "multi",
    "reorder",
  ];
  const DRAG_DEADZONE_PX = 6;
  const CLICK_SUPPRESS_MS = 280;
  const LIVE_STATUS_LABELS = {
    idle: "LIVE",
    applying: "Editing\u2026",
    saved: "Saved \u2713",
    error: "Error",
  };
  const PAGE_TURN_LABELS = {
    reading: "Reading the page\u2026",
    sent: "Sent",
    applying: "Editing\u2026",
    saved: "Saved",
    error: "Error",
    reverted: "Reverted",
  };
  const PAGE_CHAT_PLACEHOLDER =
    "Talk to the whole page (restructure layout, tighten density, move sections, or edit across components)... Enter to send, Shift+Enter for newline";
  const PAGE_CHAT_SHORTCUT =
    typeof navigator !== "undefined" &&
    /mac|iphone|ipad/i.test(navigator.platform || "")
      ? "\u2318K"
      : "Ctrl K";
  const PAGE_MODELS = [
    {id: "opus", label: "Opus 5.5", ref: "anthropic/claude-opus-5-5"},
    {id: "sonnet", label: "Sonnet 5.5", ref: "anthropic/claude-sonnet-5-5"},
    {id: "neon", label: "Neon", ref: "google/gemini-4-neon"},
    {id: "carbon", label: "Carbon", ref: "google/gemini-4-carbon"},
    {id: "astra", label: "Astra", ref: "openrouter/openai/gpt-6-astra"},
    {id: "sol", label: "Sol", ref: "openrouter/openai/gpt-6.2-sol"},
  ];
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
        width: window.innerWidth,
        height: window.innerHeight,
        display: window.innerWidth + "x" + window.innerHeight,
      },
      animationsFrozen: state.frozen,
      activeProto: state.activeProto,
      ...packet,
      harness: state.harness,
      model: state.pageModel,
      effort: state.effort || (state.pageModel === "sonnet" ? "medium" : "high"),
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

  /* 5. Six-mode forensic capture & evolutionary prototype route switcher */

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

  /* 6. Whole-page blueprint & Ask Page turns */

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
    const multi = state.multiSelected.filter(function (el) {
      return el && el.isConnected;
    });
    if (multi.length > 0) {
      return multi;
    }
    return state.selectedEl && state.selectedEl.isConnected
      ? [state.selectedEl]
      : [];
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
      viewport: { width: window.innerWidth, height: window.innerHeight },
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

  function findPageTurn(turnId) {
    return state.pageChatHistory.find(function (turn) {
      return turn.id === turnId;
    });
  }

  async function submitPagePrompt(promptText) {
    const prompt = String(promptText || "").trim();
    if (!prompt) {
      return null;
    }
    const attached = attachedElements();
    const turn = {
      id:
        Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8),
      prompt,
      attached: attached.length,
      status: "reading",
      reply: "",
      files: [],
    };
    state.pageChatHistory.push(turn);
    clearAttachedElements();
    if (state.config.liveEdit) {
      setLiveStatus({ state: "applying", message: "Reading the page" });
    }
    renderPageTurns();
    try {
      const blueprint = await collectPageBlueprint(attached);
      const activeModel = currentPageModelOption();
      const packetPayload = {
        kind: state.glassMode === "ask" ? "ask" : "page_prompt",
        threadId: state.glassThreadId || null,
        captureMode: "page_prompt",
        turnId: turn.id,
        prompt,
        comment: prompt,
        pageModel: activeModel.id,
        ...blueprint,
      };
      if (activeModel.ref) {
        packetPayload.model = activeModel.ref;
      }
      const packet = await emitPacket(packetPayload);
      if (turn.status === "reading") {
        turn.status = "sent";
        renderPageTurns();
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

  /* 7. Closed Shadow-DOM HUD renderer & interaction loop */

  let hostEl = null;
  let shadowRootRef = null;
  let els = null;

  const HUD_CSS = [
    ":host { all: initial; position: fixed !important; inset: 0 !important; pointer-events: none !important; z-index: 2147483646 !important; font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace !important; color: #f4f4f6 !important; }",
    "*, *::before, *::after { box-sizing: border-box; }",
    ".hud-layer { position: fixed; inset: 0; pointer-events: none; overflow: hidden; }",
    ".hover-box { position: fixed; border: 1.5px solid #22d3ee; background: rgba(34, 211, 238, 0.07); pointer-events: none; border-radius: 3px; transition: none; display: none; }",
    ".select-box { position: fixed; border: 2px solid #f59e0b; background: rgba(245, 158, 11, 0.08); pointer-events: none; border-radius: 3px; display: none; }",
    ".marquee-box { position: fixed; border: 1.5px dashed #38bdf8; background: rgba(56, 189, 248, 0.12); pointer-events: none; display: none; }",
    ".hover-tag { position: fixed; background: #0d1017; color: #e2e8f0; border: 1px solid rgba(34, 211, 238, 0.45); border-radius: 4px; padding: 3px 7px; font-size: 11px; line-height: 1.35; white-space: nowrap; pointer-events: none; box-shadow: 0 6px 18px rgba(0, 0, 0, 0.36); display: none; gap: 6px; align-items: center; }",
    ".hover-tag .comp { color: #67e8f9; font-weight: 600; }",
    ".hover-tag .dims { color: #94a3b8; }",
    ".hover-tag .tok { color: #fcd34d; background: rgba(251, 191, 36, 0.14); padding: 1px 4px; border-radius: 3px; }",
    ".multi-badges { position: fixed; inset: 0; pointer-events: none; }",
    ".multi-badge { position: fixed; border: 1.5px solid #a855f7; background: rgba(168, 85, 247, 0.09); pointer-events: none; border-radius: 3px; }",
    ".multi-badge span { position: absolute; top: -18px; left: -1px; background: #9333ea; color: #fff; font-size: 10px; font-weight: 700; padding: 1px 5px; border-radius: 3px; }",
    ".dock { position: fixed; bottom: 14px; left: 50%; transform: translateX(-50%); display: flex; flex-direction: column; align-items: center; gap: 6px; width: max-content; max-width: calc(100vw - 24px); }",
    ".dock > * { pointer-events: auto; }",
    ".proto-bar, .mode-bar { display: flex; align-items: center; gap: 4px; background: rgba(12, 15, 22, 0.94); border: 1px solid rgba(148, 163, 184, 0.24); border-radius: 8px; padding: 4px 6px; box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45); backdrop-filter: blur(10px); flex-wrap: wrap; }",
    ".proto-bar[hidden] { display: none !important; }",
    ".brand { font-size: 10px; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: #67e8f9; padding: 0 6px; border-right: 1px solid rgba(148, 163, 184, 0.2); }",
    "button.btn { appearance: none; border: 1px solid transparent; background: transparent; color: #cbd5e1; font: inherit; font-size: 11px; line-height: 1.2; padding: 5px 8px; border-radius: 5px; cursor: pointer; white-space: nowrap; transition: background 120ms ease, color 120ms ease, border-color 120ms ease; }",
    "button.btn:hover { background: rgba(255, 255, 255, 0.08); color: #fff; }",
    'button.btn[data-active="true"] { background: rgba(34, 211, 238, 0.18); color: #67e8f9; border-color: rgba(34, 211, 238, 0.45); font-weight: 600; }',
    "button.btn.action-branch { color: #fcd34d; border-color: rgba(252, 211, 77, 0.3); }",
    "button.btn.action-lock { color: #4ade80; border-color: rgba(74, 222, 128, 0.35); font-weight: 600; }",
    "button.btn.freeze-on { background: rgba(244, 63, 94, 0.22); color: #fda4af; border-color: rgba(244, 63, 94, 0.5); }",
    ".sep { width: 1px; height: 15px; background: rgba(148, 163, 184, 0.22); margin: 0 2px; }",
    ".popover { position: fixed; width: 320px; max-width: calc(100vw - 20px); background: rgba(13, 16, 23, 0.97); border: 1px solid rgba(148, 163, 184, 0.3); border-radius: 8px; padding: 10px; pointer-events: auto; box-shadow: 0 16px 40px rgba(0, 0, 0, 0.55); display: none; flex-direction: column; gap: 8px; }",
    ".pop-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 6px; font-size: 11px; }",
    ".pop-source { color: #67e8f9; word-break: break-all; font-weight: 600; }",
    ".pop-comp { color: #94a3b8; font-size: 10px; }",
    ".pop-close { appearance: none; border: 0; background: transparent; color: #94a3b8; cursor: pointer; font: inherit; font-size: 13px; padding: 0 4px; }",
    ".note-row { display: flex; gap: 5px; }",
    ".note-input { flex: 1; background: #161b26; border: 1px solid rgba(148, 163, 184, 0.32); color: #f8fafc; border-radius: 5px; padding: 6px 8px; font: inherit; font-size: 11px; outline: none; }",
    ".note-input:focus { border-color: #22d3ee; }",
    ".send-btn { appearance: none; background: #0891b2; color: #fff; border: 0; border-radius: 5px; padding: 6px 10px; font: inherit; font-size: 11px; font-weight: 600; cursor: pointer; }",
    ".send-btn:hover { background: #06b6d4; }",
    ".scrub-grid { display: grid; grid-template-columns: 76px 1fr; gap: 4px 6px; align-items: center; font-size: 10px; color: #94a3b8; border-top: 1px solid rgba(148, 163, 184, 0.16); padding-top: 7px; }",
    ".scrub-select { width: 100%; background: #161b26; color: #e2e8f0; border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 4px; padding: 3px 5px; font: inherit; font-size: 10px; }",
    ".scrub-pill { position: fixed; background: #0d1017; color: #fcd34d; border: 1px solid rgba(252, 211, 77, 0.55); border-radius: 4px; padding: 3px 7px; font-size: 11px; font-weight: 600; pointer-events: none; display: none; }",
    ".live-pill { display: inline-flex; align-items: center; font-size: 10px; font-weight: 700; letter-spacing: 0.04em; padding: 3px 8px; margin-right: 2px; border-radius: 999px; white-space: nowrap; color: #4ade80; background: rgba(74, 222, 128, 0.14); border: 1px solid rgba(74, 222, 128, 0.42); }",
    '.live-pill[data-state="applying"] { color: #fcd34d; background: rgba(252, 211, 77, 0.14); border-color: rgba(252, 211, 77, 0.45); }',
    '.live-pill[data-state="saved"] { color: #67e8f9; background: rgba(34, 211, 238, 0.14); border-color: rgba(34, 211, 238, 0.45); }',
    '.live-pill[data-state="error"] { color: #fda4af; background: rgba(244, 63, 94, 0.18); border-color: rgba(244, 63, 94, 0.5); }',
    "button.btn.undo-btn { color: #fcd34d; border-color: rgba(252, 211, 77, 0.35); font-weight: 600; }",
    ".live-pill[hidden], button.btn[hidden] { display: none !important; }",
    "button.btn.ask-btn { color: #67e8f9; border-color: rgba(34, 211, 238, 0.35); font-weight: 600; }",
    ".ask-btn kbd { font: inherit; font-weight: 400; color: #94a3b8; margin-left: 6px; }",
    ".page-bar { display: flex; flex-direction: column; gap: 8px; width: 100vw; max-width: min(640px, calc(100vw - 32px)); background: rgba(12, 15, 22, 0.96); border: 1px solid rgba(148, 163, 184, 0.3); border-radius: 10px; padding: 10px; box-shadow: 0 16px 40px rgba(0, 0, 0, 0.5); backdrop-filter: blur(10px); font-size: 12px; line-height: 1.5; }",
    ".page-bar[hidden], .page-turns:empty, .page-chip[hidden] { display: none !important; }",
    ".page-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 10px; color: #94a3b8; }",
    ".page-head-label { font-weight: 600; letter-spacing: 0.04em; text-transform: uppercase; color: #67e8f9; }",
    ".page-models { display: inline-flex; align-items: center; gap: 3px; background: #161b26; border: 1px solid rgba(148, 163, 184, 0.22); border-radius: 6px; padding: 2px; }",
    ".page-turns { display: flex; flex-direction: column; gap: 8px; max-height: 28vh; overflow-y: auto; overscroll-behavior: contain; padding-bottom: 8px; border-bottom: 1px solid rgba(148, 163, 184, 0.16); }",
    ".page-turn { flex: none; overflow-wrap: anywhere; }",
    ".page-turn-prompt { color: #f1f5f9; white-space: pre-wrap; }",
    ".page-turn-reply { color: #94a3b8; font-size: 11px; }",
    ".page-turn-status { font-weight: 600; margin-right: 6px; color: #fcd34d; }",
    '.page-turn[data-status="saved"] .page-turn-status { color: #4ade80; }',
    '.page-turn[data-status="error"] .page-turn-status { color: #fda4af; }',
    '.page-turn[data-status="reverted"] .page-turn-status, .page-turn[data-status="sent"] .page-turn-status { color: #94a3b8; }',
    '.page-turn[data-status="reverted"] .page-turn-prompt { color: #94a3b8; }',
    ".page-chip { align-self: flex-start; display: inline-flex; align-items: center; gap: 4px; max-width: 100%; font-size: 11px; color: #d8b4fe; background: rgba(168, 85, 247, 0.16); border: 1px solid rgba(168, 85, 247, 0.45); border-radius: 999px; padding: 2px 4px 2px 10px; }",
    ".page-chip-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }",
    ".page-chip-remove { appearance: none; border: 0; border-radius: 999px; background: transparent; color: inherit; cursor: pointer; font: inherit; font-size: 13px; line-height: 1; padding: 3px 6px; }",
    ".page-chip-remove:hover { background: rgba(168, 85, 247, 0.3); color: #fff; }",
    ".page-row { display: flex; align-items: flex-end; gap: 8px; }",
    ".page-input { flex: 1; min-width: 0; resize: none; max-height: 40vh; background: #161b26; border: 1px solid rgba(148, 163, 184, 0.32); color: #f8fafc; border-radius: 6px; padding: 8px 10px; font: inherit; line-height: 1.5; outline: none; }",
    ".page-input::placeholder { color: #8391a7; }",
    ".page-input:focus { border-color: #22d3ee; }",
    ".page-row .send-btn { padding: 9px 14px; font-size: 12px; transition: background 150ms ease; }",
    ".send-btn:disabled { background: #1e293b; color: #8391a7; cursor: not-allowed; }",
    "button.btn.changes-btn { color: #e2e8f0; border-color: rgba(148, 163, 184, 0.28); font-weight: 600; }",
    'button.btn.changes-btn[data-has-changes="true"] { color: #a5f3fc; border-color: rgba(34, 211, 238, 0.4); }',
    ".changes-count { display: inline-flex; align-items: center; justify-content: center; min-width: 16px; height: 15px; padding: 0 4px; margin-left: 5px; border-radius: 999px; background: rgba(34, 211, 238, 0.2); color: #67e8f9; font-size: 10px; font-weight: 700; }",
    ".history-drawer { position: fixed; top: 16px; right: 16px; bottom: 72px; width: min(384px, calc(100vw - 32px)); max-height: calc(100vh - 88px); display: flex; flex-direction: column; background: rgba(12, 15, 22, 0.96); border: 1px solid rgba(148, 163, 184, 0.3); border-radius: 10px; box-shadow: 0 20px 48px rgba(0, 0, 0, 0.55); backdrop-filter: blur(12px); pointer-events: auto; overflow: hidden; font-size: 12px; line-height: 1.45; }",
    ".history-drawer[hidden], .changes-count[hidden] { display: none !important; }",
    ".history-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 12px; border-bottom: 1px solid rgba(148, 163, 184, 0.18); background: rgba(15, 20, 30, 0.9); }",
    ".history-title-wrap { display: flex; flex-direction: column; gap: 1px; min-width: 0; }",
    ".history-title { font-size: 10px; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: #67e8f9; }",
    ".history-sub { font-size: 10px; color: #94a3b8; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }",
    ".history-actions { display: inline-flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 4px; max-width: 250px; }",
    ".history-reset { appearance: none; border: 1px solid rgba(252, 211, 77, 0.35); background: rgba(252, 211, 77, 0.08); color: #fcd34d; border-radius: 5px; padding: 3px 8px; font: inherit; font-size: 10px; font-weight: 600; cursor: pointer; }",
    ".history-reset:hover:not(:disabled) { background: rgba(252, 211, 77, 0.18); }",
    ".history-reset:disabled { opacity: 0.4; cursor: not-allowed; }",
    ".history-close { appearance: none; border: 0; background: transparent; color: #94a3b8; cursor: pointer; font: inherit; font-size: 15px; line-height: 1; padding: 2px 6px; border-radius: 4px; }",
    ".history-close:hover { color: #fff; background: rgba(255, 255, 255, 0.08); }",
    ".history-list { flex: 1; overflow-y: auto; overscroll-behavior: contain; display: flex; flex-direction: column; gap: 6px; padding: 10px; }",
    ".history-empty { color: #94a3b8; font-size: 11px; line-height: 1.5; padding: 16px 8px; text-align: center; }",
    ".history-item { display: flex; align-items: flex-start; gap: 8px; padding: 8px 9px; border-radius: 7px; background: rgba(22, 27, 38, 0.88); border: 1px solid rgba(148, 163, 184, 0.2); transition: border-color 120ms ease, opacity 120ms ease; }",
    '.history-item[data-enabled="false"] { opacity: 0.58; background: rgba(15, 19, 27, 0.7); border-style: dashed; }',
    ".history-toggle { appearance: none; flex: none; width: 18px; height: 18px; margin-top: 1px; border-radius: 4px; border: 1px solid rgba(148, 163, 184, 0.4); background: #0f141e; color: #4ade80; font: inherit; font-size: 11px; font-weight: 700; line-height: 1; display: inline-flex; align-items: center; justify-content: center; cursor: pointer; padding: 0; }",
    '.history-item[data-enabled="true"] .history-toggle { border-color: rgba(74, 222, 128, 0.55); background: rgba(74, 222, 128, 0.14); }',
    ".history-toggle:disabled, .history-remove:disabled { cursor: not-allowed; opacity: 0.45; }",
    ".history-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }",
    ".history-summary { color: #f1f5f9; font-size: 11.5px; line-height: 1.4; overflow-wrap: anywhere; }",
    '.history-item[data-enabled="false"] .history-summary { text-decoration: line-through; color: #94a3b8; }',
    ".history-idx { color: #67e8f9; font-weight: 700; margin-right: 5px; }",
    ".history-meta { color: #94a3b8; font-size: 10px; line-height: 1.35; overflow-wrap: anywhere; }",
    ".history-tag { display: inline-block; padding: 0 5px; margin-left: 4px; border-radius: 4px; font-size: 9.5px; font-weight: 600; background: rgba(34, 211, 238, 0.14); color: #67e8f9; }",
    ".history-tag.muted { background: rgba(148, 163, 184, 0.18); color: #cbd5e1; }",
    ".history-remove { appearance: none; flex: none; border: 0; background: transparent; color: #94a3b8; font: inherit; font-size: 14px; line-height: 1; padding: 2px 5px; border-radius: 4px; cursor: pointer; }",
    ".history-remove:hover:not(:disabled) { background: rgba(244, 63, 94, 0.22); color: #fda4af; }",
    "button:focus-visible { outline: 2px solid #22d3ee; outline-offset: 1px; }",
  ].join("\n");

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
    const label = buildElementLabel(el);
    const comp =
      meta && meta.reactComponents
        ? meta.reactComponents.split(" ").slice(-1)[0] + " "
        : "";
    const tokenKeys =
      meta && meta.activeTokens ? Object.keys(meta.activeTokens) : [];
    const firstTok =
      tokenKeys.length > 0
        ? tokenKeys[0] + ": " + meta.activeTokens[tokenKeys[0]]
        : "";

    els.hoverComp.textContent = comp + label;
    els.hoverDims.textContent =
      Math.round(rect.width) + "×" + Math.round(rect.height);
    if (firstTok) {
      els.hoverTok.textContent = firstTok;
      els.hoverTok.style.display = "inline-block";
    } else {
      els.hoverTok.style.display = "none";
    }
    els.hoverTag.style.display = "flex";
    const tagTop =
      rect.top >= 28
        ? rect.top - 25
        : Math.min(window.innerHeight - 26, rect.bottom + 4);
    const tagLeft = Math.max(6, Math.min(window.innerWidth - 260, rect.left));
    els.hoverTag.style.left = Math.round(tagLeft) + "px";
    els.hoverTag.style.top = Math.round(tagTop) + "px";
  }

  function renderMultiBadges() {
    if (!els) return;
    els.multiBadges.textContent = "";
    for (let i = 0; i < state.multiSelected.length; i += 1) {
      const target = state.multiSelected[i];
      if (!target || !target.isConnected) continue;
      const r = target.getBoundingClientRect();
      const badge = document.createElement("div");
      badge.className = "multi-badge";
      badge.style.left = Math.round(r.left) + "px";
      badge.style.top = Math.round(r.top) + "px";
      badge.style.width = Math.round(r.width) + "px";
      badge.style.height = Math.round(r.height) + "px";
      const num = document.createElement("span");
      num.textContent = String(i + 1);
      badge.appendChild(num);
      els.multiBadges.appendChild(badge);
    }
    renderPageChat();
  }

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

  function populateScrubControls(el) {
    if (!els) return;
    els.scrubGrid.textContent = "";
    if (!el || el.nodeType !== 1) {
      els.scrubGrid.style.display = "none";
      return;
    }
    const rows = buildScrubRows(el);

    let rendered = 0;
    for (let i = 0; i < rows.length; i += 1) {
      const row = rows[i];
      if (!row.options || row.options.length === 0) continue;
      rendered += 1;
      const lbl = document.createElement("label");
      lbl.textContent = row.prop;
      const sel = document.createElement("select");
      sel.className = "scrub-select";
      sel.setAttribute("data-prop", row.prop);
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = String(row.current || "current").slice(0, 26);
      sel.appendChild(placeholder);
      for (let o = 0; o < row.options.length; o += 1) {
        const opt = document.createElement("option");
        opt.value = String(row.options[o].val);
        opt.textContent = row.options[o].label;
        sel.appendChild(opt);
      }
      sel.addEventListener("change", function () {
        if (sel.value && state.selectedEl) {
          applyTokenScrub(state.selectedEl, row.prop, sel.value, {
            emit: true,
          });
        }
      });
      els.scrubGrid.appendChild(lbl);
      els.scrubGrid.appendChild(sel);
    }
    els.scrubGrid.style.display = rendered > 0 ? "grid" : "none";
  }

  async function openNotePopover(anchorRect, captureDescriptor) {
    if (!els) return;
    closePageChat();
    state.pendingCapture = captureDescriptor;
    els.popSource.textContent = captureDescriptor.title || "Selected target";
    els.popComp.textContent = captureDescriptor.subtitle || "";
    if (captureDescriptor.targetEl) {
      positionBox(
        els.selectBox,
        captureDescriptor.targetEl.getBoundingClientRect(),
      );
      populateScrubControls(captureDescriptor.targetEl);
      resolveElement(captureDescriptor.targetEl).then(function (resolved) {
        if (resolved && state.pendingCapture === captureDescriptor) {
          els.popSource.textContent =
            resolved.sourceFile || buildElementPath(captureDescriptor.targetEl);
          els.popComp.textContent = [
            resolved.reactComponents,
            resolved.primitive,
          ]
            .filter(Boolean)
            .join(" · ");
        }
      });
    } else {
      els.selectBox.style.display = "none";
      els.scrubGrid.style.display = "none";
    }

    els.popover.style.display = "flex";
    const left = Math.max(
      10,
      Math.min(window.innerWidth - 332, anchorRect.left),
    );
    const top =
      anchorRect.bottom + 240 < window.innerHeight
        ? Math.max(10, anchorRect.bottom + 8)
        : Math.max(10, anchorRect.top - 220);
    els.popover.style.left = Math.round(left) + "px";
    els.popover.style.top = Math.round(top) + "px";
    els.noteInput.value = "";
    setTimeout(function () {
      if (els && els.noteInput) {
        els.noteInput.focus();
      }
    }, 0);
  }

  function closePopover() {
    state.pendingCapture = null;
    state.selectedEl = null;
    if (els) {
      els.popover.style.display = "none";
      els.selectBox.style.display = "none";
      els.marqueeBox.style.display = "none";
    }
    renderPageChat();
  }

  function clearAttachedElements() {
    state.multiSelected = [];
    closePopover();
    renderMultiBadges();
  }

  /* While the Page Bar is open, a selection gesture attaches to it instead of opening a note. */
  function attachToPageChat() {
    if (state.selectedEl && state.multiSelected.length === 0) {
      positionBox(els.selectBox, state.selectedEl.getBoundingClientRect());
    } else {
      els.selectBox.style.display = "none";
    }
    renderMultiBadges();
    els.pageInput.focus({ preventScroll: true });
  }

  function attachedLabel() {
    const attached = attachedElements();
    if (attached.length === 0) {
      return "";
    }
    if (attached.length > 1 || state.multiSelected.length > 0) {
      return (
        attached.length +
        (attached.length === 1 ? " selected element" : " selected elements") +
        " attached"
      );
    }
    return describeScrubTarget(attached[0]) + " attached";
  }

  function pageSendDisabled() {
    return !els.pageInput.value.trim() || state.live.state === "applying";
  }

  function sizePageInput() {
    const input = els.pageInput;
    input.style.height = "auto";
    const borders = input.offsetHeight - input.clientHeight;
    input.style.height = input.scrollHeight + borders + "px";
    input.style.overflowY =
      input.scrollHeight > input.clientHeight ? "auto" : "hidden";
  }

  function renderPageTurns() {
    if (!els) return;
    const strip = els.pageTurns;
    strip.textContent = "";
    for (let i = 0; i < state.pageChatHistory.length; i += 1) {
      const turn = state.pageChatHistory[i];
      const row = document.createElement("div");
      row.className = "page-turn";
      row.setAttribute("data-status", turn.status);
      const promptEl = document.createElement("div");
      promptEl.className = "page-turn-prompt";
      promptEl.textContent = turn.prompt;
      const replyEl = document.createElement("div");
      replyEl.className = "page-turn-reply";
      const statusEl = document.createElement("span");
      statusEl.className = "page-turn-status";
      statusEl.textContent = PAGE_TURN_LABELS[turn.status];
      replyEl.appendChild(statusEl);
      replyEl.appendChild(document.createTextNode(turn.reply));
      replyEl.title = turn.files.join("\n");
      row.appendChild(promptEl);
      row.appendChild(replyEl);
      strip.appendChild(row);
    }
    strip.scrollTop = strip.scrollHeight;
  }

  function currentPageModelOption() {
    for (let i = 0; i < PAGE_MODELS.length; i += 1) {
      if (PAGE_MODELS[i].id === state.pageModel) {
        return PAGE_MODELS[i];
      }
    }
    return PAGE_MODELS[0];
  }

  function setPageModel(nextModel) {
    const raw = String(nextModel || "")
      .trim()
      .toLowerCase();
    let matched = PAGE_MODELS[0];
    for (let i = 0; i < PAGE_MODELS.length; i += 1) {
      const opt = PAGE_MODELS[i];
      if (
        opt.id === raw ||
        (opt.ref && opt.ref.toLowerCase() === raw) ||
        opt.label.toLowerCase() === raw
      ) {
        matched = opt;
        break;
      }
    }
    state.pageModel = matched.id;
    renderPageChat();
    return getPageChatState();
  }

  function renderPageChat() {
    if (!els) return;
    els.pageBar.hidden = !state.pageChatOpen;
    els.askBtn.setAttribute("data-active", String(state.pageChatOpen));
    els.askBtn.setAttribute("aria-expanded", String(state.pageChatOpen));
    const label = attachedLabel();
    els.pageChip.hidden = !label;
    els.pageChipLabel.textContent = label;
    els.pageSend.disabled = pageSendDisabled();
    if (els.harnessSelect) els.harnessSelect.value = state.harness;
    if (els.modelSelect) els.modelSelect.value = state.pageModel;
    if (els.effortSelect) els.effortSelect.value = state.effort || (state.pageModel === "sonnet" ? "medium" : "high");
  }

  function openPageChat() {
    if (!els) {
      return getPageChatState();
    }
    if (!state.pageChatOpen) {
      state.pageChatReturnFocus = document.activeElement;
      state.pageChatOpen = true;
    }
    // The note popover yields to the Page Bar, but what it had selected stays attached.
    state.pendingCapture = null;
    els.popover.style.display = "none";
    els.marqueeBox.style.display = "none";
    if (!state.selectedEl) {
      els.selectBox.style.display = "none";
    }
    renderPageChat();
    renderPageTurns();
    sizePageInput();
    els.pageInput.focus({ preventScroll: true });
    return getPageChatState();
  }

  function closePageChat() {
    if (state.pageChatOpen) {
      const returnTo = state.pageChatReturnFocus;
      const hadFocus = document.activeElement === hostEl;
      state.pageChatOpen = false;
      state.pageChatReturnFocus = null;
      els.pageInput.blur();
      if (!state.pendingCapture) {
        state.selectedEl = null;
        els.selectBox.style.display = "none";
      }
      renderPageChat();
      if (
        hadFocus &&
        returnTo &&
        returnTo !== hostEl &&
        returnTo !== document.body &&
        returnTo.isConnected
      ) {
        returnTo.focus({ preventScroll: true });
      }
    }
    return getPageChatState();
  }

  function togglePageChat() {
    return state.pageChatOpen ? closePageChat() : openPageChat();
  }

  function getPageChatState() {
    const activeModel = currentPageModelOption();
    return {
      open: state.pageChatOpen,
      focused: Boolean(els && shadowRootRef.activeElement === els.pageInput),
      draft: els ? els.pageInput.value : "",
      sendDisabled: els ? pageSendDisabled() : true,
      model: activeModel.id,
      harness: state.harness,
      effort: state.effort || (state.pageModel === "sonnet" ? "medium" : "high"),
      modelRef: activeModel.ref,
      attached: attachedElements().map(buildElementPath),
      attachedLabel: attachedLabel(),
      history: state.pageChatHistory.map(function (turn) {
        return { ...turn, files: turn.files.slice() };
      }),
    };
  }

  function sendPageDraft() {
    if (pageSendDisabled()) {
      return;
    }
    const prompt = els.pageInput.value;
    els.pageInput.value = "";
    sizePageInput();
    submitPagePrompt(prompt).catch(function () {
      /* the turn and the live pill already show the failure */
    });
  }

  /* Keydowns the Page Bar consumed; their keyup must not reach the page either. */
  const swallowedKeys = new Set();

  function swallowKey(ev) {
    swallowedKeys.add(ev.code);
    ev.stopImmediatePropagation();
  }

  function handlePageBarKeydown(ev) {
    if (ev.key === "Escape") {
      ev.preventDefault();
      closePageChat();
      return;
    }
    if (
      ev.key === "Enter" &&
      !ev.shiftKey &&
      !ev.isComposing &&
      shadowRootRef.activeElement === els.pageInput
    ) {
      ev.preventDefault();
      sendPageDraft();
    }
  }

  function keyTargetsPageBar() {
    return Boolean(
      state.pageChatOpen &&
        shadowRootRef.activeElement &&
        els.pageBar.contains(shadowRootRef.activeElement),
    );
  }

  async function submitPendingCapture() {
    if (!state.pendingCapture || !els) {
      return null;
    }
    const comment = els.noteInput.value.trim();
    const pending = state.pendingCapture;
    closePopover();
    if (pending.type === "click" && pending.targetEl) {
      return await annotateElement(pending.targetEl, comment);
    }
    if (pending.type === "text_range") {
      return await selectTextRange(
        pending.textNode,
        pending.startOffset,
        pending.endOffset,
        comment,
      );
    }
    if (pending.type === "marquee") {
      return await marqueeSelect(pending.region, comment);
    }
    if (pending.type === "multi_select") {
      const targets = state.multiSelected.slice();
      state.multiSelected = [];
      renderMultiBadges();
      return await multiSelectCapture(targets, comment);
    }
    return null;
  }

  function renderHud() {
    if (!els) return;
    const routes = detectProtoRoutes();
    if (routes.length > 0 || state.config.showProtoBar) {
      els.protoBar.hidden = false;
      els.protoBar.textContent = "";
      const displayRoutes =
        routes.length > 0 ? routes : ["/proto-1", "/proto-2", "/proto-3"];
      for (let i = 0; i < displayRoutes.length; i += 1) {
        const r = displayRoutes[i];
        const numMatch = r.match(/\/proto-(\d+)/);
        const idx = numMatch ? parseInt(numMatch[1], 10) : i + 1;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn";
        btn.textContent = "Proto " + idx;
        btn.setAttribute("data-proto-route", r);
        if (window.location.pathname === r || state.activeProto === idx) {
          btn.setAttribute("data-active", "true");
        }
        btn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          navigateWithViewTransition(r);
        });
        els.protoBar.appendChild(btn);
      }
      const sep = document.createElement("div");
      sep.className = "sep";
      els.protoBar.appendChild(sep);

      const branchBtn = document.createElement("button");
      branchBtn.type = "button";
      branchBtn.className = "btn action-branch";
      branchBtn.textContent = "Branch Winner";
      branchBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        triggerProtoAction("branch");
      });
      els.protoBar.appendChild(branchBtn);

      const lockBtn = document.createElement("button");
      lockBtn.type = "button";
      lockBtn.className = "btn action-lock";
      lockBtn.textContent = "Lock Winner";
      lockBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        triggerProtoAction("lock");
      });
      els.protoBar.appendChild(lockBtn);
    } else {
      els.protoBar.hidden = true;
    }

    const modeButtons = els.modeBar.querySelectorAll("button[data-mode]");
    for (let i = 0; i < modeButtons.length; i += 1) {
      const b = modeButtons[i];
      b.setAttribute(
        "data-active",
        b.getAttribute("data-mode") === state.mode ? "true" : "false",
      );
    }
    if (state.frozen) {
      els.freezeBtn.classList.add("freeze-on");
      els.freezeBtn.textContent =
        "Resume (" + state.pausedAnimations.length + ")";
    } else {
      els.freezeBtn.classList.remove("freeze-on");
      els.freezeBtn.textContent = "Freeze";
    }
    renderLiveStatus();
    renderPageChat();
    renderChangeDrawer();
  }

  function eventHitsHud(ev) {
    if (!hostEl) return false;
    if (ev.target === hostEl) return true;
    if (typeof ev.composedPath === "function") {
      const path = ev.composedPath();
      for (let i = 0; i < path.length; i += 1) {
        if (path[i] === hostEl) return true;
      }
    }
    return false;
  }

  function elementAtPointIgnoringHud(clientX, clientY) {
    const stack =
      typeof document.elementsFromPoint === "function"
        ? document.elementsFromPoint(clientX, clientY)
        : [document.elementFromPoint(clientX, clientY)];
    for (let i = 0; i < stack.length; i += 1) {
      const cand = stack[i];
      if (cand && !isHudOrIgnoredElement(cand)) {
        return cand;
      }
    }
    return null;
  }

  function isEditableFormControl(el) {
    if (!el || el.nodeType !== 1) {
      return false;
    }
    const tag = el.tagName;
    if (tag === "TEXTAREA" || tag === "SELECT" || tag === "OPTION") {
      return true;
    }
    if (el.isContentEditable) {
      return true;
    }
    if (tag === "INPUT") {
      const type = String(el.getAttribute("type") || "text").toLowerCase();
      return !/^(?:button|submit|reset|image)$/.test(type);
    }
    const label =
      tag === "LABEL" ? el : el.closest ? el.closest("label") : null;
    if (label) {
      let control = null;
      try {
        control = label.control || null;
      } catch (_err) {
        control = null;
      }
      if (!control && label.htmlFor) {
        control = document.getElementById(label.htmlFor);
      }
      if (!control) {
        control = label.querySelector("input, textarea, select");
      }
      if (control && control !== label && control.tagName !== "LABEL") {
        return isEditableFormControl(control);
      }
    }
    return false;
  }

  function isTypingContext(el) {
    if (!el || el.nodeType !== 1) {
      return false;
    }
    const tag = el.tagName;
    return (
      tag === "INPUT" ||
      tag === "TEXTAREA" ||
      tag === "SELECT" ||
      Boolean(el.isContentEditable)
    );
  }

  function isMultiChildFlexGrid(el) {
    if (!el || el.nodeType !== 1 || isHudOrIgnoredElement(el)) {
      return false;
    }
    if (!el.children || el.children.length < 2) {
      return false;
    }
    return /flex|grid/.test(getComputedStyle(el).display);
  }

  function pickAltScrubTarget(target) {
    if (isMultiChildFlexGrid(target)) {
      return { el: target, property: "gap" };
    }
    const childCount = target.children ? target.children.length : 0;
    if (childCount === 0) {
      let anc = target.parentElement;
      for (let hop = 0; hop < 2 && anc; hop += 1) {
        if (anc === document.documentElement || anc === document.body) {
          break;
        }
        if (isMultiChildFlexGrid(anc)) {
          return { el: anc, property: "gap" };
        }
        anc = anc.parentElement;
      }
    }
    return { el: target, property: "padding" };
  }

  function describeScrubTarget(el) {
    if (!el || el.nodeType !== 1) {
      return "";
    }
    const meta = resolveElementSync(el);
    if (meta && meta.reactComponents) {
      const parts = String(meta.reactComponents).trim().split(/\s+/);
      const last = parts[parts.length - 1];
      if (last) {
        return last;
      }
    }
    return "<" + el.tagName.toLowerCase() + ">";
  }

  let dragSelectLock = null;

  function beginDragSelectLock() {
    if (dragSelectLock || !document.documentElement) {
      return;
    }
    const rootStyle = document.documentElement.style;
    dragSelectLock = {
      userSelect: rootStyle.userSelect,
      webkitUserSelect: rootStyle.webkitUserSelect,
    };
    rootStyle.userSelect = "none";
    rootStyle.webkitUserSelect = "none";
    try {
      const sel = window.getSelection ? window.getSelection() : null;
      if (sel && !sel.isCollapsed) {
        sel.removeAllRanges();
      }
    } catch (_err) {
      /* ignore selection reset failures */
    }
  }

  function endDragSelectLock() {
    if (!dragSelectLock || !document.documentElement) {
      dragSelectLock = null;
      return;
    }
    const rootStyle = document.documentElement.style;
    rootStyle.userSelect = dragSelectLock.userSelect || "";
    rootStyle.webkitUserSelect = dragSelectLock.webkitUserSelect || "";
    dragSelectLock = null;
  }

  function isPopoverOpen() {
    return Boolean(
      state.pendingCapture ||
        (els && els.popover && els.popover.style.display === "flex"),
    );
  }

  function openClickAnnotation(target) {
    if (!target || target.nodeType !== 1 || isHudOrIgnoredElement(target)) {
      return;
    }
    state.selectedEl = target;
    if (state.pageChatOpen) {
      state.multiSelected = [];
      attachToPageChat();
      return;
    }
    const syncMeta = resolveElementSync(target);
    openNotePopover(target.getBoundingClientRect(), {
      type: "click",
      targetEl: target,
      title: (syncMeta && syncMeta.sourceFile) || buildElementPath(target),
      subtitle:
        (syncMeta && syncMeta.reactComponents) || buildElementLabel(target),
    });
  }

  function setCanvasMode(nextMode) {
    const wanted = String(nextMode || "");
    state.mode = CANVAS_MODES.indexOf(wanted) >= 0 ? wanted : "interact";
    closePopover();
    state.hoveredEl = null;
    updateHoverOverlay(null);
    renderHud();
    return state.mode;
  }

  function getLiveSnapshot() {
    return {
      state: state.live.state,
      label: LIVE_STATUS_LABELS[state.live.state] || LIVE_STATUS_LABELS.idle,
      message: state.live.message,
      canUndo: Boolean(state.live.canUndo),
      pillVisible: Boolean(els && els.livePill && !els.livePill.hidden),
      undoVisible: Boolean(els && els.undoBtn && !els.undoBtn.hidden),
    };
  }

  function renderLiveStatus() {
    if (!els || !els.livePill || !els.undoBtn) {
      return;
    }
    const liveState = Object.prototype.hasOwnProperty.call(
      LIVE_STATUS_LABELS,
      state.live.state,
    )
      ? state.live.state
      : "idle";
    els.livePill.hidden = !state.config.liveEdit;
    els.livePill.setAttribute("data-state", liveState);
    els.livePill.textContent = LIVE_STATUS_LABELS[liveState];
    els.livePill.title = state.live.message || "";
    els.undoBtn.hidden = !state.live.canUndo;
    els.pageSend.disabled = pageSendDisabled();
    renderChangeDrawer();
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
    const turn = opts.turnId ? findPageTurn(opts.turnId) : null;
    if (turn) {
      turn.status = opts.reverted ? "reverted" : state.live.state;
      turn.reply = state.live.message;
      renderPageTurns();
    }
    renderLiveStatus();
    return getLiveSnapshot();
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

  function shortModelBadge(rawModel) {
    const text = String(rawModel || "").trim();
    if (!text) {
      return "";
    }
    const slug = text.split("/").pop() || text;
    if (/opus-5-5/i.test(slug)) return "Opus 5.5";
    if (/gemini-4-neon/i.test(slug)) return "Neon";
    if (/sonnet-5-5/i.test(slug)) return "Sonnet 5.5";
    if (/gpt-6\.2-sol/i.test(slug)) return "GPT-6.2 Sol";
    return slug;
  }

  function recordPageReply(opts, files, summary) {
    let turn = opts.turnId
      ? findPageTurn(opts.turnId)
      : state.pageChatHistory[state.pageChatHistory.length - 1];
    if (!turn && opts.prompt) {
      // A full page reload mid-turn empties the strip; the reply restores its own row.
      turn = { id: opts.turnId, prompt: String(opts.prompt), attached: 0 };
      state.pageChatHistory.push(turn);
    }
    if (turn) {
      turn.status = "saved";
      const filePart = files.length === 1 ? files[0] : files.length + " files";
      const modelPart = shortModelBadge(opts.model);
      turn.reply =
        summary +
        " (" +
        (modelPart ? filePart + " \u00b7 " + modelPart : filePart) +
        ")";
      turn.files = files;
      if (opts.model) {
        turn.model = String(opts.model);
      }
      renderPageTurns();
    }
  }

  function onLiveApplied(info) {
    const opts = info && typeof info === "object" ? info : {};
    const cleared = opts.clearSelector
      ? clearTweaksForSelector(opts.clearSelector)
      : 0;
    const files = Array.isArray(opts.files) ? opts.files.map(String) : null;
    const file = files ? files.join(", ") : opts.file ? String(opts.file) : "";
    const summary = opts.summary ? String(opts.summary) : "";
    if (files) {
      recordPageReply(opts, files, summary);
    }
    state.live.state = "saved";
    state.live.message = [file, summary].filter(Boolean).join(": ");
    state.live.canUndo =
      typeof opts.canUndo === "boolean" ? opts.canUndo : true;
    renderLiveStatus();
    const snapshot = getLiveSnapshot();
    snapshot.clearedRules = cleared;
    return snapshot;
  }

  function requestLiveUndo() {
    state.live.state = "applying";
    state.live.message = "Reverting last edit";
    renderLiveStatus();
    return emitPacket({ kind: "undo_edit" });
  }

  function setChangeHistory(snapshot) {
    const raw = snapshot && typeof snapshot === "object" ? snapshot : {};
    const rows = Array.isArray(raw.changes)
      ? raw.changes.map(function (item, idx) {
          const row = item && typeof item === "object" ? item : {};
          return {
            id: String(row.id || "chg-" + (idx + 1)),
            index: Number(row.index || idx + 1),
            kind: String(row.kind || "annotation"),
            intent: String(row.intent || ""),
            summary: String(row.summary || row.intent || "Edit"),
            files: Array.isArray(row.files) ? row.files.map(String) : [],
            model: row.model ? String(row.model) : null,
            turnId: row.turnId ? String(row.turnId) : null,
            enabled: row.enabled !== false,
            rebased: Boolean(row.rebased),
          };
        })
      : [];
    const activeCount = rows.filter(function (r) {
      return r.enabled;
    }).length;
    state.changeHistory = {
      changes: rows,
      activeCount,
      totalCount: rows.length,
      canReset: activeCount > 0,
    };
    if (typeof raw.canUndo === "boolean") {
      state.live.canUndo = raw.canUndo;
    }
    renderChangeDrawer();
    if (els && els.undoBtn) {
      els.undoBtn.hidden = !state.live.canUndo;
    }
    return getChangeHistoryState();
  }

  function getChangeHistoryState() {
    return {
      open: Boolean(state.changeDrawerOpen),
      activeCount: state.changeHistory.activeCount,
      totalCount: state.changeHistory.totalCount,
      canReset: Boolean(state.changeHistory.canReset),
      changes: state.changeHistory.changes.map(function (c) {
        return { ...c, files: c.files.slice() };
      }),
    };
  }

  function openChangeDrawer() {
    state.changeDrawerOpen = true;
    renderChangeDrawer();
    return getChangeHistoryState();
  }

  function closeChangeDrawer() {
    state.changeDrawerOpen = false;
    renderChangeDrawer();
    return getChangeHistoryState();
  }

  function toggleChangeDrawer() {
    return state.changeDrawerOpen ? closeChangeDrawer() : openChangeDrawer();
  }

  function requestRemoveChange(changeId) {
    const id = String(changeId || "").trim();
    if (!id) {
      return Promise.resolve(null);
    }
    state.live.state = "applying";
    state.live.message = "Reverting selected change\u2026";
    renderLiveStatus();
    return emitPacket({ kind: "remove_change", changeId: id });
  }

  function requestResetChanges(mode) {
    const cleanMode =
      String(mode || "").toLowerCase() === "clear" ? "clear" : "all";
    state.live.state = "applying";
    state.live.message =
      cleanMode === "clear"
        ? "Clearing change history\u2026"
        : "Resetting to clean baseline\u2026";
    renderLiveStatus();
    return emitPacket({ kind: "reset_changes", mode: cleanMode });
  }

  function renderChangeDrawer() {
    if (!els || !els.historyDrawer || !els.changesBtn) {
      return;
    }
    const hist = state.changeHistory;
    const busy = state.live.state === "applying";
    const showBtn = Boolean(state.config.liveEdit || hist.totalCount > 0);
    els.changesBtn.hidden = !showBtn;
    els.changesBtn.setAttribute(
      "data-active",
      String(Boolean(state.changeDrawerOpen)),
    );
    els.changesBtn.setAttribute(
      "data-has-changes",
      String(hist.activeCount > 0),
    );
    els.changesBtn.setAttribute(
      "aria-expanded",
      String(Boolean(state.changeDrawerOpen)),
    );
    els.changesCount.hidden = hist.totalCount === 0;
    els.changesCount.textContent =
      hist.activeCount === hist.totalCount
        ? String(hist.totalCount)
        : hist.activeCount + "/" + hist.totalCount;

    els.historyDrawer.hidden = !state.changeDrawerOpen;
    els.historySub.textContent =
      hist.totalCount === 0
        ? "Uncommitted working-tree edits"
        : hist.activeCount +
          " active of " +
          hist.totalCount +
          " \u00b7 uncommitted on disk";

    els.historyReset.disabled = busy || !state.config.liveEdit || hist.activeCount === 0;
    els.historyLock.disabled = busy || !state.config.liveEdit;
    els.historyStartOver.disabled = busy || !state.config.liveEdit;

    const list = els.historyList;
    list.textContent = "";
    if (hist.changes.length === 0) {
      const empty = document.createElement("div");
      empty.className = "history-empty";
      empty.textContent =
        "No live edits yet in this session. Each Ask Page or element edit lands here in plain English so you can undo any single change while keeping independent edits.";
      list.appendChild(empty);
      return;
    }

    for (let i = 0; i < hist.changes.length; i += 1) {
      const entry = hist.changes[i];
      const item = document.createElement("div");
      item.className = "history-item";
      item.setAttribute("data-change-id", entry.id);
      item.setAttribute("data-enabled", String(Boolean(entry.enabled)));

      const body = document.createElement("div");
      body.className = "history-body";
      const sum = document.createElement("div");
      sum.className = "history-summary";
      const idxSpan = document.createElement("span");
      idxSpan.className = "history-idx";
      idxSpan.textContent = "#" + entry.index;
      sum.appendChild(idxSpan);
      sum.appendChild(document.createTextNode(entry.summary));

      const meta = document.createElement("div");
      meta.className = "history-meta";
      const filePart =
        entry.files.length <= 2
          ? entry.files.join(", ")
          : entry.files.length + " files";
      const modelBadge = shortModelBadge(entry.model);
      const intentSnippet =
        entry.intent && entry.intent !== entry.summary
          ? '"' +
            (entry.intent.length > 56
              ? entry.intent.slice(0, 55) + "\u2026"
              : entry.intent) +
            '"'
          : "";
      meta.textContent = [intentSnippet, filePart, modelBadge]
        .filter(Boolean)
        .join(" \u00b7 ");
      if (!entry.enabled) {
        const mutedTag = document.createElement("span");
        mutedTag.className = "history-tag muted";
        mutedTag.textContent = "Muted";
        meta.appendChild(mutedTag);
      } else if (entry.rebased) {
        const rebasedTag = document.createElement("span");
        rebasedTag.className = "history-tag";
        rebasedTag.textContent = "Rebased";
        meta.appendChild(rebasedTag);
      }

      body.appendChild(sum);
      body.appendChild(meta);

      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "history-remove";
      remove.disabled = busy;
      remove.textContent = "\u00d7";
      remove.title = "Remove this change and cleanly merge remaining changes";
      remove.setAttribute("aria-label", "Remove change #" + entry.index);
      remove.addEventListener("click", function (ev) {
        ev.stopPropagation();
        requestRemoveChange(entry.id);
      });

      item.appendChild(body);
      item.appendChild(remove);
      list.appendChild(item);
    }
  }

  function requestLifecycle(kind, threadId) {
    state.live.state = "applying";
    state.live.message = "Updating session…";
    renderLiveStatus();
    return emitPacket({kind, ...(threadId ? {threadId} : {})});
  }

  function clearPageHistory() {
    state.pageChatHistory = [];
    renderPageTurns();
  }

  function setThreads(value) {
    state.glassThreads = Array.isArray(value.threads) ? value.threads : [];
    if (!state.glassThreads.some(t => t.thread_id === state.glassThreadId)) state.glassThreadId = null;
    const root = state.glassThreadContainer;
    if (!root) return;
    root.textContent = "";
    const clear = document.createElement("button");
    clear.type = "button";
    clear.className = "btn";
    clear.textContent = "Clear Threads";
    clear.disabled = state.glassThreads.length === 0;
    clear.onclick = () => requestLifecycle("clear_threads");
    root.appendChild(clear);
    state.glassClearThreads = clear;
    for (const thread of state.glassThreads) {
      const row = document.createElement("section");
      for (const turn of thread.turns) {
        const question = document.createElement("strong"); question.textContent = turn.question;
        const answer = document.createElement("p"); answer.textContent = turn.answer;
        row.append(question, answer);
        const citations = document.createElement("small");
        citations.textContent = (turn.citations || []).map(c => typeof c === "string" ? c : c.label).join(" · ");
        row.appendChild(citations);
      }
      const reply = document.createElement("button"); reply.textContent = "Reply";
      reply.onclick = () => { state.glassMode = "ask"; if(state.glassModeSelect) state.glassModeSelect.value = "ask"; state.glassThreadId = thread.thread_id; els.pageInput.focus(); };
      const apply = document.createElement("button"); apply.textContent = "Apply as Edit";
      apply.onclick = () => emitPacket({kind:"apply_thread", threadId:thread.thread_id});
      apply.disabled = !state.config.liveEdit;
      const dismiss = document.createElement("button");
      dismiss.type = "button";
      dismiss.textContent = "×";
      dismiss.setAttribute("aria-label", "Dismiss thread");
      dismiss.dataset.threadId = thread.thread_id;
      dismiss.onclick = () => requestLifecycle("delete_thread", thread.thread_id);
      row.append(reply, apply, dismiss); root.appendChild(row);
    }
  }

  function getHudButtonRect(name) {
    if (!els) {
      return null;
    }
    let btn = null;
    if (name === "undo") {
      btn = els.undoBtn;
    } else if (name === "freeze") {
      btn = els.freezeBtn;
    } else if (name === "live") {
      btn = els.livePill;
    } else if (name === "ask") {
      btn = els.askBtn;
    } else if (name === "page-send") {
      btn = els.pageSend;
    } else if (name === "page-input") {
      btn = els.pageInput;
    } else if (name === "page-chip-remove") {
      btn = els.pageChipRemove;
    } else if (name === "changes") {
      btn = els.changesBtn;
    } else if (name === "changes-reset") {
      btn = els.historyReset;
    } else if (name === "changes-lock") {
      btn = els.historyLock;
    } else if (name === "changes-start-over") {
      btn = els.historyStartOver;
    } else if (name === "threads-clear") {
      btn = state.glassClearThreads;
    } else if (String(name).startsWith("thread-dismiss:")) {
      const id = String(name).slice("thread-dismiss:".length);
      btn = Array.from(state.glassThreadContainer.querySelectorAll("button[data-thread-id]")).find(b => b.dataset.threadId === id);
    } else if (name === "changes-close") {
      btn = els.historyClose;
    } else if (String(name).startsWith("change-remove:")) {
      const cid = String(name).slice("change-remove:".length);
      btn =
        els.historyList &&
        els.historyList.querySelector(
          '.history-item[data-change-id="' + cid + '"] .history-remove',
        );
    } else {
      btn = els.modeBar.querySelector(
        'button[data-mode="' + String(name).replace(/[^a-z]/gi, "") + '"]',
      );
    }
    if (!btn || btn.hidden) {
      return null;
    }
    const r = btn.getBoundingClientRect();
    if (r.width === 0) {
      return null;
    }
    return {
      x: r.left,
      y: r.top,
      width: r.width,
      height: r.height,
      cx: Math.round(r.left + r.width / 2),
      cy: Math.round(r.top + r.height / 2),
    };
  }

  function finishAltScrub(ev, commit) {
    const scrub = state.altScrub;
    state.altScrub = null;
    endDragSelectLock();
    if (els) {
      els.scrubPill.style.display = "none";
      if (scrub && scrub.active) {
        const pendingTarget =
          state.pendingCapture && state.pendingCapture.targetEl;
        if (pendingTarget && pendingTarget.isConnected) {
          positionBox(els.selectBox, pendingTarget.getBoundingClientRect());
        } else if (!state.pendingCapture) {
          els.selectBox.style.display = "none";
        }
      }
    }
    if (!scrub || !commit) {
      return;
    }
    state.suppressClickUntil = Date.now() + CLICK_SUPPRESS_MS;
    if (scrub.active) {
      if (scrub.lastDiff) {
        emitTokenTweakPacket(scrub.el, [scrub.lastDiff]);
      }
      return;
    }
    openClickAnnotation(scrub.originEl);
  }

  function bindGlobalEvents() {
    window.addEventListener(
      "pointermove",
      function (ev) {
        if (state.altScrub) {
          const scrub = state.altScrub;
          const dx = ev.clientX - scrub.startX;
          const dy = ev.clientY - scrub.startY;
          if (!scrub.active) {
            if (Math.hypot(dx, dy) < DRAG_DEADZONE_PX) {
              return;
            }
            scrub.active = true;
            scrub.axis = Math.abs(dx) >= Math.abs(dy) ? "x" : "y";
            scrub.label = describeScrubTarget(scrub.el);
            beginDragSelectLock();
            state.hoveredEl = null;
            updateHoverOverlay(null);
          }
          ev.preventDefault();
          const delta = scrub.axis === "x" ? dx : -dy;
          const desiredPx = Math.max(0, Math.round(scrub.startPx + delta));
          const diff = applyTokenScrub(scrub.el, scrub.property, desiredPx, {
            emit: false,
          });
          if (els && scrub.el.isConnected) {
            positionBox(els.selectBox, scrub.el.getBoundingClientRect());
          }
          if (diff) {
            scrub.lastDiff = diff;
            state.lastScrubPill =
              scrub.label +
              " " +
              diff.property +
              ": " +
              diff.from +
              " -> " +
              diff.to;
          }
          if (diff && els) {
            els.scrubPill.textContent = state.lastScrubPill;
            els.scrubPill.style.display = "block";
            els.scrubPill.style.left =
              Math.min(window.innerWidth - 260, ev.clientX + 12) + "px";
            els.scrubPill.style.top = Math.max(8, ev.clientY - 26) + "px";
          }
          return;
        }

        if (eventHitsHud(ev)) {
          updateHoverOverlay(null);
          return;
        }

        if (state.marquee && els) {
          state.marquee.x2 = ev.clientX;
          state.marquee.y2 = ev.clientY;
          positionBox(els.marqueeBox, {
            left: Math.min(state.marquee.x1, state.marquee.x2),
            top: Math.min(state.marquee.y1, state.marquee.y2),
            width: Math.abs(state.marquee.x2 - state.marquee.x1),
            height: Math.abs(state.marquee.y2 - state.marquee.y1),
          });
          return;
        }

        if (state.reorderDrag) {
          const drag = state.reorderDrag;
          const siblings = Array.from(drag.parent.children);
          let targetIdx = drag.currentIndex;
          for (let i = 0; i < siblings.length; i += 1) {
            const r = siblings[i].getBoundingClientRect();
            const cx = r.left + r.width / 2;
            const cy = r.top + r.height / 2;
            if (drag.isRow ? ev.clientX < cx : ev.clientY < cy) {
              targetIdx = i;
              break;
            }
            targetIdx = i;
          }
          if (targetIdx !== drag.currentIndex) {
            const remaining = siblings.filter(function (c) {
              return c !== drag.child;
            });
            drag.parent.insertBefore(drag.child, remaining[targetIdx] || null);
            drag.currentIndex = Array.from(drag.parent.children).indexOf(
              drag.child,
            );
          }
          if (els) {
            positionBox(els.selectBox, drag.child.getBoundingClientRect());
          }
          return;
        }

        if (
          state.mode === "text" ||
          (state.mode === "interact" && !ev.altKey)
        ) {
          state.hoveredEl = null;
          updateHoverOverlay(null);
          return;
        }
        const target = elementAtPointIgnoringHud(ev.clientX, ev.clientY);
        state.hoveredEl = target;
        updateHoverOverlay(target);
      },
      true,
    );

    window.addEventListener(
      "pointerdown",
      function (ev) {
        if (eventHitsHud(ev) || ev.button !== 0) {
          return;
        }
        const target = elementAtPointIgnoringHud(ev.clientX, ev.clientY);
        if (!target) {
          return;
        }

        if (ev.altKey) {
          ev.preventDefault();
          ev.stopPropagation();
          const pick = pickAltScrubTarget(target);
          const cs = getComputedStyle(pick.el);
          const startPx =
            parseFloat(
              cs.getPropertyValue(
                pick.property === "gap" ? "column-gap" : "padding-top",
              ),
            ) ||
            parseFloat(
              cs.getPropertyValue(
                pick.property === "gap" ? "row-gap" : pick.property,
              ),
            ) ||
            0;
          state.altScrub = {
            el: pick.el,
            originEl: target,
            property: pick.property,
            startX: ev.clientX,
            startY: ev.clientY,
            startPx,
            active: false,
            axis: null,
            label: "",
            lastDiff: null,
          };
          return;
        }

        if (state.mode === "interact") {
          return;
        }
        if (isEditableFormControl(target) && !ev.shiftKey) {
          return;
        }

        if (state.mode === "marquee") {
          ev.preventDefault();
          ev.stopPropagation();
          beginDragSelectLock();
          state.marquee = {
            x1: ev.clientX,
            y1: ev.clientY,
            x2: ev.clientX,
            y2: ev.clientY,
          };
          return;
        }

        if (state.mode === "reorder") {
          let child = target;
          while (
            child &&
            child.parentElement &&
            child.parentElement !== document.documentElement
          ) {
            const pcs = getComputedStyle(child.parentElement);
            if (
              /flex|grid/.test(pcs.display) &&
              child.parentElement.children.length > 1
            ) {
              break;
            }
            child = child.parentElement;
          }
          if (
            child &&
            child.parentElement &&
            child.parentElement.children.length > 1
          ) {
            ev.preventDefault();
            ev.stopPropagation();
            beginDragSelectLock();
            const parent = child.parentElement;
            if (!originalParentOrder.has(parent)) {
              originalParentOrder.set(parent, Array.from(parent.children));
            }
            const pcs = getComputedStyle(parent);
            const siblings = Array.from(parent.children);
            const startIdx = siblings.indexOf(child);
            state.reorderDrag = {
              parent,
              child,
              fromIndex: startIdx,
              currentIndex: startIdx,
              beforeOrder: siblings.map(buildElementLabel),
              isRow: pcs.flexDirection !== "column",
            };
          }
        }
      },
      true,
    );

    window.addEventListener(
      "pointerup",
      function (ev) {
        if (state.altScrub) {
          ev.preventDefault();
          ev.stopPropagation();
          finishAltScrub(ev, true);
          return;
        }

        if (state.marquee) {
          const region = state.marquee;
          state.marquee = null;
          endDragSelectLock();
          state.suppressClickUntil = Date.now() + CLICK_SUPPRESS_MS;
          if (
            Math.abs(region.x2 - region.x1) >= 6 &&
            Math.abs(region.y2 - region.y1) >= 6
          ) {
            openNotePopover(
              {
                left: Math.min(region.x1, region.x2),
                top: Math.min(region.y1, region.y2),
                bottom: Math.max(region.y1, region.y2),
              },
              {
                type: "marquee",
                region,
                title: "Marquee Region Selection",
                subtitle:
                  Math.round(Math.abs(region.x2 - region.x1)) +
                  "\u00d7" +
                  Math.round(Math.abs(region.y2 - region.y1)) +
                  "px",
              },
            );
          } else if (els) {
            els.marqueeBox.style.display = "none";
          }
          return;
        }

        if (state.reorderDrag) {
          const drag = state.reorderDrag;
          state.reorderDrag = null;
          endDragSelectLock();
          state.suppressClickUntil = Date.now() + CLICK_SUPPRESS_MS;
          if (els && !state.pendingCapture) {
            els.selectBox.style.display = "none";
          }
          const afterOrder = Array.from(drag.parent.children).map(
            buildElementLabel,
          );
          buildForensicElementRecord(drag.parent).then(function (parentRecord) {
            emitPacket({
              kind: "layout_reorder",
              captureMode: "layout_reorder",
              comment: "",
              ...parentRecord,
              orderDiff: {
                containerSelector: parentRecord.elementPath,
                containerSourceFile: parentRecord.sourceFile,
                movedElement: buildElementLabel(drag.child),
                movedSelector: buildElementPath(drag.child),
                fromIndex: drag.fromIndex,
                toIndex: drag.currentIndex,
                beforeOrder: drag.beforeOrder,
                afterOrder,
              },
            });
          });
          return;
        }

        if (state.mode === "text" && !eventHitsHud(ev)) {
          const sel = window.getSelection ? window.getSelection() : null;
          if (sel && !sel.isCollapsed && sel.rangeCount > 0) {
            const range = sel.getRangeAt(0);
            const quote = sel.toString();
            if (
              quote.trim().length > 0 &&
              range.startContainer &&
              range.startContainer.nodeType === 3
            ) {
              const rect = range.getBoundingClientRect();
              const host = range.startContainer.parentElement;
              if (host && !isHudOrIgnoredElement(host)) {
                openNotePopover(rect, {
                  type: "text_range",
                  textNode: range.startContainer,
                  startOffset: range.startOffset,
                  endOffset:
                    range.startContainer === range.endContainer
                      ? range.endOffset
                      : (range.startContainer.nodeValue || "").length,
                  targetEl: host,
                  title: 'Text Pinpoint: "' + quote.trim().slice(0, 32) + '"',
                  subtitle: buildElementPath(host),
                });
              }
            }
          }
        }
      },
      true,
    );

    window.addEventListener(
      "pointercancel",
      function (ev) {
        if (state.altScrub) {
          finishAltScrub(ev, false);
        }
        if (state.marquee) {
          state.marquee = null;
          if (els) {
            els.marqueeBox.style.display = "none";
          }
        }
        if (state.reorderDrag) {
          state.reorderDrag = null;
        }
        endDragSelectLock();
      },
      true,
    );

    window.addEventListener(
      "click",
      function (ev) {
        if (eventHitsHud(ev)) {
          return;
        }
        if (state.suppressClickUntil && Date.now() < state.suppressClickUntil) {
          state.suppressClickUntil = 0;
          ev.preventDefault();
          ev.stopPropagation();
          return;
        }
        state.suppressClickUntil = 0;

        if (ev.altKey) {
          const altTarget = elementAtPointIgnoringHud(ev.clientX, ev.clientY);
          if (altTarget) {
            ev.preventDefault();
            ev.stopPropagation();
            openClickAnnotation(altTarget);
          }
          return;
        }

        if (state.mode === "interact") {
          return;
        }

        const target = elementAtPointIgnoringHud(ev.clientX, ev.clientY);
        if (target && isEditableFormControl(target) && !ev.shiftKey) {
          if (isPopoverOpen()) {
            closePopover();
          }
          return;
        }

        if (
          state.mode === "text" ||
          state.mode === "marquee" ||
          state.mode === "reorder"
        ) {
          if (state.mode !== "text") {
            ev.preventDefault();
            ev.stopPropagation();
          }
          return;
        }
        if (!target) {
          return;
        }
        ev.preventDefault();
        ev.stopPropagation();

        if (state.mode === "multi" || ev.shiftKey) {
          const existingIdx = state.multiSelected.indexOf(target);
          if (existingIdx >= 0) {
            state.multiSelected.splice(existingIdx, 1);
          } else {
            state.multiSelected.push(target);
          }
          if (state.pageChatOpen) {
            state.selectedEl = null;
            attachToPageChat();
            return;
          }
          renderMultiBadges();
          if (state.multiSelected.length > 0) {
            openNotePopover(target.getBoundingClientRect(), {
              type: "multi_select",
              title:
                "Multi-Select (" + state.multiSelected.length + " elements)",
              subtitle: state.multiSelected
                .map(buildElementLabel)
                .join(", ")
                .slice(0, 80),
            });
          } else {
            closePopover();
          }
          return;
        }

        openClickAnnotation(target);
      },
      true,
    );

    window.addEventListener(
      "keydown",
      function (ev) {
        swallowedKeys.delete(ev.code);
        if (
          (ev.metaKey || ev.ctrlKey) &&
          !ev.altKey &&
          !ev.shiftKey &&
          String(ev.key).toLowerCase() === "k"
        ) {
          ev.preventDefault();
          swallowKey(ev);
          if (!ev.repeat) {
            togglePageChat();
          }
          return;
        }
        if (keyTargetsPageBar()) {
          // Stopped at the window, so no page listener below ever sees the keystroke.
          swallowKey(ev);
          handlePageBarKeydown(ev);
          return;
        }
        if (
          (ev.metaKey || ev.ctrlKey) &&
          !ev.altKey &&
          ev.shiftKey &&
          String(ev.key).toLowerCase() === "h"
        ) {
          ev.preventDefault();
          swallowKey(ev);
          if (!ev.repeat) {
            toggleChangeDrawer();
          }
          return;
        }
        if (ev.key === "Escape" && state.pageChatOpen) {
          ev.preventDefault();
          swallowKey(ev);
          closePageChat();
          return;
        }
        if (ev.key === "Escape" && state.changeDrawerOpen) {
          ev.preventDefault();
          swallowKey(ev);
          closeChangeDrawer();
          return;
        }
        if (ev.key === "Escape") {
          if (isPopoverOpen()) {
            closePopover();
            return;
          }
          if (state.mode !== "interact") {
            setCanvasMode("interact");
          }
          return;
        }
        if (eventHitsHud(ev) || isTypingContext(document.activeElement)) {
          return;
        }
        if (ev.code === "Space" && ev.shiftKey) {
          ev.preventDefault();
          toggleAnimationFreeze();
        }
      },
      true,
    );

    window.addEventListener(
      "keypress",
      function (ev) {
        if (keyTargetsPageBar()) {
          ev.stopImmediatePropagation();
        }
      },
      true,
    );

    window.addEventListener(
      "keyup",
      function (ev) {
        if (swallowedKeys.delete(ev.code) || keyTargetsPageBar()) {
          ev.stopImmediatePropagation();
        }
        if (ev.key === "Alt" && state.mode === "interact" && !state.altScrub) {
          state.hoveredEl = null;
          updateHoverOverlay(null);
        }
      },
      true,
    );

    window.addEventListener("popstate", renderHud);
    window.addEventListener("hashchange", renderHud);
  }

  function buildPageBar() {
    const pageBar = document.createElement("div");
    pageBar.className = "page-bar";
    pageBar.hidden = true;
    pageBar.setAttribute("role", "dialog");
    pageBar.setAttribute("aria-label", "Ask Page");

    const pageHead = document.createElement("div");
    pageHead.className = "page-head";
    const pageHeadLabel = document.createElement("span");
    pageHeadLabel.className = "page-head-label";
    pageHeadLabel.textContent = "Glass";
    const mode = document.createElement("select");
    mode.setAttribute("aria-label", "Glass action");
    for (const [value, label] of [["edit", "Edit"], ["ask", "Challenge / Ask"]]) {
      const option = document.createElement("option");
      option.value = value; option.textContent = label; mode.appendChild(option);
    }
    mode.value = state.glassMode || "edit";
    state.glassModeSelect = mode;
    mode.addEventListener("change", () => { state.glassMode = mode.value; state.glassThreadId = null; });
    pageHead.appendChild(mode);
    const pageModels = document.createElement("div");
    pageModels.className = "page-models";
    pageModels.setAttribute("role", "group");
    pageModels.setAttribute("aria-label", "Page editor model");
    function modelControl(label, options, value, change) {
      const select = document.createElement("select");
      select.setAttribute("aria-label", label);
      select.title = label;
      for (const [key, title] of options) {
        const option = document.createElement("option");
        option.value = key; option.textContent = title; select.appendChild(option);
      }
      select.value = value;
      select.addEventListener("change", () => change(select.value));
      pageModels.appendChild(select);
      return select;
    }
    const harnessSelect = modelControl("Harness", [["auto","Auto"],["claude","Claude"],["agy","Agy"],["codex","Codex"],["api","API"]], state.harness, value => { state.harness = value; });
    const modelSelect = modelControl("Model", PAGE_MODELS.map(m => [m.id,m.label]), state.pageModel, setPageModel);
    const effortSelect = modelControl("Effort", [["low","Low"],["medium","Med"],["high","High"],["xhigh","XHigh"],["max","Max"]], state.effort || (state.pageModel === "sonnet" ? "medium" : "high"), value => { state.effort = value; });
    pageHead.appendChild(pageHeadLabel);
    pageHead.appendChild(pageModels);

    const pageTurns = document.createElement("div");
    pageTurns.className = "page-turns";
    pageTurns.setAttribute("role", "log");
    const threads = document.createElement("div");
    threads.className = "glass-threads";
    pageHead.after(threads);
    state.glassThreadContainer = threads;

    const pageChip = document.createElement("div");
    pageChip.className = "page-chip";
    pageChip.hidden = true;
    const pageChipLabel = document.createElement("span");
    pageChipLabel.className = "page-chip-label";
    const pageChipRemove = document.createElement("button");
    pageChipRemove.type = "button";
    pageChipRemove.className = "page-chip-remove";
    pageChipRemove.textContent = "\u00d7";
    pageChipRemove.setAttribute("aria-label", "Detach selected elements");
    pageChipRemove.addEventListener("click", function () {
      clearAttachedElements();
      els.pageInput.focus({ preventScroll: true });
    });
    pageChip.appendChild(pageChipLabel);
    pageChip.appendChild(pageChipRemove);

    const pageRow = document.createElement("div");
    pageRow.className = "page-row";
    const pageInput = document.createElement("textarea");
    pageInput.className = "page-input";
    pageInput.rows = 2;
    pageInput.placeholder = PAGE_CHAT_PLACEHOLDER;
    pageInput.setAttribute("aria-label", "Direction for the whole page");
    pageInput.addEventListener("input", function () {
      sizePageInput();
      els.pageSend.disabled = pageSendDisabled();
    });
    const pageSend = document.createElement("button");
    pageSend.type = "button";
    pageSend.className = "send-btn";
    pageSend.textContent = "Send";
    pageSend.disabled = true;
    pageSend.addEventListener("click", function () {
      sendPageDraft();
      els.pageInput.focus({ preventScroll: true });
    });
    pageRow.appendChild(pageInput);
    pageRow.appendChild(pageSend);

    pageBar.appendChild(pageHead);
    pageBar.appendChild(threads);
    pageBar.appendChild(pageTurns);
    pageBar.appendChild(pageChip);
    pageBar.appendChild(pageRow);
    return {
      pageBar,
      pageTurns,
      pageChip,
      pageChipLabel,
      pageChipRemove,
      pageInput,
      pageSend,
      modelSelect,
      harnessSelect,
      effortSelect,
    };
  }

  function buildChangeDrawer() {
    const historyDrawer = document.createElement("aside");
    historyDrawer.className = "history-drawer";
    historyDrawer.hidden = true;
    historyDrawer.setAttribute("role", "complementary");
    historyDrawer.setAttribute("aria-label", "Live Changes History");

    const historyHead = document.createElement("div");
    historyHead.className = "history-head";
    const titleWrap = document.createElement("div");
    titleWrap.className = "history-title-wrap";
    const historyTitle = document.createElement("div");
    historyTitle.className = "history-title";
    historyTitle.textContent = "Live Changes";
    const historySub = document.createElement("div");
    historySub.className = "history-sub";
    historySub.textContent = "Uncommitted working-tree edits";
    titleWrap.appendChild(historyTitle);
    titleWrap.appendChild(historySub);

    const actions = document.createElement("div");
    actions.className = "history-actions";
    const historyReset = document.createElement("button");
    historyReset.type = "button";
    historyReset.className = "history-reset";
    historyReset.textContent = "Reset All";
    historyReset.disabled = true;
    historyReset.addEventListener("click", function (ev) {
      ev.stopPropagation();
      requestResetChanges("all");
    });
    const historyLock = document.createElement("button");
    historyLock.type = "button";
    historyLock.className = "history-reset";
    historyLock.textContent = "Clear List";
    historyLock.title = "Lock baseline: keep edits and clear undo history";
    historyLock.addEventListener("click", () => requestResetChanges("clear"));
    const historyStartOver = document.createElement("button");
    historyStartOver.type = "button";
    historyStartOver.className = "history-reset";
    historyStartOver.textContent = "Revert & Start Over";
    historyStartOver.addEventListener("click", () => requestLifecycle("start_over"));
    const historyClose = document.createElement("button");
    historyClose.type = "button";
    historyClose.className = "history-close";
    historyClose.textContent = "\u00d7";
    historyClose.setAttribute("aria-label", "Close Live Changes drawer");
    historyClose.addEventListener("click", function (ev) {
      ev.stopPropagation();
      closeChangeDrawer();
    });
    actions.append(historyReset, historyLock, historyStartOver);
    actions.appendChild(historyClose);
    historyHead.appendChild(titleWrap);
    historyHead.appendChild(actions);

    const historyList = document.createElement("div");
    historyList.className = "history-list";
    historyList.setAttribute("role", "list");

    historyDrawer.appendChild(historyHead);
    historyDrawer.appendChild(historyList);
    return {
      historyDrawer,
      historySub,
      historyReset,
      historyLock,
      historyStartOver,
      historyClose,
      historyList,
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
    const stale = document.querySelectorAll(HOST_TAG);
    for (let i = 0; i < stale.length; i += 1) {
      stale[i].remove();
    }

    hostEl = document.createElement(HOST_TAG);
    hostEl.setAttribute(IGNORE_ATTR, "true");
    shadowRootRef = hostEl.attachShadow({ mode: "closed" });

    const style = document.createElement("style");
    style.textContent = HUD_CSS;
    shadowRootRef.appendChild(style);

    const layer = document.createElement("div");
    layer.className = "hud-layer";

    const hoverBox = document.createElement("div");
    hoverBox.className = "hover-box";
    const selectBox = document.createElement("div");
    selectBox.className = "select-box";
    const marqueeBox = document.createElement("div");
    marqueeBox.className = "marquee-box";
    const multiBadges = document.createElement("div");
    multiBadges.className = "multi-badges";

    const hoverTag = document.createElement("div");
    hoverTag.className = "hover-tag";
    const hoverComp = document.createElement("span");
    hoverComp.className = "comp";
    const hoverDims = document.createElement("span");
    hoverDims.className = "dims";
    const hoverTok = document.createElement("span");
    hoverTok.className = "tok";
    hoverTag.appendChild(hoverComp);
    hoverTag.appendChild(hoverDims);
    hoverTag.appendChild(hoverTok);

    const scrubPill = document.createElement("div");
    scrubPill.className = "scrub-pill";

    const popover = document.createElement("div");
    popover.className = "popover";
    const popHead = document.createElement("div");
    popHead.className = "pop-head";
    const popMeta = document.createElement("div");
    const popSource = document.createElement("div");
    popSource.className = "pop-source";
    const popComp = document.createElement("div");
    popComp.className = "pop-comp";
    popMeta.appendChild(popSource);
    popMeta.appendChild(popComp);
    const popClose = document.createElement("button");
    popClose.type = "button";
    popClose.className = "pop-close";
    popClose.textContent = "×";
    popClose.addEventListener("click", closePopover);
    popHead.appendChild(popMeta);
    popHead.appendChild(popClose);

    const noteRow = document.createElement("div");
    noteRow.className = "note-row";
    const noteInput = document.createElement("input");
    noteInput.type = "text";
    noteInput.className = "note-input";
    noteInput.placeholder = "4-word surgical note (Enter)…";
    noteInput.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        ev.preventDefault();
        ev.stopPropagation();
        submitPendingCapture();
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        closePopover();
      }
    });
    const sendBtn = document.createElement("button");
    sendBtn.type = "button";
    sendBtn.className = "send-btn";
    sendBtn.textContent = "Send";
    sendBtn.addEventListener("click", function () {
      submitPendingCapture();
    });
    noteRow.appendChild(noteInput);
    noteRow.appendChild(sendBtn);

    const scrubGrid = document.createElement("div");
    scrubGrid.className = "scrub-grid";

    popover.appendChild(popHead);
    popover.appendChild(noteRow);
    popover.appendChild(scrubGrid);

    const dock = document.createElement("div");
    dock.className = "dock";
    const protoBar = document.createElement("div");
    protoBar.className = "proto-bar";
    protoBar.hidden = true;

    const modeBar = document.createElement("div");
    modeBar.className = "mode-bar";
    const brand = document.createElement("span");
    brand.className = "brand";
    brand.textContent = "CANVAS";
    modeBar.appendChild(brand);

    const livePill = document.createElement("span");
    livePill.className = "live-pill";
    livePill.setAttribute("data-state", "idle");
    livePill.textContent = LIVE_STATUS_LABELS.idle;
    livePill.hidden = true;
    modeBar.appendChild(livePill);

    const modes = [
      { id: "interact", label: "Interact" },
      { id: "click", label: "Annotate" },
      { id: "text", label: "Text" },
      { id: "marquee", label: "Marquee" },
      { id: "multi", label: "Multi" },
      { id: "reorder", label: "Reorder" },
    ];
    for (let i = 0; i < modes.length; i += 1) {
      const m = modes[i];
      const b = document.createElement("button");
      b.type = "button";
      b.className = "btn";
      b.setAttribute("data-mode", m.id);
      b.textContent = m.label;
      b.addEventListener("click", function (ev) {
        ev.stopPropagation();
        if (m.id !== "interact" && state.mode === m.id) {
          setCanvasMode("interact");
        } else {
          setCanvasMode(m.id);
        }
      });
      modeBar.appendChild(b);
    }

    const sep = document.createElement("div");
    sep.className = "sep";
    modeBar.appendChild(sep);

    const freezeBtn = document.createElement("button");
    freezeBtn.type = "button";
    freezeBtn.className = "btn";
    freezeBtn.textContent = "Freeze";
    freezeBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      toggleAnimationFreeze();
    });
    modeBar.appendChild(freezeBtn);

    const undoBtn = document.createElement("button");
    undoBtn.type = "button";
    undoBtn.className = "btn undo-btn";
    undoBtn.textContent = "Undo";
    undoBtn.title = "Revert the last live source edit";
    undoBtn.hidden = true;
    undoBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      requestLiveUndo();
    });
    modeBar.appendChild(undoBtn);

    const askBtn = document.createElement("button");
    askBtn.type = "button";
    askBtn.className = "btn ask-btn";
    askBtn.textContent = "Ask Page";
    const askKey = document.createElement("kbd");
    askKey.textContent = PAGE_CHAT_SHORTCUT;
    askBtn.appendChild(askKey);
    askBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      togglePageChat();
    });
    modeBar.insertBefore(askBtn, sep);

    const changesBtn = document.createElement("button");
    changesBtn.type = "button";
    changesBtn.className = "btn changes-btn";
    changesBtn.title = "Open right-hand Live Changes history drawer";
    changesBtn.appendChild(document.createTextNode("Changes"));
    const changesCount = document.createElement("span");
    changesCount.className = "changes-count";
    changesCount.hidden = true;
    changesCount.textContent = "0";
    changesBtn.appendChild(changesCount);
    changesBtn.hidden = true;
    changesBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      toggleChangeDrawer();
    });
    modeBar.appendChild(changesBtn);

    const pageChat = buildPageBar();
    const changeDrawer = buildChangeDrawer();
    dock.appendChild(pageChat.pageBar);
    dock.appendChild(protoBar);
    dock.appendChild(modeBar);

    layer.appendChild(hoverBox);
    layer.appendChild(selectBox);
    layer.appendChild(marqueeBox);
    layer.appendChild(multiBadges);
    layer.appendChild(hoverTag);
    layer.appendChild(scrubPill);
    layer.appendChild(popover);
    layer.appendChild(changeDrawer.historyDrawer);
    layer.appendChild(dock);
    shadowRootRef.appendChild(layer);

    document.documentElement.appendChild(hostEl);

    els = {
      hoverBox,
      selectBox,
      marqueeBox,
      multiBadges,
      hoverTag,
      hoverComp,
      hoverDims,
      hoverTok,
      scrubPill,
      popover,
      popSource,
      popComp,
      noteInput,
      scrubGrid,
      protoBar,
      modeBar,
      freezeBtn,
      livePill,
      undoBtn,
      askBtn,
      changesBtn,
      changesCount,
      ...pageChat,
      ...changeDrawer,
    };

    renderHud();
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
      const previousLiveEdit = Boolean(state.config.liveEdit);
      const normalized = normalizeConfig(nextCfg);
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
      if (
        !nextCfg ||
        typeof nextCfg !== "object" ||
        !Object.prototype.hasOwnProperty.call(nextCfg, "liveEdit")
      ) {
        state.config.liveEdit = previousLiveEdit;
      }
      if (nextCfg && nextCfg.model !== undefined) state.pageModel = nextCfg.model;
      if (nextCfg && nextCfg.harness !== undefined) state.harness = nextCfg.harness;
      if (nextCfg && nextCfg.effort !== undefined) state.effort = nextCfg.effort;
      state.tokens = null;
      mountHud();
      renderPageChat();
      renderLiveStatus();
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
        popoverOpen: isPopoverOpen(),
        hoverTarget: state.hoveredEl ? buildElementPath(state.hoveredEl) : null,
        selectedPath: state.selectedEl
          ? buildElementPath(state.selectedEl)
          : null,
        altScrubActive: Boolean(state.altScrub && state.altScrub.active),
        altScrubPending: Boolean(state.altScrub),
        lastScrubPill: state.lastScrubPill,
        pageChatOpen: state.pageChatOpen,
        changeDrawerOpen: state.changeDrawerOpen,
      };
    },
    openPageChat,
    closePageChat,
    togglePageChat,
    setPageModel,
    getPageChatState,
    submitPagePrompt,
    setChangeHistory,
    setThreads,
    clearPageHistory,
    getChangeHistoryState,
    openChangeDrawer,
    closeChangeDrawer,
    toggleChangeDrawer,
    requestRemoveChange,
    requestResetChanges,
    collectPageBlueprint: function () {
      return collectPageBlueprint();
    },
    setMode: function (mode) {
      return setCanvasMode(mode);
    },
    setLiveStatus: function (status) {
      return setLiveStatus(status);
    },
    onLiveApplied: function (info) {
      return onLiveApplied(info);
    },
    requestUndo: function () {
      return requestLiveUndo();
    },
    getHudButtonRect: getHudButtonRect,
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
    isEditableFormControl: function (target) {
      const el =
        typeof target === "string" ? document.querySelector(target) : target;
      return isEditableFormControl(el);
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
