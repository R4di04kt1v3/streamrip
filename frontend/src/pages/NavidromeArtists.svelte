<script lang="ts">
  import { loadLocalArtists, plural, when, type NvLocalArtist } from "../lib/navidrome";
  import Badge from "../lib/ui/Badge.svelte";
  import PageHead from "../lib/ui/PageHead.svelte";

  // The library's own artists, and which of them have been compared.
  //
  // Opening this page asks the server for the artist list — one request, no
  // catalog — and reads what the stored comparisons already say. It never
  // compares anything by itself: a whole library compared on a page load would
  // be a burst nobody asked for.

  let starred = $state(false);
  let artists = $state<NvLocalArtist[] | null>(null);
  let loading = $state(false);
  let error = $state("");
  let search = $state("");

  const shown = $derived.by(() => {
    const text = search.trim().toLowerCase();
    const list = artists ?? [];
    return text ? list.filter((artist) => artist.name.toLowerCase().includes(text)) : list;
  });

  async function load() {
    loading = true;
    error = "";
    try {
      artists = (await loadLocalArtists(starred)).artists;
    } catch (e) {
      error = (e as Error).message;
      artists = [];
    } finally {
      loading = false;
    }
  }

  load();
</script>

<PageHead title="Artists">
  Every artist your Navidrome library holds, with what the last comparison of each found. Comparing happens on
  <a class="link" href="/navidrome">Discover</a>; nothing is compared here.
</PageHead>

<section class="card mb-6">
  <div class="flex flex-wrap items-end justify-between gap-3">
    <label class="min-w-56 flex-1">
      <span class="label">Find an artist in the list</span>
      <input bind:value={search} placeholder="Filter by name" autocomplete="off" />
    </label>
    <div class="flex flex-wrap items-center gap-2">
      <label class="flex items-center gap-2 text-sm text-muted">
        <input type="checkbox" bind:checked={starred} onchange={() => void load()} /> Starred only
      </label>
      <button type="button" class="btn btn-small" onclick={() => void load()} disabled={loading}>
        {loading ? "Reading…" : "Read the list again"}
      </button>
    </div>
  </div>
  {#if artists && !error}
    <p class="mt-3 text-xs text-muted">
      {plural(shown.length, "artist")} shown{search ? ` of ${artists.length.toLocaleString()}` : ""}.
    </p>
  {/if}
</section>

{#if artists}
  <ul class="space-y-2">
    {#each shown.slice(0, 300) as artist (artist.id)}
      <li class="card flex flex-wrap items-center gap-3 p-4">
        <div class="min-w-0 flex-1">
          <p class="flex flex-wrap items-center gap-2">
            <span class="truncate font-medium">{artist.name}</span>
            {#if artist.starred}<Badge tone="free" text="starred" />{/if}
          </p>
          <p class="mt-1 text-xs text-muted">
            {#if artist.album_count !== null}{plural(artist.album_count, "release")} filed under them{/if}
            {#if artist.compared}
              · compared {when(artist.compared.compared_at)} with {artist.compared.source}
            {/if}
          </p>
          {#if artist.compared}
            <p class="mt-1 flex flex-wrap items-center gap-2 text-xs">
              <Badge tone="ok" text={`${artist.compared.counts.complete} in the library`} />
              {#if artist.compared.counts.missing}
                <Badge tone="error" text={`${artist.compared.counts.missing} missing`} />
              {/if}
              {#if artist.compared.counts.partial}
                <Badge tone="warn" text={`${artist.compared.counts.partial} partly here`} />
              {/if}
              {#if artist.compared.proposal.releases + artist.compared.proposal.tracks}
                <span class="text-muted">
                  {plural(artist.compared.proposal.releases, "release")} and
                  {plural(artist.compared.proposal.tracks, "track")} could be fetched
                </span>
              {/if}
              {#if artist.compared.empty_because}
                <span class="text-muted">{artist.compared.empty_because}</span>
              {/if}
            </p>
          {/if}
        </div>
        {#if artist.compared}
          <a
            class="btn btn-small"
            href={`/navidrome?source=${encodeURIComponent(artist.compared.source)}&id=${encodeURIComponent(
              artist.compared.artist_id,
            )}&name=${encodeURIComponent(artist.name)}`}>Open the discography</a
          >
        {:else}
          <a class="btn btn-small" href={`/navidrome?name=${encodeURIComponent(artist.name)}`}>Compare</a>
        {/if}
      </li>
    {/each}
  </ul>
  {#if shown.length > 300}
    <p class="mt-3 text-xs text-muted">
      The first 300 are shown: filter the list to find one.
    </p>
  {/if}
  {#if !shown.length}
    <p class="card text-sm text-muted">
      {search ? "No artist of the library matches that." : "The library lists no artists."}
    </p>
  {/if}
{/if}
