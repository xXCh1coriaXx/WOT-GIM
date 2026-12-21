const $ = (id) => document.getElementById(id);
const VIEW_ORDER = ["split", "vanilla", "upscaled"];
let comparison;

async function loadTextureImage(url, alt, signal) {
  signal.throwIfAborted();
  const image = new Image();
  image.alt = alt;
  image.draggable = false;
  const cancel = () => image.removeAttribute("src");
  signal.addEventListener("abort", cancel, { once: true });
  image.src = url;
  try {
    await image.decode();
    return image;
  } finally {
    signal.removeEventListener("abort", cancel);
  }
}

function syncViewportPannable() {
  const viewport = $("comparisonViewport");
  viewport.classList.toggle(
    "is-pannable",
    viewport.scrollWidth > viewport.clientWidth + 1 || viewport.scrollHeight > viewport.clientHeight + 1,
  );
}

function getCurrentZoomFactor(stage, image) {
  if (comparison?.zoomFactor != null) return comparison.zoomFactor;
  const zoom = $("comparisonZoom").value;
  if (zoom !== "fit") return Number(zoom) || 1;
  if (stage.clientWidth > 0 && image.naturalWidth > 0) return stage.clientWidth / image.naturalWidth;
  return 1;
}

function syncZoomSelect(factor) {
  const select = $("comparisonZoom");
  select.querySelector("[data-custom-zoom]")?.remove();
  const preset = ["1", "2", "4"].find((v) => Math.abs(Number(v) - factor) < 0.02);
  if (preset) {
    select.value = preset;
    return;
  }
  const opt = document.createElement("option");
  opt.value = String(factor);
  opt.textContent = `${Math.round(factor * 100)}%`;
  opt.dataset.customZoom = "1";
  select.append(opt);
  select.value = opt.value;
}

function updateComparisonZoom() {
  const stage = $("comparisonStage");
  const image = stage.firstElementChild;
  if (!image) return;
  const zoom = comparison?.zoomFactor != null ? String(comparison.zoomFactor) : $("comparisonZoom").value;
  const ratio = image.naturalWidth / image.naturalHeight;
  stage.dataset.zoom = zoom;
  stage.style.aspectRatio = ratio;
  stage.style.width = zoom === "fit"
    ? `min(100%, ${image.naturalWidth}px, ${58 * ratio}vh)`
    : `${Math.round(image.naturalWidth * Number(zoom))}px`;
  syncViewportPannable();
}

function updateComparisonView() {
  const stage = $("comparisonStage");
  const view = $("comparisonView");
  stage.dataset.view = view.disabled ? "" : view.value;
  $("comparisonSplit").disabled = stage.dataset.view !== "split";
}

function openComparisonModal(nextState, renderFn) {
  comparison = nextState;
  $("comparisonSplit").value = 50;
  const stage = $("comparisonStage");
  stage.hidden = true;
  stage.style.setProperty("--split", "50%");
  const zoomSelect = $("comparisonZoom");
  zoomSelect.querySelector("[data-custom-zoom]")?.remove();
  zoomSelect.value = "fit";
  $("comparisonMip").value = "0";
  $("comparisonView").value = "split";
  $("textureComparison").showModal();
  renderFn();
}

// Fixed offline captures. Never use the active graphics draft or texture cache.
const TAA_SCENES = [
  { file: "Steppes", frame: 3386, name: "Steppes · Railway" },
  { file: "Formation", frame: 4507, name: "Cliff · Tank formation" },
  /* full gallery */ { file: "Ruins", frame: 19848, name: "Cliff · Ruins" },
  /* full gallery */ { file: "Cliff", frame: 19932, name: "Cliff · Village" },
];

const SSR_SCENES = [
  { file: "Island21986", frame: 21986, name: "Island · Tree reflections in shallow water", finalFrame: true },
  { file: "Bridge16499", frame: 16499, name: "Bridge · Truss in the water, left edge" },
  /* full gallery */ { file: "Reeds6698", frame: 6698, name: "Shoreline · Reeds and trees" },
  /* full gallery */ { file: "TankFire6339", frame: 6339, name: "Tank firing near water, left edge" },
  /* full gallery */ { file: "Shots12152", frame: 12152, name: "Water · Shots and right edge" },
  /* full gallery */ { file: "UnderBridge17303", frame: 17303, name: "Under the bridge · Deck mirror" },
];

const SSR_V31_SCENES = [
  { file: "LiveOaks7638", frame: 7638, name: "Live Oaks · Bridge and shoreline" },
  { file: "LiveOaks14189", frame: 14189, name: "Live Oaks · Buildings across the water" },
];

function setComparisonLabels(mode) {
  const taa = mode === "taa";
  const ssr = mode === "ssr";
  $("comparisonTaaLabel").hidden = !taa;
  $("comparisonSsrLabel").hidden = !ssr;
  $("comparisonSsrSourceLabel").hidden = !ssr || $("comparisonSsr").value === "v31";
  $("comparisonMipLabel").hidden = taa || ssr;

  let left = "Original";
  let right = "Sharper";
  if (taa) {
    const taaMode = $("comparisonTaa").value;
    if (taaMode === "v4a") {
      left = "Stock TSSAA";
      right = "V4 Neon · 7/10";
    } else if (taaMode === "v3_v4a") {
      left = "V3 · 7/10";
      right = "V4 Neon · 7/10";
    } else if (taaMode === "quality") {
      left = "V3 · 7/10";
      right = "V4 Quality · 7/10";
    } else {
      left = "Stock TSSAA";
      right = "V3 · 7/10";
    }
  } else if (ssr) {
    const ssrMode = $("comparisonSsr").value;
    left = ssrMode === "gim" ? "Extended SSR" : "Stock SSR shader";
    right = ssrMode === "v31" ? "SSR v3.1" : "SSR v2.7";
  }
  $("comparisonStage").dataset.left = left;
  $("comparisonStage").dataset.right = right;
  $("comparisonLeft").textContent = left;
  $("comparisonRight").textContent = right;
  const options = $("comparisonView").options;
  options[1].textContent = left;
  options[2].textContent = right;
}

async function renderSsrComparison(scene) {
  const ui = prepareComparisonRender(scene.name, "Loading SSR preview…");
  const url = "/static/ssr/" + scene.file;
  const mode = $("comparisonSsr").value;
  const current = mode === "v31";
  const layer = current || $("comparisonSsrSource").value === "layer";
  const suffix = layer ? "-SSR.webp" : ".webp";
  const leftFile = (mode === "gim" ? "-GIM" : "-Stock") + suffix;
  const rightFile = (current ? "-V31" : "-V2") + suffix;
  const { left, right } = ui.stage.dataset;
  const [before, after] = await Promise.allSettled([
    loadTextureImage(url + leftFile, left, ui.signal),
    loadTextureImage(url + rightFile, right, ui.signal),
  ]);
  if (ui.signal.aborted || !$("textureComparison").open) return;
  const messages = [];
  if (!before.value) messages.push(left + " preview unavailable.");
  if (!after.value) messages.push(right + " preview unavailable.");
  finalizeComparisonImages(ui, before.value, left, after.value, right, messages);
  const source = layer
    ? "Water SSR on gray · " + (scene.finalFrame || scene.frame === 17303 ? "Single frame with empty SSR history" : "8 frames with separate SSR histories")
    : (scene.finalFrame ? "Frame replay" : "Water composite") + " · Includes history from a modded capture";
  ui.details.textContent = "Frame " + scene.frame + " · " + (current
    ? "Offline water SSR comparison · Separate reflection histories with captured prior scene color"
    : source);
}

async function renderTaaComparison(scene) {
  const ui = prepareComparisonRender(scene.name, "Loading TAA preview…");
  const url = "/static/taa/" + scene.file;
  // Both pairs use the same captured game grading pass and share the V3 reference.
  const taaMode = $("comparisonTaa").value;
  const [leftFile, rightFile] = taaMode === "v4a"
    ? ["-Stock.webp", "-V4A-7.webp"]
    : taaMode === "v3_v4a"
      ? ["-V3-7.webp", "-V4A-7.webp"]
      : taaMode === "quality"
        ? ["-V3-7.webp", "-V4-7.webp"]
        : ["-Stock.webp", "-V3-7.webp"];
  const { left, right } = ui.stage.dataset;
  const [before, after] = await Promise.allSettled([
    loadTextureImage(url + leftFile, left, ui.signal),
    loadTextureImage(url + rightFile, right, ui.signal),
  ]);
  if (ui.signal.aborted || !$("textureComparison").open) return;
  const messages = [];
  if (!before.value) messages.push(left + " preview unavailable.");
  if (!after.value) messages.push(right + " preview unavailable.");
  finalizeComparisonImages(ui, before.value, left, after.value, right, messages);
  const note = taaMode === "stock" ? "Offline preview · Game color grading" : "Experimental still · Game color grading";
  ui.details.textContent = note + " · Frame " + scene.frame + " · 2560 × 1369 · " + ui.details.textContent;
}

export function openTextureComparison(textures, index) {
  setComparisonLabels("texture");
  openComparisonModal({ textures, index, pan: [0, 0] }, renderTextureComparison);
}

function navigateComparison(offset) {
  if (!comparison?.textures) return;
  const index = comparison.index + offset;
  if (index < 0 || index >= comparison.textures.length) return;
  comparison.index = index;
  renderTextureComparison();
}

function prepareComparisonRender(titleText, statusText) {
  comparison.controller?.abort();
  comparison.controller = new AbortController();
  const viewport = $("comparisonViewport");
  const stage = $("comparisonStage");
  const zoom = $("comparisonZoom");
  const view = $("comparisonView");
  const status = $("comparisonStatus");
  const details = $("comparisonDetails");
  if (!stage.hidden) comparison.pan = [viewport.scrollLeft, viewport.scrollTop];
  $("comparisonTitle").textContent = titleText;
  details.textContent = "";
  status.textContent = statusText;
  status.ariaBusy = "true";
  status.hidden = false;
  stage.hidden = true;
  stage.replaceChildren();
  zoom.disabled = true;
  view.disabled = true;
  updateComparisonView();
  return { signal: comparison.controller.signal, viewport, stage, zoom, view, status, details };
}

function finalizeComparisonImages({ viewport, stage, zoom, view, status, details }, leftImg, leftLabelText, rightImg, rightLabelText, messages) {
  const labels = [];
  if (rightImg) {
    rightImg.className = "comparison-upscaled";
    stage.append(rightImg);
    labels.push(rightLabelText);
  }
  if (leftImg) {
    leftImg.className = "comparison-vanilla";
    stage.append(leftImg);
    labels.unshift(leftLabelText);
  }
  if (leftImg && rightImg) {
    const handle = document.createElement("div");
    handle.className = "comparison-handle";
    handle.setAttribute("aria-hidden", "true");
    stage.append(handle);
  }
  details.textContent = labels.join("  |  ");
  status.textContent = messages.join(" ");
  status.ariaBusy = "false";
  status.hidden = messages.length === 0;
  view.disabled = !leftImg || !rightImg;
  zoom.disabled = !leftImg && !rightImg;
  stage.hidden = zoom.disabled;
  updateComparisonView();
  updateComparisonZoom();
  viewport.scrollTo(...comparison.pan);
}

async function renderTextureComparison() {
  const { textures, index } = comparison;
  const tex = textures[index];
  const prevBtn = $("comparisonPrevious");
  const nextBtn = $("comparisonNext");
  const wasPrevFocused = document.activeElement === prevBtn;
  const wasNextFocused = document.activeElement === nextBtn;
  prevBtn.hidden = false;
  nextBtn.hidden = false;
  prevBtn.disabled = index === 0;
  nextBtn.disabled = index === textures.length - 1;
  if (wasPrevFocused && prevBtn.disabled) (!nextBtn.disabled ? nextBtn : $("comparisonView"))?.focus?.();
  else if (wasNextFocused && nextBtn.disabled) (!prevBtn.disabled ? prevBtn : $("comparisonView"))?.focus?.();
  $("comparisonPosition").textContent = `${index + 1} / ${textures.length}`;
  if (comparison.taa) return renderTaaComparison(tex);
  if (comparison.ssr) return renderSsrComparison(tex);
  const ui = prepareComparisonRender(tex.name, "Loading full-resolution textures…");
  const { signal } = ui;

  const mipSelect = $("comparisonMip");
  mipSelect.disabled = !tex.built;
  if (!tex.built) mipSelect.value = "0";
  const mip = Number(mipSelect.value);
  const imageUrl = (variant) => {
    const params = new URLSearchParams({ entry: tex.entry, variant });
    if (mip && variant === "built") params.set("mip", String(mip));
    if (tex.pkg) params.set("pkg", tex.pkg);
    if (tex.attachment) params.set("attachment", tex.attachment);
    return `/api/texture-image?${params}`;
  };
  const loadUpscaled = async () => {
    if (tex.built) {
      try {
        const image = await loadTextureImage(imageUrl("built"), "Built sharper texture", signal);
        return { image, source: "local build" };
      } catch (err) {
        if (signal.aborted || mip || !tex.cache_file) throw err;
      }
    }
    if (!tex.cache_file) return null;
    const url = `/api/preview?${new URLSearchParams({
      file: tex.cache_file,
      full: "1",
      ...(tex.entry ? { entry: tex.entry } : {}),
      ...(tex.attachment ? { scope: "attachments" } : {}),
    })}`;
    const image = await loadTextureImage(url, "Finished sharper texture", signal);
    return { image, source: "upscaling cache" };
  };
  const [vanilla, upscaled] = await Promise.allSettled([
    loadTextureImage(imageUrl("vanilla"), "Original texture", signal),
    loadUpscaled(),
  ]);
  if (signal.aborted || !$("textureComparison").open) return;
  const original = vanilla.value;
  const result = upscaled.value;
  const dimensions = (image) => `${image.naturalWidth}×${image.naturalHeight}`;
  const messages = [];
  if (!result) {
    messages.push(upscaled.status === "rejected"
      ? (mip ? "This built mip is unavailable. Select Full or a larger level." : "The sharper image couldn't be loaded.")
      : "There's no sharper image yet. Build this texture to compare it.");
  }
  if (!original) {
    messages.push("The original image couldn't be loaded.");
  }
  const meta = [tex.pkg, tex.category_label, tex.fourcc].filter(Boolean).join(" · ");
  finalizeComparisonImages(
    ui,
    original,
    original ? `Original ${dimensions(original)} · ${meta}` : "",
    result?.image || null,
    result ? `Sharper ${dimensions(result.image)} · ${result.source}` : "",
    messages,
  );
}

export function bindComparisonDialog() {
  $("compareTaa").addEventListener("click", () => {
    $("comparisonTaa").value = "v4a";
    setComparisonLabels("taa");
    openComparisonModal({ taa: true, textures: TAA_SCENES, index: 0, pan: [0, 0] }, renderTextureComparison);
  });
  $("comparisonTaa").addEventListener("change", () => {
    if (!comparison?.taa) return;
    setComparisonLabels("taa");
    renderTextureComparison();
  });
  $("compareSsr").addEventListener("click", () => {
    $("comparisonSsr").value = "v31";
    $("comparisonSsrSource").value = "layer";
    setComparisonLabels("ssr");
    openComparisonModal({ ssr: true, textures: SSR_V31_SCENES, index: 0, pan: [0, 0] }, renderTextureComparison);
  });
  $("comparisonSsrSource").addEventListener("change", () => {
    if (comparison?.ssr) renderTextureComparison();
  });
  $("comparisonSsr").addEventListener("change", () => {
    if (!comparison?.ssr) return;
    comparison.textures = $("comparisonSsr").value === "v31" ? SSR_V31_SCENES : SSR_SCENES;
    comparison.index = 0;
    setComparisonLabels("ssr");
    renderTextureComparison();
  });
  $("comparisonMip").addEventListener("change", renderTextureComparison);
  $("comparisonSplit").addEventListener("input", (e) => {
    $("comparisonStage").style.setProperty("--split", `${e.target.value}%`);
  });
  $("comparisonZoom").addEventListener("change", (e) => {
    if (comparison) comparison.zoomFactor = null;
    if (!e.target.selectedOptions[0]?.dataset.customZoom) {
      e.target.querySelector("[data-custom-zoom]")?.remove();
    }
    updateComparisonZoom();
  });
  $("comparisonView").addEventListener("change", updateComparisonView);
  $("comparisonPrevious").addEventListener("click", () => navigateComparison(-1));
  $("comparisonNext").addEventListener("click", () => navigateComparison(1));

  const viewport = $("comparisonViewport");
  const applyZoomFactor = (next, anchor = null) => {
    const stage = $("comparisonStage");
    const image = stage.firstElementChild;
    if ($("comparisonZoom").disabled || !image || stage.hidden) return;
    const prevW = stage.clientWidth || image.naturalWidth;
    const prevH = stage.clientHeight || image.naturalHeight;
    const clamped = Math.min(8, Math.max(0.25, next));
    if (comparison) comparison.zoomFactor = clamped;
    syncZoomSelect(clamped);
    updateComparisonZoom();
    if (anchor) {
      const newW = stage.clientWidth || prevW;
      const newH = stage.clientHeight || prevH;
      viewport.scrollTo(Math.max(0, anchor.relX * newW - anchor.mx), Math.max(0, anchor.relY * newH - anchor.my));
    }
    syncViewportPannable();
  };

  viewport.addEventListener("wheel", (e) => {
    const stage = $("comparisonStage");
    const image = stage.firstElementChild;
    if ($("comparisonZoom").disabled || !image || stage.hidden) return;
    e.preventDefault();
    const prevW = stage.clientWidth || image.naturalWidth;
    const prevH = stage.clientHeight || image.naturalHeight;
    const rect = viewport.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const anchor = {
      mx,
      my,
      relX: prevW > 0 ? (viewport.scrollLeft + mx) / prevW : 0.5,
      relY: prevH > 0 ? (viewport.scrollTop + my) / prevH : 0.5,
    };
    const cur = getCurrentZoomFactor(stage, image);
    applyZoomFactor(cur * (e.deltaY < 0 ? 1.25 : 0.8), anchor);
  }, { passive: false });

  let drag = null;
  viewport.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || $("comparisonStage").hidden) return;
    if (e.target.closest(".comparison-handle")) {
      drag = { mode: "split", pointerId: e.pointerId };
      viewport.setPointerCapture?.(e.pointerId);
      e.preventDefault();
      return;
    }
    if (viewport.scrollWidth > viewport.clientWidth + 1 || viewport.scrollHeight > viewport.clientHeight + 1) {
      drag = {
        mode: "pan",
        pointerId: e.pointerId,
        startX: e.clientX,
        startY: e.clientY,
        scrollLeft: viewport.scrollLeft,
        scrollTop: viewport.scrollTop,
      };
      viewport.classList.add("is-panning");
      viewport.setPointerCapture?.(e.pointerId);
      e.preventDefault();
    }
  });
  viewport.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.pointerId) return;
    if (drag.mode === "split") {
      const stage = $("comparisonStage");
      const rect = stage.getBoundingClientRect();
      if (rect.width <= 0) return;
      const pct = Math.min(100, Math.max(0, ((e.clientX - rect.left) / rect.width) * 100));
      stage.style.setProperty("--split", `${pct.toFixed(2)}%`);
      $("comparisonSplit").value = String(Math.round(pct));
    } else if (drag.mode === "pan") {
      viewport.scrollLeft = drag.scrollLeft - (e.clientX - drag.startX);
      viewport.scrollTop = drag.scrollTop - (e.clientY - drag.startY);
    }
  });
  const endDrag = (e) => {
    if (!drag || e.pointerId !== drag.pointerId) return;
    viewport.classList.remove("is-panning");
    if (viewport.hasPointerCapture?.(e.pointerId)) viewport.releasePointerCapture(e.pointerId);
    drag = null;
  };
  viewport.addEventListener("pointerup", endDrag);
  viewport.addEventListener("pointercancel", endDrag);

  const comparisonDialog = $("textureComparison");
  document.addEventListener("keydown", (e) => {
    if (!comparisonDialog.open || e.altKey || e.ctrlKey || e.metaKey) return;
    const active = document.activeElement;
    if (active && (["INPUT", "SELECT", "TEXTAREA"].includes(active.tagName) || active.isContentEditable)) return;
    if (e.key === "[" || e.key === "]") {
      e.preventDefault();
      navigateComparison(e.key === "[" ? -1 : 1);
    } else if (!e.repeat && e.key.toLowerCase() === "v") {
      const view = $("comparisonView");
      if (view.disabled) return;
      e.preventDefault();
      view.value = VIEW_ORDER[(VIEW_ORDER.indexOf(view.value) + 1) % VIEW_ORDER.length];
      updateComparisonView();
    } else if (active === viewport && ["+", "=", "-", "0"].includes(e.key)) {
      const stage = $("comparisonStage");
      const image = stage.firstElementChild;
      if ($("comparisonZoom").disabled || !image || stage.hidden) return;
      e.preventDefault();
      if (e.key === "0") {
        if (comparison) comparison.zoomFactor = null;
        const zoomSelect = $("comparisonZoom");
        zoomSelect.querySelector("[data-custom-zoom]")?.remove();
        zoomSelect.value = "fit";
        updateComparisonZoom();
      } else {
        const cur = getCurrentZoomFactor(stage, image);
        applyZoomFactor(cur * (e.key === "-" ? 0.8 : 1.25));
      }
    }
  });
  comparisonDialog.addEventListener("close", () => {
    if (comparisonDialog.open) return;
    comparison?.controller?.abort();
    comparison = undefined;
    drag = null;
    viewport.classList.remove("is-panning", "is-pannable");
    $("comparisonZoom").querySelector("[data-custom-zoom]")?.remove();
    $("comparisonStage").replaceChildren();
  });
}
