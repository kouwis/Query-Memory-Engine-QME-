// Dictionary: what the columns mean, and how QME knows it.
import { el, get, post } from "./tools.js";

export async function dictionaryPage(state, more, again) {
  const data = await get("api/dictionary");
  const typed = data.tables.some((table) => table.lines.some((line) => line.learned_from === "you"));
  const others = data.has_ai ? "When those say nothing, the AI guesses." : "When those say nothing, the line stays empty.";
  const nodes = [
    el("h1", {}, typed ? "What the columns mean" : "Nobody typed these names in"),
    el("p", { class: "lead" }, `QME learns what a column means from the names that people give it in their queries. ${others} You can correct every line.`),
    ...data.tables.map((table) => oneTable(table, again)),
    data.names_leave ? el("p", { class: "muted", style: "margin-top: 18px" }, "When a column leaves the memory, what we learned about it leaves this page too.") : null,
  ];
  return { key: JSON.stringify(data), nodes: nodes.filter(Boolean) };
}

function oneTable(table, again) {
  const most = Math.max(1, ...table.lines.map((line) => line.asked));
  const useful = (line) => line.asked && line.simple;            // long calculations go to the end
  const asked = table.lines.filter(useful), others = table.lines.filter((line) => !useful(line));
  const rows = (lines) => lines.map((line) => oneLine(table, line, most, again));
  const words = (lines, head) => el("table", { class: "words" }, columns(), head ? heading() : null, el("tbody", {}, rows(lines)));
  const first = asked.length ? asked : others, rest = asked.length ? others : [];
  return el("section", { style: "margin-top: 34px" }, el("h2", { style: "margin-bottom: 12px" }, table.table),
    el("div", { class: "card scroll" }, words(first, true),
      rest.length ? el("details", {}, el("summary", {}, `${rest.length} more: long calculations, and columns that nobody asked about yet`), words(rest, false)) : null));
}

const WIDTHS = [["18%", "Column"], ["18%", "Means"], ["24%", "People wrote"], ["14%", "Learned from"], ["16%", "Asked"], ["10%", "In memory"]];
const columns = () => el("colgroup", {}, WIDTHS.map(([width]) => el("col", { style: `width: ${width}` })));
const heading = () => el("thead", {}, el("tr", {}, WIDTHS.map(([, text]) => el("th", { scope: "col" }, text))));

function oneLine(table, line, most, again) {
  const save = async (event) => {
    const text = event.target.value.trim();
    if (!text || text === line.means) return;
    await post("api/meaning", { table: table.key, column: line.column, meaning: text });
    again();
  };
  const isOwnName = line.learned_from === "names" && line.written.every((name) => name === line.column);
  const input = el("input", { type: "text", value: line.means || "", placeholder: "Not clear yet", maxlength: 100,
    class: !line.means ? "empty" : isOwnName ? "own" : null, "aria-label": `What does ${line.column} mean?`, onchange: save,
    onkeydown: (event) => { if (event.key === "Enter") event.target.blur(); } });
  const others = line.written.filter((name) => name !== line.column);
  const from = { AI: el("span", { class: "guess" }, "AI guess"), database: "a comment in PostgreSQL", you: "you",
    names: others.length ? "queries" : "its own name" }[line.learned_from];
  return el("tr", {},
    el("td", {}, el("span", { class: "mono" }, line.column)),
    el("td", {}, input),
    el("td", { class: others.length ? null : "muted" }, others.join(", ") || "no other name yet"),
    el("td", { class: from ? null : "muted" }, from || "nothing"),
    el("td", {}, el("div", { class: "bars", style: "font-size: 15px" }, el("div", {},
      line.asked ? el("i", { style: `width: ${Math.max(4, (100 * line.asked) / most)}px; background: var(--grey)` }) : null, String(line.asked)))),
    el("td", {}, line.in_memory ? el("b", { style: "color: var(--deep-blue)" }, "Yes") : el("span", { class: "muted" }, "No")));
}
