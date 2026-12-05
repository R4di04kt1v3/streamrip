// The Navidrome workflow, as the interface sees it: the JSON surface of
// streamrip/web/navidrome_api.py, and the words for what it says.
//
// Everything here is a description of a document the Python modules wrote
// (`discover`, `report`, `selection`, `download`). Nothing is decided here: a
// release may be downloaded because the report established it as missing, not
// because this file says so.

import { api, post } from "./api";

export interface NvArtist {
  id: string;
  remote_id: string | null;
  local_id: string | null;
  name: string;
  remote_name: string | null;
  local_name: string | null;
  image: string | null;
  album_count: number | null;
  coverage: string;
  absence_basis: string;
  resolved: boolean;
  in_library: boolean;
  filtered: number;
  notes: string[];
  failures: { kind: string; entity: string; detail: string }[];
  counts: NvCounts;
}

export interface NvCounts {
  releases: number;
  states: Record<string, number>;
  complete: number;
  equivalent: number;
  missing: number;
  partial: number;
  uncertain: number;
  unavailable: number;
  errors: number;
  inspected: number;
  not_inspected: number;
  missing_tracks: number;
  uncertain_tracks: number;
  missing_recordings: number;
}

/** What streamrip has done with something, which is not what the library has. */
export interface NvDownload {
  state: string;
  // Empty when the latest comparison leaves nothing to claim: it is in the
  // library, or its identity is not settled. History is still carried below.
  label: string;
  claim?: boolean;
  verified_on_disk: boolean;
  // On a release: how many of its recordings history holds.
  history?: "all" | "some" | "none";
  tracks_in_history?: number;
  tracks?: number;
  run?: { state?: string; when?: string; execution_id?: string; detail?: string };
  // On a recording: whether history has it, and whether it failed before.
  in_history?: boolean;
  failed?: boolean;
}

/** One local recording that stops a confirmation, and the remote one it meets. */
export interface NvConflict {
  // The local recording, as the library has it.
  id: string;
  title: string | null;
  artists: string[];
  album_id: string;
  isrc: string[];
  duration_ms: number | null;
  // The recording of the release that was being looked up.
  remote_id?: string;
  remote_title?: string | null;
  remote_isrc?: string | null;
  remote_duration_ms?: number | null;
  remote_artists?: string[];
}

/**
 * What the last check of a selection found about one target: the library read
 * again, the service asked again. Empty when it has never been checked. It does
 * not replace the comparison's verdict — it is the newer of the two, shown
 * beside it, and it decides whether the target may still be offered.
 */
export interface NvCheck {
  state: string;
  label: string;
  detail: string;
  checked_at?: string | null;
  selection_id?: string | null;
  /** What was actually missing, when a refusal rests on short evidence. */
  cause?: string;
  /** A refusal that came from a failed request, not from the library. */
  transient?: boolean;
  conflicts: NvConflict[];
}

export interface NvTrack {
  id: string;
  title: string | null;
  state: string;
  label: string;
  number: number | null;
  disc: number | null;
  duration_ms: number | null;
  isrc: string | null;
  available: boolean | null;
  local_id: string | null;
  eligible: boolean;
  evidence: { kind: string; weight: string; detail: string }[];
  download: NvDownload;
  check: NvCheck;
  needs_review: boolean;
  /** Whether a download may be offered: the choice, and no refusal against it. */
  ready: boolean;
}

export interface NvRelease {
  id: string;
  title: string;
  state: string;
  label: string;
  // What the release's own identifiers and credits said about belonging to the
  // artist whose catalog listed it: "confirmed", "conflicting", "insufficient",
  // or empty for a comparison written before it was read.
  association: string;
  reason: string;
  year: number | null;
  date: string | null;
  types: string[];
  edition: string | null;
  upc: string | null;
  image: string | null;
  available: boolean | null;
  local_id: string | null;
  same_local_album_as: string | null;
  track_count: number | null;
  inspected: boolean;
  confirmed: number;
  missing: number;
  uncertain: number;
  eligible: boolean;
  track_ids: string[];
  uncertain_track_ids: string[];
  evidence: { kind: string; weight: string; detail: string }[];
  tracks: NvTrack[];
  short: boolean;
  download: NvDownload;
  check: NvCheck;
  needs_review: boolean;
  /** Whether a download may be offered: the choice, and no refusal against it. */
  ready: boolean;
}

export interface NvProposal {
  scope: string;
  releases: { id: string; title: string; tracks: number }[];
  tracks: { id: string; title: string | null; album_id: string; album_title: string | null }[];
  skipped: { id: string; title: string | null; why: string }[];
  totals: {
    releases: number;
    tracks: number;
    recordings: number;
    skipped: number;
    skipped_history: number;
  };
  empty_because: string;
}

export interface NvDiscography {
  compared: boolean;
  message?: string;
  scan_id: string;
  scan_status: string;
  source: string;
  compared_at: string | null;
  schema_version: number;
  upgraded_from?: number;
  coverage: { library?: string; absence_basis?: string; remote?: Record<string, number> };
  policy: Record<string, boolean>;
  artist: NvArtist;
  counts: NvCounts;
  releases: NvRelease[];
  empty_because: string;
  notes: string[];
  missing_recordings: { title: string | null; isrc: string | null; releases: { source: string; id: string; title: string | null }[] }[];
  proposal: NvProposal;
}

export interface NvCandidate {
  id: string;
  name: string;
  album_count: number | null;
  image: string | null;
}

export interface NvTarget {
  kind: string;
  source: string;
  id: string;
  album_id: string;
  title: string | null;
  album_title: string | null;
  classification: string;
  state: string;
  detail: string;
  present: string[];
  missing: string[];
  // What a refusal rests on, when it rests on a local recording.
  conflicts: NvConflict[];
  // Why it was refused, and whether that was a failed request.
  cause: string;
  transient: boolean;
  deferred: boolean;
  history: { state: string; downloaded?: number; tracks?: number };
}

export interface NvPreview {
  selection_id: string;
  scan_id: string;
  source: string;
  provider_checked: boolean;
  destination: string | null;
  quality: { source?: string; level?: number; label?: string };
  inventory: {
    releases?: number;
    tracks?: number;
    coverage?: string;
    library_coverage?: string;
    verified?: boolean;
  };
  totals: {
    targets: number;
    executable: number;
    refused: number;
    skipped: number;
    run: number;
    deferred: number;
  };
  counts: Record<string, number>;
  targets: NvTarget[];
  notes: string[];
  // The token is the server's, kept in the job's extras: a confirmation is for
  // one preview of one selection, and cannot be made up here.
  token?: string;
}

export interface NvSelection {
  selection_id: string;
  scan_id: string;
  source: string;
  totals: { releases: number; tracks: number };
  releases: string[];
  tracks: (string | null)[];
  notes: string[];
}

export interface NvState {
  configured: boolean;
  problem: string;
  url: string;
  directory: string;
  sources: string[];
  policy: Record<string, boolean>;
  cache: { enabled: boolean };
  destination: string;
  quality: Record<string, { source?: string; level?: number; label?: string }>;
  latest: NvLatest | null;
  counts: { reports: number; plans: number; executions: number };
  running: { id: string; kind: string; title: string } | null;
}

/** The last comparison, as the page's state carries it: named by its artists. */
export interface NvLatest {
  scan_id: string;
  source: string;
  status?: string;
  finished_at?: string | null;
  counts?: Record<string, unknown>;
  artists: { id: string; name: string; local_id: string | null }[];
}

export interface NvLocalArtist {
  id: string;
  name: string;
  album_count: number | null;
  starred: boolean;
  compared: {
    scan_id: string;
    source: string;
    artist_id: string;
    compared_at: string | null;
    status: string;
    counts: NvCounts;
    proposal: { releases: number; tracks: number; recordings: number; skipped: number };
    empty_because: string;
  } | null;
}

// The words the release states are shown in. The server sends its own label
// with every release; these are for the filters and the tone of a badge.
export const TONES: Record<string, "ok" | "free" | "warn" | "error" | "plain"> = {
  complete: "ok",
  equivalent_edition: "free",
  missing_album: "error",
  partial_album: "warn",
  additional_tracks: "warn",
  uncertain_match: "warn",
  unavailable: "plain",
  scan_error: "error",
  confirmed: "ok",
  missing: "error",
  ambiguous: "warn",
  unknown: "warn",
  ready: "ok",
  already_present: "free",
  skipped_by_history: "free",
  downloaded: "ok",
  not_attempted: "plain",
};

// What a refusal could not be settled on, in words: the evidence that was
// short, never a claim about the recordings that the check could not make.
export const CAUSES: Record<string, string> = {
  isrc_conflict: "the codes disagree",
  code_missing: "no code on the release's side",
  credits_missing: "no artist credits on the release's side",
  duration_missing: "no lengths on the release's side",
  insufficient_metadata: "titles only",
  provider_failed: "the service could not be asked",
};

/** A cause's words, or nothing if it has none. */
export const cause = (value: string | null | undefined) => (value ? (CAUSES[value] ?? value) : "");

/** A state's badge tone, defaulting to neutral. */
export const tone = (state: string) => TONES[state] ?? "plain";

/** 2026-12-03T21:11:25Z as "3 Dec 2026, 21:11 UTC". */
export function when(iso: string | null | undefined): string {
  if (!iso) return "";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${parsed.getUTCDate()} ${months[parsed.getUTCMonth()]} ${parsed.getUTCFullYear()}, ${pad(
    parsed.getUTCHours(),
  )}:${pad(parsed.getUTCMinutes())} UTC`;
}

/** Milliseconds as "4:21". */
export function duration(ms: number | null | undefined): string {
  if (!ms) return "";
  const seconds = Math.round(ms / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** "1 release", "3 releases". */
export const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

export const loadState = () => api<NvState>("/navidrome/api/state");

export const search = (source: string, q: string) =>
  api<{ source: string; query: string; candidates: NvCandidate[] }>(
    `/navidrome/api/search?source=${encodeURIComponent(source)}&q=${encodeURIComponent(q)}`,
  );

export const loadArtist = (source: string, id: string) =>
  api<NvDiscography>(
    `/navidrome/api/artist?source=${encodeURIComponent(source)}&id=${encodeURIComponent(id)}`,
  );

export const loadLocalArtists = (starred: boolean) =>
  api<{ mode: string; artists: NvLocalArtist[] }>(`/navidrome/api/artists?starred=${starred ? "1" : "0"}`);

export const compare = (source: string, id: string, name: string, refresh = false) =>
  post<{ id: string }>("/navidrome/api/compare", { source, id, name, refresh });

export const select = (body: {
  report: string;
  artist: string;
  releases?: string[];
  tracks?: string[];
  everything?: boolean;
}) => post<NvSelection>("/navidrome/api/select", body);

export const preview = (selection: string, limit?: number | null) =>
  post<{ id: string }>("/navidrome/api/preview", { selection, limit });

export const download = (selection: string, token: string) =>
  post<{ id: string }>("/navidrome/api/download", { selection, token });
