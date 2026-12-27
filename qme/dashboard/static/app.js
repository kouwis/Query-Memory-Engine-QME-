// The page asks QME every second what happened, and draws the open tab again when something is new.
import { ago, el, get } from "./tools.js";
import { dictionaryPage } from "./dictionary.js";
import { livePage } from "./live.js";
import { memoryPage } from "./memory.js";
import { questionsPage } from "./questions.js";

const PAGES = { live: livePage, memory: memoryPage, questions: questionsPage, dictionary: dictionaryPage };
const KEEP = 300;                         // questions, as many as QME keeps

const state = { live: null, questions: [] };       // questions: the newest first
const page = document.getElementById("page");
let drawn = "";                           // what is on the screen now, to see if anything is new

function open() {
  const [name, more] = location.hash.slice(1).split("/");
  return { name: PAGES[name] ? name : "live", more };
}

async function look() {
  const last = state.questions.length ? state.questions[0].id : 0;
  let live;
  try {
    live = await get(`api/live?after=${last}`);
  } catch {
    document.getElementById("ended").hidden = false;
    return;
  }
  document.getElementById("ended").hidden = true;
  if (state.live && state.live.session !== live.session) {        // QME was started again: begin from zero
    state.live = null;
    state.questions = [];
    return look();
  }
  state.live = live;
  state.questions = [...live.done.reverse(), ...state.questions].slice(0, KEEP);
  header(live);
  await draw();
}

function header(live) {
  let changes = `changes are not followed, the memory is at most ${live.max_age_hours} h old`;
  if (live.following) {
    changes = live.seconds_since_change === null ? "following every change"
      : `last change seen ${ago(live.seconds_since_change)}`;
  }
  document.getElementById("database").replaceChildren(
    "PostgreSQL ", el("span", { class: "mono" }, live.database), `, ${changes}`);
}

async function draw(always = false) {
  const { name, more } = open();
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === `#${name}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (page.contains(document.activeElement) && document.activeElement.tagName === "INPUT" && !always) return;
  let result;
  try {
    result = await PAGES[name](state, more, () => draw(true));
  } catch (problem) {
    if (page.childElementCount) return;             // the next look tries again
    result = { key: String(problem), nodes: [el("p", { class: "lead" }, String(problem.message))] };
  }
  if (open().name !== name) return;                 // somebody clicked on another tab meanwhile
  const key = name + "/" + (more || "") + result.key;
  if (key === drawn && !always) return;
  drawn = key;
  const scrolled = page.querySelector(".list")?.scrollTop;
  page.replaceChildren(...result.nodes);
  if (scrolled) page.querySelector(".list")?.scrollTo(0, scrolled);
}

// A browser slows down the timers of a page that you are not looking at, but not those of a worker.
// So a page in the background also notices soon that QME was started again.
let looking = false;
const clock = new Worker("clock.js");
clock.onmessage = async () => {
  if (looking) return;
  looking = true;
  await look();
  looking = false;
};

window.addEventListener("hashchange", () => { scrollTo(0, 0); draw(true); });
window.addEventListener("resize", () => draw(true));
document.fonts.ready.then(() => clock.postMessage("start"));
