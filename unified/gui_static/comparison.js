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

// Reduced copy for Fit view. Remembers the texture's real size and where to get full detail.
async function loadFittedImage(url, alt, signal) {
  const response = await fetch(`${url}&fit=1`, { signal });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const blobUrl = URL.createObjectURL(await response.blob());
  try {
    const image = await loadTextureImage(blobUrl, alt, signal);
    const [width, height] = (response.headers.get("X-Full-Size") || "").split("x").map(Number);
    if (width > image.naturalWidth || height > image.naturalHeight) {
      Object.assign(image, { fullWidth: width, fullHeight: height, fullUrl: url });
    }
    return image;
  } finally {
    URL.revokeObjectURL(blobUrl);
  }
}

const fullSize = (image) => [image.fullWidth || image.naturalWidth, image.fullHeight || image.naturalHeight];

function showDetails(note = "") {
  $("comparisonDetails").textContent = [comparison.details, note].filter(Boolean).join("  |  ");
}

// The reduced picture stays up until the real pixels are decoded.
async function loadFullDetail(images) {
  const { signal } = comparison.controller;
  const urls = images.map((image) => image.fullUrl);
  images.forEach((image) => { image.fullUrl = ""; });
  showDetails("Loading full detail…");
  const loads = await Promise.allSettled(images.map(async (image, i) => {
    const full = await loadTextureImage(urls[i], image.alt, signal);
    if (signal.aborted) return;
    full.className = image.className;
    image.replaceWith(full);
  }));
  if (signal.aborted) return;
  // The next zoom or resize tries again.
  loads.forEach((load, i) => { if (load.status === "rejected") images[i].fullUrl = urls[i]; });
  showDetails(loads.some((load) => load.status === "rejected") ? "Full detail couldn't be loaded" : "");
}

function syncDetail(stage) {
  const pixels = stage.clientWidth * (window.devicePixelRatio || 1);
  const blurry = [...stage.children].filter((image) => image.fullUrl && pixels > image.naturalWidth);
  if (blurry.length) loadFullDetail(blurry);
}

// Runs fn at most once per frame, with the latest value.
function perFrame(fn) {
  let queued = false;
  let latest;
  return (value) => {
    latest = value;
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      fn(latest);
    });
  };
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
  if (stage.clientWidth > 0 && image.naturalWidth > 0) return stage.clientWidth / fullSize(image)[0];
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
  const [width, height] = fullSize(image);
  const ratio = width / height;
  if (!width || !height || !Number.isFinite(ratio) || ratio <= 0) return;
  stage.dataset.zoom = zoom;
  stage.style.aspectRatio = ratio;
  stage.style.width = zoom === "fit"
    ? `min(100%, ${width}px, ${58 * ratio}vh)`
    : `${Math.round(width * Number(zoom))}px`;
  syncViewportPannable();
  syncDetail(stage);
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

// Fixed captures. Never use the active graphics draft or texture cache.
const GALLERIES = {
  shadows: {
    button: "compareShadows",
    labels: ["Stock", "WoT G.I.M"],
    files: ["Stock", "New"],
    scenes: [
      { file: "Steppes", name: "Steppes · Tanks at the start of a battle", note: "Same replay moment on a clean game and with the mod · Look at the thin gun shadow beside the wheeled tank" },
      { file: "SteppesClose", name: "Steppes · Wheeled tank, close up", note: "The same picture, enlarged 2×" },
    ],
  },
  ssr: {
    button: "compareSsr",
    labels: ["Stock", "Better reflections + water"],
    files: ["Stock", "New"],
    scenes: [
      { file: "CliffWater", name: "Cliff · Waves, foam and rocky shore", note: "Frame 4377 · Water" },
      { file: "SereneCoast", name: "Serene Coast · Lake reflecting clouds and trees", note: "Frame 2521, cropped · Water" },
    ],
    note: "Captured frame, all three reflection options on. Sharper foam textures are not shown.",
  },
  // What the app installs (V8), sharpness 0. The 7th of 8 captured frames in a row.
  taa: {
    button: "compareTaa",
    labels: ["Stock TSSAA", "TAA V8"],
    files: ["Stock", "V8"],
    scenes: [
      { file: "Cliff", name: "Cliff · Rocks and ruins, camera moving", note: "Frame 12409" },
      { file: "Swamp", name: "Swamp · Trees against the sky, camera moving", note: "Frame 28511" },
      { file: "Glacier", name: "Glacier · Tank on ice, camera still", note: "Frame 13081" },
    ],
    note: "Offline preview · Game color grading · V8 sharpness 0",
  },
  wet: {
    button: "compareWet",
    labels: ["Stock", "Realistic wet tanks"],
    files: ["Stock", "New"],
    scenes: [{ file: "Lake", name: "Tank just out of the water", note: "Captured frame" }],
    note: "Game color grading, no anti-aliasing",
  },
  wakes: {
    button: "compareWakes",
    labels: ["Water option only", "New wake and foam"],
    files: ["Off", "On"],
    scenes: [{ file: "River", name: "Tank driving through a river", note: "Captured frame" }],
    note: "Game color grading, no anti-aliasing",
  },
  mud: {
    button: "compareMud",
    labels: ["Stock", "3D mud and snow"],
    files: ["Stock", "New"],
    scenes: [
      { file: "Field", name: "Plowed field · Mud", note: "Captured frame, heavy amount set by hand, enlarged" },
      { file: "Ice", name: "Frozen coast · Snow mixed with dirt", note: "Captured frame, heavy amount set by hand, enlarged" },
    ],
    note: "Offline preview · Colors differ slightly from the game",
  },
  blur: {
    button: "compareBlur",
    labels: ["Blur off", "Blur on"],
    files: ["Stock", "New"],
    scenes: [
      { file: "Side", name: "Lost City · Tank at 50 km/h, from the side" },
      { file: "Rear", name: "Lost City · Tank at 50 km/h, from behind" },
    ],
    note: "Replay, 3D mud on, strength 5",
  },
};

function setComparisonLabels(left, right, showMip) {
  $("comparisonMipLabel").hidden = !showMip;
  $("comparisonStage").dataset.left = left;
  $("comparisonStage").dataset.right = right;
  $("comparisonLeft").textContent = left;
  $("comparisonRight").textContent = right;
  const options = $("comparisonView").options;
  options[1].textContent = left;
  options[2].textContent = right;
}

async function renderGalleryComparison(key, scene) {
  const { labels: [left, right], files, note } = GALLERIES[key];
  const ui = prepareComparisonRender(scene.name, "Loading preview…");
  const load = (file, label) => loadTextureImage(`/static/${key}/${scene.file}-${file}.webp`, label, ui.signal);
  const [before, after] = await Promise.allSettled([load(files[0], left), load(files[1], right)]);
  if (ui.signal.aborted || !$("textureComparison").open) return;
  const messages = [];
  if (!before.value) messages.push(left + " preview unavailable.");
  if (!after.value) messages.push(right + " preview unavailable.");
  finalizeComparisonImages(ui, before.value, left, after.value, right, messages);
  ui.details.textContent = [scene.note, note].filter(Boolean).join(" · ");
}

export function openTextureComparison(textures, index) {
  setComparisonLabels("Original", "Sharper", true);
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
  comparison.details = labels.join("  |  ");
  showDetails();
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
  if (comparison.gallery) return renderGalleryComparison(comparison.gallery, tex);
  const ui = prepareComparisonRender(tex.name, "Loading textures…");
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
        const image = await loadFittedImage(imageUrl("built"), "Built sharper texture", signal);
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
    const image = await loadFittedImage(url, "Finished sharper texture", signal);
    return { image, source: "upscaling cache" };
  };
  const [vanilla, upscaled] = await Promise.allSettled([
    loadFittedImage(imageUrl("vanilla"), "Original texture", signal),
    loadUpscaled(),
  ]);
  if (signal.aborted || !$("textureComparison").open) return;
  const original = vanilla.value;
  const result = upscaled.value;
  const dimensions = (image) => fullSize(image).join("×");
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
  for (const [gallery, { button, labels, scenes }] of Object.entries(GALLERIES)) {
    $(button).addEventListener("click", () => {
      setComparisonLabels(...labels, false);
      openComparisonModal({ gallery, textures: scenes, index: 0, pan: [0, 0] }, renderTextureComparison);
    });
  }
  $("comparisonMip").addEventListener("change", renderTextureComparison);
  const setSplit = perFrame((pct) => $("comparisonStage").style.setProperty("--split", `${pct}%`));
  $("comparisonSplit").addEventListener("input", (e) => setSplit(e.target.value));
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

  // Fullscreen, or a window resize can enlarge the picture past its reduced copy.
  new ResizeObserver(() => syncDetail($("comparisonStage"))).observe($("comparisonStage"));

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

  let wheelFactor = 1;
  const wheelZoom = perFrame((e) => {
    const factor = wheelFactor;
    wheelFactor = 1;
    const stage = $("comparisonStage");
    const image = stage.firstElementChild;
    if (!image || stage.hidden) return;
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
    applyZoomFactor(getCurrentZoomFactor(stage, image) * factor, anchor);
  });
  viewport.addEventListener("wheel", (e) => {
    if ($("comparisonZoom").disabled || $("comparisonStage").hidden) return;
    e.preventDefault();
    wheelFactor *= e.deltaY < 0 ? 1.25 : 0.8;
    wheelZoom(e);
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
  const moveDrag = perFrame(({ drag, e }) => {
    if (drag.mode === "split") {
      const stage = $("comparisonStage");
      const rect = stage.getBoundingClientRect();
      if (rect.width <= 0) return;
      const pct = Math.min(100, Math.max(0, ((e.clientX - rect.left) / rect.width) * 100));
      stage.style.setProperty("--split", `${pct.toFixed(2)}%`);
      $("comparisonSplit").value = String(Math.round(pct));
    } else {
      viewport.scrollTo(drag.scrollLeft - (e.clientX - drag.startX), drag.scrollTop - (e.clientY - drag.startY));
    }
  });
  viewport.addEventListener("pointermove", (e) => {
    if (drag && e.pointerId === drag.pointerId) moveDrag({ drag, e });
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
