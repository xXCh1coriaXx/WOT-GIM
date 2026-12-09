const $ = (id) => document.getElementById(id);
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

function updateComparisonZoom() {
  const stage = $("comparisonStage");
  const image = stage.firstElementChild;
  if (!image) return;
  const zoom = $("comparisonZoom").value;
  const ratio = image.naturalWidth / image.naturalHeight;
  stage.dataset.zoom = zoom;
  stage.style.aspectRatio = ratio;
  stage.style.width = zoom === "fit"
    ? `min(100%, ${image.naturalWidth}px, ${58 * ratio}vh)`
    : `${image.naturalWidth * Number(zoom)}px`;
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
  $("comparisonZoom").value = "fit";
  $("comparisonView").value = "split";
  $("textureComparison").showModal();
  renderFn();
}

export function openTextureComparison(textures, index) {
  openComparisonModal({ textures, index, pan: [0, 0] }, renderTextureComparison);
}

export function openImagePairComparison({ title, leftUrl, leftLabel, rightUrl, rightLabel }) {
  openComparisonModal({ mode: "pair", pair: { title, leftUrl, leftLabel, rightUrl, rightLabel }, pan: [0, 0] }, renderImagePairComparison);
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
    stage.append(rightImg);
    labels.push(rightLabelText);
  }
  if (leftImg) {
    leftImg.className = "comparison-vanilla";
    stage.append(leftImg);
    labels.unshift(leftLabelText);
  }
  details.textContent = labels.join("  |  ");
  status.textContent = messages.join(" ");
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
  prevBtn.hidden = false;
  nextBtn.hidden = false;
  prevBtn.disabled = index === 0;
  nextBtn.disabled = index === textures.length - 1;
  $("comparisonPosition").textContent = `${index + 1} / ${textures.length}`;
  const ui = prepareComparisonRender(tex.name, "Loading full-resolution textures…");
  const { signal } = ui;

  const imageUrl = (variant) => {
    const params = new URLSearchParams({ entry: tex.entry, variant, pkg: tex.pkg });
    if (tex.attachment) params.set("attachment", tex.attachment);
    return `/api/texture-image?${params}`;
  };
  const loadUpscaled = async () => {
    if (tex.built) {
      try {
        const image = await loadTextureImage(imageUrl("built"), "Built upscaled texture", signal);
        return { image, source: "local build" };
      } catch (err) {
        if (signal.aborted || !tex.cache_file) throw err;
      }
    }
    if (!tex.cache_file) return null;
    const url = `/api/preview?${new URLSearchParams({
      file: tex.cache_file,
      full: "1",
      ...(tex.attachment ? { scope: "attachments" } : {}),
    })}`;
    const image = await loadTextureImage(url, "Cached upscaled texture", signal);
    return { image, source: "upscaling cache" };
  };
  const [vanilla, upscaled] = await Promise.allSettled([
    loadTextureImage(imageUrl("vanilla"), "Vanilla texture", signal),
    loadUpscaled(),
  ]);
  if (signal.aborted || !$("textureComparison").open) return;
  const original = vanilla.value;
  const result = upscaled.value;
  const dimensions = (image) => `${image.naturalWidth}×${image.naturalHeight}`;
  const messages = [];
  if (!result) {
    messages.push(upscaled.status === "rejected"
      ? "The upscaled image could not be loaded."
      : "No upscaled image is available. Include this texture in a build to compare it.");
  }
  if (!original) {
    messages.push("The vanilla image could not be loaded.");
  }
  const meta = [tex.pkg, tex.category_label, tex.fourcc].filter(Boolean).join(" · ");
  finalizeComparisonImages(
    ui,
    original,
    original ? `Vanilla ${dimensions(original)} · ${meta}` : "",
    result?.image || null,
    result ? `Upscaled ${dimensions(result.image)} · ${result.source}` : "",
    messages,
  );
}

async function renderImagePairComparison() {
  const { title, leftUrl, leftLabel, rightUrl, rightLabel } = comparison.pair;
  const prevBtn = $("comparisonPrevious");
  const nextBtn = $("comparisonNext");
  prevBtn.hidden = true;
  prevBtn.disabled = true;
  nextBtn.hidden = true;
  nextBtn.disabled = true;
  $("comparisonPosition").textContent = "A vs B";
  const ui = prepareComparisonRender(title || "A vs B Comparison", "Loading capture images…");
  const { signal } = ui;

  const [leftRes, rightRes] = await Promise.allSettled([
    loadTextureImage(leftUrl, leftLabel || "Capture A", signal),
    loadTextureImage(rightUrl, rightLabel || "Capture B", signal),
  ]);
  if (signal.aborted || !$("textureComparison").open) return;
  const leftImg = leftRes.status === "fulfilled" ? leftRes.value : null;
  const rightImg = rightRes.status === "fulfilled" ? rightRes.value : null;
  const dimensions = (image) => `${image.naturalWidth}×${image.naturalHeight}`;
  const messages = [];
  if (!leftImg) messages.push(`Could not load ${leftLabel || "left image"}.`);
  if (!rightImg) messages.push(`Could not load ${rightLabel || "right image"}.`);
  finalizeComparisonImages(
    ui,
    leftImg,
    leftImg ? `${leftLabel || "A"} (${dimensions(leftImg)})` : "",
    rightImg,
    rightImg ? `${rightLabel || "B"} (${dimensions(rightImg)})` : "",
    messages,
  );
}

export function bindComparisonDialog() {
  $("comparisonSplit").addEventListener("input", (e) => {
    $("comparisonStage").style.setProperty("--split", `${e.target.value}%`);
  });
  $("comparisonZoom").addEventListener("change", updateComparisonZoom);
  $("comparisonView").addEventListener("change", updateComparisonView);
  $("comparisonPrevious").addEventListener("click", () => navigateComparison(-1));
  $("comparisonNext").addEventListener("click", () => navigateComparison(1));
  const comparisonDialog = $("textureComparison");
  document.addEventListener("keydown", (e) => {
    if (!comparisonDialog.open || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === "[" || e.key === "]") {
      e.preventDefault();
      navigateComparison(e.key === "[" ? -1 : 1);
    } else if (!e.repeat && e.key.toLowerCase() === "v") {
      const view = $("comparisonView");
      if (view.disabled) return;
      e.preventDefault();
      view.value = view.value === "vanilla" ? "upscaled" : "vanilla";
      updateComparisonView();
    }
  });
  comparisonDialog.addEventListener("close", () => {
    if (comparisonDialog.open) return;
    comparison?.controller?.abort();
    comparison = undefined;
    $("comparisonStage").replaceChildren();
  });

}

if (typeof window !== "undefined") {
  Object.assign(window, { openTextureComparison, openImagePairComparison, bindComparisonDialog });
}
