<script lang="ts">
  import { duration, type NvConflict } from "./navidrome";

  // What a refusal rests on: the local recording that stops a confirmation, the
  // release it is on, its code and its length, beside the release's own.
  //
  // Nothing here is inferred. Every field is what the check recorded when it
  // looked the recording up in the library; a fact it did not have is left out
  // rather than filled in.
  let { conflicts }: { conflicts: NvConflict[] } = $props();

  const code = (value: string | null | undefined) => value || "no code";
  const length = (value: number | null | undefined) => (value ? duration(value) : "");
</script>

<ul class="mt-2 space-y-2 text-xs text-muted">
  {#each conflicts as conflict (conflict.id + (conflict.remote_id ?? ""))}
    <li>
      <p>
        The library has
        <span class="text-text">{conflict.title ?? conflict.id}</span>
        {#if conflict.artists.length}by {conflict.artists.join(", ")}{/if}
        {#if length(conflict.duration_ms)}· {length(conflict.duration_ms)}{/if}
        · {conflict.isrc.join(", ") || "no code"}
      </p>
      <p class="pl-4">
        recording <span class="break-all">{conflict.id}</span>
        {#if conflict.album_id}on release <span class="break-all">{conflict.album_id}</span>{/if}
        — the release's
        {#if conflict.remote_title}“{conflict.remote_title}”{/if}
        {#if conflict.remote_artists?.length}by {conflict.remote_artists.join(", ")}{/if}
        carries {code(conflict.remote_isrc)}
        {#if length(conflict.remote_duration_ms)}· {length(conflict.remote_duration_ms)}{/if}.
      </p>
    </li>
  {/each}
</ul>
