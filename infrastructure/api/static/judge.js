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
  const lights = [...$("lights").children];
  const endpoint = "/judge/audits";
  const storageKey = "geolab.judge.audit";
  const validId = id => typeof id === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(id);
  const errors = {
    invalid_url: "Enter a public HTTPS address, such as https://yourwebsite.com.",
    busy: "Another audit is in progress. Try again shortly or explore the saved demo.",
    budget_exhausted: "The live audit limit has been reached. You can still explore the saved demo.",
    user_limit: "This session has reached its audit limit. You can still explore the saved demo.",
    stopped: "Live audits are paused. Explore the saved demo instead.",
    unavailable: "Live audits are unavailable right now. Try again later or explore the saved demo.",
    conflict: "This request belongs to a different website. Check the address before continuing.",
    page_unavailable: "GeoLab couldn’t read the page. Check that it’s public and works without signing in.",
    no_usable_answers: "The services returned no usable answers. There’s no recommendation rate to show.",
    submission_unknown: "A service did not confirm receipt. GeoLab stopped to avoid sending the questions twice.",
    timeout: "The audit timed out. You can still explore the saved demo.",
    interrupted: "The audit was interrupted. You can still explore the saved demo."
  };
  let pending, audit, timer, sending = false, reading = false, failures = 0;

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
    $("stages").hidden = true;
    $("current-stage").textContent = "";
    $("dial-caption").hidden = true;
    $("status").textContent = "";
    $("status").classList.remove("error");
    $("recovery").hidden = true;
    $("refresh").hidden = $("reset").hidden = $("open-report").hidden = true;
    lights.forEach(light => light.classList.remove("received"));
    failures = 0;
  }

  function schedule(delay) {
    clearTimeout(timer);
    if (audit && !document.hidden) timer = setTimeout(check, delay);
  }

  function finish(title, message, failed) {
    clearTimeout(timer);
    audit = null;
    remember(null);
    $("audit-title").textContent = title;
    $("status").textContent = message;
    $("status").classList.toggle("error", failed);
    $("recovery").hidden = $("reset").hidden = false;
    $("refresh").hidden = true;
    document.title = title + " · GeoLab";
  }

  function render(data) {
    const {status, stage, completed, planned, report_url: report} = data;
    const choices = $("offers");
    choices.replaceChildren();
    choices.hidden = true;
    if (status === "choosing" && data.id === audit.id) {
      clearTimeout(timer);
      $("stages").hidden = true;
      $("recovery").hidden = true;
      $("status").classList.remove("error");
      $("audit-title").textContent = "Which offer should we check?";
      $("status").textContent = "Select one offer to generate buyer questions.";
      choices.hidden = false;
      const path = endpoint + "/" + audit.id + "/offer";
      for (const offer of data.offers) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = offer.name + " (" + offer.id + ")";
        button.addEventListener("click", async () => {
          for (const option of choices.children) option.disabled = true;
          try {
            const result = await request(path, {
              method: "POST", headers: {"Content-Type": "application/json"},
              body: JSON.stringify({offer_id: offer.id})
            });
            if (result.response.ok) return render(result.data);
            $("status").textContent = result.data.error === "busy"
              ? errors.busy : "Check the audit status before selecting again.";
          } catch {
            $("status").textContent = "Could not confirm selection. Check the audit status.";
          } finally {
            for (const option of choices.children) option.disabled = false;
          }
          $("recovery").hidden = $("refresh").hidden = false;
        });
        choices.append(button);
      }
      return;
    }
    const index = stages.findIndex(row => row.dataset.stage === stage);
    const done = status === "done", failed = status === "failed", queued = status === "queued";
    const reportPath = endpoint + "/" + audit.id + "/report";
    if (data.id !== audit.id || !(done || failed || queued || status === "running")
        || (!queued && !done && !failed && index < 0)
        || !Number.isInteger(planned) || !Number.isInteger(completed) || completed < 0 || completed > planned
        || (done && report !== reportPath)) throw new Error("Invalid audit status");

    $("recovery").hidden = true;
    $("status").classList.remove("error");
    $("stages").hidden = false;
    stages.forEach((row, i) => {
      const state = done || (!queued && i < index) ? "complete"
        : queued || i !== index ? "" : failed ? "failed" : "active";
      row.className = state;
      if (state === "active") row.setAttribute("aria-current", "step");
      else row.removeAttribute("aria-current");
      row.querySelector(".state").textContent =
        {complete: "Complete", active: "In progress", failed: "Stopped", "": "Pending"}[state];
    });
    const collecting = done || stage === "collecting" || completed > 0;
    $("responses").hidden = !collecting;
    $("responses").textContent = completed + "/" + planned;
    if (status === "running") {
      const current = stages[index].querySelector(".stage-label").textContent
        + (stage === "collecting" ? ", " + completed + " of " + planned : "");
      if ($("current-stage").textContent !== current) $("current-stage").textContent = current;
    }
    lights.forEach((light, i) => light.classList.toggle("received", i < completed));
    $("dial-caption").hidden = !collecting;
    $("dial-caption").textContent = completed + " of " + planned + " attempts recorded";

    if (done) {
      finish("Your report is ready", "Opening your report…", false);
      $("open-report").href = reportPath;
      $("open-report").hidden = false;
      location.assign(reportPath);
      return;
    }
    if (failed) {
      finish("Audit stopped", Object.hasOwn(errors, data.error) ? errors[data.error]
        : "GeoLab couldn’t finish the audit. You can still explore the saved demo.", true);
      return;
    }
    $("audit-title").textContent = queued ? "Your audit is queued" : "Analyzing your website";
    const message = queued ? "The audit will start automatically." : "Your report will open automatically when it’s ready.";
    if ($("status").textContent !== message) $("status").textContent = message;
    document.title = $("audit-title").textContent + " · GeoLab";
    schedule(stage === "collecting" ? 3500 : 1800);
  }

  // A status read can be retried. A creation request always requires a click
  // or keyboard submission, even when its outcome is uncertain.
  async function check() {
    if (!audit || reading || document.hidden) return;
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
    if (pending?.url !== site.url) pending = {key: crypto.randomUUID(), url: site.url};
    remember(pending);
    sending = $("analyze").disabled = $("url").readOnly = true;
    $("analyze").textContent = "Starting…";
    startError("");
    try {
      const {response, data} = await request(endpoint, {
        method: "POST",
        headers: {"Content-Type": "application/json", "Idempotency-Key": pending.key},
        body: JSON.stringify({url: site.url})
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
      audit = {id: data.id, host: site.host};
      remember(audit);
      pending = null;
      showAudit();
      try { render(data); }
      catch { check(); }
    } catch {
      startError("GeoLab couldn’t confirm the request. Submit the same address again to check it with the original request key.");
    } finally {
      sending = $("analyze").disabled = $("url").readOnly = false;
      $("analyze").textContent = "Analyze Website";
    }
  });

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
    pending = saved;
    $("url").value = saved.url;
    startError("The previous request wasn’t confirmed. Submit the same address to check it.");
  } else if (saved) remember(null);
})();
