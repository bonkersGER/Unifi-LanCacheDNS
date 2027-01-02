import { count, initLanguage, lang, tr } from "./i18n.js";

const $ = (id) => document.getElementById(id);
const ACTIONS = ["add", "update", "remove"];

let overview = null;
let settings = null;
let services = [];
let connected = false;
const selected = new Set();

/** Baut Elemente ohne innerHTML, damit Texte aus fremden Quellen Text bleiben. */
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null));
  return node;
}

// Umbruch nur nach einem Doppelpunkt, sonst lässt sich der Fingerabdruck schlecht vergleichen
function fingerprintBox(value) {
  return el("p", { className: "fingerprint" }, ...value.split(/(?<=:)/).flatMap((part) => [part, el("wbr")]));
}

async function api(path, { method = "GET", body } = {}) {
  let response;
  try {
    response = await fetch(`/api/${path}`, {
      method,
      headers: {
        "X-Requested-By": "lcds",
        "X-Lang": lang,
        ...(body ? { "Content-Type": "application/json" } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error(tr("error.offline"));
  }
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  if (response.status === 401 && path !== "login") showLogin();
  const error = new Error(typeof data.detail === "string" ? data.detail : tr("error.input"));
  error.certificate = data.certificate;
  throw error;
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

function banner(text, certificate = null) {
  $("banner-text").textContent = text;
  $("banner").hidden = !text;
  $("open-certificate").hidden = !certificate;
}

async function load(refresh = false) {
  $("refresh").disabled = true;
  try {
    overview = await api(`overview${refresh ? "?refresh=true" : ""}`);
    services = overview.services;
    connected = Boolean(overview.server) && !overview.error;
    banner(overview.error, overview.certificate);
    render();
    if (overview.certificate && !document.querySelector("dialog[open]")) askCertificate(overview.certificate);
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
    renderActions();
  });
  const present = (service.ok ?? 0) + (service.outdated ?? 0);
  const amount = service.state === "off" || service.state === "unknown"
    ? count("records", service.total)
    : tr("n.of", { n: present, total: service.total });
  return el(
    "label",
    { className: "port", title: service.domains.join("\n") },
    box,
    el("strong", { textContent: service.title }),
    el(
      "span",
      { className: "state" },
      el("span", { className: `led ${service.state}` }),
      tr(`state.${service.state}`),
      el("span", { className: "count", textContent: amount }),
    ),
  );
}

function renderRoute() {
  document.querySelector(".route").classList.toggle("up", connected);
  const server = overview?.server;
  $("server-led").className = `led ${!overview ? "" : connected ? "active" : "bad"}`;
  $("server-title").textContent = server?.title ?? providerInfo(settings?.values.provider)?.title ?? tr("server");
  const details = [
    server?.version ? tr("server.version", server) : "",
    server?.site ? tr("server.site", server) : "",
  ].filter(Boolean);
  $("server-info").textContent = !overview
    ? tr("server.connecting")
    : server
      ? details.join(", ") || tr("server.connected")
      : tr("server.offline");
  const ip = settings?.values.lancache_ip;
  $("cache-info").textContent = !ip
    ? tr("cache.no_ip")
    : settings.ip_is_private
      ? ip
      : tr("cache.public_ip", { ip });
}

function render() {
  renderRoute();
  const visible = services.filter(matches);
  $("services").replaceChildren(...visible.map(port));
  $("empty").hidden = !overview || visible.length > 0;
  $("source").textContent = overview
    ? tr("services.source", {
        services: count("services", services.length),
        domains: count("domains", services.reduce((sum, s) => sum + s.total, 0)),
        source: tr(`source.${overview.source}`),
      })
    : "";
  renderAuto();
  renderActions();
}

function renderAuto() {
  const auto = overview?.auto;
  $("auto").hidden = !auto?.hours;
  if (!auto?.hours) return;
  const time = (seconds) => new Date(seconds * 1000).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" });
  const parts = [auto.checked_at ? tr("auto.checked", { time: time(auto.checked_at) }) : tr("auto.waiting")];
  if (auto.updated_at) parts.push(tr("auto.updated", { time: time(auto.updated_at), ...records(auto.records) }));
  if (auto.error) parts.push(tr("auto.failed", auto));
  $("auto").textContent = parts.join(" ");
  $("auto").classList.toggle("error", Boolean(auto.error));
}

function inUse() {
  return services.filter((s) => s.state !== "off" && s.state !== "unknown").map((s) => s.name);
}

function renderActions() {
  const n = selected.size;
  $("selection").textContent = n ? tr("selection", { services: count("services", n) }) : tr("selection.none");
  $("add").disabled = $("remove").disabled = !connected || !n;
  $("update").disabled = !connected || !inUse().length;
  $("update").textContent = tr(n ? "update" : "update.active");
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

const FIELDS = ["provider", "host", "user", "secret", "site", "lancache_ip", "record_ttl", "auto_update"];
const INTERVALS = [0, 1, 6, 12, 24, 168]; // Stunden
const PLACEHOLDERS = { unifi: "192.168.1.1", adguard: "http://192.168.1.2:3000", opnsense: "192.168.1.1" };

function providerInfo(name) {
  return settings?.providers.find((p) => p.name === name);
}

function useSettings(data) {
  settings = data;
  $("provider").replaceChildren(...settings.providers.map((p) => new Option(p.title, p.name)));
  renderIntervals(settings.values.auto_update);
  for (const name of FIELDS) $(name).value = settings.values[name];
  $("allow_http").checked = settings.values.allow_http;
  renderProvider();
  renderRoute();
}

function renderIntervals(hours) {
  // Per Umgebungsvariable sind auch andere Werte möglich.
  const values = [...new Set([...INTERVALS, hours])].sort((a, b) => a - b);
  $("auto_update").replaceChildren(
    ...values.map((n) => new Option(INTERVALS.includes(n) ? tr(`auto.${n}`) : tr("auto.other", { n }), n)),
  );
  $("auto_update").value = hours;
}

/** Zeigt nur die Felder, die der gewählte DNS-Server braucht. */
function renderProvider() {
  if (!settings) return;
  const info = providerInfo($("provider").value);
  const saved = info.name === settings.values.provider && settings.secret_set;
  const unifi = info.name === "unifi";
  for (const name of [...FIELDS, "allow_http"]) $(name).disabled = info.from_env.includes(name);
  $("env-hint").hidden = ![...FIELDS, "allow_http"].some((n) => info.from_env.includes(n));
  $("host").placeholder = PLACEHOLDERS[info.name];
  $("allow_http-row").hidden = !info.http;
  $("user-row").hidden = unifi;
  $("user").required = !unifi;
  $("user-label").textContent = unifi ? "" : tr(`user.${info.name}`);
  $("secret-label").textContent = tr(`secret.${info.name}`);
  $("secret").required = !saved;
  $("key-hint").textContent = saved ? tr("settings.key.saved") : tr(`hint.${info.name}`);
  $("site-row").hidden = !unifi;
  $("record_ttl-row").hidden = !info.has_ttl;
}

$("provider").addEventListener("change", () => {
  // Adresse und Zugangsdaten gehören immer zu genau einem DNS-Server.
  const same = $("provider").value === settings.values.provider;
  for (const name of ["host", "user"]) $(name).value = same ? settings.values[name] : "";
  $("secret").value = "";
  $("allow_http").checked = same && settings.values.allow_http;
  renderProvider();
});

$("open-settings").addEventListener("click", async () => {
  $("settings-error").textContent = "";
  try {
    useSettings(await api("settings"));
    $("settings").showModal();
  } catch (error) {
    banner(error.message);
  }
});
$("settings").querySelector("[data-close]").addEventListener("click", () => $("settings").close());
$("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = Object.fromEntries(FIELDS.map((name) => [name, $(name).value.trim()]));
  body.record_ttl = Number(body.record_ttl);
  body.auto_update = Number(body.auto_update);
  body.allow_http = $("allow_http").checked;
  try {
    useSettings(await api("settings", { method: "PUT", body }));
    $("cache-led").className = "led";
    $("settings").close();
    await load();
  } catch (error) {
    $("settings-error").textContent = error.message;
  }
});

// --- Zertifikat ---------------------------------------------------------

/** Zeigt den Fingerabdruck des DNS-Servers und speichert ihn erst nach Bestätigung. */
function askCertificate(certificate, problem = "") {
  const { host, fingerprint, expected, from_env: fromEnv, variable } = certificate;
  const title = tr(expected ? "cert.changed.title" : "cert.new.title");
  const body = [
    paragraph(tr(expected ? "cert.changed.text" : "cert.new.text", { host }), expected ? "error" : ""),
    heading(tr("cert.fingerprint")),
    fingerprintBox(fingerprint),
    expected ? heading(tr("cert.expected")) : null,
    expected ? fingerprintBox(expected) : null,
    paragraph(tr(fromEnv ? "cert.env" : "cert.help", { host, variable })),
    problem ? paragraph(problem, "error") : null,
  ];
  if (fromEnv) {
    work(title, body, [closeButton()]);
    return;
  }
  const confirm = button(
    tr("cert.confirm"),
    async () => {
      confirm.disabled = true;
      try {
        await api("certificate", { method: "POST", body: { fingerprint } });
        $("work").close();
      } catch (error) {
        await load(); // vielleicht zeigt der DNS-Server inzwischen wieder ein anderes
        if (!$("app").hidden) askCertificate(overview.certificate ?? certificate, error.message);
        return;
      }
      await load();
    },
    expected ? "primary danger" : "primary",
  );
  work(title, body, [closeButton("cancel"), confirm]);
}

$("open-certificate").addEventListener("click", () => askCertificate(overview.certificate));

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

/** Zeigt einen Fehler, bei Zertifikatsproblemen gleich die Bestätigung. */
function fail(title, error) {
  if (error.certificate) askCertificate(error.certificate);
  else work(title, [paragraph(error.message, "error")], [closeButton()]);
}

const closeButton = (key = "close") => button(tr(key), () => $("work").close());
const heading = (text) => el("h3", { textContent: text });
const paragraph = (text, className = "") => el("p", { textContent: text, className });
const list = (lines) => el("ul", { className: "list", tabIndex: 0 }, ...lines.map((t) => el("li", { textContent: t })));
const records = (n) => ({ records: count("records", n) });

$("work").addEventListener("cancel", (event) => {
  if (busy) event.preventDefault();
});

async function preview(action, force = false) {
  const target = { action, services: selected.size ? [...selected] : inUse(), force };
  const title = tr(`title.${action}`);
  work(title, [paragraph(tr("plan.loading"))], [closeButton("cancel")]);
  let plan;
  try {
    plan = await api("plan", { method: "POST", body: target });
  } catch (error) {
    fail(title, error);
    return;
  }
  const body = [];
  for (const kind of ["create", "update", "delete"]) {
    const hits = plan.actions.filter((a) => a.kind === kind);
    if (!hits.length) continue;
    body.push(heading(tr(`kind.${kind}`, records(hits.length))));
    body.push(list(hits.map((a) => (kind === "update" ? `${a.domain}  ${a.old_ip} → ${a.ip}` : a.domain))));
  }
  if (plan.conflicts.length) {
    body.push(heading(tr("plan.conflicts", records(plan.conflicts.length))));
    body.push(paragraph(tr("plan.conflicts.hint")));
    body.push(list(plan.conflicts.map((c) => `${c.domain}  ${c.value}`)));
  }
  if (action === "add" && (force || plan.conflicts.some((c) => c.type === "A"))) {
    const box = el("input", { type: "checkbox", checked: force });
    box.addEventListener("change", () => preview(action, box.checked));
    body.push(el("label", { className: "check" }, box, tr("plan.force")));
  }
  if (!plan.actions.length && !plan.pending) {
    body.push(paragraph(tr(plan.conflicts.length ? "plan.nothing_else" : "plan.nothing")));
    work(title, body, [closeButton()]);
    return;
  }
  if (plan.pending) body.push(paragraph(tr("plan.pending")));
  const { effect } = overview.server;
  if (effect !== "none") body.push(paragraph(tr(`effect.${effect}`)));
  const confirm = button(
    plan.actions.length ? tr(`confirm.${action}`, records(plan.actions.length)) : tr("plan.activate"),
    () => execute(title, { ...target, digest: plan.digest }),
    action === "remove" ? "primary danger" : "primary",
  );
  work(title, body, [closeButton("cancel"), confirm]);
}

async function execute(title, body) {
  busy = true;
  try {
    await follow(title, await api("apply", { method: "POST", body }));
  } catch (error) {
    fail(title, error);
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
    label.textContent = tr("job.progress", { n: bar.value, ...records(job.total) });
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
      paragraph(tr("job.done", records(job.done))),
      job.error ? paragraph(job.error, "error") : null,
      job.failed.length ? paragraph(tr("job.failed", records(job.failed.length)), "error") : null,
      job.failed.length ? list(job.failed.map((f) => `${f.domain}  ${f.error}`)) : null,
      job.skipped ? paragraph(tr("job.skipped", records(job.skipped))) : null,
      problems || overview.server?.effect !== "restarts" ? null : paragraph(tr("job.wait")),
    ],
    [closeButton()],
  );
}

for (const action of ACTIONS) $(action).addEventListener("click", () => preview(action));

// --- Funktionstest -----------------------------------------------------

$("verify").addEventListener("click", async () => {
  const title = tr("test.title");
  work(title, [paragraph(tr("test.loading"))], [closeButton("cancel")]);
  try {
    const { cache, total, failed, ipv6 } = await api("verify", { method: "POST", body: { services: inUse() } });
    $("cache-led").className = `led ${cache.ok ? "active" : "bad"}`;
    work(
      title,
      [
        paragraph(tr(cache.ok ? "test.cache_ok" : "test.cache_bad", cache), cache.ok ? "" : "error"),
        paragraph(
          total
            ? tr("test.domains", { n: total - failed.length, domains: count("domains", total) })
            : tr("test.no_services"),
        ),
        failed.length
          ? list(failed.map((f) => `${f.domain}  ${f.error || f.answers.join(", ") || tr("test.no_answer")}`))
          : null,
        failed.length && overview.server?.effect === "restarts" ? paragraph(tr("test.wait")) : null,
        ipv6.length ? paragraph(tr("test.ipv6", { domains: count("domains", ipv6.length) }), "error") : null,
      ],
      [closeButton()],
    );
  } catch (error) {
    fail(title, error);
  }
});

// --- Start -------------------------------------------------------------

async function start() {
  const data = await api("settings");
  $("login").hidden = true;
  $("app").hidden = false;
  useSettings(data);
  renderActions();
  if (!settings.complete) {
    $("settings").showModal();
  }
  await load();
}

async function languageChanged() {
  $("login-error").textContent = "";
  if (settings) renderIntervals(Number($("auto_update").value));
  renderProvider();
  if ($("app").hidden) return;
  render();
  await load(); // Fehlermeldungen kommen vom Server in der neuen Sprache
}

await initLanguage(languageChanged);
start().catch(() => {
  if ($("app").hidden) showLogin();
});
