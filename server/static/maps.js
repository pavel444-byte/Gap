const cards = document.querySelector("#cards");
const buttons = [...document.querySelectorAll("[data-id]")];
const copy = document.querySelector("#copy");
const link = document.querySelector("#link");
const statusLine = document.querySelector("#status");
const key = "the-map.shortlist.v1";
let items = [];
let pending = false;

function temporary() {
  document.querySelector("#note").textContent = "Storage unavailable. Changes last only on this page.";
}

function render() {
  cards.replaceChildren();
  link.hidden = true;
  copy.hidden = !items.length;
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
    remove.onclick = () => {
      change(item);
      (cards.querySelector("button") || document.querySelector("input[type=search]")).focus();
    };
    card.append(title, "By " + item.username, stats, remove);
    cards.append(card);
  }
  for (const button of buttons) {
    const selected = items.some(item => item.account_id === Number(button.dataset.id));
    button.disabled = pending || (!selected && items.length === 3);
    button.textContent = selected ? "Remove" : "+ Add";
    button.setAttribute("aria-label", button.textContent + " " + button.parentNode.querySelector("b").textContent);
  }
}

function change(item) {
  const remaining = items.filter(other => other.account_id !== item.account_id);
  items = remaining.length === items.length ? [...items, item] : remaining;
  try {
    localStorage.setItem(key, JSON.stringify(items.map(map => map.account_id)));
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
  pending = true;
  let ids = [];
  try {
    const saved = JSON.parse(localStorage.getItem(key) || "[]");
    if (Array.isArray(saved)) {
      ids = [...new Set(saved.filter(id => Number.isInteger(id) && id > 0 && id <= 2147483647))].slice(0, 3);
    }
  } catch {
    temporary();
  }
  try {
    items = ids.length ? await load(ids) : [];
    statusLine.textContent = items.length < ids.length ? "Some saved maps are unavailable." : "";
    pending = false;
  } catch {
    items = [];
    statusLine.textContent = "Could not load your shortlist. Refresh to retry.";
  }
  render();
}

if (cards) {
  window.addEventListener("pageshow", restore);
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) restore();
  });
  for (const button of buttons) {
    button.onclick = async () => {
      const id = Number(button.dataset.id);
      const selected = items.find(item => item.account_id === id);
      if (selected) return change(selected);
      pending = true;
      render();
      try {
        const [item] = await load([id]);
        if (item) change(item);
        else statusLine.textContent = "This map is unavailable.";
      } catch {
        statusLine.textContent = "Could not add this map. Try again.";
      } finally {
        pending = false;
        render();
        button.focus({preventScroll: true});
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
