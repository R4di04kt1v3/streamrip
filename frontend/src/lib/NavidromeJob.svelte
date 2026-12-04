<script lang="ts">
  import type { JobSlot } from "./jobs.svelte";
  import Badge from "./ui/Badge.svelte";
  import Bar from "./ui/Bar.svelte";
  import { post } from "./api";

  // A job of the Navidrome tab — a comparison, a check, a download — as it runs.
  //
  // The polling is `JobSlot`'s, the same one the other pages use; this draws the
  // counters a comparison keeps (releases and tracks read, cache hits and
  // misses, provider operations) because those are what make a slow scan
  // legible, and the app's own card shows a download's tracks instead.
  let { slot, cancel = true }: { slot: JobSlot; cancel?: boolean } = $props();

  const STEPS: Record<string, string> = {
    library: "Library",
    compare: "Compare",
    report: "Report",
    check: "Check",
    download: "Download",
  };

  const job = $derived(slot.job);
  const running = $derived(job?.status === "running");
  const extra = $derived((job?.extra ?? {}) as Record<string, unknown>);
  const number = (key: string) => Number(extra[key] ?? 0);

  // What a comparison counted, in the order a reader reads it.
  const counters = $derived.by(() => {
    const found: [string, string][] = [];
    if (number("releases")) found.push([number("releases").toLocaleString(), "releases"]);
    if (number("tracks")) found.push([number("tracks").toLocaleString(), "tracks"]);
    if (number("cache_hits") || number("cache_misses"))
      found.push([
        `${number("cache_hits").toLocaleString()}/${(number("cache_hits") + number("cache_misses")).toLocaleString()}`,
        "from the cache",
      ]);
    if (number("provider_operations"))
      found.push([number("provider_operations").toLocaleString(), "provider operations"]);
    if (number("failures")) found.push([number("failures").toLocaleString(), "failures"]);
    return found;
  });

  const steps = $derived(job?.phases ?? []);
  const at = $derived(job ? Math.max(steps.indexOf(job.phase ?? ""), 0) : 0);
  // A finished job is drawn from the server's view of it: its own sentence, a
  // full bar and every step behind it. Its `text` is the step it was on when it
  // ended ("Writing the report"), which is not what a finished run is doing.
  const view = $derived(job?.view ?? null);
  const headline = $derived(view?.headline ?? job?.text ?? "Starting");
  const progress = $derived(view?.progress ?? { done: job?.done ?? 0, total: job?.total ?? null });
  const stepsDone = $derived(view?.steps_done ?? false);

  async function stop() {
    if (slot.id) await post(`/navidrome/api/job/${slot.id}/cancel`).catch(() => {});
  }
</script>

{#if job}
  <section class="card">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div class="min-w-0">
        <h2 class="truncate font-semibold">{job.title}</h2>
        <p class="mt-1 text-sm text-muted">
          {headline}
          {#if running && job.current}<span class="text-muted"> · {job.current}</span>{/if}
        </p>
      </div>
      {#if job.status === "running"}
        <Badge tone="warn" text="in progress" />
      {:else if job.status === "error"}
        <Badge tone="error" text="failed" />
      {:else}
        <Badge tone="ok" text="done" />
      {/if}
    </div>

    <div class="mt-4"><Bar done={progress.done} total={progress.total} /></div>

    <ol class="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
      {#each steps as step, index (step)}
        {@const done = stepsDone || index < at}
        {@const current = !stepsDone && index === at}
        <li class={done ? "text-ok" : current ? "text-text" : "text-muted"}>{STEPS[step] ?? step}</li>
      {/each}
    </ol>

    {#if counters.length}
      <div class="mt-4 flex flex-wrap gap-x-6 gap-y-2">
        {#each counters as [value, what] (what)}
          <div>
            <b class="tabular-nums">{value}</b>
            <span class="ml-1 text-xs text-muted">{what}</span>
          </div>
        {/each}
      </div>
    {/if}

    {#if running && job.total !== null}
      <p class="mt-3 text-xs text-muted">
        {job.done.toLocaleString()} of {job.total.toLocaleString()}
        {#if job.elapsed}· {Math.round(job.elapsed).toLocaleString()} s so far{/if}
      </p>
    {:else if running}
      <p class="mt-3 text-xs text-muted">
        How many are left is not known yet
        {#if job.elapsed}· {Math.round(job.elapsed).toLocaleString()} s so far{/if}
      </p>
    {:else if view?.message || job.message}
      <p class="mt-3 text-sm">{view?.message || job.message}</p>
      {#if view?.elapsed !== undefined}
        <p class="mt-1 text-xs text-muted">took {Math.round(view.elapsed).toLocaleString()} s</p>
      {/if}
    {/if}

    {#if running && cancel}
      <div class="mt-4">
        <button type="button" class="btn btn-small" onclick={stop}>Cancel</button>
        <span class="ml-2 text-xs text-muted">It keeps what it has already done.</span>
      </div>
    {:else if !running}
      <div class="mt-3">
        <button type="button" class="btn btn-small" onclick={() => slot.dismiss()}>Dismiss</button>
        <span class="ml-2 text-xs text-muted">Closes the card; the run is over either way.</span>
      </div>
    {/if}

    {#if job.log.length}
      <details class="mt-4">
        <summary class="cursor-pointer text-xs text-accent hover:underline">What it is doing</summary>
        <ul class="mt-2 max-h-40 overflow-auto text-xs">
          {#each job.log.slice(-40) as line, index (index)}
            <li class={line.level === "warning" ? "text-warn" : line.level === "error" ? "text-error" : "text-muted"}>
              {line.text}
            </li>
          {/each}
        </ul>
      </details>
    {/if}
  </section>
{/if}
