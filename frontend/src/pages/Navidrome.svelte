<script lang="ts">
  import { JobSlot } from "../lib/jobs.svelte";
  import NavidromeConflicts from "../lib/NavidromeConflicts.svelte";
  import NavidromeConfirm from "../lib/NavidromeConfirm.svelte";
  import NavidromeJob from "../lib/NavidromeJob.svelte";
  import {
    cause as causeWords,
    duration,
    loadArtist,
    loadState,
    plural,
    search,
    select,
    tone,
    when,
    type NvCandidate,
    type NvDiscography,
    type NvPreview,
    type NvRelease,
    type NvSelection,
    type NvState,
    type NvTrack,
  } from "../lib/navidrome";
  import Badge from "../lib/ui/Badge.svelte";
  import PageHead from "../lib/ui/PageHead.svelte";

  // Discover: one artist, their discography against this library, and what to
  // fetch of it.
  //
  // The page decides nothing about what is missing — every state it shows, and
  // every target a download may name, comes from a stored comparison and from
  // the server's own revalidation (streamrip/navidrome/discover.py,
  // selection.py, download.py). What it does is put the decisions in reach: a
  // search box, the releases, and one confirmation.

  type Chosen = { id: string; name: string; image: string | null };

  let config = $state<NvState | null>(null);
  let source = $state("qobuz");
  let query = $state("");
  let candidates = $state<NvCandidate[] | null>(null);
  let searching = $state(false);
  let searchError = $state("");

  let chosen = $state<Chosen | null>(null);
  let view = $state<NvDiscography | null>(null);
  let loading = $state(false);
  let viewError = $state("");
  // A comparison is started once per choice, so a report that still names no
  // artist cannot start another, and another, in a loop.
  let tried = $state(false);

  // The selection being confirmed, the check it rests on, and what came of it.
  let selection = $state<NvSelection | null>(null);
  let review = $state<NvPreview | null>(null);
  let confirmError = $state("");
  let finished = $state<{
    execution: string;
    text: string;
    limited: boolean;
    failed: number;
    skipped: number;
  } | null>(null);

  let filter = $state("all");
  let type = $state("all");
  let order = $state("newest");
  let open = $state<string | null>(null);

  const scan = new JobSlot("navidrome-scan", () => {
    if (chosen) void openArtist(chosen.id, true);
  });
  const check = new JobSlot("navidrome-preview", (job) => {
    const found = (job.extra?.preview_view ?? null) as NvPreview | null;
    const token = String(job.extra?.token ?? "");
    if (found && token) review = { ...found, token };
  });
  const run = new JobSlot("navidrome-download", (job) => {
    const extra = (job.extra ?? {}) as Record<string, unknown>;
    review = null;
    finished = {
      execution: String(extra.execution_id ?? ""),
      text: job.message,
      limited: Number(extra.deferred ?? 0) > 0 && Number(extra.failed ?? 0) === 0,
      failed: Number(extra.failed ?? 0),
      skipped: Number(extra.skipped ?? 0),
    };
    // What streamrip has downloaded has changed; the library has not. Reading
    // the artist again re-reads history and the execution records — no catalog,
    // no inventory — so the buttons and counts match the run that just ended.
    if (chosen) void openArtist(chosen.id, true);
  });

  const sources = $derived(config?.sources ?? ["qobuz", "tidal", "spotify"]);

  $effect(() => () => {
    scan.stop();
    check.stop();
    run.stop();
  });

  loadState()
    .then((found) => {
      config = found;
      if (!found.sources.includes(source)) source = found.sources[0] ?? "qobuz";
      const link = new URLSearchParams(location.search);
      const id = link.get("id");
      if (!id) return;
      const name = link.get("name") ?? id;
      if (link.get("source")) source = String(link.get("source"));
      chosen = { id, name, image: null };
      query = name;
      void openArtist(id, false);
    })
    .catch((e) => (searchError = (e as Error).message));

  async function runSearch() {
    const text = query.trim();
    if (text.length < 2) {
      searchError = "Type at least two characters.";
      return;
    }
    searching = true;
    searchError = "";
    candidates = null;
    try {
      const found = await search(source, text);
      candidates = found.candidates;
      if (!found.candidates.length)
        searchError = `No artist called “${text}” on ${source}. The service's own search found none.`;
    } catch (e) {
      searchError = (e as Error).message;
    } finally {
      searching = false;
    }
  }

  async function openArtist(id: string, compared: boolean) {
    loading = true;
    viewError = "";
    try {
      const found = await loadArtist(source, id);
      if (found.compared) {
        view = found;
      } else if (!compared && !tried) {
        // Nothing stored yet: a comparison is what this page is for, so make
        // one — once, and only when the reader has already chosen an artist.
        tried = true;
        viewError = found.message ?? "";
        await compareNow(false);
      } else {
        viewError = found.message ?? "This artist has not been compared yet.";
      }
    } catch (e) {
      viewError = (e as Error).message;
    } finally {
      loading = false;
    }
  }

  async function choose(candidate: NvCandidate) {
    chosen = { id: candidate.id, name: candidate.name, image: candidate.image };
    query = candidate.name;
    candidates = null;
    view = null;
    tried = false;
    finished = null;
    await compareNow(false);
  }

  async function compareNow(refresh: boolean) {
    if (!chosen) return;
    // The comparison already on screen stays until a new one replaces it: a
    // failed refresh must not read as a library that suddenly holds nothing.
    viewError = "";
    finished = null;
    try {
      await scan.start("/navidrome/api/compare", {
        source,
        id: chosen.id,
        name: chosen.name,
        refresh,
      });
    } catch (e) {
      viewError = (e as Error).message;
    }
  }

  // -- a download, from a proposal to a confirmation ---------------------------

  async function propose(body: { releases?: string[]; tracks?: string[]; everything?: boolean }) {
    if (!view) return;
    searchError = "";
    confirmError = "";
    finished = null;
    try {
      selection = await select({
        report: view.scan_id,
        artist: view.artist.id ?? "",
        ...body,
      });
      review = null;
      await check.start("/navidrome/api/preview", { selection: selection.selection_id });
    } catch (e) {
      searchError = (e as Error).message;
    }
  }

  async function confirm() {
    if (!review?.token || !selection) return;
    confirmError = "";
    try {
      await run.start("/navidrome/api/download", {
        selection: selection.selection_id,
        token: review.token,
      });
    } catch (e) {
      confirmError = (e as Error).message;
    }
  }

  function cancel() {
    review = null;
    selection = null;
    confirmError = "";
  }

  // -- what the discography shows ----------------------------------------------

  const FILTERS: { id: string; label: string }[] = [
    { id: "all", label: "All" },
    { id: "missing", label: "Missing" },
    { id: "partial", label: "Partly here" },
    { id: "owned", label: "In the library" },
    { id: "review", label: "To review" },
  ];

  const SHORT = ["missing_album", "partial_album", "additional_tracks"];
  const OWNED = ["complete", "equivalent_edition"];
  const REVIEW = ["uncertain_match", "unavailable", "scan_error"];

  const types = $derived(
    [...new Set((view?.releases ?? []).flatMap((release) => release.types))].sort(),
  );

  const shown = $derived.by(() => {
    let list = [...(view?.releases ?? [])];
    if (type !== "all") list = list.filter((release) => release.types.includes(type));
    if (filter === "missing") list = list.filter((release) => SHORT.includes(release.state));
    if (filter === "partial") list = list.filter((release) => release.state === "partial_album" || release.state === "additional_tracks");
    if (filter === "owned") list = list.filter((release) => OWNED.includes(release.state));
    if (filter === "review") list = list.filter((release) => REVIEW.includes(release.state));
    return list.sort((left, right) =>
      order === "title"
        ? left.title.localeCompare(right.title)
        : (right.year ?? 0) - (left.year ?? 0) || right.title.localeCompare(left.title),
    );
  });

  const counted = (state: string) => view?.counts.states[state] ?? 0;

  // What the bulk action would fetch, from the server's own deduplicated
  // proposal: the whole discography, whatever this page is filtered to.
  const everything = $derived(view?.proposal ?? null);

  // What the bulk action would fetch, said on the button itself.
  const everythingLabel = $derived.by(() => {
    const totals = everything?.totals;
    if (!totals || !(totals.releases + totals.tracks)) return "Nothing missing to download";
    const parts = [plural(totals.releases, "release")];
    if (totals.tracks) parts.push(plural(totals.tracks, "track"));
    return `Download all missing (${parts.join(", ")})`;
  });


  const busy = $derived(check.busy || run.busy || scan.busy);

  // What of a release may still be offered: the recordings the comparison
  // established as absent, less any the newest check refused. A refusal is an
  // observation about a moment — the library read again, the service asked
  // again — so the same recordings stay here to be checked again, and only the
  // ones nothing has refused are what a download button counts.
  function offerable(release: NvRelease): NvTrack[] {
    return release.tracks.filter((track) => track.ready);
  }

  // The recordings a check refused, which are still eligible: checking them
  // again is the way back, since a refusal never becomes a verdict for good.
  function recheckable(release: NvRelease): NvTrack[] {
    return release.tracks.filter((track) => track.eligible && !track.ready);
  }

  function toneOf(state: string) {
    return tone(state);
  }
</script>

<PageHead title="Navidrome">
  Find an artist on a music service and see what your Navidrome library is missing of theirs. Nothing is searched
  until you ask, and nothing is downloaded until you confirm.
</PageHead>

{#if config && !config.configured}
  <p class="card mb-6 border-warn/40">
    <strong>Navidrome is not configured.</strong>
    {config.problem}
    Discover needs the server's address and a user in
    <code>{config.directory}/navidrome.toml</code>. Reports and downloads already made are still readable in
    <a class="link" href="/navidrome/reports">History</a>.
  </p>
{/if}

{#if !chosen}
  <section class="card mb-6">
    <h2 class="font-semibold">Search an artist</h2>
    <p class="mt-1 text-sm text-muted">
      The service's own search, once per submit. An artist who is not in your library is fine: that is exactly what
      comparing finds.
    </p>
    <form
      class="mt-4 flex flex-wrap items-end gap-3"
      onsubmit={(event) => {
        event.preventDefault();
        void runSearch();
      }}
    >
      <label class="min-w-40">
        <span class="label">Service</span>
        <select bind:value={source}>
          {#each sources as name (name)}<option value={name}>{name[0].toUpperCase() + name.slice(1)}</option>{/each}
        </select>
      </label>
      <label class="min-w-56 flex-1">
        <span class="label">Artist</span>
        <input bind:value={query} placeholder="Sample Artist" autocomplete="off" />
      </label>
      <button type="submit" class="btn btn-primary" disabled={searching}>
        {searching ? "Searching…" : "Search"}
      </button>
    </form>
    {#if searchError}<p class="mt-3 text-sm text-error">{searchError}</p>{/if}
    {#if config?.latest?.artists?.length}
      <p class="mt-4 flex flex-wrap items-center gap-2 text-xs text-muted">
        Last compared:
        {#each config.latest.artists as artist (artist.id)}
          <a
            class="rounded-full border border-border px-2.5 py-1 hover:text-text"
            href={`/navidrome?source=${encodeURIComponent(String(config.latest.source))}&id=${encodeURIComponent(
              artist.id,
            )}&name=${encodeURIComponent(artist.name)}`}>{artist.name}</a
          >
        {/each}
      </p>
    {/if}
  </section>

  {#if candidates}
    <section class="card mb-6">
      <h2 class="font-semibold">{plural(candidates.length, "artist")} found</h2>
      <p class="mt-1 text-sm text-muted">Pick the one you mean: none is chosen for you, and a collaboration is not an artist.</p>
      <ul class="mt-4 divide-y divide-border">
        {#each candidates as candidate (candidate.id)}
          <li class="flex items-center gap-3 py-2">
            {#if candidate.image}
              <img src={candidate.image} alt="" loading="lazy" class="size-10 rounded-lg object-cover" />
            {:else}
              <span class="grid size-10 place-items-center rounded-lg bg-line text-sm text-muted">
                {candidate.name.slice(0, 1)}
              </span>
            {/if}
            <div class="min-w-0 flex-1">
              <p class="truncate font-medium">{candidate.name}</p>
              <p class="text-xs text-muted">
                {source} · id {candidate.id}
                {#if candidate.album_count !== null}· {plural(candidate.album_count, "release")}{/if}
              </p>
            </div>
            <button type="button" class="btn btn-small btn-primary" onclick={() => void choose(candidate)}>
              Compare
            </button>
          </li>
        {/each}
      </ul>
    </section>
  {/if}
{:else}
  <section class="card mb-6">
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div class="flex min-w-0 items-center gap-4">
        {#if view?.artist.image ?? chosen.image}
          <img
            src={view?.artist.image ?? chosen.image ?? ""}
            alt=""
            loading="lazy"
            class="size-16 rounded-xl object-cover"
          />
        {:else}
          <span class="grid size-16 place-items-center rounded-xl bg-line text-xl text-muted">
            {(view?.artist.name ?? chosen.name).slice(0, 1)}
          </span>
        {/if}
        <div class="min-w-0">
          <h2 class="truncate text-lg font-semibold">{view?.artist.name ?? chosen.name}</h2>
          <p class="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted">
            <Badge tone="free" text={source} />
            {#if view?.artist.in_library}
              <Badge tone="ok" text="in your library" />
            {:else if view}
              <Badge tone="plain" text="not in your library" />
            {/if}
            <span>id {chosen.id}</span>
            {#if view?.compared_at}<span>· compared {when(view.compared_at)}</span>{/if}
          </p>
        </div>
      </div>
      <div class="flex flex-wrap gap-2">
        <button type="button" class="btn btn-small" onclick={() => void compareNow(true)} disabled={busy}>
          Compare again
        </button>
        <button
          type="button"
          class="btn btn-small btn-primary"
          disabled={busy || !everything || !(everything.totals.releases + everything.totals.tracks)}
          title={everything?.scope ?? ""}
          onclick={() => void propose({ everything: true })}
        >
          {everythingLabel}
        </button>
        <button
          type="button"
          class="btn btn-small"
          onclick={() => {
            chosen = null;
            view = null;
            candidates = null;
            finished = null;
            viewError = "";
          }}>Another artist</button
        >
      </div>
    </div>

    {#if view}
      <dl class="mt-5 flex flex-wrap gap-x-6 gap-y-3 text-sm">
        <div><dt class="text-xs text-muted">Releases</dt><dd class="tabular-nums">{view.counts.releases}</dd></div>
        <div>
          <dt class="text-xs text-muted" title="Releases this library holds: same title, artist and year, and every recording of them">Held as releases</dt>
          <dd class="tabular-nums">{view.counts.complete}</dd>
        </div>
        <div>
          <dt class="text-xs text-muted" title="Releases whose recordings are here under another edition">Recordings present elsewhere</dt>
          <dd class="tabular-nums">{view.counts.equivalent}</dd>
        </div>
        <div><dt class="text-xs text-muted">Missing</dt><dd class="tabular-nums text-error">{view.counts.missing}</dd></div>
        <div><dt class="text-xs text-muted">Partly here</dt><dd class="tabular-nums text-warn">{view.counts.partial}</dd></div>
        <div><dt class="text-xs text-muted">To review</dt><dd class="tabular-nums">{view.counts.uncertain}</dd></div>
        <div><dt class="text-xs text-muted">Missing tracks</dt><dd class="tabular-nums">{view.counts.missing_recordings}</dd></div>
      </dl>
      {#if view.artist.filtered}
        <p class="mt-3 text-xs text-muted">
          {plural(view.artist.filtered, "release")} of this artist's are left out by the release-type policy
          {#if !view.policy.compilations}(compilations are excluded by default){/if}: they are neither shown nor
          proposed.
        </p>
      {/if}
      {#if everything}
        <p class="mt-2 text-xs text-muted">
          “Download all missing” covers {everything.scope}, not only what is on screen.
          {#if everything.totals.skipped_history}
            {everything.totals.skipped_history === 1
              ? "1 of them is already in streamrip's download history and would be skipped, so it is not counted."
              : `${everything.totals.skipped_history} of them are already in streamrip's download history and would be skipped, so they are not counted.`}
          {/if}
        </p>
      {/if}
    {/if}
  </section>

  {#if loading}
    <p class="card text-sm text-muted">Reading the last comparison…</p>
  {/if}

  {#if viewError && !scan.busy && !view}
    <p class="card border-warn/40 text-sm">
      {viewError}
      <button type="button" class="btn btn-small ml-2" onclick={() => void compareNow(false)}>Compare now</button>
    </p>
  {/if}

  {#if scan.job}
    <div class="mb-6"><NavidromeJob slot={scan} /></div>
  {/if}

  {#if view}
    {#if view.empty_because}
      <section class="card mb-6">
        <h2 class="font-semibold">Nothing to compare yet</h2>
        <p class="mt-1 text-sm">{view.empty_because}{view.empty_because.endsWith(".") ? "" : "."}</p>
        {#if !view.artist.resolved}
          <p class="mt-2 text-sm text-muted">
            Search the name again and pick the right artist: several could be this one, and none of them should be
            chosen for you.
          </p>
          <button
            type="button"
            class="btn btn-small mt-3"
            onclick={() => {
              chosen = null;
              view = null;
              void runSearch();
            }}>Choose the artist</button
          >
        {/if}
        {#each view.notes as note, index (index)}<p class="mt-2 text-xs text-muted">{note}</p>{/each}
        {#each view.artist.failures as failure, index (index)}
          <p class="mt-2 text-xs text-error">{failure.kind}: {failure.detail}</p>
        {/each}
      </section>
    {:else}
      <section class="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div class="flex flex-wrap gap-1" role="tablist" aria-label="Filter releases">
          {#each FILTERS as item (item.id)}
            <button
              type="button"
              role="tab"
              aria-selected={filter === item.id}
              class="rounded-lg px-3 py-1.5 text-sm transition {filter === item.id
                ? 'bg-raised text-text'
                : 'text-muted hover:text-text'}"
              onclick={() => (filter = item.id)}>{item.label}</button
            >
          {/each}
        </div>
        <div class="flex flex-wrap items-end gap-2">
          {#if types.length > 1}
            <label>
              <span class="label">Type</span>
              <select bind:value={type}>
                <option value="all">Every type</option>
                {#each types as kind (kind)}<option value={kind}>{kind}</option>{/each}
              </select>
            </label>
          {/if}
          <label>
            <span class="label">Order</span>
            <select bind:value={order}>
              <option value="newest">Newest first</option>
              <option value="title">By title</option>
            </select>
          </label>
        </div>
      </section>

      <p class="mb-3 text-xs text-muted">
        {plural(shown.length, "release")} shown of {view.counts.releases}.
        {#if view.coverage.absence_basis === "library"}
          Absence was established against the whole library.
        {:else if view.coverage.absence_basis === "artist"}
          Absence was established within this artist's releases only.
        {:else}
          Absence was not established: nothing here is called missing on a guess.
        {/if}
      </p>

      <ul class="space-y-2">
        {#each shown as release (release.id)}
          <li class="card p-4" data-release={release.id}>
            <div class="flex flex-col items-start gap-3 sm:flex-row">
              {#if release.image}
                <img src={release.image} alt="" loading="lazy" class="size-14 shrink-0 rounded-lg object-cover" />
              {:else}
                <span class="grid size-14 shrink-0 place-items-center rounded-lg bg-line text-sm text-muted">
                  {release.title.slice(0, 1)}
                </span>
              {/if}
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <p class="truncate font-medium">{release.title}</p>
                  <Badge tone={toneOf(release.state)} text={release.label} />
                  {#if release.download.label}
                    <Badge tone={toneOf(release.download.state)} text={release.download.label} />
                  {/if}
                  {#if release.check.label}
                    <Badge tone={toneOf(release.check.state)} text={release.check.label} />
                  {/if}
                  {#if release.edition}<span class="text-xs text-muted">{release.edition}</span>{/if}
                </div>
                <p class="mt-1 text-xs text-muted">
                  {#if release.year}{release.year} · {/if}
                  {release.types.join(", ") || "unclassified"}
                  {#if release.track_count}· {plural(release.track_count, "track")}{/if}
                  {#if release.inspected === false}· its tracks were never read{/if}
                </p>
                {#if release.reason}<p class="mt-1 text-xs text-muted">{release.reason}</p>{/if}
                {#if release.check.detail}
                  <p class="mt-1 text-xs text-muted">
                    Last check{release.check.checked_at ? ` (${when(release.check.checked_at)})` : ""}:
                    {release.check.detail}
                    {#if release.check.cause}· {causeWords(release.check.cause)}{/if}
                  </p>
                {/if}
              </div>
              <div class="flex w-full shrink-0 flex-wrap items-center gap-2 sm:w-auto">
                {#if release.ready && release.download.history !== "all"}
                  <button
                    type="button"
                    class="btn btn-small btn-primary"
                    disabled={busy}
                    onclick={() => void propose({ releases: [release.id] })}
                  >
                    Download
                  </button>
                {:else if release.check.label && release.eligible}
                  <!-- The last check refused it. That is an observation, not a
                       verdict for good: choosing it again checks it again. -->
                  <button
                    type="button"
                    class="btn btn-small"
                    disabled={busy}
                    title="The last check refused it; this checks it again"
                    onclick={() => void propose({ releases: [release.id] })}
                  >
                    Check again
                  </button>
                {:else if release.state !== "missing_album" && release.download.history !== "all" && offerable(release).length}
                  <button
                    type="button"
                    class="btn btn-small btn-primary"
                    disabled={busy}
                    onclick={() => void propose({ tracks: offerable(release).map((track) => track.id) })}
                  >
                    Download {plural(offerable(release).length, "missing track")}
                  </button>
                {:else if release.state !== "missing_album" && release.download.history !== "all" && recheckable(release).length}
                  <!-- Every missing recording here was refused by the last
                       check. The refusal is shown in the list below; asking
                       again is how a recording gets a newer answer. -->
                  <button
                    type="button"
                    class="btn btn-small"
                    disabled={busy}
                    title="The last check refused them; this checks them again"
                    onclick={() => void propose({ tracks: recheckable(release).map((track) => track.id) })}
                  >
                    Recheck {plural(recheckable(release).length, "track")}
                  </button>
                {/if}
                <button
                  type="button"
                  class="btn btn-small"
                  aria-expanded={open === release.id}
                  onclick={() => (open = open === release.id ? null : release.id)}
                >
                  {open === release.id ? "Hide" : "Tracks"}
                </button>
              </div>
            </div>

            {#if open === release.id}
              {#if release.tracks.length}
                <ul class="mt-3 divide-y divide-border border-t border-border text-sm" data-recordings>
                  {#each release.tracks as track (track.id)}
                    <li class="flex items-center gap-3 py-1.5">
                      <span class="w-10 shrink-0 text-xs text-muted tabular-nums">
                        {#if track.disc && track.disc > 1}{track.disc}.{track.number ?? ""}{:else}{track.number ?? ""}{/if}
                      </span>
                      <span class="min-w-0 flex-1 truncate {track.state === 'confirmed' ? 'text-muted' : ''}">
                        {track.title ?? track.id}
                      </span>
                      <span class="shrink-0 text-xs text-muted">{duration(track.duration_ms)}</span>
                      <Badge tone={toneOf(track.state)} text={track.label} />
                      {#if track.check.label}
                        <Badge tone={toneOf(track.check.state)} text={track.check.label} />
                      {/if}
                      {#if track.download?.claim && track.download.state === "in_history"}
                        <span class="shrink-0 text-xs text-muted" title="streamrip downloaded it, but Navidrome has not imported it">
                          downloaded
                        </span>
                      {:else if track.download?.claim && track.download.failed}
                        <span class="shrink-0 text-xs text-error" title="streamrip recorded a failed download">failed before</span>
                      {/if}
                      {#if track.ready}
                        <button
                          type="button"
                          class="btn btn-small"
                          disabled={busy}
                          onclick={() => void propose({ tracks: [track.id] })}
                        >
                          Download
                        </button>
                      {:else if track.check.label && track.eligible}
                        <button
                          type="button"
                          class="btn btn-small"
                          disabled={busy}
                          title="The last check refused it; this checks it again"
                          onclick={() => void propose({ tracks: [track.id] })}
                        >
                          Check again
                        </button>
                      {:else}
                        <span class="w-16"></span>
                      {/if}
                    </li>
                  {/each}
                </ul>
              {:else}
                <!-- Nothing to list is a fact about the report, and it is said:
                     an expanded card with no rows and no reason reads as a
                     broken page. -->
                <p class="mt-3 border-t border-border pt-2 text-xs text-muted">
                  {#if release.inspected}
                    No recordings are known for this release: the service stated none, so there is nothing to
                    list.
                  {:else}
                    This release was never read track by track, so its recordings are not known. Comparing the
                    artist again reads them.
                  {/if}
                </p>
              {/if}
              {#if release.check.conflicts?.length || release.tracks.some((item) => item.check.conflicts?.length)}
                <details class="mt-2">
                  <summary class="cursor-pointer text-xs text-accent hover:underline">
                    What stopped the last check
                  </summary>
                  {#if release.check.conflicts?.length}
                    <NavidromeConflicts conflicts={release.check.conflicts} />
                  {/if}
                  {#each release.tracks.filter((item) => item.check.conflicts?.length) as track (track.id)}
                    <p class="mt-2 text-xs font-medium text-text">{track.title ?? track.id}</p>
                    <NavidromeConflicts conflicts={track.check.conflicts} />
                  {/each}
                </details>
              {/if}
              {#if release.evidence.length}
                <details class="mt-2">
                  <summary class="cursor-pointer text-xs text-accent hover:underline">Why the comparison says so</summary>
                  <ul class="mt-2 space-y-1 text-xs text-muted">
                    {#each release.evidence as item, index (index)}
                      <li>{item.weight}: {item.detail}</li>
                    {/each}
                    {#each release.tracks.filter((t) => t.evidence.length) as track (track.id)}
                      <li class="pt-1 font-medium text-text">{track.title ?? track.id}</li>
                      {#each track.evidence as item, index (index)}
                        <li>{item.weight}: {item.detail}</li>
                      {/each}
                    {/each}
                  </ul>
                </details>
              {/if}
            {/if}
          </li>
        {/each}
      </ul>

      {#if !shown.length}
        <p class="card text-sm text-muted">No release matches this filter.</p>
      {/if}
    {/if}
  {/if}
{/if}

{#if finished}
  <section class="card mt-6">
    <div class="flex flex-wrap items-center gap-2">
      <h2 class="font-semibold">Download finished</h2>
      {#if finished.failed}
        <Badge tone="error" text={`${finished.failed} failed`} />
      {:else if finished.skipped && !finished.limited}
        <Badge tone="free" text="nothing to fetch" />
      {:else if finished.limited}
        <Badge tone="warn" text="limited run" />
      {:else}
        <Badge tone="ok" text="done" />
      {/if}
    </div>
    <p class="mt-1 text-sm">{finished.text}</p>
    <p class="mt-2 text-xs text-muted">
      Downloaded, not yet in Navidrome: the library has to import the files, and a new comparison is what shows it.
    </p>
    <p class="mt-3 flex flex-wrap gap-2">
      {#if finished.execution}
        <a class="btn btn-small" href={`/navidrome/executions/${finished.execution}`}>Open the record</a>
      {/if}
      <button type="button" class="btn btn-small" onclick={() => void compareNow(true)}>Compare again</button>
    </p>
  </section>
{/if}

{#if run.job}
  <div class="mt-6"><NavidromeJob slot={run} /></div>
{/if}

{#if check.job && !review}
  <div class="mt-6"><NavidromeJob slot={check} /></div>
{/if}

{#if review && selection}
  <NavidromeConfirm
    preview={review}
    token={review.token ?? ""}
    {selection}
    busy={run.busy}
    error={confirmError}
    onconfirm={() => void confirm()}
    oncancel={cancel}
  />
{/if}
