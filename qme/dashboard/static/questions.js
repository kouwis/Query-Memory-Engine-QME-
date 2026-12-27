// Questions: one question, what the engine did with it, and the time budget.
import { capital, el, fromMemory, get, plural, seconds } from "./tools.js";

let search = "";

export async function questionsPage(state, more) {
  if (!state.questions.length) {
    return { key: "empty", nodes: [el("h1", {}, "No questions yet"), el("p", { class: "lead" }, "Every question that you ask appears here.")] };
  }
  const number = more ? Number(more) : state.questions[0].id;
  const q = await get(`api/question?id=${number}`);
  const list = el("div", { class: "card list" });
  const fill = () => {
    const words = search.toLowerCase().split(/\s+/);
    const found = state.questions.filter((one) => words.every((word) => `${one.title} ${one.who}`.toLowerCase().includes(word)));
    list.replaceChildren(...found.map((one) => entry(one, one.id === number)));
    if (!found.length) list.append(el("p", { class: "muted", style: "padding: 18px" }, "No question has these words."));
  };
  fill();
  const nodes = [el("div", { class: "sides" },
    el("section", { "aria-label": "Questions" },
      el("label", { for: "find", class: "muted", style: "font-size: 14px" }, "Find a question"),
      el("input", { id: "find", class: "find", type: "search", placeholder: "city, invoices, agent 1", value: search,
        oninput: (event) => { search = event.target.value; fill(); } }),
      list,
      el("div", { class: "legend" }, el("span", {}, el("i", { class: "square", style: "background: var(--blue)" }), "Memory"),
        el("span", {}, el("i", { class: "square", style: "background: var(--field)" }), "PostgreSQL"))),
    el("section", { "aria-label": capital(q.title) },
      el("h1", {}, capital(q.title)), el("p", { class: "lead" }, lead(q)), el("pre", {}, q.sql),
      el("h2", { style: "margin-top: 34px" }, "What the engine did"), steps(q),
      q.plan && q.plan.bars.length > 1 ? budget(q.plan) : null))];
  return { key: JSON.stringify([state.questions[0].id, { ...q, running_for: 0 }]), nodes };
}

function entry(q, current) {
  return el("a", { href: `#questions/${q.id}`, "aria-current": current ? "true" : null },
    el("i", { class: "square", style: `background: ${fromMemory(q) ? "var(--blue)" : "var(--field)"}` }),
    el("span", {}, capital(q.title), el("br"), el("span", {}, `${q.who}, ${seconds(q.seconds)}`)));
}

function lead(q) {
  const time = new Date(q.at * 1000).toLocaleTimeString("en-GB"), asked = `Asked by ${q.who} at ${time}.`;
  if (fromMemory(q)) return `${asked} The memory answered in ${seconds(q.seconds)}` + (q.alone ? `, PostgreSQL alone needs ${seconds(q.alone)}.` : ".");
  if (q.came_from === "both") return `${asked} The memory had a part of it, PostgreSQL read the rest.`;
  return `${asked} PostgreSQL answered` + (q.summary_names.length ? ", and the next one like it comes from memory." : ".");
}

// ---------- the steps
function steps(q) {
  const tables = q.tables.length ? q.tables.join(" and ") : "a table that QME does not watch";
  const names = q.summary_names.map(capital).join(" + ");
  const list = [["Read the SQL", `It asks about ${tables}`, ""]];
  if (fromMemory(q)) {
    list.push(["Looked in memory", names || "It was there", "var(--blue)"]);
    list.push(["Answered", `${plural(q.rows, "row")}. PostgreSQL did not have to read the table`, ""]);
  } else {
    list.push(["Looked in memory", q.came_from === "both" ? "Only a part of it was there" : "Nothing there can answer it", ""]);
    list.push(["Read PostgreSQL", q.together > 1 ? `One read for ${q.together} questions` : `${plural(q.rows, "row")} in ${seconds(q.seconds)}`, "var(--grey)"]);
    if (names) list.push(["Saved a summary", names, "var(--blue)"]);
    else list.push([q.why.includes("quiet moment") ? "Left it for later" : "Saved nothing", capital(q.why || "It was only for this question"), ""]);
  }
  return el("ol", { class: "steps" }, list.map(([title, text, color], i) =>
    el("li", { class: "card", style: color ? `border: 2px solid ${color}` : null }, el("b", {}, `${i + 1}. ${title}`), el("br"), el("span", {}, text))));
}

// ---------- the time budget
function budget(plan) {
  const longest = Math.max(plan.limit, ...plan.bars.map((bar) => bar.seconds)) / 0.78;      // room for the numbers at the end
  const looks = { asked: "background: var(--field)", added: "background: var(--deep-blue)", "left out": "border: 2px dashed var(--grey)",
    later: "border: 2px dashed var(--deep-blue)" };
  const says = { asked: "", added: ", added", "left out": ", over the limit", later: ", in a quiet moment" };
  const grid = el("div", {});
  for (const bar of plan.bars) {
    const small = bar.kind === "asked" ? "what was asked" : `${bar.column} was asked ${plural(bar.uses, "time")}`;
    grid.append(el("div", {}, capital(bar.name), el("br"), el("span", {}, small)),
      el("div", { class: "bar" }, el("i", { style: `width: ${(100 * bar.seconds) / longest}%; ${looks[bar.kind]}` }),
        el("b", {}, seconds(bar.seconds) + says[bar.kind])));
  }
  grid.append(el("div", { class: "line", style: `left: calc(210px + (100% - 210px) * ${plan.limit / longest})` }, el("b", {}, `Limit ${seconds(plan.limit)}`)));
  const skipped = plan.not_tried.map((one) => `${one.name} (${one.reason})`).join(", ");
  return el("div", {}, el("h2", { style: "margin-top: 38px" }, "Time budget"),
    el("p", { class: "muted", style: "margin-top: 4px" }, `This question may take ${seconds(plan.limit)} at most. Columns that people ask for often are tried first.`),
    el("div", { class: "card budget" }, grid),
    skipped ? el("p", { class: "muted", style: "margin-top: 12px; font-size: 15px" }, `Not tried: ${skipped}.`) : null);
}
