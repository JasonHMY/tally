/* Tally: the languages of the page. The words of each are a file in lang/, and only the one shown is fetched. */

const LS_LANG = "tally.lang.v1";
const LS_FIRST = "tally.first.v1";

/* locale: how numbers and dates are written where the browser names no region. units: 100,000,000 and 10,000. */
export const LANGS = {
  en: { name: "English", locale: "en-US" },
  zh: { name: "简体中文", locale: "zh-CN", units: ["亿", "万"] },
  "zh-Hant": { name: "繁體中文", locale: "zh-TW", units: ["億", "萬"] },
  ja: { name: "日本語", locale: "ja-JP", units: ["億", "万"] },
  ko: { name: "한국어", locale: "ko-KR", units: ["억", "만"] },
  es: { name: "Español", locale: "es-ES" },
  fr: { name: "Français", locale: "fr-FR" },
  de: { name: "Deutsch", locale: "de-DE" },
  "pt-BR": { name: "Português", locale: "pt-BR" },
  ru: { name: "Русский", locale: "ru-RU" },
};

/** The language here for a tag like pt-PT or zh-HK, if there is one. */
export function langOf(tag) {
  if (/^zh\b.*\b(hant|tw|hk|mo)\b/i.test(tag)) return "zh-Hant";
  const first = String(tag).toLowerCase().split("-")[0];
  return Object.keys(LANGS).find((id) => id.split("-")[0] === first);
}

const read = (key) => { try { return langOf(localStorage.getItem(key)); } catch { /* private mode */ } };
const keep = (key, id) => { try { id ? localStorage.setItem(key, id) : localStorage.removeItem(key); } catch { /* not remembered, still switched */ } };

const asked = globalThis.navigator?.languages ?? [];
const browsers = asked.map(langOf).find(Boolean) ?? "en";
let first = read(LS_FIRST) ?? browsers; // where nobody has picked one
let picking = "";
let turn = 0;
let latest; // the one asked for last
let lang, words, locale;

/** Of several asked for at once, the last one is shown. Whoever waits for an earlier one waits until that one is there. */
const show = (id) => (latest = fetched(id, ++turn));

async function fetched(id, mine) {
  let file;
  try {
    file = await import(`./lang/${id}.js`);
  } catch (error) {
    if (mine === turn) throw error;
  }
  if (mine !== turn) return latest;
  [words, lang] = [file.default, id];
  locale = asked.find((tag) => tag.includes("-") && langOf(tag) === id) ?? LANGS[id].locale;
}

/** The words are there. The page asks for its numbers meanwhile. */
export const ready = show(read(LS_LANG) ?? first).catch(() => show("en"));

export const getLang = () => lang;
export const getLocale = () => locale;

/** Picked by hand. */
export async function setLang(next) {
  const id = (picking = langOf(next) ?? "en");
  try {
    await show(id);
    if (lang === id) keep(LS_LANG, (first = id));
  } finally {
    if (picking === id) picking = "";
  }
}

/** Show what is picked now, perhaps in another tab or the other window of the Mac app. True when this page has changed. */
export async function followLang() {
  const id = read(LS_LANG) ?? first;
  if (picking || id === lang) return false;
  await show(id).catch(() => { /* the next time */ });
  return lang === id;
}

/** What the server says for those who have not picked. The next visit starts in it at once. */
export function startIn(next) {
  first = langOf(next) ?? browsers;
  keep(LS_FIRST, langOf(next));
  return followLang();
}

export const t = (key, values = {}) => words[key]?.replace(/\{(\w+)\}/g, (_, name) => values[name] ?? "") ?? key;

/** Several names in a row. */
export const listed = (names) => names.join(t("list"));
