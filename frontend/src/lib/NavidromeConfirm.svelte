<script lang="ts">
  import type { NvPreview, NvSelection, NvTarget } from "./navidrome";
  import { cause as causeWords, plural, tone, when } from "./navidrome";
  import NavidromeConflicts from "./NavidromeConflicts.svelte";
  import Badge from "./ui/Badge.svelte";

  // The one confirmation a download gets.
  //
  // What it shows is what the server checked: the plan it validated, the
  // targets the library and the service let through, the destination and the
  // quality those would be fetched at. The token belongs to that check and is
  // good for one run, so a confirmation cannot outlive what it was made about.
  let {
    preview,
    token,
    selection,
    busy = false,
    error = "",
    onconfirm,
    oncancel,
  }: {
    preview: NvPreview;
    token: string;
    selection: NvSelection | null;
    busy?: boolean;
    error?: string;
    onconfirm: () => void;
    oncancel: () => void;
  } = $props();

  const ready = $derived(preview.targets.filter((t) => t.state === "ready" && !t.deferred));
  const deferred = $derived(preview.targets.filter((t) => t.deferred));
  const skipped = $derived(preview.targets.filter((t) => t.state === "skipped_by_history"));
  const refused = $derived(
    preview.targets.filter((t) => t.state !== "ready" && t.state !== "skipped_by_history"),
  );
  const present = $derived(preview.counts["already_present"] ?? 0);

  // "1 release", "2 releases and 3 tracks": downloads are counted in what they
  // are, never as "release or recording".
  const counted = (targets: typeof preview.targets) => {
    const releases = targets.filter((target) => target.kind === "release").length;
    const tracks = targets.length - releases;
    const parts: string[] = [];
    if (releases) parts.push(plural(releases, "release"));
    if (tracks) parts.push(plural(tracks, "track"));
    return parts.join(" and ");
  };
  // What the run would fetch, or the plain truth that it would fetch nothing:
  // "Download nothing that can be downloaded" was the heading over an empty
  // confirmation, and a confirmation with nothing to confirm has no Download
  // button — only the reasons, and a way to close them.
  const what = $derived(counted(ready));
  const heading = $derived(what ? `Download ${what}` : "No tracks eligible for download");

  // A target is named by what it is. A recording by its own title, with the
  // release it is on beside it; a release by its title alone. Eight recordings
  // of one release are eight different things, and naming them all after the
  // album says nothing about which one was refused and why.
  const named = (target: NvTarget) =>
    target.kind === "track"
      ? target.title || target.album_title || target.id
      : target.album_title || target.title || target.id;
  const parent = (target: NvTarget) => (target.kind === "track" ? target.album_title : "");
  const kindOf = (target: NvTarget) => (target.kind === "release" ? "release" : "recording");
</script>

<div class="fixed inset-0 z-30 overflow-auto bg-page/80 p-4 backdrop-blur-sm" role="dialog" aria-modal="true" aria-label="Confirm the download">
  <div class="card mx-auto mt-8 max-w-2xl">
    <h2 class="text-lg font-semibold">{heading}</h2>
    <p class="mt-1 text-sm text-muted">
      Checked against your library and {preview.source} just now.
      {#if preview.inventory.releases}
        Your library was read whole: {plural(preview.inventory.releases, "release")},
        {plural(preview.inventory.tracks ?? 0, "track")}
        {#if preview.inventory.verified}· verified{/if}.
      {/if}
    </p>

    <dl class="mt-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
      <dt class="text-muted">Provider</dt>
      <dd>{preview.source}</dd>
      <dt class="text-muted">Quality</dt>
      <dd>{preview.quality.label || preview.quality.level || "as configured"}</dd>
      <dt class="text-muted">Into</dt>
      <dd class="break-all">{preview.destination}</dd>
      {#if selection}
        <dt class="text-muted">Selection</dt>
        <dd class="break-all">{selection.selection_id}</dd>
      {/if}
      <dt class="text-muted">Checked</dt>
      <dd>{when(new Date().toISOString())}</dd>
    </dl>

    <ul class="mt-4 flex flex-wrap gap-2 text-xs">
      <li><Badge tone="ok" text={`${ready.length} ready`} /></li>
      {#if deferred.length}<li><Badge tone="plain" text={`${deferred.length} past this run's limit`} /></li>{/if}
      {#if present}<li><Badge tone="free" text={`${present} already in the library`} /></li>{/if}
      {#if skipped.length}
        <li><Badge tone="free" text={`${skipped.length} already in streamrip's history`} /></li>
      {/if}
      {#if refused.length}<li><Badge tone="error" text={`${refused.length} refused`} /></li>{/if}
    </ul>

    {#if ready.length}
      <ul class="mt-4 max-h-64 space-y-1 overflow-auto text-sm" data-confirm-ready>
        {#each ready as target (target.kind + target.id)}
          <li class="flex items-baseline gap-2">
            <span class="truncate">{named(target)}</span>
            {#if parent(target)}<span class="truncate text-xs text-muted">{parent(target)}</span>{/if}
            <span class="text-xs text-muted">{kindOf(target)}</span>
          </li>
        {/each}
      </ul>
    {/if}

    {#if refused.length}
      <details class="mt-4">
        <summary class="cursor-pointer text-xs text-accent hover:underline">
          {plural(refused.length, "target")} will not be downloaded, and why
        </summary>
        <ul class="mt-2 space-y-1 text-xs" data-confirm-refused>
          {#each refused as target (target.kind + target.id)}
            <li>
              <span class="font-medium">{named(target)}</span>
              {#if parent(target)}<span class="text-muted">· {parent(target)}</span>{/if}
              <Badge tone={tone(target.state)} text={target.state} />
              <span class="text-muted">{target.detail}</span>
              {#if target.cause}
                <span class="text-muted">— {causeWords(target.cause)}</span>
              {/if}
              {#if target.conflicts.length}
                <NavidromeConflicts conflicts={target.conflicts} />
              {/if}
            </li>
          {/each}
        </ul>
      </details>
    {/if}

    {#if skipped.length}
      <div class="mt-3 text-xs text-muted">
        <p>
          {plural(skipped.length, "target")} {skipped.length === 1 ? "is" : "are"} already in
          streamrip's download history: the pipeline skips
          {skipped.length === 1 ? "it" : "them"}, so
          {skipped.length === 1 ? "it is" : "they are"} not counted as work this run will do.
          Nothing is downloaded again.
        </p>
        <ul class="mt-1 space-y-0.5">
          {#each skipped as target (target.kind + target.id)}
            <li>
              {named(target)}
              {#if parent(target)}<span class="text-muted">· {parent(target)}</span>{/if}
            </li>
          {/each}
        </ul>
      </div>
    {/if}

    {#if deferred.length}
      <p class="mt-3 text-xs text-muted">
        {plural(deferred.length, "target")} are past this run's limit and are left for a later run,
        not refused.
      </p>
    {/if}

    {#each preview.notes as note, index (index)}
      <p class="mt-3 text-xs text-muted">{note}</p>
    {/each}

    {#if error}<p class="mt-3 text-sm text-error">{error}</p>{/if}

    <div class="mt-5 flex flex-wrap items-center justify-end gap-2">
      {#if ready.length}
        <button type="button" class="btn" onclick={oncancel} disabled={busy}>Cancel</button>
        <button
          type="button"
          class="btn btn-primary"
          disabled={busy || !token}
          onclick={onconfirm}
        >
          {busy ? "Downloading…" : `Download ${what}`}
        </button>
      {:else}
        <!-- Nothing to confirm: the refusals are the answer, and closing them
             is all that is left to do. -->
        <button type="button" class="btn btn-primary" onclick={oncancel} disabled={busy}>
          Close
        </button>
      {/if}
    </div>
    <p class="mt-2 text-right text-xs text-muted">
      Nothing is fetched until you confirm; the check itself read no audio.
    </p>
  </div>
</div>
