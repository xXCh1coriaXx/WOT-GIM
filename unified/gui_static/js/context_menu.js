import { apiFetch } from "./api.js";
import { $, state, toast } from "./state.js";
import { showPage } from "./shell.js";
import { resetShadowOption } from "./shadows.js";
import { isGarageSelected, isGarageSelecting, setGarageSelectMode, toggleGarageSelection } from "./dashboard.js";

const providers = [];
let bound = false;
let lastTrigger = null;

export async function copyText(text, label = "Copied") {
  const value = String(text || "").trim();
  if (!value) {
    toast("Nothing to copy.", "warn");
    return;
  }
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
    } else {
      const ta = document.createElement("textarea");
      ta.value = value;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    toast(label, "ok");
  } catch {
    toast("Could not copy to clipboard.", "err");
  }
}

function shouldAllowNativeMenu(target) {
  if (!target || !(target instanceof Element)) return false;
  if (target.closest("textarea, [contenteditable='true'], [contenteditable='']")) return true;
  const input = target.closest("input");
  if (input && !["checkbox", "radio", "range", "button", "submit", "reset"].includes(input.type)) {
    return true;
  }
  const sel = window.getSelection?.();
  if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return true;
  return false;
}

export function registerContextMenu(selector, builder) {
  providers.push({ selector, builder });
}

export function closeContextMenu({ refocus = false } = {}) {
  const menu = $("contextMenu");
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  menu.replaceChildren();
  if (refocus && lastTrigger && document.contains(lastTrigger) && typeof lastTrigger.focus === "function") {
    lastTrigger.focus({ preventScroll: true });
  }
  lastTrigger = null;
}

function openContextMenu(items, x, y, triggerEl) {
  const menu = $("contextMenu");
  if (!menu || !items.length) return;
  lastTrigger = triggerEl || document.activeElement;
  menu.replaceChildren();

  // Trim leading/trailing/duplicate separators
  const clean = [];
  for (const item of items) {
    if (!item) continue;
    if (item.type === "separator") {
      if (!clean.length || clean[clean.length - 1].type === "separator" || clean[clean.length - 1].header) continue;
    }
    clean.push(item);
  }
  while (clean.length && clean[clean.length - 1].type === "separator") clean.pop();
  if (!clean.length) return;

  for (const item of clean) {
    if (item.header) {
      const h = document.createElement("div");
      h.className = "popup-header";
      h.textContent = item.header;
      menu.appendChild(h);
      continue;
    }
    if (item.type === "separator") {
      const sep = document.createElement("div");
      sep.className = "popup-sep";
      sep.setAttribute("role", "separator");
      menu.appendChild(sep);
      continue;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `popup-item${item.danger ? " popup-item-danger" : ""}`;
    if (item.checked !== undefined) {
      btn.setAttribute("role", "menuitemcheckbox");
      btn.setAttribute("aria-checked", String(Boolean(item.checked)));
    } else {
      btn.setAttribute("role", "menuitem");
    }
    if (item.disabled) btn.disabled = true;

    const left = document.createElement("span");
    left.className = "popup-item-label";
    left.appendChild(document.createTextNode(item.label));
    btn.appendChild(left);

    if (item.checked !== undefined) {
      const mark = document.createElement("span");
      mark.className = "popup-check";
      mark.setAttribute("aria-hidden", "true");
      mark.textContent = item.checked ? "✓" : "";
      btn.appendChild(mark);
    } else if (item.kbd) {
      const kbd = document.createElement("span");
      kbd.className = "popup-kbd";
      kbd.textContent = item.kbd;
      btn.appendChild(kbd);
    }

    btn.addEventListener("click", () => {
      closeContextMenu();
      item.action?.();
    });
    menu.appendChild(btn);
  }

  // Close Tools popup if open
  const toolsMenu = $("toolsMenu");
  if (toolsMenu && !toolsMenu.hidden) {
    toolsMenu.hidden = true;
    $("btnTools")?.setAttribute("aria-expanded", "false");
  }

  menu.hidden = false;
  menu.style.left = "0px";
  menu.style.top = "0px";
  const rect = menu.getBoundingClientRect();
  const pad = 8;
  const clampedX = Math.max(pad, Math.min(x, window.innerWidth - rect.width - pad));
  const clampedY = Math.max(pad, Math.min(y, window.innerHeight - rect.height - pad));
  menu.style.left = `${Math.round(clampedX)}px`;
  menu.style.top = `${Math.round(clampedY)}px`;

  menu.querySelector("[role='menuitem']:not(:disabled), [role='menuitemcheckbox']:not(:disabled)")?.focus({ preventScroll: true });
}

function registerDefaultProviders() {
  // 1. Garage tank card
  registerContextMenu(".vehicle-card", (card) => {
    const openBtn = card.querySelector("[data-tank-key]");
    const key = openBtn?.dataset?.tankKey || "";
    const upscaleInput = card.querySelector("input[data-upscale]");
    const starBtn = card.querySelector(".btn-star");
    const qualityBtn = card.querySelector("button[data-quality]");
    const name = card.querySelector(".tank-card-name")?.textContent?.trim() || "Tank";
    const isFav = starBtn?.getAttribute("aria-pressed") === "true";
    const selected = Boolean(key && isGarageSelecting() && isGarageSelected(key));
    const tankStatus = key ? state.status?.tanks?.[key] : null;
    const isBuilt = Boolean(tankStatus?.built ?? tankStatus?.exists);

    const items = [
      { header: name },
      {
        label: "Open tank details",
        disabled: !openBtn && !key,
        action: () => {
          if (key && isGarageSelecting()) {
            state.catalogReturnTo = "tanks";
            state.activeVehicle = key;
            state.vehicleView = "mine";
            showPage("vehicles", { focusBack: true });
          } else {
            openBtn?.click();
          }
        },
      },
    ];
    if (upscaleInput) {
      items.push({
        label: "Upscale in game",
        checked: upscaleInput.checked,
        disabled: upscaleInput.disabled,
        action: () => {
          upscaleInput.checked = !upscaleInput.checked;
          upscaleInput.dispatchEvent(new Event("change", { bubbles: true }));
        },
      });
    }
    if (starBtn) {
      items.push({
        label: isFav ? "Remove from favorites" : "Add to favorites",
        action: () => starBtn.click(),
      });
    }
    if (qualityBtn) {
      items.push({
        label: "Texture quality…",
        action: () => qualityBtn.click(),
      });
    }
    if (key) {
      items.push({
        label: selected ? "Deselect tank" : "Select tank",
        action: () => {
          if (!isGarageSelecting()) setGarageSelectMode(true);
          toggleGarageSelection(key);
        },
      });
    }
    items.push({ type: "separator" });
    if (key && isBuilt) {
      items.push({
        label: "Rebuild this tank",
        disabled: Boolean(state.jobRunning),
        action: () => document.dispatchEvent(new CustomEvent("gim:rebuild-tank", { detail: { key } })),
      });
    }
    items.push({ label: "Copy tank name", action: () => copyText(name, `Copied “${name}”`) });
    if (key) {
      items.push(
        { type: "separator" },
        {
          label: "Remove tank",
          danger: true,
          action: () => document.dispatchEvent(new CustomEvent("gim:remove-tank", { detail: { key } })),
        },
      );
    }
    return items;
  });

  // 2. Add Tank catalog card
  registerContextMenu("#vehiclesCatalog .tank-card-add", (card) => {
    const nameEl = card.querySelector(".tank-card-name");
    const dataEl = card.querySelector("[data-name]");
    const name = dataEl?.dataset?.name || nameEl?.textContent?.trim() || "Tank";
    const actionBtn = card.querySelector("button.btn-add-catalog:not(:disabled), button[data-open-added-tank]:not(:disabled), button:not(:disabled)");
    const items = [{ header: name }];
    if (actionBtn) {
      items.push({ label: actionBtn.textContent.trim() || "Add tank", action: () => actionBtn.click() });
    }
    items.push({ label: "Copy tank name", action: () => copyText(name, `Copied “${name}”`) });
    return items;
  });

  // 3. Tank Details texture card
  registerContextMenu("#vehTexGrid .catalog-card", (card) => {
    const name = card.querySelector(".catalog-card-name, strong")?.textContent?.trim() || "Texture";
    const compareBtn = card.querySelector("button");
    const items = [{ header: name }];
    if (compareBtn) {
      items.push({ label: compareBtn.getAttribute("aria-label") || "Compare before & after", action: () => compareBtn.click() });
    }
    items.push({ label: "Copy texture name", action: () => copyText(name, `Copied “${name}”`) });
    return items;
  });

  // 4. Graphics option
  registerContextMenu("#panel-shadows .option[data-option]", (option) => {
    const key = option.dataset.option;
    const label = option.querySelector(".option-text strong")?.childNodes?.[0]?.textContent?.trim() || key;
    const sw = option.querySelector('input[type="checkbox"][role="switch"]');
    const resetBtn = option.querySelector("button[data-reset-option]:not([hidden])");
    const compareBtn = option.querySelector("button[id^='compare'], button[data-compare]");
    const group = option.closest(".option-group");

    const items = [{ header: label }];
    if (sw) {
      items.push({
        label: sw.checked ? "Turn off" : "Turn on",
        checked: sw.checked,
        disabled: sw.disabled,
        action: () => {
          sw.checked = !sw.checked;
          sw.dispatchEvent(new Event("change", { bubbles: true }));
        },
      });
    }
    items.push({
      label: "Reset option to default",
      disabled: !resetBtn && (!sw || sw.disabled),
      action: () => {
        if (resetBtn) {
          resetBtn.click();
        } else {
          const el = resetShadowOption(key);
          el?.dispatchEvent(new Event("change", { bubbles: true }));
        }
      },
    });
    if (compareBtn) {
      items.push({ label: compareBtn.textContent.trim() || "Compare", action: () => compareBtn.click() });
    }
    if (group) {
      const groupTitle = group.querySelector("h2")?.childNodes?.[0]?.textContent?.trim() || "section";
      items.push(
        { type: "separator" },
        {
          label: `Reset ${groupTitle}`,
          action: () => {
            group.querySelectorAll(".option[data-option]").forEach((optEl) => {
              const swEl = optEl.querySelector('input[type="checkbox"][role="switch"]');
              if (swEl && swEl.disabled) return;
              const el = resetShadowOption(optEl.dataset.option);
              el?.dispatchEvent(new Event("change", { bubbles: true }));
            });
            toast(`Reset ${groupTitle} in draft.`, "ok");
          },
        },
      );
    }
    return items;
  });

  // 5. Replay row
  registerContextMenu(".replay-row[data-open-replay]", (row) => {
    const path = row.dataset.openReplay || "";
    const replay = state.replayLab?.client_replays?.find((r) => r.path === path);
    const mapName = replay?.map_display || replay?.map || "";
    const tankName = replay?.vehicle_display || replay?.vehicle || "";
    const title = [tankName, mapName].filter(Boolean).join(" · ") || path.split(/[\\/]/).pop() || "Replay";
    const folder = path.replace(/[\\/][^\\/]*$/, "");

    const items = [
      { header: title },
      {
        label: "Play replay",
        action: () => {
          row.click();
          row.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
        },
      },
    ];
    if (mapName) {
      items.push({
        label: `Filter by ${mapName}`,
        action: () => {
          const input = $("replaySearchInput");
          if (!input) return;
          input.value = mapName;
          input.dispatchEvent(new Event("input", { bubbles: true }));
        },
      });
    }
    if (tankName) {
      items.push({
        label: `Filter by ${tankName}`,
        action: () => {
          const input = $("replaySearchInput");
          if (!input) return;
          input.value = tankName;
          input.dispatchEvent(new Event("input", { bubbles: true }));
        },
      });
    }
    items.push(
      { type: "separator" },
      {
        label: "Open replays folder",
        disabled: !folder,
        action: () => apiFetch("/api/open-folder", { method: "POST", body: JSON.stringify({ path: folder }) })
          .catch((err) => toast(err.message || "Could not open folder.", "err")),
      },
      { label: "Copy replay path", action: () => copyText(path, "Copied replay path") },
    );
    return items;
  });

  // 6. Settings storage rows
  registerContextMenu("#panel-settings tr", (tr) => {
    const openBtn = tr.querySelector("[data-open-folder]");
    const delBtn = tr.querySelector("[data-clear-tank]");
    if (!openBtn && !delBtn) return null;
    const label = tr.querySelector("th, td")?.textContent?.trim() || "Storage";
    const folderKey = openBtn?.dataset?.openFolder;
    const path = folderKey ? state.storage?.usage?.[folderKey]?.path : "";
    const items = [{ header: label }];
    if (openBtn) {
      items.push({ label: "Open folder", disabled: openBtn.disabled, action: () => openBtn.click() });
    }
    if (path) {
      items.push({ label: "Copy folder path", action: () => copyText(path, "Copied folder path") });
    }
    if (delBtn) {
      items.push({ type: "separator" }, { label: "Delete cached tank", danger: true, disabled: delBtn.disabled, action: () => delBtn.click() });
    }
    return items;
  });

  // 7. Development task row
  registerContextMenu(".dev-task-row[data-dev-task]", (row) => {
    const id = row.dataset.devTask || "";
    const title = row.querySelector(".dev-task-title")?.textContent?.trim() || "";
    return [
      { header: id || "Task" },
      { label: "Open details", action: () => row.click() },
      { label: `Copy ID (${id})`, action: () => copyText(id, `Copied ${id}`) },
      ...(title ? [{ label: "Copy ID & title", action: () => copyText(`${id}: ${title}`, "Copied task summary") }] : []),
    ];
  });

  // 8. Activity log tail
  registerContextMenu("#logTail", (logEl) => {
    const text = logEl.textContent?.trim() || "";
    return [
      { header: "Activity log" },
      { label: "Copy log", disabled: !text, action: () => copyText(text, "Copied activity log") },
      { label: "Clear log", disabled: !text, action: () => $("btnClearLog")?.click() },
      { type: "separator" },
      {
        label: "Export diagnostics",
        action: () => {
          const btn = $("btnExportDiagnostics");
          if (btn && !btn.disabled) {
            btn.click();
          } else {
            showPage("settings");
          }
        },
      },
    ];
  });
}

function buildFallbackMenu() {
  const drawer = $("activityDrawer");
  const drawerOpen = drawer && !drawer.classList.contains("collapsed");
  return [
    { header: "WOT G.I.M" },
    { label: "Check installation", action: () => $("btnVerifyAll")?.click() },
    { label: drawerOpen ? "Close Activity & log" : "Open Activity & log", kbd: "Ctrl+L", action: () => $("btnToggleDrawer")?.click() },
    { label: "Settings", kbd: "Alt+4", action: () => showPage("settings") },
    { type: "separator" },
    { label: "Reload app", action: () => $("btnRestartGui")?.click() },
  ];
}

export function bindContextMenu() {
  if (bound) return;
  bound = true;
  registerDefaultProviders();

  const menu = $("contextMenu");
  if (!menu) return;

  document.addEventListener("contextmenu", (event) => {
    if (shouldAllowNativeMenu(event.target)) {
      closeContextMenu();
      return;
    }
    if (document.querySelector("dialog[open]")) {
      closeContextMenu();
      return;
    }

    let items = null;
    let matchedEl = null;
    for (const p of providers) {
      const el = event.target.closest?.(p.selector);
      if (el) {
        const built = p.builder(el, event);
        if (Array.isArray(built) && built.length) {
          items = built;
          matchedEl = el;
          break;
        }
      }
    }
    if (!items) items = buildFallbackMenu();

    event.preventDefault();
    const focusableTrigger = event.target.closest?.("button, a[href], input, select, [tabindex]")
      || matchedEl?.querySelector?.("button, a[href], input, select, [tabindex]")
      || document.activeElement;
    openContextMenu(items, event.clientX, event.clientY, focusableTrigger);
  });

  menu.addEventListener("keydown", (event) => {
    const list = [...menu.querySelectorAll("[role='menuitem']:not(:disabled), [role='menuitemcheckbox']:not(:disabled)")];
    if (!list.length) return;
    const index = list.indexOf(document.activeElement);
    if (event.key === "Escape") {
      event.preventDefault();
      closeContextMenu({ refocus: true });
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      list[(index + 1) % list.length]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      list[(index + list.length - 1) % list.length]?.focus();
    } else if (event.key === "Home") {
      event.preventDefault();
      list[0]?.focus();
    } else if (event.key === "End") {
      event.preventDefault();
      list.at(-1)?.focus();
    } else if (event.key === "Tab") {
      closeContextMenu();
    }
  });

  document.addEventListener("click", (event) => {
    if (!menu.hidden && !event.target.closest("#contextMenu")) closeContextMenu();
  });
  window.addEventListener("scroll", (event) => {
    if (event.target === menu || (event.target instanceof Node && menu.contains(event.target))) return;
    closeContextMenu();
  }, true);
  window.addEventListener("resize", () => closeContextMenu());
  window.addEventListener("blur", () => closeContextMenu());
}
