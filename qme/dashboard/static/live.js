// Live: the last questions, and where each one got its answer.
import { ago, capital, count, el, fromMemory, megabytes, plural, seconds } from "./tools.js";

const CARD = 60, GAP = 12, SHOWN = 3;                       // three questions for the memory, three for PostgreSQL
const BOX = SHOWN * CARD + (SHOWN - 1) * GAP;               // the height of one box
const BETWEEN = 58;                                         // the space between the two boxes

export function livePage(state) {
  const { live, questions } = state;
  const memory = pick(live, questions, (q) => q.place === "memory", fromMemory);
  const postgres = pick(live, questions, (q) => q.place === "table", (q) => !fromMemory(q));
  const nodes = [
    ...title(questions),
    el("div", { class: "scroll" }, flow(live, memory, postgres)),
    questions.length ? lastQuestions(questions.slice(0, 8)) : null,
  ];
  const minute = Math.floor(Date.now() / 60000);            // "3 min ago" has to change too
  const key = JSON.stringify([questions[0]?.id, live.running, live.saving, live.memory, live.tables, minute]);
  return { key, nodes: nodes.filter(Boolean) };
}

// the questions that are running now, then the last ones
function pick(live, questions, runningHere, answeredHere) {
  const running = live.running.filter(runningHere).map((q) => ({ ...q, running: true }));
  const shown = [...running, ...questions.filter(answeredHere)].slice(0, SHOWN);
  return shown.sort((a, b) => a.room.localeCompare(b.room));      // questions that were read together stand together
}

function title(questions) {
  if (!questions.length) {
    return [el("h1", {}, "No questions yet"),
      el("p", { class: "lead" }, "Ask something in Python, and you will see here where the answer comes from."),
      el("pre", {}, 'answer = db.ask("SELECT city, SUM(amount) FROM sales GROUP BY city")')];
  }
  const last = questions.slice(0, 100), found = last.filter(fromMemory).length;
  const took = last.reduce((sum, q) => sum + q.seconds, 0);
  const alone = last.reduce((sum, q) => sum + (q.alone || q.seconds), 0);
  return [el("h1", {}, `${found} of the last ${plural(last.length, "question")} came from memory`),
    el("p", { class: "lead" }, `Together they took ${seconds(took)}. PostgreSQL alone needs about ${seconds(alone)}.`)];
}

// ---------- the picture: cards on the left, arrows, two boxes on the right
function flow(live, memory, postgres) {
  const width = Math.max(960, document.getElementById("page").clientWidth - 80);
  const box = 0.632 * width, card = 0.31 * width, below = BOX + BETWEEN;
  const picture = el("div", { class: "flow", style: `height: ${2 * BOX + BETWEEN}px` });
  const lines = el("svg", { "aria-hidden": "true" }, arrowHeads());
  picture.append(lines);

  memory.forEach((q, i) => {
    const top = i * (CARD + GAP), middle = top + CARD / 2;
    const under = q.alone ? `PostgreSQL alone: ${seconds(q.alone)}` : "";
    picture.append(cardOf(q, top), ...labels(q, card, box, middle, under, "var(--deep-blue)"));
    lines.append(arrow(`M ${card} ${middle} L ${box - 9} ${middle}`, "blue", q.running));
  });

  let i = 0;
  while (i < postgres.length) {
    const group = postgres.filter((q) => q.room === postgres[i].room && q.together > 1);
    const size = Math.max(group.length, 1), first = below + i * (CARD + GAP);
    const middle = first + (size * (CARD + GAP) - GAP) / 2;
    postgres.slice(i, i + size).forEach((q, k) => picture.append(cardOf(q, first + k * (CARD + GAP))));
    if (group.length > 1) readTogether(picture, lines, group, first, middle, width);
    else {
      const q = postgres[i];
      const under = q.came_from === "both" ? "the memory had a part of it" : q.why || "";
      picture.append(...labels(q, card, box, middle, capital(under), "var(--ink)"));
      lines.append(arrow(`M ${card} ${middle} L ${box - 9} ${middle}`, "grey", q.running));
    }
    i += size;
  }

  if (live.saving) {
    const x = box + 0.04 * width;
    lines.append(arrow(`M ${x} ${below - 2} L ${x} ${BOX + 9}`, "blue", true));
    const what = live.saving.summaries === 1 ? "a summary" : `${live.saving.summaries} summaries`;
    const text = `Saving ${what} in the background, month ${live.saving.done + 1} of ${live.saving.months}`;
    picture.append(el("div", { class: "saving", style: `top: ${BOX + BETWEEN / 2 - 9}px; width: ${width - x - 14}px` }, text));
  }
  picture.append(memoryBox(live, [...memory, ...postgres], width - box), postgresBox(live, postgres, width - box, below));
  return picture;
}

function arrowHeads() {
  const head = (id, color) => el("marker", { id, orient: "auto", markerWidth: 5, markerHeight: 5, refX: 2, refY: 2 },
    el("path", { d: "M0 0 L4 2 L0 4 Z", fill: color }));
  return el("defs", {}, head("blue", "#257de0"), head("grey", "#7d838d"));
}

function arrow(d, color, moving, head = true) {
  return el("path", { d, "stroke-width": head ? 4 : 2.5, stroke: color === "blue" ? "#257de0" : "#7d838d",
    "marker-end": head ? `url(#${color})` : null, class: moving ? "moving" : null });
}

function cardOf(q, top) {
  const when = q.running ? "asking now" : ago(Date.now() / 1000 - q.at);
  return el(q.running ? "div" : "a", { class: "ask", style: `top: ${top}px`, href: q.running ? null : `#questions/${q.id}`, title: q.title },
    el("span", {}, `${q.who}, ${when}`), el("b", {}, capital(q.title)));
}

function labels(q, from, to, middle, under, color) {
  const place = `left: ${from + 10}px; width: ${to - from - 40}px;`;
  return [el("div", { class: "took", style: `${place} top: ${middle - 29}px; color: ${color}` }, seconds(q.running ? q.running_for : q.seconds)),
    el("div", { class: "why", style: `${place} top: ${middle + 9}px`, title: under }, under)];
}

// several questions, one read: their lines meet in a black box
function readTogether(picture, lines, group, first, middle, width) {
  const card = 0.31 * width, meet = 0.354 * width, left = 0.397 * width, right = 0.544 * width, box = 0.632 * width;
  const q = group[0];
  group.forEach((_, k) => {
    const y = first + k * (CARD + GAP) + CARD / 2;
    lines.append(arrow(`M ${card} ${y} L ${meet} ${y} L ${meet} ${middle} L ${left} ${middle}`, "grey", q.running, false));
  });
  lines.append(arrow(`M ${right} ${middle} L ${box - 9} ${middle}`, "grey", q.running));
  picture.append(el("div", { class: "together", style: `top: ${middle - 34}px` },
    el("b", {}, `${q.together} questions, 1 read`), el("span", {}, "asked at the same time")));
  picture.append(el("div", { class: "took", style: `left: ${right}px; width: ${box - right - 16}px; top: ${middle - 29}px` },
    seconds(q.running ? q.running_for : Math.max(...group.map((one) => one.seconds)))));
}

// ---------- squares
function squares(width, rows, colors) {
  const columns = Math.floor((width - 48 + 3) / 14), all = columns * rows;
  const list = colors(all), svg = el("svg", { width: columns * 14, height: rows * 14, "aria-hidden": "true" });
  list.slice(0, all).forEach((fill, i) => svg.append(el("rect",
    { x: 14 * Math.floor(i / rows), y: 14 * (i % rows), width: 11, height: 11, rx: 2.5, fill })));
  return svg;
}

const keys = (...list) => el("div", { class: "keys" }, list.map(([color, text]) =>
  el("span", {}, el("i", { class: "square", style: `background: ${color}` }), text)));

function memoryBox(live, shown, width) {
  const memory = live.memory || { mb: 0, limit: 1, summaries: [] };
  const used = new Set(shown.filter(fromMemory).flatMap((q) => q.summaries || []));
  const colors = (all) => {
    const list = [];
    for (const summary of memory.summaries) {
      const size = Math.max(1, Math.round((all * summary.mb) / memory.limit));
      for (let i = 0; i < size; i++) list.push(used.has(summary.id) ? "#1561b8" : "#9cc6f3");
    }
    while (list.length < all) list.push("#e9ecf0");
    return list;
  };
  return el("section", { class: "box", style: `top: 0; height: ${BOX}px`, "aria-label": "Memory" },
    el("div", {}, el("b", {}, "Memory"), `${megabytes(memory.mb)} of ${megabytes(memory.limit)}, in DuckDB`),
    squares(width, 7, colors), keys(["#1561b8", "answered these questions"], ["#9cc6f3", "ready"]));
}

function postgresBox(live, shown, width, top) {
  const now = new Set(shown.filter((q) => q.running).flatMap((q) => q.tables));
  if (live.saving) live.saving.table.split("*").forEach((name) => now.add(name));
  const before = new Set(shown.flatMap((q) => q.tables));
  const rows = live.tables.reduce((sum, table) => sum + table.rows, 0) || 1;
  const colors = (all) => {
    const list = [];
    for (const table of live.tables) {
      const size = Math.max(1, Math.round((all * table.rows) / rows));
      const color = now.has(table.name) ? "#4d545e" : before.has(table.name) ? "#a4aab3" : "#dcdfe4";
      for (let i = 0; i < size; i++) list.push(color);
    }
    return list;
  };
  return el("section", { class: "box postgres", style: `top: ${top}px; height: ${BOX}px`, "aria-label": "PostgreSQL" },
    el("div", {}, el("b", {}, "PostgreSQL"), `${plural(live.tables.length, "table")}, ${count(rows)} rows`),
    squares(width, 7, colors), keys(["#4d545e", "being read now"], ["#a4aab3", "read for these questions"]));
}

// ---------- the table under the picture
function lastQuestions(questions) {
  const longest = Math.max(...questions.map((q) => Math.max(q.seconds, q.alone || 0)));
  const bar = (s, color) => el("i", { style: `width: ${Math.max(2, (180 * s) / longest)}px; background: ${color}` });
  const time = (q) => {
    if (fromMemory(q)) {
      return el("div", { class: "bars" }, el("div", {}, bar(q.seconds, "var(--blue)"), seconds(q.seconds)),
        q.alone ? el("div", { class: "muted" }, bar(q.alone, "var(--light-grey)"), seconds(q.alone)) : null);
    }
    const note = q.why || (q.together > 1 ? `one read for ${q.together} questions` : "");
    return el("div", { class: "bars" }, el("div", {}, bar(q.seconds, "var(--grey)"), el("span", { class: "nowrap" }, seconds(q.seconds)),
      el("span", { class: "muted" }, note)));
  };
  const line = (q) => el("tr", {},
    el("td", { class: "muted nowrap" }, new Date(q.at * 1000).toLocaleTimeString("en-GB")),
    el("td", { class: "nowrap" }, q.who),
    el("td", {}, el("a", { href: `#questions/${q.id}`, style: "color: inherit" }, capital(q.title))),
    el("td", {}, fromMemory(q) ? el("b", { style: "color: var(--deep-blue)" }, "Memory")
      : el("b", {}, q.came_from === "both" ? "Both" : "PostgreSQL")),
    el("td", {}, time(q)));
  const head = [["9%", "Asked"], ["11%", "By"], ["31%", "Question"], ["14%", "Answered by"], ["35%", "Time, next to PostgreSQL alone"]];
  return el("section", { style: "margin-top: 44px" }, el("h2", { style: "margin-bottom: 14px" }, "Last questions"),
    el("div", { class: "card scroll" }, el("table", { style: "min-width: 980px" },
      el("thead", {}, el("tr", {}, head.map(([width, text]) => el("th", { scope: "col", style: `width: ${width}` }, text)))),
      el("tbody", {}, questions.map(line)))));
}
