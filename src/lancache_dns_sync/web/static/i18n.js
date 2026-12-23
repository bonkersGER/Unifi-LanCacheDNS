// Texte liegen in lang/en.json und lang/de.json. Elemente mit data-t bekommen den Text,
// data-t-label das aria-label und data-t-placeholder den Platzhalter.

const LANGUAGES = ["en", "de"];
const STORAGE_KEY = "lcds-lang";
const texts = {};

export let lang = "en";

export function tr(key, params = {}) {
  const text = texts[lang]?.[key] ?? texts.en?.[key] ?? key;
  return text.replace(/\{(\w+)\}/g, (_, name) => params[name] ?? "");
}

/** Anzahl mit passender Ein- oder Mehrzahl, z. B. count("records", 3). */
export function count(noun, n) {
  return tr(`n.${noun}.${n === 1 ? "one" : "other"}`, { n });
}

function preferred() {
  let saved = null;
  try {
    saved = localStorage.getItem(STORAGE_KEY);
  } catch {
    // Ohne Speicher entscheidet die Browsersprache.
  }
  if (LANGUAGES.includes(saved)) return saved;
  return navigator.language.toLowerCase().startsWith("de") ? "de" : "en";
}

function show(next) {
  lang = next;
  document.documentElement.lang = lang;
  for (const node of document.querySelectorAll("[data-t]")) node.textContent = tr(node.dataset.t);
  for (const node of document.querySelectorAll("[data-t-label]")) node.setAttribute("aria-label", tr(node.dataset.tLabel));
  for (const node of document.querySelectorAll("[data-t-placeholder]")) node.placeholder = tr(node.dataset.tPlaceholder);
  for (const node of document.querySelectorAll("[data-lang]")) {
    node.setAttribute("aria-pressed", String(node.dataset.lang === lang));
  }
}

/** Lädt die Texte, zeigt die Sprache an und ruft `changed` nach jedem Wechsel auf. */
export async function initLanguage(changed) {
  await Promise.all(
    LANGUAGES.map(async (name) => {
      const response = await fetch(`/static/lang/${name}.json`);
      texts[name] = await response.json();
    }),
  );
  show(preferred());
  for (const node of document.querySelectorAll("[data-lang]")) {
    node.addEventListener("click", () => {
      if (node.dataset.lang === lang) return;
      show(node.dataset.lang);
      try {
        localStorage.setItem(STORAGE_KEY, lang);
      } catch {
        // Die Wahl gilt dann nur bis zum Neuladen.
      }
      changed();
    });
  }
}
