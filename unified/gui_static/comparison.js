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

export function openTextureComparison(textures, index) {
  const dialog = $("textureComparison");
  comparison = { textures, index, pan: [0, 0] };
  $("comparisonSplit").value = 50;
  const stage = $("comparisonStage");
  stage.hidden = true;
  stage.style.setProperty("--split", "50%");
  $("comparisonZoom").value = "fit";
  $("comparisonView").value = "split";
  dialog.showModal();
  renderTextureComparison();
}

function navigateComparison(offset) {
  const index = comparison.index + offset;
  if (index < 0 || index >= comparison.textures.length) return;
  comparison.index = index;
  renderTextureComparison();
}

async function renderTextureComparison() {
  const { textures, index } = comparison;
  const tex = textures[index];
  comparison.controller?.abort();
  comparison.controller = new AbortController();
  const { signal } = comparison.controller;
  const viewport = $("comparisonViewport");
  const stage = $("comparisonStage");
  const zoom = $("comparisonZoom");
  const view = $("comparisonView");
  const status = $("comparisonStatus");
  const details = $("comparisonDetails");
  if (!stage.hidden) comparison.pan = [viewport.scrollLeft, viewport.scrollTop];
  $("comparisonPrevious").disabled = index === 0;
  $("comparisonNext").disabled = index === textures.length - 1;
  $("comparisonPosition").textContent = `${index + 1} / ${textures.length}`;
  $("comparisonTitle").textContent = tex.name;
  details.textContent = "";
  status.textContent = "Loading full-resolution textures…";
  status.hidden = false;
  stage.hidden = true;
  stage.replaceChildren();
  zoom.disabled = true;
  view.disabled = true;
  updateComparisonView();

  const imageUrl = (variant) => {
    const params = new URLSearchParams({ entry: tex.entry, variant, pkg: tex.pkg });
    if (tex.map) params.set("map", tex.map);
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
    const previewParams = new URLSearchParams({ file: tex.cache_file, full: "1" });
    if (tex.map) previewParams.set("scope", "maps");
    const url = `/api/preview?${previewParams}`;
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
  const labels = [];
  const messages = [];
  if (result) {
    stage.append(result.image);
    labels.push(`Upscaled ${dimensions(result.image)} · ${result.source}`);
  } else {
    messages.push(upscaled.status === "rejected"
      ? "The upscaled image could not be loaded."
      : tex.map ? "No built or cached upscale is available for this texture yet."
        : "No upscaled image is available. Include this texture in a build to compare it.");
  }
  if (original) {
    original.className = "comparison-vanilla";
    stage.append(original);
    const meta = [tex.pkg, tex.category_label, tex.fourcc].filter(Boolean).join(" · ");
    labels.unshift(`Vanilla ${dimensions(original)} · ${meta}`);
  } else {
    messages.push("The vanilla image could not be loaded.");
  }
  details.textContent = labels.join("  |  ");
  status.textContent = messages.join(" ");
  status.hidden = messages.length === 0;
  view.disabled = !original || !result;
  zoom.disabled = !original && !result;
  stage.hidden = zoom.disabled;
  updateComparisonView();
  updateComparisonZoom();
  viewport.scrollTo(...comparison.pan);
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
    comparison.controller.abort();
    comparison = undefined;
    $("comparisonStage").replaceChildren();
  });

}
