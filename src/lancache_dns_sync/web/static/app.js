const $ = (id) => document.getElementById(id);

const STATES = {
  active: "aktiv",
  outdated: "veraltet",
  off: "aus",
  conflict: "Konflikt",
  unknown: "unbekannt",
};
const SOURCES = {
  github: "aktuell von GitHub geladen",
  cache: "GitHub nicht erreichbar, letzte gespeicherte Kopie",
  image: "GitHub nicht erreichbar, mitgelieferte Kopie",
};
const ACTIONS = {
  add: { title: "Einträge erstellen", verb: "schreiben" },
  update: { title: "Einträge aktualisieren", verb: "schreiben" },
  remove: { title: "Einträge löschen", verb: "löschen" },
};
const KINDS = { create: "Neu", update: "Ändern", delete: "Löschen" };

let services = [];
let connected = false;
const selected = new Set();

/** Baut Elemente ohne innerHTML, damit Texte aus fremden Quellen Text bleiben. */
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null));
  return node;
}

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const entries = (n) => plural(n, "Eintrag", "Einträge");

async function api(path, { method = "GET", body } = {}) {
  let response;
  try {
    response = await fetch(`/api/${path}`, {
      method,
      headers: { "X-Requested-By": "lcds", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error("Der Dienst ist nicht erreichbar.");
  }
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  if (response.status === 401 && path !== "login") showLogin();
  const detail = typeof data.detail === "string" ? data.detail : "Bitte die Eingaben prüfen.";
  throw new Error(detail);
}

// --- Anmeldung ---------------------------------------------------------

function showLogin() {
  for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  $("app").hidden = true;
  $("login").hidden = false;
  $("password").focus();
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-error").textContent = "";
  try {
    await api("login", { method: "POST", body: { password: $("password").value } });
    $("password").value = "";
    await start();
  } catch (error) {
    $("login-error").textContent = error.message;
  }
});

$("logout").addEventListener("click", async () => {
  await api("logout", { method: "POST" }).catch(() => {});
  showLogin();
});

// --- Übersicht ---------------------------------------------------------

function banner(text) {
  $("banner").textContent = text;
  $("banner").hidden = !text;
}

async function load(refresh = false) {
  $("refresh").disabled = true;
  try {
    const data = await api(`overview${refresh ? "?refresh=true" : ""}`);
    services = data.services;
    connected = Boolean(data.udm) && !data.error;
    banner(data.error);
    $("udm-led").className = `led ${connected ? "active" : "bad"}`;
    $("udm-info").textContent = data.udm
      ? `Network ${data.udm.version}, Site ${data.udm.site}`
      : "nicht verbunden";
    document.querySelector(".route").classList.toggle("up", connected);
    const total = services.reduce((sum, s) => sum + s.total, 0);
    $("source").textContent =
      `${services.length} Dienste mit ${total} Domains aus uklans/cache-domains (${SOURCES[data.source]})`;
    render();
  } catch (error) {
    banner(error.message);
  } finally {
    $("refresh").disabled = false;
  }
}

function matches(service) {
  const term = $("search").value.trim().toLowerCase();
  return !term || [service.name, service.title, ...service.domains].some((t) => t.toLowerCase().includes(term));
}

function port(service) {
  const box = el("input", { type: "checkbox", checked: selected.has(service.name) });
  box.addEventListener("change", () => {
    if (box.checked) selected.add(service.name);
    else selected.delete(service.name);
    updateActions();
  });
  const present = (service.ok ?? 0) + (service.outdated ?? 0);
  const count = service.state === "off" || service.state === "unknown"
    ? entries(service.total)
    : `${present} von ${service.total}`;
  return el(
    "label",
    { className: "port", title: service.domains.join("\n") },
    box,
    el("strong", { textContent: service.title }),
    el(
      "span",
      { className: "state" },
      el("span", { className: `led ${service.state}` }),
      STATES[service.state],
      el("span", { className: "count", textContent: count }),
    ),
  );
}

function render() {
  const visible = services.filter(matches);
  $("services").replaceChildren(...visible.map(port));
  $("empty").hidden = visible.length > 0;
  updateActions();
}

function inUse() {
  return services.filter((s) => s.state !== "off" && s.state !== "unknown").map((s) => s.name);
}

function updateActions() {
  const count = selected.size;
  $("selection").textContent = count ? `${plural(count, "Dienst", "Dienste")} ausgewählt` : "Kein Dienst ausgewählt";
  $("add").disabled = $("remove").disabled = !connected || !count;
  $("update").disabled = !connected || !inUse().length;
  $("update").textContent = count ? "Aktualisieren" : "Alle aktiven aktualisieren";
  $("verify").disabled = !connected;
}

$("search").addEventListener("input", render);
$("refresh").addEventListener("click", () => load(true));
$("select-all").addEventListener("click", () => {
  for (const service of services.filter(matches)) selected.add(service.name);
  render();
});
$("select-none").addEventListener("click", () => {
  selected.clear();
  render();
});

// --- Einstellungen -----------------------------------------------------

const FIELDS = ["unifi_host", "unifi_api_key", "unifi_site", "lancache_ip", "record_ttl"];

function fillSettings(settings) {
  for (const name of FIELDS) {
    $(name).value = settings.values[name];
    $(name).disabled = settings.from_env.includes(name);
  }
  $("unifi_api_key").required = !settings.api_key_set;
  $("key-hint").textContent = settings.api_key_set
    ? "Gespeichert. Leer lassen, um ihn zu behalten."
    : "In UniFi Network unter Einstellungen, Integrations anlegen.";
  $("env-hint").hidden = !settings.from_env.some((n) => FIELDS.includes(n));
  $("cache-info").textContent = settings.values.lancache_ip || "keine IP eingetragen";
  if (!settings.ip_is_private) {
    $("cache-info").textContent += " (keine private IP: Steam, EA und Riot umgehen den Cache)";
  }
}

async function openSettings() {
  $("settings-error").textContent = "";
  try {
    fillSettings(await api("settings"));
    $("settings").showModal();
  } catch (error) {
    banner(error.message);
  }
}

$("open-settings").addEventListener("click", openSettings);
$("settings").querySelector("[data-close]").addEventListener("click", () => $("settings").close());
$("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = Object.fromEntries(FIELDS.map((name) => [name, $(name).value.trim()]));
  body.record_ttl = Number(body.record_ttl);
  try {
    fillSettings(await api("settings", { method: "PUT", body }));
    $("cache-led").className = "led";
    $("settings").close();
    await load();
  } catch (error) {
    $("settings-error").textContent = error.message;
  }
});

// --- Vorschau und Ausführung -------------------------------------------

let busy = false;

function work(title, body, buttons) {
  $("work-title").textContent = title;
  $("work-body").replaceChildren(...body.filter((node) => node !== null));
  $("work-buttons").replaceChildren(...buttons);
  if (!$("work").open) $("work").showModal();
}

function button(text, onclick, className = "") {
  return el("button", { type: "button", textContent: text, onclick, className });
}

const closeButton = (text = "Schließen") => button(text, () => $("work").close());
const paragraph = (text, className = "") => el("p", { textContent: text, className });
const list = (lines) => el("ul", { className: "list", tabIndex: 0 }, ...lines.map((t) => el("li", { textContent: t })));

$("work").addEventListener("cancel", (event) => {
  if (busy) event.preventDefault();
});

async function preview(action, force = false) {
  const names = selected.size ? [...selected] : inUse();
  const target = { action, services: names, force };
  const { title } = ACTIONS[action];
  work(title, [paragraph("Vergleiche mit der UDM …")], [closeButton("Abbrechen")]);
  let plan;
  try {
    plan = await api("plan", { method: "POST", body: target });
  } catch (error) {
    work(title, [paragraph(error.message, "error")], [closeButton()]);
    return;
  }
  const body = [];
  for (const [kind, label] of Object.entries(KINDS)) {
    const hits = plan.actions.filter((a) => a.kind === kind);
    if (!hits.length) continue;
    body.push(el("h3", { textContent: `${label}: ${entries(hits.length)}` }));
    body.push(list(hits.map((a) => (kind === "update" ? `${a.domain}  ${a.old_ip} → ${a.ip}` : a.domain))));
  }
  if (plan.conflicts.length) {
    body.push(el("h3", { textContent: `Konflikte: ${entries(plan.conflicts.length)}` }));
    body.push(paragraph("Diese Domains haben schon einen anderen Eintrag. Er bleibt unverändert."));
    body.push(list(plan.conflicts.map((c) => `${c.domain}  ${c.value}`)));
  }
  const takeover = action === "add" && (force || plan.conflicts.some((c) => c.type === "A_RECORD"));
  if (takeover) {
    const box = el("input", { type: "checkbox", checked: force });
    box.addEventListener("change", () => preview(action, box.checked));
    body.push(el("label", { className: "check" }, box, "Vorhandene A-Einträge übernehmen und überschreiben"));
  }
  if (!plan.actions.length) {
    body.push(paragraph(plan.conflicts.length ? "Sonst gibt es nichts zu ändern." : "Alles ist auf dem aktuellen Stand."));
    work(title, body, [closeButton()]);
    return;
  }
  body.push(paragraph("Beim Schreiben startet die UDM ihren DNS-Dienst neu. DNS kann im ganzen Netz mehrmals kurz aussetzen."));
  const confirm = button(
    `${entries(plan.actions.length)} ${ACTIONS[action].verb}`,
    () => execute(action, { ...target, digest: plan.digest }),
    action === "remove" ? "primary danger" : "primary",
  );
  work(title, body, [closeButton("Abbrechen"), confirm]);
}

async function execute(action, body) {
  const { title } = ACTIONS[action];
  busy = true;
  try {
    await follow(title, await api("apply", { method: "POST", body }));
  } catch (error) {
    work(title, [paragraph(error.message, "error")], [closeButton()]);
  } finally {
    busy = false;
  }
  await load();
}

async function follow(title, job) {
  const bar = el("progress", { max: job.total || 1, value: 0 });
  const label = paragraph("");
  label.setAttribute("aria-live", "polite");
  work(title, [bar, label], []);
  while (true) {
    bar.value = job.done + job.failed.length;
    label.textContent = `${bar.value} von ${entries(job.total)}`;
    if (!job.running) break;
    await new Promise((resolve) => setTimeout(resolve, 400));
    // Während des DNS-Neustarts kann eine Abfrage scheitern, der Vorgang läuft trotzdem weiter.
    job = await api("job").catch((error) => {
      if ($("app").hidden) throw error;
      return job;
    });
  }
  const problems = job.failed.length + job.skipped > 0 || job.error;
  work(
    title,
    [
      paragraph(`${entries(job.done)} geschrieben oder gelöscht.`),
      job.error ? paragraph(job.error, "error") : null,
      job.failed.length ? paragraph(`${entries(job.failed.length)} fehlgeschlagen:`, "error") : null,
      job.failed.length ? list(job.failed.map((f) => `${f.domain}  ${f.error}`)) : null,
      job.skipped ? paragraph(`${entries(job.skipped)} nicht mehr versucht.`) : null,
      problems ? null : paragraph("Die UDM braucht bis zu 45 Sekunden, bis sie danach antwortet."),
    ],
    [closeButton()],
  );
}

for (const action of Object.keys(ACTIONS)) $(action).addEventListener("click", () => preview(action));

// --- Funktionstest -----------------------------------------------------

$("verify").addEventListener("click", async () => {
  const title = "Funktionstest";
  work(title, [paragraph("Frage den DNS der UDM und den LanCache ab …")], [closeButton("Abbrechen")]);
  try {
    const result = await api("verify", { method: "POST", body: { services: inUse() } });
    $("cache-led").className = `led ${result.cache.ok ? "active" : "bad"}`;
    work(
      title,
      [
        paragraph(
          result.cache.ok
            ? `LanCache ${result.cache.ip} antwortet (${result.cache.note}).`
            : `LanCache ${result.cache.ip}: ${result.cache.note}.`,
          result.cache.ok ? "" : "error",
        ),
        paragraph(
          result.total
            ? `${result.total - result.failed.length} von ${result.total} Domains zeigen auf den LanCache.`
            : "Es ist noch kein Dienst eingerichtet.",
        ),
        result.failed.length
          ? list(result.failed.map((f) => `${f.domain}  ${f.error || f.answers.join(", ") || "keine Antwort"}`))
          : null,
        result.failed.length ? paragraph("Neue Einträge brauchen bis zu 45 Sekunden.") : null,
        result.ipv6.length
          ? paragraph(
              `${plural(result.ipv6.length, "Domain hat", "Domains haben")} zusätzlich eine IPv6-Antwort. ` +
                "Clients mit IPv6 können den Cache dort umgehen.",
              "error",
            )
          : null,
      ],
      [closeButton()],
    );
  } catch (error) {
    work(title, [paragraph(error.message, "error")], [closeButton()]);
  }
});

// --- Start -------------------------------------------------------------

async function start() {
  const settings = await api("settings");
  $("login").hidden = true;
  $("app").hidden = false;
  fillSettings(settings);
  if (!settings.api_key_set || !settings.values.unifi_host || !settings.values.lancache_ip) {
    $("settings").showModal();
  }
  await load();
}

start().catch(() => {
  if ($("app").hidden) showLogin();
});
