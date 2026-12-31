const cards = document.querySelector("#cards");
const buttons = [...document.querySelectorAll("[data-id]")];
const copy = document.querySelector("#copy");
const link = document.querySelector("#link");
const statusLine = document.querySelector("#status");
const key = "the-map.shortlist.v1";
let items = [];
const retry = document.querySelector("#retry");
let generation = 0;
let pending = false;
let snapshot;

function savedList() {
  try {
    return localStorage.getItem(key);
  } catch {
    temporary();
    return null;
  }
}

function temporary() {
  document.querySelector("#note").textContent = "Storage unavailable. Changes last only on this page.";
}

function render() {
  cards.replaceChildren();
  link.hidden = true;
  const locked = pending || !retry.hidden;
  copy.hidden = !items.length || locked;
  document.querySelector("#selection").textContent = `My shortlist · ${items.length}/3`;
  for (const item of items) {
    const card = document.createElement("article");
    const title = document.createElement("h3");
    title.textContent = item.display_name || item.username;
    const stats = document.createElement("p");
    stats.textContent = `Levels ${item.levels} · Towers ${item.towers}`;
    const remove = document.createElement("button");
    remove.textContent = "Remove";
    remove.setAttribute("aria-label", "Remove " + title.textContent);
    remove.disabled = locked;
    remove.onclick = () => {
      change(item, false);
      (cards.querySelector("button") || document.querySelector("input[type=search]")).focus();
    };
    card.append(title, "By " + item.username, stats, remove);
    cards.append(card);
  }
  for (const button of buttons) {
    const selected = items.some(item => item.account_id === Number(button.dataset.id));
    button.disabled = locked || (!selected && items.length >= 3);
    button.textContent = selected ? "Remove" : "+ Add";
    button.setAttribute("aria-label", button.textContent + " " + button.parentNode.querySelector("b").textContent);
  }
}

function change(item, adding) {
  // Another tab may already have written before its storage event reaches us.
  if (savedList() !== snapshot) return restore();
  const exists = items.some(other => other.account_id === item.account_id);
  if (adding === exists || (adding && items.length >= 3)) return;
  items = adding ? [...items, item] : items.filter(other => other.account_id !== item.account_id);
  const next = JSON.stringify(items.map(map => map.account_id));
  try {
    localStorage.setItem(key, next);
    snapshot = next;
  } catch {
    temporary();
  }
  render();
  statusLine.textContent = items.length === 3 ? "Shortlist full. Remove a map to add another." :
    `${items.length} of 3 maps selected.`;
}

async function load(ids) {
  const response = await fetch("/v1/maps/compare?ids=" + ids.join(","));
  if (!response.ok) throw new Error();
  return (await response.json()).maps;
}

async function restore() {
  const request = ++generation;
  let focusSelection = false;
  pending = true;
  if (!retry.hidden) retry.setAttribute("aria-disabled", "true");
  items = [];
  render();
  snapshot = savedList();
  let saved;
  try {
    saved = JSON.parse(snapshot || "[]");
  } catch {
    saved = [];
  }
  try {
    const ids = Array.isArray(saved)
      ? [...new Set(saved.filter(id => Number.isInteger(id) && id > 0 && id <= 2147483647))].slice(0, 3)
      : [];
    const restored = ids.length ? await load(ids) : [];
    if (request !== generation) return;
    // Only move focus if it is still on the control we are about to hide.
    focusSelection = document.activeElement === retry;
    retry.hidden = true;
    items = restored;
    statusLine.textContent = items.length < ids.length ? "Some saved maps are unavailable." : "";
  } catch {
    if (request !== generation) return;
    retry.hidden = false;
    statusLine.textContent = "Could not load your shortlist. Retry before making changes.";
  } finally {
    if (request === generation) {
      retry.removeAttribute("aria-disabled");
      pending = false;
      render();
      if (focusSelection) document.querySelector("#selection").focus();
    }
  }
}

if (cards) {
  retry.onclick = () => {
    if (!pending) restore();
  };
  window.addEventListener("pageshow", restore);
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) restore();
  });
  for (const button of buttons) {
    button.onclick = async () => {
      const id = Number(button.dataset.id);
      const selected = items.find(item => item.account_id === id);
      if (selected) return change(selected, false);
      const request = ++generation;
      // Disabling the active button drops focus. Respect any later focus choice.
      let restoreFocus = document.activeElement === button;
      const focusMoved = () => { restoreFocus = false; };
      document.addEventListener("focusin", focusMoved, {once: true});
      pending = true;
      render();
      try {
        const [item] = await load([id]);
        if (request !== generation) return;
        if (item) change(item, true);
        else statusLine.textContent = "This map is unavailable.";
      } catch {
        if (request === generation) statusLine.textContent = "Could not add this map. Try again.";
      } finally {
        document.removeEventListener("focusin", focusMoved);
        if (request === generation) {
          pending = false;
          render();
          if (restoreFocus && document.activeElement === document.body) {
            button.focus({preventScroll: true});
          }
        }
      }
    };
  }
  copy.onclick = async () => {
    const url = location.origin + "/maps?ids=" + items.map(item => item.account_id).join(",");
    try {
      await navigator.clipboard.writeText(url);
      statusLine.textContent = "Comparison link copied.";
    } catch {
      link.value = url;
      link.hidden = false;
      link.select();
      statusLine.textContent = "Copy the selected link.";
    }
  };
}

const discover = document.querySelector("#discover");
if (discover) {
  const message = document.querySelector("#discovery");
  let previous;
  discover.hidden = false;
  discover.onclick = async () => {
    if (discover.hasAttribute("aria-busy")) return;
    const candidates = buttons.filter(button => !button.closest(".row").hidden);
    const choices = candidates.length > 1 ? candidates.filter(button => button !== previous) : candidates;
    const button = choices[Math.floor(Math.random() * choices.length)];
    const row = button.closest(".row");
    previous?.closest(".row").classList.remove("pick");
    discover.setAttribute("aria-busy", "true");
    message.textContent = "Checking this map…";
    try {
      // Recheck visibility and metadata before highlighting a possibly stale result.
      const [map] = await load([Number(button.dataset.id)]);
      if (!map || row.querySelector("b").textContent !== (map.display_name || map.username) ||
          row.querySelector("small").textContent !== "By " + map.username) {
        row.hidden = true;
        if (candidates.length === 1) {
          discover.disabled = true;
          message.textContent = "These results have changed. Refresh or search again.";
        } else {
          message.textContent = "This result has changed. Try another map.";
        }
        return;
      }
      previous = button;
      message.after(row);
      row.classList.add("pick");
      const name = map.display_name || map.username;
      const term = document.querySelector("input[name=q]").defaultValue.toLowerCase();
      const reason = term
        ? (map.username.toLowerCase().includes(term) ? "Creator matches your search" : "Map name matches your search")
        : "Random pick from this page";
      message.textContent = `${reason} · ${name} · Levels ${map.levels} · Towers ${map.towers}`;
      discover.textContent = candidates.length > 1 ? "Pick another map" : "Check map again";
    } catch {
      message.textContent = "Could not check this map. Try again.";
      discover.textContent = "Retry discovery";
    } finally {
      discover.removeAttribute("aria-busy");
    }
  };
}
