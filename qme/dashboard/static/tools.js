// Small helpers that every page uses.

// el("div", {class: "card"}, "text", another) makes <div class="card">text...</div>.
// Text is always put in as text, never as HTML, so a strange value in a question cannot do anything here.
export function el(name, options = {}, ...children) {
  const svg = ["svg", "g", "rect", "path", "defs", "marker"].includes(name);
  const node = svg ? document.createElementNS("http://www.w3.org/2000/svg", name) : document.createElement(name);
  for (const [key, value] of Object.entries(options)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== null && value !== undefined && value !== false) node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

export async function get(address) {
  const answer = await fetch(address);
  const data = await answer.json();
  if (!answer.ok) throw new Error(data.error);
  return data;
}

export async function post(address, values) {
  const answer = await fetch(address, { method: "POST", headers: { "X-QME": "1" }, body: JSON.stringify(values) });
  if (!answer.ok) throw new Error((await answer.json()).error);
}

// ---------- numbers for people
export const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
export const plural = (n, word, words = word + "s") => `${n.toLocaleString("en")} ${n === 1 ? word : words}`;

export function seconds(s) {
  if (s === null || s === undefined) return "";
  if (s < 0.095) return `${Math.max(s, 0.001).toFixed(s < 0.0095 ? 3 : 2)} s`;
  if (s < 0.95) return `${s.toFixed(2)} s`;
  return s < 9.95 ? `${s.toFixed(1)} s` : `${Math.round(s).toLocaleString("en")} s`;
}

export function megabytes(mb) {
  if (mb < 0.1) return "under 0.1 MB";
  if (mb >= 1000) return `${(mb / 1000).toFixed(1).replace(".0", "")} GB`;
  return mb < 9.95 ? `${mb.toFixed(1).replace(".0", "")} MB` : `${Math.round(mb)} MB`;
}

export function count(n) {
  if (n >= 1e6) return `${(n / 1e6).toFixed(1).replace(".0", "")}M`;
  return Math.round(n).toLocaleString("en");
}

export function ago(s) {
  if (s < 2) return "now";
  if (s < 60) return `${Math.round(s)} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return plural(Math.round(s / 86400), "day") + " ago";
}

// "both" means that PostgreSQL had to read something, so it counts as PostgreSQL
export const fromMemory = (question) => question.came_from === "memory";
