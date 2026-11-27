/**
 * Which trailer to play, in what order to try them.
 *
 * Kept free of imports so it can be unit tested off-device.
 *
 * Steam stopped putting plain video files in its store API around
 * October 2026; a trailer now comes as a streaming manifest. So a result
 * carries up to three sources:
 *
 * - `trailer_url`: the short hover clip (microtrailer) where one exists.
 *   Tiny, loops cleanly, and meant to be silent.
 * - `trailer_stream_url`: Steam's HLS stream of the full trailer, with
 *   sound, played through hls.js.
 * - `trailer_audio_url`: a full trailer *file*, for any payload that
 *   still carries one.
 *
 * Each is tried in turn; one that will not play hands over to the next.
 */

export interface TrailerSource {
  url: string;
  kind: "hls" | "file";
  /** Whether this source has the game's audio. */
  sound: boolean;
}

export interface TrailerUrls {
  trailer_url: string | null;
  trailer_audio_url: string | null;
  trailer_stream_url: string | null;
}

export function pickTrailerSources(media: TrailerUrls, muted: boolean): TrailerSource[] {
  const stream: TrailerSource | null = media.trailer_stream_url
    ? { url: media.trailer_stream_url, kind: "hls", sound: true }
    : null;
  const file: TrailerSource | null = media.trailer_audio_url
    ? { url: media.trailer_audio_url, kind: "file", sound: true }
    : null;
  const preview: TrailerSource | null = media.trailer_url
    ? { url: media.trailer_url, kind: "file", sound: media.trailer_url === media.trailer_audio_url }
    : null;

  // Muted: the small clip first, then the stream -- which is also what
  // brings back a trailer for a game with no clip. With sound: whatever
  // has sound first, the silent clip only as a last resort.
  const order = muted ? [preview, stream, file] : [stream, file, preview];

  const seen = new Set<string>();
  const sources: TrailerSource[] = [];
  for (const source of order) {
    if (!source || seen.has(source.url)) continue;
    seen.add(source.url);
    sources.push(source);
  }
  return sources;
}

/** A stable identity for a list of sources, for keying a player. */
export function sourcesKey(sources: readonly TrailerSource[]): string {
  return sources.map((source) => `${source.kind}:${source.url}`).join("|");
}
