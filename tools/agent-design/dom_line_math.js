/* Pure browser DOM line-box, orphan, clipping, control-alignment, and overflow math.
 * Evaluated in the rendered page via agent-do browse. Zero copy-contract, srcdoc,
 * or canvas/pseudo-element/shadow-root penalties; elements inside [data-agent-do-ignore]
 * (such as the <agent-do-canvas> HUD) are excluded automatically. */
async function measureDomLines(config = {}) {
  for (const a of config.alignments || []) {
    if (!a.source || !["top", "center", "bottom"].includes(a.mode)) {
      throw new Error(
        "alignment relationships require a source and top, center or bottom mode",
      );
    }
  }
  await document.fonts.ready;
  await new Promise(requestAnimationFrame);
  const pixel = 1 / devicePixelRatio;
  const norm = (s) => s.replace(/\s+/gu, " ").trim();
  const rect = (r) => ({
    x: r.x,
    y: r.y,
    width: r.width,
    height: r.height,
    left: r.left,
    right: r.right,
    top: r.top,
    bottom: r.bottom,
  });
  const selector = (el) => {
    if (el.id) return "#" + CSS.escape(el.id);
    const parts = [];
    while (el && el !== document.body) {
      const tag = el.localName;
      const siblings = [...(el.parentElement?.children || [])].filter(
        (e) => e.localName === tag,
      );
      parts.unshift(
        tag +
          (siblings.length > 1
            ? ":nth-of-type(" + (siblings.indexOf(el) + 1) + ")"
            : ""),
      );
      el = el.parentElement;
    }
    return ["body", ...parts].join(" > ");
  };
  const excluded = (el) =>
    !!el.closest(
      "script,style,noscript,template,head,svg defs,svg title,svg desc,[data-agent-do-ignore]",
    );
  const visible = (el) => {
    for (let p = el; p; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (
        s.display === "none" ||
        s.visibility === "hidden" ||
        s.visibility === "collapse" ||
        Number(s.opacity) === 0 ||
        p.hidden
      ) {
        return false;
      }
      if (p.matches("details:not([open])")) {
        const summary = [...p.children].find(
          (child) => child.localName === "summary",
        );
        if (!summary?.contains(el)) return false;
      }
    }
    return true;
  };
  const paddingBounds = (el) => {
    const b = el.getBoundingClientRect(),
      s = getComputedStyle(el);
    return {
      left: b.left + parseFloat(s.borderLeftWidth),
      right: b.right - parseFloat(s.borderRightWidth),
      top: b.top + parseFloat(s.borderTopWidth),
      bottom: b.bottom - parseFloat(s.borderBottomWidth),
    };
  };
  const clamps = new Map();
  const controls = [
    ...document.querySelectorAll('[aria-expanded="false"]'),
  ].filter(
    (el) =>
      el.matches('button,[role="button"],input[type="button"]') &&
      visible(el) &&
      !excluded(el) &&
      el.getClientRects().length &&
      !el.matches(":disabled") &&
      !el.closest('[inert],[aria-disabled="true"]'),
  );
  for (const el of document.querySelectorAll("[data-polish-clamp]")) {
    if (
      !visible(el) ||
      excluded(el) ||
      !["hidden", "clip"].includes(getComputedStyle(el).overflowY)
    )
      continue;
    const control = controls.find((c) => {
      if (c.hasAttribute("aria-controls")) {
        return (
          el.id && c.getAttribute("aria-controls").split(/\s+/u).includes(el.id)
        );
      }
      const container = el.parentElement;
      return (
        container &&
        container.contains(c) &&
        container.querySelectorAll("[data-polish-clamp]").length === 1 &&
        container.querySelectorAll("[aria-expanded]").length === 1
      );
    });
    if (control) clamps.set(el, control);
  }
  const owner = (el) => {
    if (el.closest("svg text")) return el.closest("svg text");
    for (let p = el; p && p !== document.body; p = p.parentElement) {
      if (
        p.matches("button,label,legend,figcaption,summary,[data-polish-phrase]")
      )
        return p;
      const d = getComputedStyle(p).display;
      if (!["inline", "contents"].includes(d)) return p;
    }
    return document.body;
  };
  const lh = (el, ranges = []) => {
    const value = parseFloat(getComputedStyle(el).lineHeight);
    if (Number.isFinite(value)) return value;
    const measured = ranges.filter((r) => r.height > 0).map((r) => r.height);
    if (measured.length) return Math.max(...measured);
    const range = document.createRange();
    range.selectNodeContents(el);
    const boxes = [...range.getClientRects()].filter((r) => r.height > 0);
    return boxes.length
      ? Math.max(...boxes.map((r) => r.height))
      : parseFloat(getComputedStyle(el).fontSize);
  };
  const findings = {
    orphans: [],
    phrase_wraps: [],
    duplicates: [],
    floating_controls: [],
    clipped_text: [],
    overflow: [],
  };
  const clipBounds = (el) => {
    const value = getComputedStyle(el).clipPath;
    if (!value || value === "none") return null;
    const match = value.match(/url\(["']?(?:[^#]*)#([^"')]+)["']?\)/u);
    const clip = match ? document.getElementById(match[1]) : null;
    if (
      !(el instanceof SVGGraphicsElement) ||
      !clip ||
      clip.children.length !== 1 ||
      clip.children[0].localName !== "rect"
    ) {
      return null;
    }
    const shape = clip.children[0],
      box = shape.getBBox();
    if (shape.rx.baseVal.value || shape.ry.baseVal.value) return null;
    let matrix = el.getScreenCTM();
    if (!matrix) return null;
    if (
      clip.clipPathUnits.baseVal ===
      SVGUnitTypes.SVG_UNIT_TYPE_OBJECTBOUNDINGBOX
    ) {
      const target = el.getBBox();
      matrix = matrix
        .translate(target.x, target.y)
        .scaleNonUniform(target.width, target.height);
    }
    const clipTransform = clip.transform.baseVal.consolidate();
    if (clipTransform) matrix = matrix.multiply(clipTransform.matrix);
    const shapeTransform = shape.transform.baseVal.consolidate();
    if (shapeTransform) matrix = matrix.multiply(shapeTransform.matrix);
    if (matrix.b !== 0 || matrix.c !== 0) return null;
    const a = new DOMPoint(box.x, box.y).matrixTransform(matrix);
    const b = new DOMPoint(
      box.x + box.width,
      box.y + box.height,
    ).matrixTransform(matrix);
    return {
      left: Math.min(a.x, b.x),
      right: Math.max(a.x, b.x),
      top: Math.min(a.y, b.y),
      bottom: Math.max(a.y, b.y),
    };
  };
  const groups = new Map(),
    ordered = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode,
      el = node.parentElement;
    if (!el || excluded(el) || !visible(el)) continue;
    const style = getComputedStyle(el);
    if (
      /rgba\([^)]*,\s*0(?:\.0+)?\s*\)$/u.test(style.color) ||
      style.webkitTextFillColor === "transparent"
    )
      continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const boxes = [...range.getClientRects()].filter(
      (r) => r.width > 0 && r.height > 0,
    );
    if (!boxes.length || boxes.every((b) => b.right <= 0 || b.bottom <= 0))
      continue;
    const block = owner(el);
    if (!groups.has(block))
      groups.set(block, { el: block, nodes: [], words: [], text: "" });
    const previous = ordered.at(-1);
    let separator = "";
    if (previous) {
      const between = document.createRange();
      between.setStartAfter(previous.node);
      between.setEndBefore(node);
      if (between.cloneContents().querySelector("br")) separator = "\n";
    }
    const g = groups.get(block);
    g.nodes.push(node);
    g.text += separator + node.textContent;
    ordered.push({
      node,
      el,
      block,
      text: separator + node.textContent,
      boxes,
    });
    for (const match of node.textContent.matchAll(/\S+/gu)) {
      range.setStart(node, match.index);
      range.setEnd(node, match.index + match[0].length);
      for (const box of range.getClientRects()) {
        if (box.width > 0 && box.height > 0)
          g.words.push({ text: match[0], ...rect(box) });
      }
    }
  }
  const runs = [],
    sentenceGroups = new Map();
  const segmenter = new Intl.Segmenter(document.documentElement.lang || "en", {
    granularity: "sentence",
  });
  for (const g of groups.values()) {
    const words = g.words,
      lines = [],
      disclosureBounds = [];
    for (let p = g.el; p; p = p.parentElement)
      if (clamps.has(p)) disclosureBounds.push(paddingBounds(p));
    const layoutWords = words.filter((word) =>
      disclosureBounds.every((b) => word.bottom > b.top && word.top < b.bottom),
    );
    for (const word of layoutWords) {
      let line = lines.find(
        (l) => Math.min(l.bottom, word.bottom) - Math.max(l.top, word.top) > 0,
      );
      if (!line) {
        line = { top: word.top, bottom: word.bottom, words: [] };
        lines.push(line);
      }
      line.words.push(word);
      line.top = Math.max(line.top, word.top);
      line.bottom = Math.min(line.bottom, word.bottom);
    }
    lines.sort((a, b) => a.top - b.top);
    const text = norm(g.text),
      sel = selector(g.el),
      lineHeight = lh(g.el, words);
    const role = g.el.dataset.role || g.el.dataset.designRole || null;
    const record = {
      selector: sel,
      text,
      rect: rect(g.el.getBoundingClientRect()),
      lines: lines.map((l) => ({
        top: l.top,
        bottom: l.bottom,
        words: l.words,
      })),
      line_height: lineHeight,
      role,
      font: {
        family: getComputedStyle(g.el).fontFamily,
        size_px: parseFloat(getComputedStyle(g.el).fontSize),
        weight: getComputedStyle(g.el).fontWeight,
      },
    };
    runs.push(record);
    if (lines.length > 1 && lines.at(-1).words.length === 1) {
      findings.orphans.push({
        selector: sel,
        text,
        last_word: lines.at(-1).words[0].text,
        lines: lines.length,
        rect: record.rect,
        source: "rendered line-box physics: no single-word orphan tail line",
      });
    }
    const protectedRole =
      g.el.matches("button,label,legend,[data-polish-phrase]") ||
      ["label", "figure", "caption", "action"].includes(role);
    if (protectedRole && lines.length > 1) {
      findings.phrase_wraps.push({
        selector: sel,
        text,
        lines: lines.length,
        source: "semantic label/action/figure role must not wrap across lines",
      });
    }
    for (const phrase of (config.phrases || []).filter((p) =>
      text.includes(typeof p === "string" ? p : p.text),
    )) {
      const value = typeof phrase === "string" ? phrase : phrase.text;
      const tokens = norm(value).split(" ");
      const flat = lines.flatMap((line, index) =>
        line.words.map((w) => ({ text: w.text, line: index })),
      );
      for (let start = 0; start <= flat.length - tokens.length; start++) {
        if (
          tokens.every((t, i) => flat[start + i].text === t) &&
          flat[start].line !== flat[start + tokens.length - 1].line
        ) {
          findings.phrase_wraps.push({
            selector: sel,
            text: value,
            lines: flat[start + tokens.length - 1].line - flat[start].line + 1,
            source:
              typeof phrase === "string" ? "protected phrase" : phrase.source,
          });
        }
      }
    }
    for (const item of segmenter.segment(text)) {
      const sentence = norm(item.segment);
      if (!/[.!?]["'”’)]?$/u.test(sentence)) continue;
      if (!sentenceGroups.has(sentence)) sentenceGroups.set(sentence, []);
      sentenceGroups.get(sentence).push(sel);
    }
    for (const word of words) {
      const reachable = { x: [], y: [] };
      for (let p = g.el; p; p = p.parentElement) {
        const style = getComputedStyle(p),
          b = p.getBoundingClientRect();
        const clipping = clipBounds(p);
        if (
          clipping &&
          (word.left < clipping.left - pixel ||
            word.right > clipping.right + pixel ||
            word.top < clipping.top - pixel ||
            word.bottom > clipping.bottom + pixel)
        ) {
          const by = selector(p) + " clipPath";
          if (
            !findings.clipped_text.some(
              (f) => f.selector === sel && f.clipped_by === by,
            )
          ) {
            findings.clipped_text.push({
              selector: sel,
              text,
              clipped_by: by,
              text_rect: word,
              clip_rect: clipping,
              tolerance_px: pixel,
              threshold_source:
                "one physical pixel converted through devicePixelRatio",
            });
          }
        }
        const clipX = ["hidden", "clip"].includes(style.overflowX);
        const clipY =
          ["hidden", "clip"].includes(style.overflowY) && !clamps.has(p);
        const { left, right, top, bottom } = paddingBounds(p);
        const reachableX = reachable.x.some(
          (port) => port.left >= left - pixel && port.right <= right + pixel,
        );
        const reachableY = reachable.y.some(
          (port) => port.top >= top - pixel && port.bottom <= bottom + pixel,
        );
        if (
          (clipX &&
            !reachableX &&
            (word.left < left - pixel || word.right > right + pixel)) ||
          (clipY &&
            !reachableY &&
            (word.top < top - pixel || word.bottom > bottom + pixel))
        ) {
          const by = selector(p);
          if (
            !findings.clipped_text.some(
              (f) => f.selector === sel && f.clipped_by === by,
            )
          ) {
            findings.clipped_text.push({
              selector: sel,
              text,
              clipped_by: by,
              text_rect: word,
              clip_rect: rect(b),
              tolerance_px: pixel,
              threshold_source:
                "one physical pixel converted through devicePixelRatio",
            });
          }
        }
        const port = { left, right, top, bottom };
        const horizontal = style.writingMode === "horizontal-tb";
        let reverseX = horizontal
          ? style.direction === "rtl"
          : style.writingMode.endsWith("-rl");
        let reverseY =
          !horizontal &&
          (style.direction === "rtl") !== (style.writingMode === "sideways-lr");
        if (["flex", "inline-flex"].includes(style.display)) {
          if (
            style.flexDirection ===
            (horizontal ? "row-reverse" : "column-reverse")
          )
            reverseX = !reverseX;
          if (
            style.flexDirection ===
            (horizontal ? "column-reverse" : "row-reverse")
          )
            reverseY = !reverseY;
        }
        const startX = reverseX ? right - p.scrollWidth : left,
          endX = reverseX ? right : left + p.scrollWidth;
        const startY = reverseY ? bottom - p.scrollHeight : top,
          endY = reverseY ? bottom : top + p.scrollHeight;
        const inScrollX = [word, ...reachable.x].some(
          (r) =>
            r.left + p.scrollLeft >= startX - pixel &&
            r.right + p.scrollLeft <= endX + pixel,
        );
        const inScrollY = [word, ...reachable.y].some(
          (r) =>
            r.top + p.scrollTop >= startY - pixel &&
            r.bottom + p.scrollTop <= endY + pixel,
        );
        if (
          ["auto", "scroll"].includes(style.overflowX) &&
          p.scrollWidth > p.clientWidth + pixel &&
          inScrollX
        )
          reachable.x.push(port);
        if (
          (["auto", "scroll"].includes(style.overflowY) &&
            p.scrollHeight > p.clientHeight + pixel &&
            inScrollY) ||
          clamps.has(p)
        )
          reachable.y.push(port);
      }
    }
  }
  for (const [sentence, selectors] of sentenceGroups) {
    if (selectors.length > 1) {
      findings.duplicates.push({
        sentence,
        count: selectors.length,
        selectors,
        source: "duplicate rendered prose sentence",
      });
    }
  }
  const all = [document.body, ...document.body.querySelectorAll("*")].filter(
    (e) => visible(e) && !excluded(e),
  );
  for (const container of all) {
    const style = getComputedStyle(container);
    if (!["flex", "grid", "inline-flex", "inline-grid"].includes(style.display))
      continue;
    const children = [...container.children].filter(
      (e) => visible(e) && !excluded(e) && e.getBoundingClientRect().height > 0,
    );
    if (children.length !== 2) continue;
    const [a, b] = children.map((e) => e.getBoundingClientRect());
    if (
      Math.min(a.bottom, b.bottom) <= Math.max(a.top, b.top) ||
      Math.min(a.right, b.right) > Math.max(a.left, b.left) + pixel
    )
      continue;
    const isControl = (e) => {
      const text = norm(e.innerText || e.textContent);
      const list = e.matches("button,a,input,select")
        ? [e]
        : [...e.querySelectorAll("button,a,input,select")];
      return (
        list.length > 0 &&
        list.map((c) => norm(c.innerText || c.textContent)).join(" ") === text
      );
    };
    if (children.filter(isControl).length !== 1) continue;
    const declared = (config.alignments || []).find((r) =>
      container.matches(r.selector),
    );
    const mode = declared?.mode || "center";
    const position = (r) =>
      mode === "top"
        ? r.top
        : mode === "bottom"
          ? r.bottom
          : (r.top + r.bottom) / 2;
    const delta = Math.abs(position(a) - position(b)),
      tolerance = Math.max(...children.map((e) => lh(e)));
    if (delta > tolerance) {
      findings.floating_controls.push({
        selector: selector(container),
        mode,
        delta_px: delta,
        tolerance_px: tolerance,
        threshold_source: "maximum computed line-height of the paired siblings",
        relationship_source:
          declared?.source ||
          "paired control aligned beside neighboring content",
        rects: [rect(a), rect(b)],
      });
    }
  }
  const root = document.documentElement;
  if (root.scrollWidth > root.clientWidth + pixel) {
    findings.overflow.push({
      selector: "html",
      axis: "x",
      scroll: root.scrollWidth,
      client: root.clientWidth,
      tolerance_px: pixel,
      threshold_source: "one physical pixel converted through devicePixelRatio",
    });
  }
  for (const el of all) {
    if (!(el instanceof HTMLElement)) continue;
    const style = getComputedStyle(el);
    if (
      ["hidden", "clip"].includes(style.overflowX) &&
      el.scrollWidth > el.clientWidth + pixel
    ) {
      findings.overflow.push({
        selector: selector(el),
        axis: "x",
        scroll: el.scrollWidth,
        client: el.clientWidth,
        hidden: true,
        tolerance_px: pixel,
        threshold_source:
          "one physical pixel converted through devicePixelRatio",
      });
    }
    if (
      ["hidden", "clip"].includes(style.overflowY) &&
      !clamps.has(el) &&
      el.scrollHeight > el.clientHeight + pixel
    ) {
      findings.overflow.push({
        selector: selector(el),
        axis: "y",
        scroll: el.scrollHeight,
        client: el.clientHeight,
        hidden: true,
        tolerance_px: pixel,
        threshold_source:
          "one physical pixel converted through devicePixelRatio",
      });
    }
  }
  let rendered = "",
    lastBlock = null;
  for (const row of ordered) {
    if (lastBlock && lastBlock !== row.block) rendered += "\n";
    rendered += row.text;
    lastBlock = row.block;
  }
  const fontFailures = [...document.fonts]
    .filter((f) => f.status === "error")
    .map((f) => f.family);
  const coverage = {
    text_runs: runs.length,
    svg_text_runs: runs.filter((r) => r.selector.includes("text")).length,
    fonts: document.fonts.status,
    font_failures: fontFailures,
    intentional_clamps: [...clamps].map(([el, control]) => ({
      selector: selector(el),
      control: selector(control),
      axis: "y",
      source:
        "data-polish-clamp with a related enabled aria-expanded=false control",
    })),
  };
  const complete = fontFailures.length === 0;
  return {
    schema: 2,
    url: location.href,
    viewport: {
      width: innerWidth,
      height: innerHeight,
      device_pixel_ratio: devicePixelRatio,
    },
    coverage,
    complete,
    clean: complete && Object.values(findings).every((a) => a.length === 0),
    findings,
    runs,
    text: { rendered },
    document: { width: root.scrollWidth, height: root.scrollHeight },
  };
}
