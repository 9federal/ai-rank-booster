"use strict";

(() => {
  const $ = id => document.getElementById(id);
  if (typeof mark === "string") {
    document.querySelector(".wordmark").insertAdjacentHTML("afterbegin", mark);
    document.querySelectorAll("[data-service]").forEach(node => {
      node.insertAdjacentHTML("afterbegin", service(Number(node.dataset.service)));
    });
  }
  const stages = [...$("stages").children];
  const labels = stages.map(row => row.querySelector(".stage-label").textContent);
  const endpoint = "/judge/audits";
  const storageKey = "geolab.judge.audit";
  const validId = id => typeof id === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(id);
  const errors = {
    invalid_url: "Enter a public HTTPS address, such as https://yourwebsite.com.",
    busy: "The queue is full. All five audit slots are taken. Try again shortly or explore the saved demo.",
    budget_exhausted: "The live audit limit for this depth has been reached. Try a smaller audit or explore the saved demo.",
    invalid_depth: "Choose an audit depth from Quick through Research 5.",
    review_limit: "The research request limit has been reached. You can still try a live audit.",
    user_limit: "This session has reached its audit limit. You can still explore the saved demo.",
    stopped: "Live audits are paused. Explore the saved demo instead.",
    unavailable: "Live audits are unavailable right now. Try again later or explore the saved demo.",
    conflict: "This request belongs to a different website or audit depth. Check your selection.",
    page_unavailable: "GeoLab couldn’t read the page. Check that it’s public and works without signing in.",
    no_usable_answers: "The services returned no usable answers. There’s no recommendation rate to show.",
    submission_unknown: "A service did not confirm receipt. GeoLab stopped to avoid sending the questions twice.",
    timeout: "The audit timed out. You can still explore the saved demo.",
    interrupted: "The audit was interrupted. You can still explore the saved demo."
  };
  let pending, audit, timer, sending = false, reading = false, choosing = false, failures = 0;
  const depths = $("website").elements.namedItem("depth");
  const liveHint = $("hint").textContent;
  const notes = [
    "One buyer goal. Each service answers each question once.",
    "One buyer goal. Ask each question twice to see how consistent the answers are.",
    "Explore up to two buyer goals, with two runs per service.",
    "Explore up to three buyer goals, with two runs per service.",
    "No operator is currently available. Save a request for later review. No audit will start and no credits will be used."
  ];

  function showDepth() {
    const option = $("depth").querySelector(":checked");
    const depth = Number(option.value);
    const {questions, attempts, credits} = option.dataset;
    const prefix = depth === 5 ? "Proposed study · " : depth > 2 ? "Up to " : "";
    $("estimate").textContent = prefix + questions + " questions · "
      + Number(attempts).toLocaleString("en-US") + " AI requests"
      + (depth === 5 ? " · 6 services" : " · " + credits + " GeoLab credits");
    $("depth-note").textContent = notes[depth - 1];
    $("analyze").textContent = depth === 5 ? "Request review" : "Analyze Website";
    $("hint").textContent = depth === 5
      ? "Only the public page URL will be saved for the operator. Remove query parameters and avoid personal data."
      : liveHint;
  }
  $("depth").addEventListener("change", () => { startError(""); showDepth(); });

  // Keep the request key across an interrupted submission. After acceptance
  // only the audit ID and display hostname are needed for status checks.
  function remember(value) {
    try {
      if (value) sessionStorage.setItem(storageKey, JSON.stringify(value));
      else sessionStorage.removeItem(storageKey);
    } catch { /* The audit still works in this tab without storage. */ }
  }

  function website(value) {
    const raw = value.trim().split("#")[0];
    if (raw.includes("?")) return null;
    const url = raw.includes("://") ? raw : "https://" + raw;
    try {
      const parsed = new URL(url);
      if (parsed.protocol === "https:" && !parsed.port && !parsed.username && !parsed.password
          && !/[\\\s]/.test(url) && url.length <= 2048 && (parsed.hostname.includes(".") || parsed.hostname.startsWith("["))) {
        return {url, host: parsed.hostname};
      }
    } catch { /* Keep invalid input editable. */ }
    return null;
  }

  async function request(path, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(path, {
        credentials: "same-origin", mode: "same-origin", cache: "no-store",
        // WebKit can send Origin: null on POST under the page's no-referrer
        // policy. Keep the exact origin check and omit the page path and query.
        ...(options.method === "POST"
          ? {referrer: location.origin + "/", referrerPolicy: "same-origin"} : {}),
        redirect: "error", signal: controller.signal, ...options
      });
      return {response, data: await response.json()};
    } finally {
      clearTimeout(timeout);
    }
  }

  function startError(message, invalid = false) {
    $("start-error").textContent = message;
    $("start-error").hidden = !message;
    $("url").setAttribute("aria-invalid", String(invalid));
    if (invalid) $("url").focus();
  }

  function showAudit() {
    $("start").hidden = true;
    $("audit").hidden = false;
    document.body.classList.add("tracking");
    $("site").textContent = audit.host;
    $("audit-title").textContent = "Checking audit status";
    $("audit-title").focus();
    $("stages").hidden = $("step-count").hidden = $("progress").hidden = $("offers").hidden = true;
    $("current-stage").textContent = "";
    $("status").textContent = "";
    $("status").classList.remove("error");
    $("recovery").hidden = true;
    for (const action of $("recovery").children) action.hidden = true;
    failures = 0;
  }

  function schedule(delay) {
    clearTimeout(timer);
    if (audit && !document.hidden) timer = setTimeout(check, delay);
  }

  function finish(title, message, failed, canResume = false, completed = 0) {
    clearTimeout(timer);
    const saved = $("saved-audits");
    const previous = [...saved.children].find(button => button.dataset.id === audit.id);
    if (canResume) {
      const button = previous || document.createElement("button");
      button.type = "button";
      button.textContent = "Resume " + audit.host + (completed ? ` (${completed} recorded)` : "");
      for (const action of [button, $("resume")]) {
        action.dataset.id = audit.id;
        action.dataset.host = audit.host;
        action.dataset.completed = completed;
      }
      if (!previous) saved.append(button);
    } else previous?.remove();
    $("saved").hidden = !saved.children.length;
    $("resume").hidden = !canResume;
    audit = null;
    remember(pending);
    $("audit-title").textContent = title;
    $("status").textContent = message;
    $("status").classList.toggle("error", failed);
    $("recovery").hidden = $("reset").hidden = false;
    $("demo-report").hidden = !failed;
    $("refresh").hidden = true;
    $("offers").hidden = true;
    document.title = title + " · GeoLab";
  }

  function detail(data) {
    const model = data.model || "GeoLab";
    switch (data.stage) {
      case "reading":
        return "Looking for product details on your page.";
      case "product":
        return data.step === "4"
          ? model + " is identifying what buyers want to achieve."
          : model + " is identifying what you offer and who it’s for.";
      case "questions":
        return model + " is writing questions that leave out your brand name.";
      case "competitors":
        if (data.step === "9") {
          const rivals = data.competitors === 1 ? "1 competitor" : data.competitors + " competitors";
          const pages = data.pages === 1 ? "1 page" : data.pages + " pages";
          return `Found ${rivals}. Checked ${pages} so far.`;
        }
        return model + " is finding other brands in the answers.";
      case "report":
        return data.step === "14" ? "Saving your results."
          : model + " is checking recommendations and matching page edits to the answers.";
      default:
        return "";
    }
  }

  function ticks(planned, completed, usable) {
    const strip = document.createElement("span");
    strip.className = "ticks";
    strip.setAttribute("aria-hidden", "true");
    for (let i = 0; i < planned; i++) {
      const tick = document.createElement("i");
      if (i < completed) tick.className = i < usable ? "received" : "missing";
      strip.append(tick);
    }
    return strip;
  }

  // Segments group attempts by outcome. The API returns aggregate counts.
  function showProviders({providers, planned, completed, status}) {
    const lights = $("lights");
    lights.replaceChildren();
    let caption = `${completed} of ${planned} attempts recorded`;
    if (!providers?.length) {
      lights.append(ticks(planned, completed, completed));
    } else {
      let usable = 0;
      for (const p of providers) {
        const row = document.createElement("div");
        row.className = "service-row";
        const name = document.createElement("span");
        name.className = "service-name";
        name.textContent = p.name;
        const index = ["ChatGPT Search", "Grok", "Google AI Overviews"].indexOf(p.name);
        if (index >= 0 && typeof service === "function") name.insertAdjacentHTML("afterbegin", service(index));
        const count = document.createElement("span");
        count.className = "service-count";
        count.textContent = `${p.completed} of ${p.planned}`;
        count.title = `${p.completed} attempts recorded, ${p.usable} usable`;
        row.append(name, ticks(p.planned, p.completed, p.usable), count);
        lights.append(row);
        usable += p.usable;
      }
      if (completed) {
        caption = usable + (usable === 1 ? " usable answer" : " usable answers");
        if (completed > usable) caption += completed === 1 ? " from 1 attempt" : ` from ${completed} attempts`;
        caption += ".";
      } else if (status === "running") {
        caption = providers.every(p => p.state === "submitted")
          ? "Waiting for the first answers. This can take a few minutes."
          : "Sending your questions to each service.";
      }
    }
    $("dial-caption").textContent = caption;
  }

  function render(data) {
    const {status, stage, completed, planned, report_url: report} = data;
    const choices = $("offers");
    choices.replaceChildren();
    choices.hidden = true;
    if (status === "choosing" && data.id === audit.id) {
      clearTimeout(timer);
      $("stages").hidden = $("step-count").hidden = $("progress").hidden = true;
      $("recovery").hidden = true;
      $("status").classList.remove("error");
      $("audit-title").textContent = "Which offer should we check?";
      document.title = $("audit-title").textContent + " · GeoLab";
      $("status").textContent = "Choose one product or service. We’ll write the buyer questions for that offer.";
      $("current-stage").textContent = "";
      choices.hidden = false;
      const path = endpoint + "/" + audit.id + "/offer";
      for (const offer of data.offers) {
        const button = document.createElement("button");
        button.type = "button";
        const duplicate = data.offers.some(other => other !== offer && other.name === offer.name);
        button.textContent = duplicate ? offer.name + " (" + offer.id + ")" : offer.name;
        if (typeof icon === "function") button.insertAdjacentHTML("beforeend", icon("right"));
        button.addEventListener("click", async () => {
          if (reading || choosing) return;
          choosing = true;
          for (const option of choices.children) option.disabled = true;
          $("status").textContent = "Confirming your selection…";
          $("recovery").hidden = true;
          try {
            const result = await request(path, {
              method: "POST", headers: {"Content-Type": "application/json"},
              body: JSON.stringify({offer_id: offer.id})
            });
            if (result.response.ok) {
              render(result.data);
              $("audit-title").focus();
              return;
            }
            $("status").textContent = result.data.error === "busy"
              ? errors.busy
              : result.data.error === "budget_exhausted" ? errors.budget_exhausted
              : "Check the audit status before selecting again.";
            if (result.data.error === "busy") {
              for (const option of choices.children) option.disabled = false;
            }
          } catch {
            $("status").textContent = "Could not confirm selection. Check the audit status.";
          } finally {
            choosing = false;
          }
          $("status").classList.add("error");
          $("recovery").hidden = $("refresh").hidden = false;
        });
        choices.append(button);
      }
      $("audit-title").focus();
      return;
    }
    const index = stages.findIndex(row => row.dataset.stage === stage);
    const done = status === "done", failed = status === "failed", queued = status === "queued";
    const reportPath = endpoint + "/" + audit.id + "/report";
    if (data.id !== audit.id || !(done || failed || queued || status === "running")
        || (!queued && !done && !failed && index < 0)
        || !Number.isInteger(planned) || planned < 0 || planned > 120
        || !Number.isInteger(completed) || completed < 0 || completed > planned
        || (done && report !== reportPath)) throw new Error("Invalid audit status");

    $("recovery").hidden = true;
    $("status").classList.remove("error");
    $("stages").hidden = $("step-count").hidden = $("progress").hidden = false;
    const reached = Math.max(0, index);
    const count = done ? stages.length : reached + 1;
    const position = queued && Number.isInteger(data.queue_position) ? data.queue_position : 0;
    $("step-count").textContent = position ? `Queue position ${position}`
      : queued ? "Waiting to start" : `Step ${count} of ${stages.length}`;
    // Measure completed steps, including the fraction of attempts recorded.
    // Waiting on the network never advances the bar.
    $("progress").max = stages.length;
    $("progress").value = done ? stages.length : reached +
      (stage === "collecting" && planned ? completed / planned : 0);
    $("progress").setAttribute("aria-valuetext", $("step-count").textContent +
      (stage === "collecting" ? `, ${completed} of ${planned} attempts recorded` : ""));
    const estimated = (data.depth || 1) > 2 && reached < 3 && !done;
    const questions = data.questions > 0 ? (estimated ? "up to " : "") + data.questions + " " : "";
    const finished = {
      reading: "Read your website",
      product: "Identified your product",
      questions: (data.model ? data.model + " wrote " : "Generated ") + questions + "buyer questions",
      collecting: "Checked AI responses",
      competitors: "Analyzed competitors",
      report: "Prepared recommendations"
    };
    const note = status === "running" ? detail(data) : "";
    stages.forEach((row, i) => {
      const state = done || i < index ? "complete"
        : queued || i !== index ? "" : failed ? "failed" : "active";
      row.className = state;
      if (state === "active") row.setAttribute("aria-current", "step");
      else row.removeAttribute("aria-current");
      row.querySelector(".state").textContent =
        {complete: "Complete", active: "In progress", failed: "Stopped", "": "Pending"}[state];
      const key = row.dataset.stage;
      row.querySelector(".stage-label").textContent = state === "complete" ? finished[key]
        : key === "questions" ? "Generating " + questions + "buyer questions" : labels[i];
      const subtitle = row.querySelector(".stage-note");
      subtitle.hidden = i !== index || !note;
      subtitle.textContent = subtitle.hidden ? "" : note;
    });
    const collecting = done || stage === "collecting" || completed > 0;
    $("responses").hidden = !collecting;
    $("responses").textContent = completed + "/" + planned;
    $("meter").hidden = stage !== "collecting" || done || queued;
    if (!$("meter").hidden) showProviders(data);
    if (status === "running") {
      const current = stages[index].querySelector(".stage-label").textContent
        + (stage === "collecting" ? ", " + completed + " of " + planned : ". " + note);
      if ($("current-stage").textContent !== current) $("current-stage").textContent = current;
    } else $("current-stage").textContent = "";

    if (done) {
      finish("Your report is ready", "Opening your report…", false);
      $("open-report").href = reportPath;
      $("open-report").hidden = false;
      location.assign(reportPath);
      return;
    }
    if (failed) {
      const message = data.message || (Object.hasOwn(errors, data.error) ? errors[data.error]
        : "GeoLab couldn’t finish the audit. You can still explore the saved demo.");
      finish(data.can_resume ? "Audit paused" : "Audit stopped", message, true, data.can_resume, completed);
      return;
    }
    $("audit-title").textContent = queued ? "Your audit is queued" : "Analyzing your website";
    const message = position > 1
      ? `${position - 1} ${position === 2 ? "audit" : "audits"} ahead of you. Your audit will start automatically.`
      : queued ? "The audit will start automatically." : "Your report will open automatically when it’s ready.";
    if ($("status").textContent !== message) $("status").textContent = message;
    document.title = $("audit-title").textContent + " · GeoLab";
    schedule(stage === "collecting" ? 3500 : 1800);
  }

  // A status read can be retried. A creation request always requires a click
  // or keyboard submission, even when its outcome is uncertain.
  async function check() {
    if (!audit || reading || choosing || document.hidden) return;
    clearTimeout(timer);
    reading = $("refresh").disabled = true;
    try {
      const {response, data} = await request(endpoint + "/" + audit.id);
      if ([401, 403, 404, 410].includes(response.status)) {
        finish("Audit unavailable", "This browser session can’t access the audit. You can still explore the saved demo.", true);
        return;
      }
      if (!response.ok) throw new Error("Status unavailable");
      render(data);
      failures = 0;
    } catch {
      failures++;
      $("status").classList.add("error");
      $("status").textContent = failures < 5
        ? "Connection interrupted. GeoLab will check this audit again shortly."
        : "Status updates paused. Check again to reconnect to this audit.";
      $("recovery").hidden = $("refresh").hidden = false;
      if (failures < 5) schedule(2000 * 2 ** (failures - 1));
    } finally {
      reading = $("refresh").disabled = false;
    }
  }

  $("website").addEventListener("submit", async event => {
    event.preventDefault();
    if (sending || audit) return;
    if ($("url").value.split("#")[0].includes("?")) {
      return startError("Remove query parameters, starting with the question mark, before submitting this page.", true);
    }
    const site = website($("url").value);
    if (!site) return startError(errors.invalid_url, true);
    const depth = Number(depths.value);
    if (pending?.url !== site.url || pending.depth !== depth) {
      pending = {key: crypto.randomUUID(), url: site.url, depth};
    }
    remember(pending);
    sending = $("depth").disabled = $("analyze").disabled = $("url").readOnly = true;
    $("analyze").textContent = depth === 5 ? "Saving…" : "Starting…";
    startError("");
    try {
      const {response, data} = await request(endpoint, {
        method: "POST",
        headers: {"Content-Type": "application/json", "Idempotency-Key": pending.key},
        body: JSON.stringify({url: site.url, depth})
      });
      if (!response.ok) {
        if ([401, 403, 413].includes(response.status)) {
          remember(null);
          startError(response.status === 413
            ? "This address is too long. Enter a shorter public HTTPS address."
            : "GeoLab couldn’t verify your session. Allow cookies for this site and reload the page.",
            response.status === 413);
          return;
        }
        if (!Object.hasOwn(errors, data.error)) throw new Error("Unconfirmed submission");
        if (response.status < 500 || data.error !== "unavailable") remember(null);
        startError(errors[data.error], data.error === "invalid_url");
        return;
      }
      if (!validId(data.id)) throw new Error("Missing audit ID");
      if (depth === 5) {
        if (data.status !== "review_requested") throw new Error("Unconfirmed review");
        pending = null;
        audit = {id: data.id, host: site.host};
        showAudit();
        finish("Research request saved", "Your URL is in the operator’s review queue. No operator is currently available. No audit has started and no credits were used.", false);
        return;
      }
      audit = {id: data.id, host: site.host};
      remember(audit);
      pending = null;
      showAudit();
      try { render(data); }
      catch { check(); }
    } catch {
      startError("GeoLab couldn’t confirm the request. Submit the same address and depth again to check it with the original request key.");
    } finally {
      sending = $("depth").disabled = $("analyze").disabled = $("url").readOnly = false;
      showDepth();
    }
  });

  // Resume only from an explicitly selected receipt. If confirmation is
  // lost, read its status instead of repeating this POST or starting over.
  async function resume(event) {
    const button = event.target.closest("button");
    if (sending || reading || audit || !button || !validId(button.dataset.id)) return;
    const {id, host} = button.dataset;
    reading = true;
    audit = {id, host};
    showAudit();
    remember(audit);
    try {
      const {response, data} = await request(endpoint + "/" + id + "/resume", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"
      });
      if (response.ok) return render(data);
      if (["busy", "unavailable", "stopped", "budget_exhausted"].includes(data.error)) {
        finish("Audit paused", errors[data.error], true, true, Number(button.dataset.completed) || 0);
        return;
      }
    } catch { /* Recover with a status read below. */ }
    finally { reading = false; }
    check();
  }

  $("saved").hidden = !$("saved-audits").children.length;
  $("saved-audits").addEventListener("click", resume);
  $("resume").addEventListener("click", resume);
  $("url").addEventListener("input", () => startError(""));
  $("refresh").addEventListener("click", () => { failures = 0; check(); });
  $("reset").addEventListener("click", () => {
    $("audit").hidden = true;
    $("start").hidden = false;
    document.body.classList.remove("tracking");
    document.title = $("headline").textContent + " · GeoLab";
    $("url").focus();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(timer);
    else if (failures < 5) check();
  });
  window.addEventListener("online", check);

  $("analyze").disabled = false;
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(storageKey)); }
  catch { /* Missing or disabled storage starts a blank form. */ }
  if (validId(saved?.id) && typeof saved.host === "string") {
    audit = saved;
    showAudit();
    check();
  } else if (typeof saved?.url === "string" && website(saved.url)?.url === saved.url && validId(saved.key)) {
    depths.value = String(saved.depth ?? 1);
    if (!depths.value) depths.value = "1";
    pending = {...saved, depth: Number(depths.value)};
    $("url").value = saved.url;
    startError("The previous request wasn’t confirmed. Submit the same address to check it.");
  } else if (saved) remember(null);
  showDepth();
})();
