"use strict";

const $ = id => document.getElementById(id);
const providers = {chatgpt_search: "ChatGPT Search", grok: "Grok", google_ai_overviews: "Google AI Overviews"};
const statuses = {
  done: "Готово", partial: "Неполный отчёт", paused: "На паузе",
  failed: "Ошибка", running: "Идёт замер", queued: "В очереди"
};
const stages = {
  "1": "Приём ссылки", "2": "Загрузка страницы", "3-5": "План опроса",
  "6": "Опрос сервисов", "7": "Сбор ответов", "8": "Поиск конкурентов",
  "9": "Сайты конкурентов", "11-14": "Подготовка отчёта", "14": "Отчёт"
};
const errors = {
  bad_request: "Проверьте данные и повторите попытку.",
  forbidden: "Нет доступа. Обновите страницу и войдите заново.",
  not_found: "Запись не найдена или срок ссылки истёк.",
  too_many_requests: "Слишком много попыток. Попробуйте через минуту.",
  fetch_disabled: "Загрузка страниц отключена на сервере.",
  conflict: "Запись изменилась. Обновите замер перед продолжением.",
  invalid_input: "Проверьте формат данных.",
  invalid_audit: "Файл не прошёл проверку формата GeoLab.",
  request_entity_too_large: "Слишком большой объём данных.",
  invalid_url: "Нужна публичная HTTPS-ссылка без логина и пароля.",
  url_too_long: "Слишком длинная ссылка. Максимум 2048 символов.",
  invalid_authority: "Разрешён только стандартный порт HTTPS.",
  invalid_host: "Проверьте доменное имя сайта.",
  blocked_destination: "Адрес недоступен для публичной загрузки.",
  brand_in_question: "Уберите название клиента из вопросов.",
  offer_url_mismatch: "Ссылка в описании продукта должна совпадать с адресом замера.",
  invalid_source: "Проверьте ссылки на источники.",
  invalid_sources: "Слишком много источников. Максимум 64 в одном ответе.",
  invalid_text: "Проверьте текст ответа, ссылки и заголовки источников.",
  duplicate_id: "Идентификаторы должны быть уникальными.",
  duplicate_competitor: "У каждого конкурента должен быть свой идентификатор.",
  duplicate_question: "Вопросы не должны повторяться.",
  unknown_job: "Проверьте соответствие job_id в вопросах и id в jobs.",
  invalid_comparison: "В comparison укажите каждого конкурента один раз.",
  invalid_metrics: "В metrics укажите клиента и каждого конкурента один раз.",
  invalid_count: "Проверьте числа в метриках. Первых мест не может быть больше, чем рекомендаций.",
  cited_without_site: "Для конкурента без адреса укажите null в поле cited.",
  comparison_without_page: "Если страница конкурента не загрузилась, укажите null в полях features, price и terms.",
  too_many_attempts: "Уменьшите число вопросов. Максимум 120 попыток в замере.",
  unknown_answer: "Для обоснования нужны идентификаторы содержательных ответов.",
  coverage_mismatch: "Числа в coverage должны совпадать с итогами опроса.",
  no_usable_answers: "Нет содержательных ответов для расчёта.",
  page_unavailable: "Не удалось получить текст страницы.",
  interrupted: "Обработка прервалась. Запросы автоматически не повторяются.",
  live_stopped: "Сетевые запросы остановлены.",
  submission_unknown: "Статус отправки неизвестен. Не повторяйте запрос, пока не проверите его у провайдера.",
  operator_stop: "Замер остановлен оператором. Полученные данные сохранены.",
  analysis_unavailable: "Анализ недоступен. Проверьте подключение модели.",
  invalid_stage_data: "Данные этапа не прошли проверку.",
  stage_failed: "Не удалось завершить этап.",
  timeout: "Время ожидания истекло."
};
const dates = new Intl.DateTimeFormat("ru-RU", {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});
const shares = new Map();
let session, current, selectedId, poll, pendingStart, noticeTimer;
let pageToken = 0, dialogToken = 0, starting = false;

// Only static tag and attribute names. Model answers and page text stay text nodes.
function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (typeof attrs === "string") node.className = attrs;
  else for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, v);
  node.append(...children.flat().filter(c => c !== null && c !== undefined));
  return node;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}

function message(text, success = false, inDialog = false) {
  const box = inDialog && $("modal").open ? $("modal-notice") : $("notice");
  clearTimeout(noticeTimer);
  box.textContent = text;
  box.classList.toggle("success", success);
  box.hidden = false;
  noticeTimer = setTimeout(() => { box.hidden = true; }, success ? 3000 : 8000);
}

function on(target, handler, type = "click") {
  target.addEventListener(type, async event => {
    event.preventDefault();
    const control = event.submitter || target;
    if (control.disabled) return;
    // A previous request may finish after the operator has moved to another cell.
    const inDialog = $("modal").contains(target);
    const token = dialogToken;
    const ownsDialog = () => $("modal").open && dialogToken === token;
    control.disabled = true;
    try { await handler(ownsDialog); }
    catch (error) {
      if (!inDialog || ownsDialog() || !session?.authenticated) message(error.message, false, inDialog);
    } finally {
      control.disabled = false;
      if (target === $("start") && session?.authenticated) estimate();
    }
  });
  return target;
}

function button(text, fn, css = "", glyph) {
  return on(el("button", {type: "button", class: css}, glyph ? icon(glyph) : null, text), fn);
}

function external(url, text = url) {
  try {
    const parsed = new URL(url);
    if (parsed.protocol === "https:" && !parsed.username && !parsed.password) {
      return el("a", {href: parsed.href, target: "_blank", rel: "noopener noreferrer nofollow"}, text);
    }
  } catch { /* Invalid links stay inert. */ }
  return el("span", "", text);
}

function dialog(title, ...nodes) {
  dialogToken++;
  $("modal-heading").textContent = title;
  $("modal-body").replaceChildren(...nodes);
  $("modal-notice").hidden = true;
  $("notice").hidden = true;
  if (!$("modal").open) $("modal").showModal();
  $("modal").scrollTop = 0;
}

async function copy(text) {
  const token = dialogToken;
  try { await navigator.clipboard.writeText(text); }
  catch { throw new Error("Буфер обмена недоступен. Скопируйте текст вручную."); }
  if ($("modal").open && dialogToken === token) message("Скопировано", true, true);
}

async function api(path, payload, headers = {}) {
  const url = new URL("/api/" + path, location.origin);
  if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) throw new Error("Неверный адрес API.");
  const request = {credentials: "same-origin", mode: "same-origin", cache: "no-store", redirect: "error", headers};
  const token = sessionStorage.getItem("geolab.session");
  if (token) headers.Authorization = "Bearer " + token;
  if (payload !== undefined) {
    request.method = "POST";
    request.body = JSON.stringify(payload);
    headers["Content-Type"] = "application/json";
    if (session?.csrf) headers["X-CSRF-Token"] = session.csrf;
  }
  let response, body;
  try {
    response = await fetch(url, request);
    body = await response.json();
  } catch {
    throw new Error("Сервер недоступен. Проверьте соединение и обновите данные.");
  }
  if (response.ok) return body;
  if (response.status === 401) {
    sessionStorage.removeItem("geolab.session");
    if (path === "login") throw new Error("Неверный ключ оператора.");
    setSession({authenticated: false, local: session.local});
    throw new Error("Сеанс завершён. Войдите заново.");
  }
  const [field, cause] = (body.detail || "").split(" - ");
  const explanation = errors[cause] || errors[body.error] || "Ошибка сервера (" + (body.error || response.status) + ").";
  throw new Error(explanation + (field ? " Поле " + field : ""));
}

function setSession(info) {
  if (info.authenticated && info.local && info.token) {
    sessionStorage.setItem("geolab.session", info.token);
    delete info.token;
  }
  if (!info.authenticated || !info.local) sessionStorage.removeItem("geolab.session");
  session = info;
  $("loading").hidden = true;
  $("connection").textContent = info.local ? "Локальный сервер" : "Сервер команды";
  $("connection").hidden = false;
  $("local-key").hidden = !info.local;
  $("auth").hidden = info.authenticated;
  for (const id of ["workspace", "logout", "toggle-nav"]) $(id).hidden = !info.authenticated;
  $("secret").value = "";
  $("secret").type = "password";
  $("reveal").setAttribute("aria-pressed", "false");
  $("reveal").setAttribute("aria-label", "Показать ключ");
  $("notice").hidden = true;
  if (!info.authenticated) {
    setNav(false);
    clearTimeout(poll);
    pageToken++;
    selectedId = current = pendingStart = null;
    shares.clear();
    $("modal").close();
    document.title = "Вход · GeoLab";
    for (const id of ["recent", "audit", "modal-body", "usage"]) $(id).replaceChildren();
    $("start").reset();
    return;
  }
  $("providers").replaceChildren(...info.providers.map(provider => el("label", "chip",
    el("input", {type: "checkbox", value: provider, checked: ""}), providers[provider])));
  newAudit();
}

function setNav(open) {
  $("sidebar").classList.toggle("open", open);
  $("toggle-nav").setAttribute("aria-expanded", String(open));
}

function newAudit() {
  clearTimeout(poll);
  selectedId = current = pendingStart = null;
  pageToken++;
  setNav(false);
  $("audit").hidden = true;
  $("create").hidden = false;
  $("audit").replaceChildren();
  $("start").reset();
  estimate();
  document.title = "Новый замер · GeoLab";
  window.scrollTo(0, 0);
  refreshSidebar().catch(error => message(error.message));
}

function config() {
  return {
    providers: [...$("providers").querySelectorAll(":checked")].map(input => input.value),
    repeats: Number($("repeats").value)
  };
}

function estimate() {
  const {providers: choices, repeats} = config();
  const count = choices.length * repeats;
  const enabled = session.fetch_enabled && !session.live_stopped;
  $("settings").hidden = $("estimate").hidden = !enabled;
  $("url").disabled = !enabled;
  $("begin").disabled = !count || !enabled || starting;
  $("offline").hidden = enabled || session.live_stopped;
  $("halted").hidden = !session.live_stopped;
  $("fetch-tip").hidden = !session.local;
  $("estimate").textContent = !count ? "Выберите хотя бы один сервис."
    : "Попыток на вопрос — " + count + ". Ответы вносятся вручную."
      + (session.business_enabled ? "" : " План и анализ загружаются в JSON.");
}

async function start(fixture) {
  if (starting) return;
  const data = fixture
    ? {url: session.sample_url, mode: "fixture"}
    : {url: $("url").value.trim(), mode: "manual", config: config()};
  const signature = JSON.stringify(data);
  // Keep the key on transport failure. A deliberate new audit gets a new identity.
  if (pendingStart?.signature !== signature) pendingStart = {signature, key: crypto.randomUUID()};
  const token = pageToken;
  starting = $("sample").disabled = $("begin").disabled = true;
  $("settings").inert = true;
  try {
    const record = await api("start", data, {"Idempotency-Key": pendingStart.key});
    pendingStart = null;
    if (token === pageToken) await openAudit(record.audit_id);
    else if (session.authenticated) await refreshSidebar();
  } finally {
    starting = $("sample").disabled = false;
    $("settings").inert = false;
    if (session.authenticated) estimate();
  }
}

function badge(a) {
  const status = a.error_code === "operator_stop" ? "Остановлен" : statuses[a.status];
  return el("span", "badge " + a.status, status);
}

function time(a) { return dates.format(new Date(a.created_at * 1000)); }
function endpoint(a) { return "audits/" + encodeURIComponent(a.audit_id); }
function host(a) { return new URL(a.url).hostname.replace(/^www\./, ""); }

async function refreshSidebar() {
  const token = pageToken;
  const [info, history] = await Promise.all([api("session"), api("audits")]);
  if (pageToken !== token || !info.authenticated) return;
  session = info;
  estimate();
  const limits = {pages: "Страницы", survey: "Попытки", analysis: "Анализ", olostep: "Olostep"};
  $("usage").replaceChildren(...Object.entries(limits).map(([key, title]) => {
    const used = info.usage[key] || 0;
    const limit = info.limits[key] || 0;
    return el("div", "quota", el("span", "", title), el("span", "", limit ? used + " / " + limit : "Выкл."),
      limit ? el("progress", {value: used, max: limit, "aria-label": title}) : null);
  }));
  const rows = history.audits.map(a => {
    const item = button(el("span", "history-entry", el("strong", "", host(a)),
      el("small", "", time(a), a.imported || a.imported_from ? " · Импорт" : a.mode === "fixture" ? " · Пример" : ""), badge(a)),
    () => openAudit(a.audit_id), "history-item");
    item.title = a.url;
    if (current?.audit_id === a.audit_id) item.setAttribute("aria-current", "page");
    return item;
  });
  $("recent").replaceChildren(...(rows.length ? rows : [
    el("div", "empty", icon("history"), "Здесь появятся ваши замеры")
  ]));
}

async function openAudit(id, scroll = true) {
  clearTimeout(poll);
  selectedId = id;
  const token = ++pageToken;
  setNav(false);
  const load = async () => {
    const data = await api("audits/" + encodeURIComponent(id));
    if (token !== pageToken) return;
    const first = current?.audit_id !== id;
    current = data;
    $("create").hidden = true;
    $("audit").hidden = false;
    renderAudit(data);
    if (scroll && first) window.scrollTo(0, 0);
    const running = ["queued", "running"].includes(data.status);
    if (running) poll = setTimeout(() => load().catch(e => message(e.message)), 1100);
    if (first || !running) await refreshSidebar();
  };
  await load();
}

function download(a, content, format, suffix = "") {
  const blob = new Blob([content], {type: format === "html" ? "text/html;charset=utf-8" : "application/json"});
  const href = URL.createObjectURL(blob);
  el("a", {href, download: "geolab-" + a.audit_id + suffix + "." + format}).click();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}

function exportAudit(a) {
  download(a, JSON.stringify(a, null, 2), "json");
}

function importAudit() {
  setNav(false);
  const file = el("input", {type: "file", required: "", accept: ".json,application/json"});
  const form = el("form", "fields",
    el("p", "", "Выберите готовый или неполный отчёт GeoLab. Запросов к ИИ и сайтам не будет."),
    el("label", "", "Файл JSON версии 1 · до 8 МиБ", file),
    el("small", "", "На сервер поступит весь файл, включая исходные ответы и тексты страниц. Отчёт останется закрытым до публикации."),
    el("button", "primary", "Импортировать", icon("upload")));
  let key = crypto.randomUUID();
  file.addEventListener("change", () => { key = crypto.randomUUID(); $("modal-notice").hidden = true; });
  on(form, async ownsDialog => {
    const source = file.files[0];
    if (!source || source.size > 8 * 1024 * 1024) throw new Error("Выберите файл JSON до 8 МиБ.");
    const requestKey = key;
    let audit;
    try { audit = JSON.parse(await source.text()); }
    catch { throw new Error("Не удалось прочитать файл. Проверьте формат JSON и кодировку UTF-8."); }
    if (audit?.schema_version !== 1 || !["done", "partial"].includes(audit.status) || !audit.report) {
      throw new Error("Нужен готовый или неполный отчёт GeoLab версии 1.");
    }
    if (!ownsDialog() || key !== requestKey) return;
    const record = await api("import", {audit}, {"Idempotency-Key": requestKey});
    if (ownsDialog()) {
      $("modal").close();
      await openAudit(record.audit_id);
    } else if (session.authenticated) await refreshSidebar();
  }, "submit");
  dialog("Импорт замера", form);
}

async function refreshAfterSave(a, ownsDialog) {
  if (ownsDialog()) $("modal").close();
  if (selectedId === a.audit_id) await openAudit(a.audit_id, false);
  else if (session.authenticated) await refreshSidebar();
}

function confirmStageChange(a, action) {
  const resume = action === "resume";
  const label = resume ? "Продолжить вручную" : "Остановить замер";
  const description = resume
    ? "Прогресс сохранится. Оставшиеся этапы нужно заполнить вручную. GeoLab может загрузить недостающие HTTPS-страницы. Повторных запросов к ИИ не будет."
    : "Уже полученные ответы сохранятся. Если запрос отправлен, остановка не отменит его у провайдера.";
  dialog(label + "?", el("p", "", description), button(label, async ownsDialog => {
    await api(endpoint(a) + "/" + action, {});
    await refreshAfterSave(a, ownsDialog);
  }, resume ? "primary" : "danger", resume ? "arrow" : "stop"));
}

function renderAudit(a) {
  const name = a.plan?.offer.brand || host(a);
  document.title = name + " · GeoLab";
  const finished = ["done", "partial"].includes(a.status);
  const active = ["queued", "running"].includes(a.status);
  const awaiting = a.status === "paused" && a.error_code?.startsWith("awaiting_");
  const controls = el("div", "row tools",
    button("Обновить", () => openAudit(a.audit_id, false), "ghost", "refresh"),
    button("JSON", () => exportAudit(a), "", "download"),
    (active || awaiting) ? button("Остановить", () => confirmStageChange(a, "stop"), "warn", "stop") : null,
    a.can_resume ? button("Продолжить вручную", () => confirmStageChange(a, "resume"), "primary", "arrow") : null,
    finished ? button("Поделиться", () => publish(a), "primary", "link") : null);
  const head = el("div", "audit-head",
    el("div", "row", badge(a),
      a.mode === "fixture" ? el("span", "badge mint", icon("lab"), "Симуляция") : null,
      a.imported_from ? el("span", "badge", icon("upload"), "Импорт JSON") : null,
      el("small", "", time(a))),
    el("div", "section-title", el("h1", "", name), controls),
    el("div", "address", external(a.url)));
  const sections = [head];
  if (active || awaiting) {
    const step = el("div", "step", el("strong", "", "Этап " + a.stage + " · " + (stages[a.stage] || a.stage)),
      el("span", "", awaiting ? "Нужны данные" : statuses[a.status]));
    if (active) step.append(el("progress", {"aria-label": "Выполняется замер"}));
    sections.push(step);
  } else if (!finished) {
    const code = a.error_code || "stage_failed";
    const reason = code.startsWith("quota_") ? "Исчерпан лимит проекта." : errors[code] || "Замер приостановлен.";
    sections.push(el("div", "step problem", el("strong", "", reason),
      el("small", "", "Этап " + a.stage + " · " + (a.page?.error_code || code))));
  }
  if (awaiting && a.error_code !== "awaiting_answers") sections.push(handoffPanel(a));
  if (finished && a.report) sections.push(...reportPanels(a));
  if (a.attempts?.length) sections.push(matrix(a));
  if (a.page) sections.push(pagePanel(a));
  $("audit").replaceChildren(...sections);
}

function table(headings, rows, css) {
  const head = el("tr", "", headings.map(heading => el("th", {scope: "col"}, heading)));
  rows.forEach(row => [...row.cells].forEach((cell, i) => { cell.dataset.label = headings[i]; }));
  return el("div", "table-wrap", el("table", css, el("thead", "", head), el("tbody", "", rows)));
}

function reportPanels(a) {
  const {coverage, metrics, actions, comparison} = a.report;
  const isClient = row => row.brand === a.plan.offer.brand;
  const brands = [...metrics].sort((a, b) => Number(isClient(b)) - Number(isClient(a)));
  const percent = row => coverage.ok
    ? (row.recommended / coverage.ok).toLocaleString("ru-RU", {style: "percent", maximumFractionDigits: 1})
    : "—";
  const rows = brands.map(row => el("tr", isClient(row) ? "client" : "",
    el("th", {scope: "row"}, row.brand),
    el("td", "", el("div", "bar", el("progress", {max: coverage.ok || 1, value: row.recommended,
      "aria-label": "Доля рекомендаций " + row.brand}), percent(row))),
    ...[row.mentioned, row.recommended, row.first, row.cited].map(n => el("td", "", n ?? "—"))));
  const score = el("section", "panel score",
    el("div", "section-title", el("h2", "", "Видимость в ответах"),
      el("span", "sample-size", "В расчёте " + coverage.ok + " из " + coverage.planned + " попыток")),
    el("div", "scoreline", el("strong", "", percent(brands[0])),
      el("span", "", "Клиента рекомендуют в " + brands[0].recommended + " из " + coverage.ok + " ответов")),
    table(["Бренд", "Доля рекомендаций", "Упоминания", "Рекомендации", "1-е место", "Ссылки"], rows, "metrics"));
  const sections = [score];
  if (actions.length) {
    const suggestions = actions.map(item => {
      const links = item.answer_ids.map(id => {
        const answer = a.answers.find(answer => answer.id === id);
        return button(providers[answer.provider] + " · " + answer.id, () => answerDialog(a, answer), "reference");
      });
      return el("article", "suggestion", el("h3", "", item.action), el("p", "", item.observation),
        external(item.target_url), el("div", "row", links));
    });
    sections.push(el("section", "panel", el("h2", "", "Рекомендации"), suggestions));
  }
  if (comparison.length) {
    const rows = comparison.map(item => {
      const rival = a.competitors.find(r => r.id === item.competitor_id);
      return el("tr", "", el("th", {scope: "row"}, external(rival.url, rival.name)),
        el("td", "", item.features?.join(", ") || "—"), el("td", "", item.price || "—"),
        el("td", "", item.terms || "—"));
    });
    sections.push(el("details", "panel", el("summary", "", "Предложения конкурентов"),
      table(["Конкурент", "Особенности", "Цена", "Условия"], rows, "rivals")));
  }
  return sections;
}

function pagePanel(a) {
  const details = el("details", "panel", el("summary", "", "Собранные страницы"));
  for (const page of [a.page, ...(a.pages || [])]) {
    const name = page.competitor_id
      ? a.competitors.find(c => c.id === page.competitor_id)?.name
      : "Клиент";
    details.append(el("section", "page", el("strong", "", name), external(page.url, page.url || "Сайт неизвестен"),
      el("div", "raw", page.status === "ok" ? page.text : "Страница недоступна · " + page.error_code)));
  }
  return details;
}

function handoffPanel(a) {
  const stage = a.error_code.slice("awaiting_".length);
  const [label, help] = {
    plan: ["План опроса", "Для этапа 3 скачайте адрес и текст страницы. После этапов 3–5 вставьте план с полями offer, jobs и questions. Ссылка в offer.url должна совпадать с адресом замера."],
    competitors: ["Конкуренты", "Массив объектов с полями id, name, url и answer_ids. Если конкурентов нет, передайте []."],
    report: ["Результат анализа", "Объект с полями coverage, metrics, comparison и actions. Привяжите действия к ответам через answer_ids."]
  }[stage];
  const input = el("textarea", {required: "", rows: 6, spellcheck: "false",
    placeholder: "Вставьте JSON · " + stage, "aria-label": label + " в JSON"});
  const form = el("form", "panel handoff",
    el("h2", "", label), el("p", "", help), input, el("div", "row",
      el("button", "primary", "Продолжить", icon("arrow")),
      stage === "plan" ? button("Скачать вход для этапа 3", () => {
        const payload = {url: a.page.url, page_text: a.page.text};
        download(a, JSON.stringify(payload, null, 2), "json", "-step3");
      }, "", "download") : null,
      button("Скачать данные замера", () => exportAudit(a), "ghost", "download")));
  return on(form, async () => {
    let data;
    try { data = JSON.parse(input.value); }
    catch { throw new Error("Проверьте синтаксис JSON."); }
    await api(endpoint(a) + "/inputs/" + stage, {data});
    if (selectedId === a.audit_id) await openAudit(a.audit_id, false);
  }, "submit");
}

const answerLabels = {
  ok: "Ответ", error: "Ошибка", no_overview: "Нет обзора", waiting: "Нет данных", locked: "В обработке"
};
const editable = (a, attempt) => a.error_code === "awaiting_answers"
  && !a.batches?.[attempt.provider + ":" + attempt.repeat];
const questionOf = (a, row) => a.plan.questions.find(q => q.id === row.question_id);
const answerOf = (a, row) => a.answers.find(answer => answer.id === row.id);
const attemptTitle = item => providers[item.provider] + " · Повтор " + item.repeat;

function matrix(a) {
  const providersUsed = a.config.providers;
  const rows = a.plan.questions.map((question, i) => {
    const label = el("th", {scope: "row"}, el("small", "", "Вопрос " + (i + 1)), question.text);
    const cells = providersUsed.map(provider => {
      const attempts = a.attempts.filter(row => row.provider === provider && row.question_id === question.id);
      return el("td", "", el("div", "slots", attempts.map(attempt => {
        const answer = answerOf(a, attempt);
        const state = answer?.status || (a.batches?.[provider + ":" + attempt.repeat] ? "locked" : "waiting");
        const canAdd = !answer && editable(a, attempt);
        const glyph = {ok: "check", error: "close", no_overview: "minus", locked: "refresh"}[state];
        const slot = button(String(attempt.repeat), () => answerDialog(a, attempt),
          "slot " + state, glyph || (canAdd ? "plus" : null));
        slot.disabled = !answer && !canAdd;
        slot.title = attemptTitle(attempt) + " · " + (canAdd ? "Добавить ответ" : answerLabels[state]);
        slot.setAttribute("aria-label", "Вопрос " + (i + 1) + " · " + slot.title);
        return slot;
      })));
    });
    return el("tr", "", label, cells);
  });
  const {completed, planned, ok} = a.progress;
  const help = a.error_code === "awaiting_answers"
    ? "Выберите свободную ячейку, чтобы внести ответ вручную." : "Нажмите на ячейку, чтобы посмотреть ответ и источники.";
  return el("section", "panel answers",
    el("div", "section-title", el("h2", "", "Ответы ИИ"), el("span", "sample-size", "Сохранено " + completed + " из " + planned)),
    el("progress", {max: planned, value: completed, "aria-label": "Сохранено попыток"}),
    el("p", "", help),
    table(["Вопрос покупателя", ...providersUsed.map(p => providers[p])], rows, "matrix"),
    el("div", "row legend",
      el("span", "ok", icon("check"), "Ответы · " + ok),
      el("span", "error", icon("close"), "Ошибки · " + a.answers.filter(x => x.status === "error").length),
      el("span", "no_overview", icon("minus"), "Без обзора · " + a.answers.filter(x => x.status === "no_overview").length)));
}

function answerDialog(a, attempt) {
  const answer = answerOf(a, attempt);
  const q = questionOf(a, attempt);
  const question = el("div", "question", el("span", "", q.text),
    button("Скопировать вопрос", () => copy(q.text), "ghost", "copy"));
  if (!answer) {
    dialog(attemptTitle(attempt), question, answerForm(a, attempt));
    return;
  }
  const origin = {fixture: "Симуляция", olostep: "Olostep", manual: "Ручной ввод", imported: "Импорт"}[answer.origin];
  const sections = [question, el("div", "row",
    el("span", "badge " + answer.status, answerLabels[answer.status]),
    el("small", "", [answer.id, origin, answer.error_code].filter(Boolean).join(" · ")))];
  if (answer.text) sections.push(el("div", "raw", answer.text));
  if (answer.sources.length) sections.push(el("h3", "", "Источники"),
    el("ul", "sources", answer.sources.map(s => el("li", "", external(s.url, s.title || s.url)))));
  dialog(attemptTitle(attempt), ...sections);
}

function answerForm(a, attempt) {
  const status = el("select", {}, el("option", {value: "ok"}, "Есть ответ"),
    attempt.provider === "google_ai_overviews" ? el("option", {value: "no_overview"}, "Нет ИИ-обзора") : null,
    el("option", {value: "error"}, "Ошибка"));
  const text = el("textarea", {rows: 6, maxlength: 64000, placeholder: "Вставьте исходный ответ сервиса"});
  const sources = el("textarea", {rows: 3, placeholder: "https://example.com Название страницы", spellcheck: "false"});
  const code = el("select", {}, el("option", {value: "timeout"}, "Время ожидания истекло"),
    el("option", {value: "unavailable"}, "Сервис недоступен"),
    el("option", {value: "provider_error"}, "Другая ошибка"));
  const response = el("div", "fields", el("label", "", "Текст ответа", text),
    el("label", "", "Источники · по одному URL с названием на строку", sources));
  const reason = el("label", "", "Причина", code);
  const update = () => {
    reason.hidden = status.value !== "error";
    response.hidden = status.value !== "ok";
    text.required = !response.hidden;
  };
  update();
  status.addEventListener("change", update);
  const form = el("form", "fields", el("label", "", "Результат", status), response, reason,
    el("button", "primary", "Сохранить ответ", icon("check")));
  return on(form, async ownsDialog => {
    const data = {status: status.value};
    if (status.value === "ok") {
      data.text = text.value;
      data.sources = sources.value.split("\n").map(line => line.trim()).filter(Boolean).map(line => {
        const [url, ...title] = line.split(/\s+/);
        return {url, title: title.join(" ")};
      });
    }
    if (status.value === "error") data.error_code = code.value;
    await api(endpoint(a) + "/answers/" + encodeURIComponent(attempt.id), data);
    await refreshAfterSave(a, ownsDialog);
  }, "submit");
}

function publish(a, previous = null) {
  const saved = shares.get(a.audit_id);
  if (saved && saved.until > Date.now() && !previous) {
    showLink(a, saved, []);
    return;
  }
  const items = a.answers.map(answer => {
    const check = el("input", {type: "checkbox", value: answer.id});
    check.checked = previous?.includes(answer.id) ?? false;
    const description = answer.id + " · " + attemptTitle(answer) + " · " + answerLabels[answer.status];
    return el("label", "share-choice", check, el("span", "", el("strong", "", description),
      el("small", "", questionOf(a, answer).text)));
  });
  const all = el("input", {type: "checkbox"});
  const list = el("div", "share-list", items);
  const boxes = [...list.querySelectorAll("input")];
  const hint = el("p", "note");
  function selection() {
    const ids = boxes.filter(box => box.checked).map(box => box.value);
    all.checked = ids.length === boxes.length;
    all.indeterminate = !all.checked && ids.length > 0;
    const count = a.report.actions.filter(action => action.answer_ids.every(id => ids.includes(id))).length;
    hint.textContent = "Выбрано ответов — " + ids.length + ". Рекомендаций в отчёте — " + count + ".";
    return ids;
  }
  selection();
  list.addEventListener("change", selection);
  all.addEventListener("change", () => { boxes.forEach(box => { box.checked = all.checked; }); selection(); });
  const share = button("Создать ссылку на 1 час", async ownsDialog => {
    const result = await api(endpoint(a) + "/publish", {answer_ids: selection(), ttl: 3600});
    if (!session.authenticated) return;
    const record = {token: result.share_id, until: Date.now() + result.ttl * 1000};
    shares.set(a.audit_id, record);
    if (ownsDialog()) showLink(a, record, selection());
  }, "primary", "link");
  const html = button("Скачать HTML", async () => {
    const result = await api(endpoint(a) + "/export", {answer_ids: selection()});
    download(a, result.html, "html");
  }, "", "download");
  dialog("Поделиться отчётом",
    el("p", "", "В отчёт войдут продукт, сравнение и метрики. Выберите ответы, которые можно показать вместе с вопросами и источниками. Для каждого совета нужны все связанные ответы."),
    el("label", "row check-all", all, "Выбрать все"), list, hint, el("div", "row", share, html),
    el("small", "", "Файл HTML доступен без сети и не имеет срока действия."),
    button("Отозвать все ссылки", () => confirmRevoke(a, selection()), "ghost"));
}

function showLink(a, record, selected) {
  const url = new URL("/r/" + encodeURIComponent(record.token), location.origin).href;
  const life = "Доступ до " + dates.format(new Date(record.until)) + ".";
  dialog("Ссылка на отчёт", el("p", "", life + (session.local ? " Работает только на этом компьютере." : "")),
    el("a", {href: url, target: "_blank", rel: "noopener noreferrer"}, url),
    el("div", "row", button("Скопировать", () => copy(url), "primary", "copy"),
      button("Отозвать ссылку", ownsDialog => revoke(record.token, ownsDialog), "warn")),
    button("Другие варианты и скачивание", () => publish(a, selected), "ghost"));
}

function confirmRevoke(a, selected) {
  dialog("Отозвать все ссылки?", el("p", "", "Перестанут работать все ссылки на отчёт этого замера. Ранее скачанные файлы останутся у читателей."),
    el("strong", "", a.url), el("span", "", time(a) + " · " + a.audit_id),
    el("div", "row", button("Отозвать все ссылки", async ownsDialog => {
      const {revoked} = await api(endpoint(a) + "/unpublish", {});
      shares.delete(a.audit_id);
      if (!ownsDialog()) return;
      $("modal").close();
      message("Отозвано ссылок — " + revoked, true);
    }, "danger"), button("Отмена", () => publish(a, selected))));
}

async function revoke(token, ownsDialog) {
  await api("shares/" + encodeURIComponent(token) + "/revoke", {});
  for (const [id, record] of shares) if (record.token === token) shares.delete(id);
  if (!ownsDialog()) return;
  $("modal").close();
  message("Доступ по ссылке закрыт", true);
}

on($("login"), async () => {
  const secret = $("secret").value.trim();
  $("secret").value = "";
  setSession(await api("login", {secret}));
}, "submit");
on($("logout"), async () => {
  await api("logout", {});
  setSession({authenticated: false, local: session.local});
});
on($("reveal"), () => {
  const reveal = $("secret").type === "password";
  $("secret").type = reveal ? "text" : "password";
  $("reveal").setAttribute("aria-pressed", String(reveal));
  $("reveal").setAttribute("aria-label", reveal ? "Скрыть ключ" : "Показать ключ");
});
on($("toggle-nav"), () => setNav(!$("sidebar").classList.contains("open")));
on($("new"), newAudit);
on($("import"), importAudit);
on($("reload"), refreshSidebar);
on($("sample"), () => start(true));
on($("start"), () => start(false), "submit");
on($("dismiss"), () => $("modal").close());
$("settings").addEventListener("change", estimate);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !$("modal").open) setNav(false);
});
document.addEventListener("click", event => {
  if (!event.target.closest("#sidebar, #toggle-nav")) setNav(false);
});
api("session").then(setSession).catch(error => {
  $("loading").replaceChildren(error.message, button("Повторить", () => location.reload()));
});
