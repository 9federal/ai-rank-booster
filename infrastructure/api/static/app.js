"use strict";

const $ = id => document.getElementById(id);
const providers = {chatgpt_search: "ChatGPT Search", grok: "Grok", google_ai_overviews: "Google AI Overviews"};
const statuses = {
  done: "Complete", partial: "Partial results", paused: "Paused",
  failed: "Failed", running: "Running", queued: "Queued"
};
const stages = {
  "1": "Checking the URL", "2": "Fetching the page", "3-5": "Survey plan",
  "3": "Offers", "4": "Buyer jobs", "5": "Buyer questions",
  "6": "Querying AI services", "7": "Collecting answers", "8": "Identifying competitors",
  "9": "Competitor websites", "11-14": "Preparing the report", "14": "Report"
};
const errors = {
  bad_request: "Check your input and try again.",
  forbidden: "Access denied. Refresh the page and sign in again.",
  not_found: "The record is missing or the link has expired.",
  too_many_requests: "Too many attempts. Try again in a minute.",
  fetch_disabled: "Website fetching is disabled on this server.",
  conflict: "This audit has changed. Refresh it before continuing.",
  invalid_input: "Check the input format.",
  invalid_audit: "The file does not match the GeoLab format.",
  request_entity_too_large: "The request is too large.",
  invalid_url: "Enter a public HTTPS URL without a username or password.",
  url_too_long: "Shorten the URL to 2,048 characters or fewer.",
  invalid_authority: "Use the standard HTTPS port.",
  invalid_host: "Check the domain name.",
  blocked_destination: "This address is unavailable for public access.",
  brand_in_question: "Remove the client’s brand name from the questions.",
  product_in_question: "Remove the product name from the questions.",
  domain_in_question: "Remove links and domain names from the questions.",
  feature_combination_review: "These features could identify the supplier. Make the question more general.",
  missing_language: "Enter the page language in company.language.",
  missing_brand: "Enter the verified brand name in company.brand.",
  no_offers: "No offers were found on this page.",
  missing_quotes: "Include supporting quotes for each offer.",
  quote_mismatch: "Each quote must match the text of the fetched page exactly.",
  ambiguous_geography: "Make the city clear in the description and quotes for each local offer.",
  missing_geography: "Enter a verified city for this local offer.",
  question_geography_mismatch: "Include the city for the matching offer in the question.",
  no_jobs: "Add at least one buyer job to start the survey.",
  too_many_jobs: "Each audit can include up to 48 buyer jobs.",
  too_many_scenarios: "Each offer can include up to three buyer jobs.",
  invalid_source_refs: "In source_refs, list only populated fields from the matching offer. Remove any duplicates.",
  unknown_offer: "Check the offer_id for each job.",
  job_id_reused: "Use a new job_id if you change the job or its offer.",
  no_prompts: "Add questions to start the survey.",
  mixed_question_sources: "Use either links or duplicates for a question. Remove the other field.",
  invalid_prompt_type: "Enter a valid, non-empty type for each prompt.",
  invalid_prompt_types: "Each job needs one question of each of the six types.",
  duplicate_prompt_type: "A job has multiple questions of the same type.",
  duplicate_job_question: "Each job needs six distinct questions.",
  too_many_questions: "Use up to 24 questions after combining duplicates.",
  offer_job_mismatch: "The offer and job IDs in the question must match step 4.",
  run_mismatch: "This result belongs to a different audit.",
  offer_url_mismatch: "The product URL must match the audit URL.",
  invalid_source: "Check the source URLs.",
  invalid_sources: "Each answer can include up to 64 sources.",
  invalid_text: "Check the answer text, source URLs and page titles.",
  duplicate_id: "Each ID must be unique.",
  duplicate_competitor: "Each competitor needs a unique ID.",
  duplicate_question: "Remove duplicate questions.",
  unknown_job: "Each question’s job_id must match an id in jobs.",
  invalid_comparison: "List each competitor once in comparison.",
  invalid_metrics: "List the client and each competitor once in metrics.",
  invalid_count: "Check the metrics. First picks cannot exceed recommendations.",
  cited_without_site: "Set cited to null for any competitor without a URL.",
  comparison_without_page: "If a competitor’s page failed to load, set features, price and terms to null.",
  too_many_attempts: "Reduce the number of questions. Each audit allows up to 120 attempts.",
  depth_mismatch: "Choose the services and runs for this depth or start a custom audit.",
  depth_exceeded: "Reduce the buyer jobs or questions to fit the selected depth.",
  unknown_answer: "Use IDs of valid answers as evidence.",
  coverage_mismatch: "The counts in coverage must match the survey results.",
  no_usable_answers: "No usable answers are available to calculate metrics.",
  page_unavailable: "Could not retrieve the page text.",
  interrupted: "Processing was interrupted. GeoLab will not retry requests automatically.",
  live_stopped: "Network requests have stopped.",
  submission_unknown: "The provider may have received this request. Do not resend it. Verify the outcome with the provider.",
  billing_unverified: "Free usage could not be verified. Check your billing settings.",
  quota_survey: "This plan exceeds the remaining project limit. GeoLab reserved no survey attempts.",
  quota_olostep: "This batch exceeds the remaining Olostep project limit.",
  quota_grok: "The project has no Grok API calls left. Enter the result manually.",
  quota_exceeded: "The provider has insufficient credits or disallows usage.",
  olostep_disabled: "Olostep is unavailable. Check your server settings.",
  grok_disabled: "Grok API access is disabled. You can still enter an answer manually.",
  unauthorized: "The provider rejected the credentials. Check the server settings.",
  batch_mismatch: "The provider’s receipt does not match these questions. Check the batch before continuing.",
  batch_conflict: "A batch or manual response already exists for this run.",
  estimate_changed: "The cost has changed. Check the new estimate before submitting.",
  confirm_estimate: "Refresh the estimate and confirm the exact credit amount.",
  invalid_response: "The provider sent an unreadable response.",
  network_error: "The provider connection failed. Check the saved status before continuing.",
  operator_stop: "The operator stopped the audit. GeoLab saved the data collected so far.",
  analysis_unavailable: "Analysis is unavailable. Check the model connection.",
  invalid_stage_data: "The data for this step failed validation.",
  stage_failed: "This step could not be completed.",
  timeout: "The request timed out."
};
const dates = new Intl.DateTimeFormat("en-GB", {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});
const shares = new Map();
const checks = new Map();
let session, current, selectedId, poll, pendingStart, noticeTimer;
let pageToken = 0, dialogToken = 0, starting = false;
let custom = false;
const presetProviders = ["chatgpt_search", "google_ai_overviews"];
const depthNames = ["Fictional demo", "Quick check", "Repeat check", "Two buyer jobs", "Three-job pilot"];
const jobsAtDepth = depth => Math.max(1, depth - 1);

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
  catch { throw new Error("Clipboard unavailable. Copy the text manually."); }
  if ($("modal").open && dialogToken === token) message("Copied", true, true);
}

async function api(path, payload, headers = {}) {
  const url = new URL("/api/" + path, location.origin);
  if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) throw new Error("Invalid API URL.");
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
    throw new Error("Cannot reach the server. Check your connection and refresh.");
  }
  if (response.ok) return body;
  if (response.status === 401) {
    sessionStorage.removeItem("geolab.session");
    if (path === "login") throw new Error("Invalid operator key.");
    setSession({authenticated: false, local: session.local});
    throw new Error("Your session has expired. Sign in again.");
  }
  const [field, cause] = (body.detail || "").split(" - ");
  const explanation = errors[cause] || errors[body.error] || "Server error (" + (body.error || response.status) + ").";
  throw new Error(explanation + (field ? " Check the field " + field + "." : ""));
}

function setSession(info) {
  if (info.authenticated && info.local && info.token) {
    sessionStorage.setItem("geolab.session", info.token);
    delete info.token;
  }
  if (!info.authenticated || !info.local) sessionStorage.removeItem("geolab.session");
  session = info;
  $("loading").hidden = true;
  $("connection").textContent = info.local ? "Local server" : "Report server";
  $("connection").hidden = false;
  $("local-key").hidden = !info.local;
  $("auth").hidden = info.authenticated;
  for (const id of ["workspace", "logout", "toggle-nav"]) $(id).hidden = !info.authenticated;
  $("secret").value = "";
  $("secret").type = "password";
  $("reveal").setAttribute("aria-pressed", "false");
  $("reveal").setAttribute("aria-label", "Show key");
  $("notice").hidden = true;
  if (!info.authenticated) {
    setNav(false);
    clearTimeout(poll);
    pageToken++;
    selectedId = current = pendingStart = null;
    shares.clear();
    checks.clear();
    $("modal").close();
    document.title = "Sign in · GeoLab";
    for (const id of ["recent", "audit", "modal-body", "usage"]) $(id).replaceChildren();
    $("start").reset();
    return;
  }
  $("providers").replaceChildren(...info.providers.map(provider => el("label", "chip",
    el("input", {type: "checkbox", value: provider, checked: ""}), providers[provider])));
  $("new").hidden = document.querySelector(".usage").hidden = !info.local;
  $("import").classList.toggle("primary", !info.local);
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
  $("create").hidden = !session.local;
  $("reports").hidden = session.local;
  $("audit").replaceChildren();
  $("start").reset();
  custom = false;
  estimate();
  document.title = session.local ? "New audit · GeoLab" : "Audit reports · GeoLab";
  window.scrollTo(0, 0);
  refreshSidebar().catch(error => message(error.message));
}

function config() {
  const depth = Number($("depth").value);
  if (!custom && depth > 0 && depth <= 4) {
    return {depth, providers: presetProviders, repeats: depth === 1 ? 1 : 2};
  }
  return {
    providers: [...$("providers").querySelectorAll(":checked")].map(input => input.value),
    repeats: Number($("repeats").value)
  };
}

function quantity(count, noun) {
  return count + " " + noun + (count === 1 ? "" : "s");
}

function estimate() {
  if (!session.local) return;
  const {providers: choices, repeats} = config();
  const count = choices.length * repeats;
  const enabled = session.fetch_enabled && !session.live_stopped;
  const depth = Number($("depth").value);
  const demo = !custom && depth === 0;
  const research = !custom && depth > 4;
  const name = depthNames[depth] || "Research";
  $("custom").setAttribute("aria-pressed", String(custom));
  for (const link of document.querySelectorAll("[data-depth]")) {
    link.setAttribute("aria-pressed", String(!custom && Number(link.dataset.depth) === depth));
  }
  $("depth").setAttribute("aria-valuetext", depth + " · " + name);
  $("depth-name").textContent = custom ? "Custom audit" : depth + " · " + name;
  $("depth-mode").textContent = demo ? "No external calls" : research ? "Estimate only"
    : session.olostep_enabled && choices.some(p => presetProviders.includes(p)) ? "Olostep available" : "Manual entry";
  $("settings").hidden = !custom;
  $("url").required = !demo;
  $("begin").formNoValidate = demo;
  $("url").disabled = !enabled || research;
  $("url").placeholder = demo ? "URL for a custom audit" : "https://example.com";
  $("begin-label").textContent = demo ? "Open demo" : research ? "Estimate only" : "Start audit";
  $("begin").disabled = starting || research || (!demo && (!count || !enabled));
  $("offline").hidden = enabled || session.live_stopped;
  $("halted").hidden = !session.live_stopped;
  $("fetch-tip").hidden = !session.local;
  const metrics = $("workload");
  metrics.replaceChildren();
  const stat = (value, label) => metrics.append(el("div", "", el("strong", "", value.toLocaleString("en-GB")), label));
  let detail;
  if (demo) {
    detail = "Open the saved Kursraum example with 0 new attempts and 0 credits. Move the slider to plan a fresh audit.";
  } else if (custom) {
    detail = count ? quantity(count, "attempt") + " per question. Enter answers manually or confirm each available provider request."
      + (choices.includes("grok") ? " Grok is separate from Olostep." : "") : "Select at least one service.";
  } else if (research) {
    const situations = (depth - 4) * 96;
    const questions = situations + situations / 4 + 24;
    stat(questions, "questions");
    stat(questions * 12, "attempts");
    stat(questions * 40, "credits");
    const margin = (98 / Math.sqrt(situations * .75)).toFixed(1);
    detail = situations + " buyer situations + " + situations / 4 + " rewordings + 24 pilot questions. "
      + "Six services, two runs. Estimated 95% margin of ±" + margin
      + " percentage points per service assumes 75% usable, independent first responses. Research cannot run here.";
  } else {
    const questions = jobsAtDepth(depth) * 6;
    const prefix = depth > 2 ? "max. " : "";
    stat(questions, prefix + "questions");
    stat(questions * count, prefix + "attempts");
    stat(questions * repeats * 8, prefix + "credits");
    detail = "ChatGPT Search and Google AI Overviews · " + quantity(repeats, "run") + " per question. "
      + "GeoLab merges duplicates before you confirm any batch. Manual entry uses no Olostep credits.";
  }
  $("estimate").textContent = detail;
}

async function start(fixture) {
  if (starting || !session.local) return;
  const data = fixture
    ? {url: session.sample_url, mode: "fixture"}
    : {url: $("url").value.trim(), mode: "manual", config: config()};
  const signature = JSON.stringify(data);
  // Keep the key on transport failure. A deliberate new audit gets a new identity.
  if (pendingStart?.signature !== signature) pendingStart = {signature, key: crypto.randomUUID()};
  const token = pageToken;
  starting = $("sample").disabled = $("begin").disabled = true;
  $("start").inert = true;
  try {
    const record = await api("start", data, {"Idempotency-Key": pendingStart.key});
    pendingStart = null;
    if (token === pageToken) await openAudit(record.audit_id);
    else if (session.authenticated) await refreshSidebar();
  } finally {
    starting = $("sample").disabled = false;
    $("start").inert = false;
    if (session.authenticated) estimate();
  }
}

function badge(a) {
  const status = a.error_code === "operator_stop" ? "Stopped" : statuses[a.status];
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
  const limits = {pages: "Pages", survey: "Attempts", analysis: "Analysis", olostep: "Olostep"};
  if (info.limits.grok) limits.grok = "Grok API";
  $("usage").replaceChildren(...Object.entries(limits).map(([key, title]) => {
    const used = info.usage[key] || 0;
    const limit = info.limits[key] || 0;
    return el("div", "quota", el("span", "", title), el("span", "", limit ? used + " / " + limit : "Off"),
      limit ? el("progress", {value: used, max: limit, "aria-label": title}) : null);
  }));
  const rows = history.audits.map(a => {
    const item = button(el("span", "history-entry", el("strong", "", host(a)),
      el("small", "", time(a), a.imported || a.imported_from ? " · Imported" : a.mode === "fixture" ? " · Demo" : ""), badge(a)),
    () => openAudit(a.audit_id), "history-item");
    item.title = a.url;
    if (current?.audit_id === a.audit_id) item.setAttribute("aria-current", "page");
    return item;
  });
  $("recent").replaceChildren(...(rows.length ? rows : [
    el("div", "empty", icon("history"), "Your audits will appear here")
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
    $("create").hidden = $("reports").hidden = true;
    $("audit").hidden = false;
    renderAudit(data);
    if (scroll && first) window.scrollTo(0, 0);
    const running = session.local && ["queued", "running"].includes(data.status);
    if (running) poll = setTimeout(() => load().catch(e => message(e.message)), 1100);
    const previous = session;
    if (first || !running) await refreshSidebar();
    if (token === pageToken && data.error_code === "awaiting_answers") {
      if (previous.olostep_enabled !== session.olostep_enabled
          || previous.olostep_read_only !== session.olostep_read_only
          || previous.live_stopped !== session.live_stopped) renderAudit(data);
      scheduleCollection(data, token);
    }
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
    el("p", "", "Choose a complete or partial GeoLab report. Importing it makes no requests to AI services or websites."),
    el("label", "", "GeoLab v1 JSON file · up to 8 MiB", file),
    el("small", "", "The server receives the entire file, including original answers and page text. The report stays private until you publish it."),
    el("button", "primary", "Import", icon("upload")));
  let key = crypto.randomUUID();
  file.addEventListener("change", () => { key = crypto.randomUUID(); $("modal-notice").hidden = true; });
  on(form, async ownsDialog => {
    const source = file.files[0];
    if (!source || source.size > 8 * 1024 * 1024) throw new Error("Choose a JSON file up to 8 MiB.");
    const requestKey = key;
    let audit;
    try { audit = JSON.parse(await source.text()); }
    catch { throw new Error("Could not read the file. Check that it contains valid JSON encoded in UTF-8."); }
    if (audit?.schema_version !== 1 || !["done", "partial"].includes(audit.status) || !audit.report) {
      throw new Error("Choose a complete or partial GeoLab v1 report.");
    }
    if (!ownsDialog() || key !== requestKey) return;
    const record = await api("import", {audit}, {"Idempotency-Key": requestKey});
    if (ownsDialog()) {
      $("modal").close();
      await openAudit(record.audit_id);
    } else if (session.authenticated) await refreshSidebar();
  }, "submit");
  dialog("Import audit", form);
}

async function refreshAfterSave(a, ownsDialog) {
  if (ownsDialog()) $("modal").close();
  if (selectedId === a.audit_id) await openAudit(a.audit_id, false);
  else if (session.authenticated) await refreshSidebar();
}

function confirmStageChange(a, action) {
  const resume = action === "resume";
  const label = resume ? "Resume manually" : "Stop audit";
  const description = resume
    ? "GeoLab will keep your progress. Complete the remaining steps manually. GeoLab may fetch missing HTTPS pages but will not repeat AI requests."
    : "GeoLab will keep the answers collected so far. The provider may still process requests already sent.";
  dialog(label + "?", el("p", "", description), button(label, async ownsDialog => {
    await api(endpoint(a) + "/" + action, {});
    await refreshAfterSave(a, ownsDialog);
  }, resume ? "primary" : "danger", resume ? "arrow" : "stop"));
}

function renderAudit(a) {
  const name = a.plan?.offer.brand || host(a);
  document.title = name + " · GeoLab";
  const finished = ["done", "partial"].includes(a.status);
  const active = session.local && ["queued", "running"].includes(a.status);
  const awaiting = session.local && a.status === "paused" && a.error_code?.startsWith("awaiting_");
  const controls = el("div", "row tools",
    button("Refresh", () => openAudit(a.audit_id, false), "ghost", "refresh"),
    button("JSON", () => exportAudit(a), "", "download"),
    (active || awaiting) ? button("Stop", () => confirmStageChange(a, "stop"), "warn", "stop") : null,
    session.local && a.can_resume ? button("Resume manually", () => confirmStageChange(a, "resume"), "primary", "arrow") : null,
    finished ? button("Share", () => publish(a), "primary", "link") : null);
  const head = el("div", "audit-head",
    el("div", "row", badge(a),
      a.config?.depth ? el("span", "badge mint", depthNames[a.config.depth]) : null,
      a.mode === "fixture" ? el("span", "badge mint", icon("lab"), "Demo · Fictional data") : null,
      a.imported_from ? el("span", "badge", icon("upload"), "Imported audit") : null,
      el("small", "", time(a))),
    el("div", "section-title", el("h1", "", name), controls),
    el("div", "address", external(a.url)));
  const sections = [head];
  if (a.config?.depth === 1 && session.local && !finished) {
    sections.push(el("p", "demo-note", "Separate fictional example · ",
      el("a", {href: "/demo", target: "_blank", rel: "noopener"}, "Open the saved Kursraum demo")));
  }
  if (active || awaiting) {
    const step = el("div", "step", el("strong", "", "Step " + a.stage + " · " + (stages[a.stage] || a.stage)),
      el("span", "", awaiting ? "Waiting for input" : statuses[a.status]));
    if (active) step.append(el("progress", {"aria-label": "Audit in progress"}));
    sections.push(step);
  } else if (!finished) {
    const code = a.error_code || "stage_failed";
    const reason = code.startsWith("quota_") ? "Project limit reached." : errors[code] || "Audit paused.";
    sections.push(el("div", "step problem", el("strong", "", reason),
      el("small", "", "Step " + a.stage + " · " + (a.page?.error_code || code))));
  }
  if (a.page?.truncated) sections.push(el("p", "step problem", "GeoLab kept the first 16,000 characters of the page. Some offers may be missing."));
  if (a.planning_error) {
    let reason = errors[a.planning_error] || errors.invalid_stage_data;
    if (a.planning_error === "quota_survey") {
      reason += a.error_code === "awaiting_prompts"
        ? " Select Review buyer jobs to reduce the scope, then submit six prompts per remaining job."
        : " Submit a smaller plan with fewer buyer jobs and six prompts per job.";
    }
    sections.push(el("p", "step problem", reason));
  }
  if (a.survey_estimate && a.mode === "manual" && !a.imported_from) {
    const {questions, attempts, credits} = a.survey_estimate;
    const raw = a.plan.questions.reduce((n, q) => n + (q.links?.length || 1 + (q.duplicates?.length || 0)), 0);
    sections.push(el("p", "plan-summary", quantity(a.plan.jobs.length, "buyer job"), " · ",
      raw > questions ? quantity(raw, "wording") + " → " : "", quantity(questions, "unique question"),
      " · ", quantity(attempts, "attempt"), " · Up to ", quantity(credits, "Olostep credit")));
  }
  for (const [provider, code] of [["Olostep", a.batch_error], ["Grok API", a.grok_error]]) {
    if (code) sections.push(el("p", "step problem", provider + " · ",
      errors[code] || "Provider check stopped · " + code));
  }
  for (const [id, call] of Object.entries(a.grok_dispatches || {})) {
    if (call.state === "received") continue;
    const outcome = active && call.state === "sending" ? "Request in progress" : "Unconfirmed request · do not resend";
    sections.push(el("p", active ? "step" : "step problem", "Grok API · " + id + " · " + outcome));
  }
  if (awaiting && a.error_code === "awaiting_offer") {
    const choices = a.extraction.offers.map(offer => {
      const title = offer.name || offer.category || offer.offer_id;
      return button(title + " (" + offer.offer_id + ")", async () => {
        await api(endpoint(a) + "/inputs/offer", {offer_id: offer.offer_id});
        if (selectedId === a.audit_id) await openAudit(a.audit_id, false);
      });
    });
    sections.push(el("section", "panel", el("h2", "", "Choose one offer"),
      el("p", "", "Only this offer will be used to generate buyer questions."),
      el("div", "row", choices)));
  } else if (awaiting && a.error_code !== "awaiting_answers") {
    sections.push(handoffPanel(a));
  }
  if (!finished && a.comparison) sections.push(offerComparison(a, a.comparison));
  if (session.local && a.attempts?.length && a.mode === "manual" && !a.imported_from
      && a.config.providers.some(p => presetProviders.includes(p))
      && (a.error_code === "awaiting_answers" || Object.keys(a.batches || {}).length)) {
    sections.push(batchPanel(a));
  }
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
    ? (row.recommended / coverage.ok).toLocaleString("en-GB", {style: "percent", maximumFractionDigits: 1})
    : "—";
  const rows = brands.map(row => el("tr", isClient(row) ? "client" : "",
    el("th", {scope: "row"}, row.brand),
    el("td", "", el("div", "bar", el("progress", {max: coverage.ok || 1, value: row.recommended,
      "aria-label": row.brand + " recommendation rate"}), percent(row))),
    ...[row.mentioned, row.recommended, row.first, row.cited].map(n => el("td", "", n ?? "—"))));
  const score = el("section", "panel score",
    el("div", "section-title", el("h2", "", "AI visibility"),
      el("span", "sample-size", quantity(coverage.ok, "usable answer") + " from " + quantity(coverage.planned, "attempt"))),
    el("div", "scoreline", el("strong", "", percent(brands[0])),
      el("span", "", brands[0].recommended + " of " + quantity(coverage.ok, "answer")
        + (brands[0].recommended === 1 ? " recommends " : " recommend ") + brands[0].brand + ".")),
    table(["Brand", "Recommendation rate", "Mentioned", "Recommended", "First pick", "Cited"], rows, "metrics"));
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
    sections.push(el("section", "panel", el("h2", "", "What to change"), suggestions));
  }
  if (comparison.length) sections.push(offerComparison(a, comparison));
  return sections;
}

function offerComparison(a, comparison) {
    if (!comparison.length) return el("p", "panel", "No competitors identified in the answers.");
    const rows = comparison.map(item => {
      const rival = a.competitors.find(r => r.id === item.competitor_id);
      return el("tr", "", el("th", {scope: "row"}, external(rival.url, rival.name)),
        el("td", "", item.features?.join(", ") || "—"), el("td", "", item.price || "—"),
        el("td", "", item.terms || "—"));
    });
    return el("details", {class: "panel", open: ""}, el("summary", "", "Competitor offers"),
      table(["Competitor", "Features", "Price", "Terms"], rows, "rivals"));
}

function pagePanel(a) {
  const details = el("details", "panel", el("summary", "", "Fetched pages"));
  for (const page of [a.page, ...(a.pages || [])]) {
    const name = page.competitor_id
      ? a.competitors.find(c => c.id === page.competitor_id)?.name
      : "Client";
    details.append(el("section", "page", el("strong", "", name), external(page.url, page.url || "Unknown website"),
      el("div", "raw", page.status === "ok" ? page.text : "Page unavailable · " + page.error_code)));
  }
  return details;
}

function jobPicker(a, input) {
  const fieldset = el("fieldset", "job-picker");
  const depth = a.config.depth;
  const limit = depth ? jobsAtDepth(depth) : 48;
  const offers = new Map(a.extraction.offers.map(o => [o.offer_id, o.name || o.offer_id]));
  const render = () => {
    fieldset.hidden = true;
    fieldset.replaceChildren();
    input.setCustomValidity("");
    let data;
    try { data = JSON.parse(input.value); }
    catch { return; }
    const jobs = data?.jobs;
    if (!Array.isArray(jobs) || !jobs.length || jobs.length > 48
        || !jobs.every(j => typeof j?.core_job === "string" && typeof j.offer_id === "string")) return;
    const checks = jobs.map(() => {
      const box = el("input", {type: "checkbox"});
      box.checked = limit !== 1 || jobs.length === 1;
      return box;
    });
    const count = el("small", {"aria-live": "polite"});
    const update = changed => {
      if (changed?.checked && limit === 1) {
        for (const box of checks) box.checked = box === changed;
      }
      const selected = jobs.filter((_, i) => checks[i].checked);
      const issue = !selected.length ? "Select at least one buyer job."
        : selected.length > limit ? "Select up to " + quantity(limit, "job") + " across all offers." : "";
      count.textContent = quantity(selected.length, "job") + " selected · " + (issue || quantity(selected.length * 6, "question") + " before merging duplicates");
      count.classList.toggle("warning", !!issue);
      input.setCustomValidity(issue);
      if (changed) input.value = JSON.stringify({...data, jobs: selected}, null, 2);
    };
    const rows = jobs.map((job, i) => {
      checks[i].addEventListener("change", () => update(checks[i]));
      return el("label", "share-choice", checks[i],
        el("span", "", el("strong", "", offers.get(job.offer_id) || job.offer_id),
          el("small", "", job.core_job), job.context ? el("small", "", job.context) : null));
    });
    fieldset.append(el("legend", "", "Choose buyer jobs"), el("div", "share-list", rows), count);
    fieldset.hidden = false;
    update();
  };
  input.addEventListener("input", render);
  render();
  return fieldset;
}

function handoffPanel(a) {
  const stage = a.error_code.slice("awaiting_".length);
  const maxJobs = a.config.depth ? jobsAtDepth(a.config.depth) : null;
  const jobHelp = !maxJobs ? "Include up to three jobs per offer." : maxJobs === 1
    ? "Choose one buyer job from any offer." : "Choose up to " + quantity(maxJobs, "buyer job") + " across all offers.";
  const [label, help] = {
    plan: ["Survey plan", "Paste the step 3 output with url, company and offers. For all three steps together, include jobs and prompts too. The URL is optional for combined input. You can also use a v1 plan with offer, jobs and questions."],
    jobs: ["Buyer jobs", "Download the input for step 4, then paste the output with the jobs field. " + jobHelp],
    prompts: ["Buyer questions", "The step 5 input includes the company, offers and jobs for this audit. Paste the output with the prompts field. GeoLab combines duplicate questions."],
    competitors: ["Competitors", "Paste an array of objects with id, name, url and answer_ids. Use [] if there are no competitors."],
    report: ["Analysis results", "Paste an object with coverage, metrics, comparison and actions. Use answer_ids to link each action to its supporting answers."]
  }[stage];
  const number = {plan: 3, jobs: 4, prompts: 5}[stage];
  const input = el("textarea", {required: "", rows: 6, spellcheck: "false",
    placeholder: "Paste JSON · " + stage, "aria-label": label + " as JSON"});
  if (stage === "jobs" && a.review_jobs) input.value = JSON.stringify(a.jtbd, null, 2);
  const form = el("form", "panel handoff",
    el("h2", "", label), el("p", "", help), stage === "jobs" ? jobPicker(a, input) : null,
    input, el("div", "row",
      el("button", "primary", "Continue", icon("arrow")),
      number ? button("Download input for step " + number, async () => {
        const payload = await api(endpoint(a) + "/planning-input");
        download(a, JSON.stringify(payload, null, 2), "json", "-step" + number);
      }, "", "download") : button("Download handoff JSON", async () => {
        const payload = await api(endpoint(a) + "/handoff");
        download(a, JSON.stringify(payload, null, 2), "json", "-" + stage);
      }, "", "download"),
      stage === "prompts" ? button("Review buyer jobs", async () => {
        await api(endpoint(a) + "/review-jobs", {});
        if (selectedId === a.audit_id) await openAudit(a.audit_id, false);
      }, "ghost", "refresh") : null,
      button("Download audit data", () => exportAudit(a), "ghost", "download")));
  return on(form, async () => {
    let data;
    try { data = JSON.parse(input.value); }
    catch { throw new Error("Check your JSON syntax."); }
    // Send the whole object to the server. Never split a combined plan into
    // partial checkpoints or discard conflicting keys before validation.
    const offersOnly = stage === "plan" && data && Object.hasOwn(data, "offers")
      && Object.keys(data).every(key => ["url", "company", "offers"].includes(key));
    const step = offersOnly ? "offers" : stage;
    const payload = number && step !== "plan" ? {data, run_id: a.audit_id} : {data};
    await api(endpoint(a) + "/inputs/" + step, payload);
    if (selectedId === a.audit_id) {
      $("notice").hidden = true;
      await openAudit(a.audit_id, false);
    }
  }, "submit");
}

const answerLabels = {
  ok: "Answer", error: "Error", no_overview: "No AI Overview", waiting: "No data", locked: "Processing",
  unknown: "Submission unknown · do not resend"
};
const editable = (a, attempt) => session.local && a.error_code === "awaiting_answers"
  && !a.grok_dispatches?.[attempt.id]
  && !a.batches?.[attempt.provider + ":" + attempt.repeat];
const questionOf = (a, row) => a.plan.questions.find(q => q.id === row.question_id);
const answerOf = (a, row) => a.answers.find(answer => answer.id === row.id);
const attemptTitle = item => providers[item.provider] + " · Run " + item.repeat;

const batchPath = (a, provider, run) => endpoint(a) + "/batches/" + provider + "/" + run + "/";
const canCollect = () => session.local && !session.live_stopped && (session.olostep_enabled || session.olostep_read_only);
const maxChecks = 20;

// Only receipt reads run unattended. The worker accepts one queued job at a time.
function scheduleCollection(a, token) {
  if (!canCollect() || a.batch_error || a.status !== "paused" || a.mode !== "manual") return;
  const pending = [];
  for (const [group, entry] of Object.entries(a.batches || {})) {
    if (!entry.id || entry.state !== "submitted") continue;
    const [provider, run] = group.split(":");
    if (!presetProviders.includes(provider) || !/^[1-5]$/.test(run)) continue;
    const path = batchPath(a, provider, run) + "collect";
    if (!checks.has(path)) checks.set(path, {count: 0, due: Date.now() + 4000});
    const check = checks.get(path);
    if (check.count < maxChecks) pending.push({path, check});
  }
  if (!pending.length) return;
  const {path, check} = pending.sort((x, y) => x.check.due - y.check.due)[0];
  async function collect() {
    if (token !== pageToken || !canCollect()) return;
    if (document.hidden || $("modal").open) {
      poll = setTimeout(collect, 2000);
      return;
    }
    check.count++;
    check.due = Date.now() + Math.min(90000, 4000 * 2 ** check.count);
    try {
      await api(path, {});
      if (token === pageToken) await openAudit(a.audit_id, false);
    } catch (error) {
      if (token === pageToken) message(error.message + " Automatic collection paused. Refresh to check the receipt.");
    }
  }
  poll = setTimeout(collect, Math.max(1000, check.due - Date.now()));
}

function batchPanel(a) {
  const groups = [];
  for (let run = 1; run <= a.config.repeats; run++) {
    for (const provider of a.config.providers.filter(p => presetProviders.includes(p))) {
      const path = batchPath(a, provider, run);
      const entry = a.batches?.[provider + ":" + run];
      const saved = a.answers.filter(x => x.provider === provider && x.repeat === run).length;
      const waiting = a.error_code === "awaiting_answers" && !session.live_stopped;
      const title = attemptTitle({provider, repeat: run});
      let action, status = "Manual entry";
      if (entry) {
        status = {dispatching: "Sending", submitted: "Submitted", received: "Received", unknown: "Unknown · do not resend"}[entry.state];
        if (entry.state === "submitted" && entry.id && waiting && canCollect()) {
          if (checks.get(path + "collect")?.count >= maxChecks) status += " · automatic checks ended";
          action = button("Collect", async () => {
            clearTimeout(poll);
            await api(path + "collect", {});
            if (selectedId === a.audit_id) await openAudit(a.audit_id, false);
          }, "", "refresh");
        }
      } else if (waiting && !saved && session.olostep_enabled) {
        status = "Ready to review";
        action = button("Estimate", () => reviewBatch(a, path, title), "", "chart");
      }
      groups.push(el("div", "section-title batch",
        el("div", "", el("strong", "", title), el("small", "", status, " · ", saved, " of ", a.plan.questions.length, " saved",
          entry ? " · " + quantity(entry.credits, "credit") : "", entry?.id ? " · Receipt " + entry.id : "")), action));
    }
  }
  const tip = !canCollect() ? "Olostep is off. Enter results below for any unlocked run."
    : !session.olostep_enabled ? "Read-only access. You can collect results from existing receipts."
    : "Review and confirm each run separately. Adding a manual result keeps the rest of that run manual.";
  return el("section", "panel batches", el("h2", "", "Olostep batches"), el("p", "", tip), groups,
    canCollect() && a.error_code === "awaiting_answers" && !a.batch_error
      ? el("small", "", "GeoLab checks pending receipts up to 20 times while this screen is active.") : null);
}

async function reviewBatch(a, path, title) {
  const token = pageToken;
  const action = dialogToken;
  const [estimate, info] = await Promise.all([api(path + "estimate", {}), api("session")]);
  if (pageToken !== token || action !== dialogToken) return;
  const {credits, questions, enabled} = estimate;
  const balance = (info.limits.olostep || 0) - (info.usage.olostep || 0);
  const details = el("p", "", quantity(questions, "question"), " · ", quantity(credits, "Olostep credit"),
    " · ", balance, " left in this project");
  if (!enabled || !info.olostep_enabled || credits > balance) {
    dialog(title, details, el("p", "step problem", credits > balance ? errors.quota_olostep : errors.olostep_disabled));
    return;
  }
  const confirm = el("input", {type: "checkbox"});
  const send = button("Submit batch", owns => dispatch(a, path + "submit", {credits}, owns), "primary", "arrow");
  send.disabled = true;
  confirm.addEventListener("change", () => { send.disabled = !confirm.checked; });
  dialog(title, details,
    el("p", "", "Only the questions in this run go to Olostep. A submitted batch cannot be cancelled."),
    el("label", "row check-all", confirm, "I verified that free credits cover the batch and paid billing and automatic top-ups are off."),
    send);
}

async function dispatch(a, path, data, ownsDialog) {
  if (!ownsDialog() || current !== a || session.live_stopped) throw new Error(errors.conflict);
  clearTimeout(poll);
  try {
    await api(path, data);
  } catch (error) {
    if (ownsDialog()) dialog("Check submission status", el("p", "", error.message),
      button("Refresh audit", owns => refreshAfterSave(a, owns), "primary", "refresh"));
    else if (session.authenticated) message(error.message + " Refresh the audit to check submission status.");
    return;
  }
  await refreshAfterSave(a, ownsDialog);
}

function questionLinks(plan, question) {
  const links = question.links || (question.duplicates?.length ? [question, ...question.duplicates] : []);
  if (!links.length) return null;
  const offerCount = new Set(links.map(link => link.offer_id)).size;
  const jobCount = new Set(links.map(link => link.job_id)).size;
  const rows = links.map(link => {
    const offer = plan.offers?.find(o => o.offer_id === link.offer_id);
    const job = plan.jobs.find(j => j.id === link.job_id);
    return el("li", "",
      el("strong", "", offer?.name || offer?.category || offer?.offer_id || plan.offer.product),
      el("div", "", job.goal),
      el("small", "", [offer?.offer_id, job.id, link.prompt_id || link.id, link.type].filter(Boolean).join(" · ")));
  });
  return el("details", "question-links",
    el("summary", "", quantity(offerCount, "offer") + " · " + quantity(jobCount, "buyer job")),
    el("ul", "", rows));
}

function matrix(a) {
  const providersUsed = a.config.providers;
  const rows = a.plan.questions.map((question, i) => {
    const label = el("th", {scope: "row"}, el("small", "", "Question " + (i + 1)), question.text,
      questionLinks(a.plan, question));
    const cells = providersUsed.map(provider => {
      const attempts = a.attempts.filter(row => row.provider === provider && row.question_id === question.id);
      return el("td", "", el("div", "slots", attempts.map(attempt => {
        const answer = answerOf(a, attempt);
        const receipt = a.batches?.[provider + ":" + attempt.repeat] || a.grok_dispatches?.[attempt.id];
        const state = answer?.status || (!receipt ? "waiting" : receipt.state === "unknown" ? "unknown" : "locked");
        const canAdd = !answer && editable(a, attempt);
        const glyph = {ok: "check", error: "close", no_overview: "minus", locked: "refresh"}[state];
        const slot = button(String(attempt.repeat), () => answerDialog(a, attempt),
          "slot " + state, glyph || (canAdd ? "plus" : null));
        slot.disabled = !answer && !canAdd;
        slot.title = attemptTitle(attempt) + " · " + (canAdd ? "Add answer" : answerLabels[state]);
        slot.setAttribute("aria-label", "Question " + (i + 1) + " · " + slot.title);
        return slot;
      })));
    });
    return el("tr", "", label, cells);
  });
  const {completed, planned, ok} = a.progress;
  const help = a.error_code === "awaiting_answers"
    ? "Select an empty cell to enter an answer manually." : "Select a cell to view the answer and its sources.";
  return el("section", "panel answers",
    el("div", "section-title", el("h2", "", "AI answers"), el("span", "sample-size", completed + " of " + planned + " saved")),
    el("progress", {max: planned, value: completed, "aria-label": "Attempts saved"}),
    el("p", "", help),
    table(["Buyer question", ...providersUsed.map(p => providers[p])], rows, "matrix"),
    el("div", "row legend",
      el("span", "", "Missing · " + (planned - completed)),
      el("span", "ok", icon("check"), "Answers · " + ok),
      el("span", "error", icon("close"), "Errors · " + a.answers.filter(x => x.status === "error").length),
      el("span", "no_overview", icon("minus"), "No AI Overview · " + a.answers.filter(x => x.status === "no_overview").length)));
}

function answerDialog(a, attempt) {
  const answer = answerOf(a, attempt);
  const text = attempt.question_text ?? questionOf(a, attempt).text;
  const question = el("div", "question", el("span", "", text),
    button("Copy question", () => copy(text), "ghost", "copy"));
  if (!answer) {
    if (!editable(a, attempt)) return;
    const options = [];
    if (attempt.provider === "grok" && session.grok_enabled && !session.live_stopped
        && (session.usage.grok || 0) < session.limits.grok) {
      options.push(button("Ask Grok API", () => {
        dialog("Send one Grok web search?", question,
          el("p", "", "This sends the question to the Grok API and uses separate API credits. Verify that paid billing is off before sending."),
          button("Send to Grok", owns => {
            if (!session.grok_enabled) throw new Error(errors.grok_disabled);
            return dispatch(a, endpoint(a) + "/grok/" + encodeURIComponent(attempt.id), {}, owns);
          }, "primary", "arrow"));
      }), el("h3", "", "Or enter a result manually"));
    }
    dialog(attemptTitle(attempt), question, ...options, answerForm(a, attempt));
    return;
  }
  const origin = {fixture: "Demo · Fictional data", olostep: "Via Olostep", grok_api: "Grok API",
    manual: "Entered manually", imported: "Imported"}[answer.origin];
  const sections = [question, el("div", "row",
    el("span", "badge " + answer.status, answerLabels[answer.status]),
    el("small", "", [answer.id, origin, answer.error_code].filter(Boolean).join(" · ")))];
  if (answer.text) sections.push(el("div", "raw", answer.text));
  if (answer.sources.length) sections.push(el("h3", "", "Sources"),
    el("ul", "sources", answer.sources.map(s => el("li", "", external(s.url, s.title || s.url)))));
  dialog(attemptTitle(attempt), ...sections);
}

function answerForm(a, attempt) {
  const status = el("select", {}, el("option", {value: "ok"}, "Answer received"),
    attempt.provider === "google_ai_overviews" ? el("option", {value: "no_overview"}, "No AI Overview") : null,
    el("option", {value: "error"}, "Error"));
  const text = el("textarea", {rows: 6, maxlength: 64000, placeholder: "Paste the original answer from the service"});
  const sources = el("textarea", {rows: 3, placeholder: "https://example.com Page title", spellcheck: "false"});
  const code = el("select", {}, el("option", {value: "timeout"}, "Request timed out"),
    el("option", {value: "unavailable"}, "Service unavailable"),
    el("option", {value: "provider_error"}, "Other error"));
  const response = el("div", "fields", el("label", "", "Answer text", text),
    el("label", "", "Sources · one URL and page title per line", sources));
  const reason = el("label", "", "Reason", code);
  const update = () => {
    reason.hidden = status.value !== "error";
    response.hidden = status.value !== "ok";
    text.required = !response.hidden;
  };
  update();
  status.addEventListener("change", update);
  const form = el("form", "fields", el("label", "", "Result", status), response, reason,
    el("button", "primary", "Save answer", icon("check")));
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
    hint.textContent = quantity(ids.length, "answer") + " selected · " + quantity(count, "suggested change");
    return ids;
  }
  selection();
  list.addEventListener("change", selection);
  all.addEventListener("change", () => { boxes.forEach(box => { box.checked = all.checked; }); selection(); });
  const share = button("Create a 1-hour link", async ownsDialog => {
    const result = await api(endpoint(a) + "/publish", {answer_ids: selection(), ttl: 3600});
    if (!session.authenticated) return;
    const record = {token: result.share_id, until: Date.now() + result.ttl * 1000};
    shares.set(a.audit_id, record);
    if (ownsDialog()) showLink(a, record, selection());
  }, "primary", "link");
  const html = button("Download HTML", async () => {
    const result = await api(endpoint(a) + "/export", {answer_ids: selection()});
    download(a, result.html, "html");
  }, "", "download");
  dialog("Share report",
    el("p", "", "The report includes the product, comparison and metrics. Select the answers to share with their questions and sources. To include a suggested change, select all the answers that support it."),
    el("label", "row check-all", all, "Select all"), list, hint, el("div", "row", share, html),
    el("small", "", "The HTML file works offline and never expires."),
    button("Revoke all links", () => confirmRevoke(a, selection()), "ghost"));
}

function showLink(a, record, selected) {
  const url = new URL("/r/" + encodeURIComponent(record.token), location.origin).href;
  const life = "Expires on " + dates.format(new Date(record.until)) + ".";
  dialog("Report link", el("p", "", life + (session.local ? " This link only works on this computer." : "")),
    el("a", {href: url, target: "_blank", rel: "noopener noreferrer"}, url),
    el("div", "row", button("Copy link", () => copy(url), "primary", "copy"),
      button("Revoke link", ownsDialog => revoke(record.token, ownsDialog), "warn")),
    button("More sharing and download options", () => publish(a, selected), "ghost"));
}

function confirmRevoke(a, selected) {
  dialog("Revoke all links?", el("p", "", "All links to this audit’s report will stop working. Anyone who downloaded a file will keep their copy."),
    el("strong", "", a.url), el("span", "", time(a) + " · " + a.audit_id),
    el("div", "row", button("Revoke all links", async ownsDialog => {
      const {revoked} = await api(endpoint(a) + "/unpublish", {});
      shares.delete(a.audit_id);
      if (!ownsDialog()) return;
      $("modal").close();
      message(quantity(revoked, "link") + " revoked", true);
    }, "danger"), button("Cancel", () => publish(a, selected))));
}

async function revoke(token, ownsDialog) {
  await api("shares/" + encodeURIComponent(token) + "/revoke", {});
  for (const [id, record] of shares) if (record.token === token) shares.delete(id);
  if (!ownsDialog()) return;
  $("modal").close();
  message("Link revoked", true);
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
  $("reveal").setAttribute("aria-label", reveal ? "Hide key" : "Show key");
});
on($("toggle-nav"), () => setNav(!$("sidebar").classList.contains("open")));
on($("new"), newAudit);
on($("import"), importAudit);
on($("import-report"), importAudit);
on($("reload"), refreshSidebar);
on($("sample"), () => start(true));
on($("start"), () => {
  if (!session.local) return;
  const depth = Number($("depth").value);
  if (!custom && depth > 4) return;
  if (!custom && !depth) {
    return location.assign("/demo");
  }
  if (session.fetch_enabled && !session.live_stopped && config().providers.length) return start(false);
}, "submit");
on($("dismiss"), () => $("modal").close());
$("settings").addEventListener("change", estimate);
for (let depth = 0; depth <= 14; depth++) {
  $("depth-marks").append(el("option", {value: depth}));
  $("depth-scale").append(el("span", "", depth));
}
$("custom").addEventListener("click", () => { custom = !custom; estimate(); });
$("url").addEventListener("input", () => {
  if (!custom && $("depth").value === "0") { custom = true; estimate(); }
});
$("depth").addEventListener("input", () => { custom = false; estimate(); });
for (const link of document.querySelectorAll("[data-depth]")) {
  link.addEventListener("click", () => {
    $("depth").value = link.dataset.depth;
    custom = false;
    estimate();
  });
}
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !$("modal").open) setNav(false);
});
document.addEventListener("click", event => {
  if (!event.target.closest("#sidebar, #toggle-nav")) setNav(false);
});
api("session").then(setSession).catch(error => {
  $("loading").replaceChildren(error.message, button("Try again", () => location.reload()));
});
