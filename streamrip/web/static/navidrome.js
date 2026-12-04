// The one thing this tab needs a script for: following a job.
//
// A scan, a preview and a download run outside the request that started them,
// so their page is a page of their progress: it asks for their state, and
// reloads once, when they are over, so that what they left behind (a report, a
// preview with its confirmation, an execution record) is rendered by the server
// that knows how. No inline script, no framework: the interface's
// Content-Security-Policy allows only this file.

const POLL = 1500;

function bar(element, done, total) {
  if (!element) return;
  if (!total) {
    element.classList.add("nd-unknown");
    element.classList.remove("nd-full");
    element.style.width = "";
    return;
  }
  element.classList.remove("nd-unknown");
  element.style.width = `${Math.min(100, (100 * done) / Math.max(total, 1))}%`;
}

// A finished job: the full bar, still, and its own sentence rather than the
// step it happened to be on when it ended.
function settled(element, view) {
  if (!element || !view || view.running) return;
  const fill = element.querySelector("#nd-bar");
  if (fill) {
    fill.classList.remove("nd-unknown");
    fill.classList.add("nd-full");
    fill.style.width = "";
  }
  const text = document.querySelector("#nd-job-text");
  if (text) text.textContent = view.headline;
}

function facts(element, extra) {
  if (!element) return;
  const shown = Object.entries(extra).filter(([key]) => !["token", "preview"].includes(key));
  element.replaceChildren(
    ...shown.map(([key, value]) => {
      const cell = document.createElement("div");
      const number = document.createElement("b");
      const label = document.createElement("span");
      number.textContent = String(value);
      label.className = "nd-note";
      label.textContent = key.replaceAll("_", " ");
      cell.append(number, label);
      return cell;
    }),
  );
}

function log(lines) {
  if (!lines) return;
  const list = document.querySelector("#nd-job-log");
  if (!list) return;
  list.replaceChildren(
    ...lines.map((line) => {
      const item = document.createElement("li");
      item.className = `nd-log-${line.level}`;
      // Provider and library metadata: text, never markup.
      item.textContent = line.text;
      return item;
    }),
  );
}

async function follow(element) {
  const id = element.dataset.job;
  let finished = Number(element.dataset.elapsed || 0);
  for (;;) {
    let state;
    try {
      const answer = await fetch(`/navidrome/jobs/${encodeURIComponent(id)}`, {
        headers: { Accept: "application/json" },
      });
      if (!answer.ok) return;
      state = await answer.json();
    } catch {
      return; // the server went away: the page simply stops following
    }
    const running = state.status === "running";
    const status = document.querySelector("#nd-job-status");
    if (status) status.textContent = running ? "running" : state.status;
    const text = document.querySelector("#nd-job-text");
    if (text) text.textContent = state.view?.headline ?? state.text ?? "";
    const message = document.querySelector("#nd-job-facts");
    if (message) message.textContent = state.message || "";
    const elapsed = document.querySelector("#nd-job-elapsed");
    if (elapsed) elapsed.textContent = `${Math.round(state.elapsed)}s`;
    bar(document.querySelector("#nd-bar"), state.view?.progress.done ?? state.done, state.view?.progress.total ?? state.total);
    settled(element, state.view);
    facts(document.querySelector("#nd-job-extra"), state.extra || {});
    log(state.log);
    if (!running) {
      if (finished !== state.elapsed) {
        // Once, so the page shows what the job left: a preview, a report, a record.
        location.reload();
      }
      return;
    }
    finished = state.elapsed;
    await new Promise((resolve) => setTimeout(resolve, POLL));
  }
}

const job = document.querySelector("#nd-job[data-job]");
if (job && job.dataset.status === "running") follow(job);
