// Memory: every summary that is kept, how big it is, and which one leaves first.
import { ago, capital, count, el, fromMemory, get, megabytes, plural, post, seconds } from "./tools.js";

const ROWS = 6, STEP = 21;                                  // squares above each other, and pixels from one to the next
const BLUES = ["#0b3a75", "#0f4f99", "#1561b8", "#257de0", "#4a93e6", "#6fabec", "#93c1f2", "#b5d5f7", "#d3e6fb"];
let chosen = null;                                          // the number of the summary on the right side
let sure = null;                                            // "Forget" was clicked once for this one

export async function memoryPage(state, more, again) {
  const data = await get("api/memory"), all = data.summaries;
  if (!all.length) {
    return { key: "empty", nodes: [el("h1", {}, "The memory is empty"),
      el("p", { class: "lead" }, "The first question fills it. A hard question is remembered a few seconds later, in a quiet moment."),
      ...left(data.removed)] };
  }
  all.forEach((s, i) => { s.color = BLUES[all.length < 2 ? 3 : Math.round((i * (BLUES.length - 1)) / (all.length - 1))]; });
  const summary = all.find((s) => s.id === chosen) || all.reduce((best, s) => (s.uses > best.uses ? s : best));
  const pick = (id) => { chosen = id; sure = null; again(); };
  const answered = state.questions.filter((q) => fromMemory(q) && (q.summaries || []).includes(summary.id));

  const nodes = [
    el("h1", {}, `${plural(all.length, "summary", "summaries")} fill${all.length === 1 ? "s" : ""} ${megabytes(data.sizes.mb)} of the ${megabytes(data.sizes.limit)}`),
    strip(all, data.sizes, summary, pick),
    el("div", { class: "halves" },
      el("div", {}, table(all, summary, pick), ...left(data.removed)),
      detail(summary, answered, state.live, again)),
  ];
  const minute = Math.floor(Date.now() / 60000);
  const steady = all.map((s) => ({ ...s, idle_seconds: 0, uses: Math.round(s.uses) }));
  return { key: JSON.stringify([steady, data.removed, summary.id, answered[0]?.id, minute]), nodes };
}

// ---------- the strip of squares
function strip(all, sizes, summary, pick) {
  const width = document.getElementById("page").clientWidth - 80, columns = Math.floor((width + 4) / STEP), total = columns * ROWS;
  const one = sizes.limit / total, cells = el("div", { class: "cells" }), names = [];
  let place = 0;
  for (const s of all) {
    const size = Math.min(Math.max(1, Math.round(s.mb / one)), total - place), start = Math.floor(place / ROWS) * STEP;
    for (let i = 0; i < size; i++) {
      cells.append(el("i", { title: capital(s.name), style: `background: ${s === summary ? "var(--ink)" : s.color}`, onclick: () => pick(s.id) }));
    }
    place += size;
    const room = Math.floor(place / ROWS) * STEP - start - 10;
    if (room > 120) names.push(el("span", { style: `left: ${start}px; top: 170px; max-width: ${room}px` }, capital(s.name)));
  }
  const free = Math.ceil(place / ROWS) * STEP;
  for (; place < total; place++) cells.append(el("i", { style: "background: #e6e9ed; cursor: default" }));
  if (columns * STEP - free > 60) names.push(el("span", { class: "muted", style: `left: ${free}px; top: 170px` }, "Free"));

  const limit = (share, text) => {
    const x = Math.round(columns * share) * STEP - 3;
    return [el("div", { class: "limit", style: `left: ${x}px`, "aria-hidden": "true" }),
      el("span", { style: `right: ${width - x + 10}px; top: 6px` }, `${text} ${Math.round(share * 100)}%`)];
  };
  return el("div", {},
    el("p", { class: "lead" }, `One square is ${megabytes(one)}. The most useful summaries stand on the left, and cleaning removes from the right.`),
    el("div", { class: "scroll" }, el("div", { class: "strip" }, cells,
      ...limit(sizes.clean_to, "Cleaning stops at"), ...limit(sizes.clean_at, "Cleaning starts at"), ...names)));
}

// ---------- the list
function table(all, summary, pick) {
  const line = (s) => el("tr", { class: s === summary ? "on" : null },
    el("td", {}, el("button", { type: "button", class: "pick", "aria-pressed": String(s === summary), onclick: () => pick(s.id) },
      el("i", { class: "square", style: `background: ${s === summary ? "var(--ink)" : s.color}` }), capital(s.name))),
    el("td", { class: "right nowrap" }, megabytes(s.mb)),
    el("td", { class: "right nowrap" }, plural(Math.round(s.uses), "time")),
    el("td", { class: "right nowrap" }, s.uses && s.saves ? seconds(s.saves) : "not yet"),
    el("td", { class: "right nowrap muted" }, s.uses ? ago(s.idle_seconds) : "never"));
  const head = [["46%", "Summary", ""], ["12%", "Size", "right"], ["12%", "Used", "right"], ["14%", "Saves", "right"], ["16%", "Last used", "right"]];
  return el("section", { class: "card scroll", "aria-label": "All summaries" }, el("table", { class: "summaries", style: "min-width: 640px" },
    el("thead", {}, el("tr", {}, head.map(([width, text, side]) => el("th", { scope: "col", class: side, style: `width: ${width}` }, text)))),
    el("tbody", {}, all.map(line))));
}

function left(removed) {
  if (!removed.length) return [];
  return [el("section", { style: "margin-top: 26px" }, el("h2", { style: "font-size: 18px" }, "Left the memory lately"),
    removed.map((r) => el("div", { class: "pair" }, el("span", {}, capital(r.name)),
      el("span", { class: "muted" }, `${ago(Date.now() / 1000 - r.at)}, ${r.reason}`))))];
}

// ---------- the chosen summary
function detail(s, answered, live, again) {
  const instead = s.of ? ` instead of ${count(s.of)}` : "";
  const different = [...new Map(answered.map((q) => [q.title, q])).values()].slice(0, 5);
  const forget = async () => {
    if (sure !== s.id) { sure = s.id; return again(); }
    sure = null;
    await post("api/forget", { id: s.id });
    again();
  };
  return el("section", { class: "card detail", "aria-label": "The chosen summary" },
    el("div", {}, el("h2", {}, capital(s.name)),
      el("p", { class: "muted", style: "margin-top: 6px" }, "Made from ", el("span", { class: "mono", style: "color: var(--ink)" }, s.tables.join(" + ")),
        `. ${count(s.rows)} rows${instead}.`)),
    el("div", {}, el("h3", {}, "Can be asked by"),
      el("div", { class: "chips" }, s.columns.map((c) => el("span", {}, c.means, c.means === c.column ? null
        : [" ", el("span", { class: "mono" }, c.column)])), s.by_month ? el("span", {}, "month") : null),
      s.adds.length ? el("p", { style: "margin-top: 10px; font-size: 15px" }, el("span", { class: "muted" }, "Adds up "), [...new Set(s.adds)].join(", ")) : null),
    s.first_day ? months(s, live) : null,
    different.length ? el("div", {}, el("h3", {}, "Questions it answered"), different.map((q) =>
      el("div", { class: "pair" }, el("a", { href: `#questions/${q.id}`, style: "color: inherit" }, capital(q.title)),
        el("span", { class: "muted nowrap" }, q.alone ? seconds(q.alone) + " " : "", el("b", { style: "color: var(--deep-blue); padding-left: 8px" }, seconds(q.seconds)))))) : null,
    el("button", { type: "button", class: "plain", onclick: forget }, sure === s.id ? "Click again to forget it" : "Forget this summary"));
}

function months(s, live) {
  const first = s.first_day.slice(0, 7), last = s.last_day.slice(0, 7), known = new Set(s.known), grid = el("div", { class: "months" });
  for (let year = Math.max(+first.slice(0, 4), +last.slice(0, 4) - 9); year <= +last.slice(0, 4); year++) {
    grid.append(el("span", {}, String(year)));
    for (let m = 1; m <= 12; m++) {
      const month = `${year}-${String(m).padStart(2, "0")}`, there = month >= first && month <= last;
      const color = !there ? "transparent" : known.has(month) || !s.by_month ? "var(--blue)" : "var(--line)";
      grid.append(el("i", { title: there ? month : null, style: `background: ${color}` }));
    }
  }
  const fresh = live.following ? "New rows are added as they arrive." : `Changes are not followed, so it is thrown away after ${live.max_age_hours} hours.`;
  return el("div", {}, el("h3", {}, "Months it knows"), grid,
    el("p", { class: "muted", style: "margin-top: 8px; font-size: 14px" }, `The last day in the table is ${s.last_day}. ${fresh}`));
}
