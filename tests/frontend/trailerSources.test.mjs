/**
 * Which trailer to try first.
 *
 * Since Steam stopped sending plain video files (October 2026), the only
 * trailer with sound is its HLS stream. These pin that turning Muted off
 * reaches that stream, and that a game with no short clip still gets a
 * trailer rather than falling to screenshots.
 */

import assert from "node:assert/strict";
import test from "node:test";

import { pickTrailerSources, sourcesKey } from "../../.tsbuild/src/trailerSources.js";

const CLIP = "https://cdn.akamai.steamstatic.com/steam/apps/1/microtrailer.webm";
const STREAM = "https://video.akamai.steamstatic.com/store_trailers/440/1/h/2/hls_264_master.m3u8";
const FILE = "https://cdn.akamai.steamstatic.com/steam/apps/1/movie480_vp9.webm";

const current = { trailer_url: CLIP, trailer_audio_url: null, trailer_stream_url: STREAM };

test("with sound on, Steam's stream is tried first", () => {
  const sources = pickTrailerSources(current, false);
  assert.deepEqual(sources[0], { url: STREAM, kind: "hls", sound: true });
  // ...and the silent clip only as a last resort.
  assert.deepEqual(sources.at(-1), { url: CLIP, kind: "file", sound: false });
});

test("muted, the small clip is tried first and the stream after it", () => {
  const sources = pickTrailerSources(current, true);
  assert.deepEqual(sources.map((s) => s.url), [CLIP, STREAM]);
});

test("a game with no short clip still gets a trailer, muted or not", () => {
  const noClip = { trailer_url: null, trailer_audio_url: null, trailer_stream_url: STREAM };
  for (const muted of [true, false]) {
    assert.deepEqual(pickTrailerSources(noClip, muted), [{ url: STREAM, kind: "hls", sound: true }]);
  }
});

test("an old payload with a full trailer file still uses it for sound", () => {
  const legacy = { trailer_url: CLIP, trailer_audio_url: FILE, trailer_stream_url: null };
  assert.deepEqual(pickTrailerSources(legacy, false).map((s) => s.url), [FILE, CLIP]);
});

test("the same URL is never tried twice", () => {
  const same = { trailer_url: FILE, trailer_audio_url: FILE, trailer_stream_url: null };
  const sources = pickTrailerSources(same, false);
  assert.equal(sources.length, 1);
  assert.equal(sources[0].sound, true);
});

test("nothing to play means no sources", () => {
  const none = { trailer_url: null, trailer_audio_url: null, trailer_stream_url: null };
  assert.deepEqual(pickTrailerSources(none, false), []);
  assert.deepEqual(pickTrailerSources(none, true), []);
});

test("toggling Muted changes the key, so the player starts over", () => {
  assert.notEqual(sourcesKey(pickTrailerSources(current, true)), sourcesKey(pickTrailerSources(current, false)));
  assert.equal(sourcesKey(pickTrailerSources(current, true)), sourcesKey(pickTrailerSources(current, true)));
});
