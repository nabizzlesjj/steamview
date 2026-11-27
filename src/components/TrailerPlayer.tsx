/**
 * Plays a trailer, or tells its parent to fall back.
 *
 * Video is the most expensive thing this plugin does, so the component
 * is careful about when it exists at all:
 *
 * - It mounts nothing until `delayMs` has elapsed since focus settled,
 *   so scrolling past a game never starts a decode.
 * - `preload="none"` means the delay actually saves bandwidth, not just
 *   playback.
 * - On unmount the element is paused, its source cleared and reloaded,
 *   which is what actually releases the decoder. Simply unmounting a
 *   `<video>` is not always enough. A stream's hls.js instance is
 *   destroyed with it.
 *
 * It is given a list of sources (see `trailerSources.ts`) and tries them
 * in order: one that will not play hands over to the next, and only when
 * all have failed does `onUnplayable` drop the overlay to screenshots.
 *
 * A source is either a file the `<video>` plays itself, or Steam's HLS
 * stream, which Steam's browser cannot play natively (it is Chromium 126;
 * native HLS arrived around Chrome 142), so hls.js feeds it in through
 * Media Source Extensions. hls.js runs in the plugin's window and the
 * `<video>` lives in Steam's library window; that pairing was tested in
 * Chromium with the video in a separate window, sound included.
 *
 * Playback is started with an explicit `play()` (`startPlayback`) rather
 * than the `autoplay` attribute, so that a refusal of sound can be
 * handled: the trailer then plays silently and `onSound("blocked")` lets
 * the settings panel say why.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import Hls from "hls.js/dist/hls.min.js";

import { startPlayback } from "../playback";
import type { TrailerSource } from "../trailerSources";

/**
 * hls.js settings for a small, muted-by-default preview card, not a
 * movie player: never fetch more than the card can show, and keep only
 * a few seconds buffered either side of the playhead.
 */
const HLS_CONFIG = {
  capLevelToPlayerSize: true,
  maxBufferLength: 10,
  maxMaxBufferLength: 20,
  backBufferLength: 10,
} as const;

interface TrailerPlayerProps {
  /** Tried in order; see `pickTrailerSources`. */
  sources: TrailerSource[];
  poster?: string | null;
  muted: boolean;
  loop: boolean;
  /** How long to wait after focus settles before starting. */
  delayMs: number;
  /** Called when no source can be played, for any reason. */
  onUnplayable: () => void;
  /** Whether a trailer meant to have sound got to play with it. */
  onSound?: (outcome: "ok" | "blocked") => void;
}

export function TrailerPlayer({
  sources,
  poster,
  muted,
  loop,
  delayMs,
  onUnplayable,
  onSound,
}: TrailerPlayerProps) {
  const [armed, setArmed] = useState(delayMs <= 0);
  /** Which source is being tried. The parent re-keys us when the list changes. */
  const [index, setIndex] = useState(0);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const source = sources[index];

  /**
   * True once sound was refused and the trailer fell back to silence.
   * Read by `onPlaying`, which otherwise re-applies the user's setting
   * and would undo the fallback it just made.
   */
  const forcedMute = useRef(false);

  /** The setting as of now, for a stream that becomes ready later. */
  const mutedRef = useRef(muted);

  const advance = useCallback(() => setIndex((current) => current + 1), []);

  // Every source tried and failed: let the parent fall back.
  useEffect(() => {
    if (index >= sources.length) onUnplayable();
  }, [index, sources.length, onUnplayable]);

  // Arm once, after the delay. Changing sources re-keys the component.
  useEffect(() => {
    if (delayMs <= 0) {
      setArmed(true);
      return;
    }
    const timer = setTimeout(() => setArmed(true), delayMs);
    return () => clearTimeout(timer);
  }, [delayMs]);

  // Attach the source and start it.
  useEffect(() => {
    const video = videoRef.current;
    if (!armed || !video || !source) return;
    let cancelled = false;
    let hls: Hls | null = null;
    forcedMute.current = false;

    const begin = () =>
      void startPlayback(video, mutedRef.current, () => cancelled, {
        onSound: source.sound ? onSound : undefined,
        onUnplayable: advance,
        onForcedMute: () => {
          forcedMute.current = true;
        },
      });

    if (source.kind === "hls") {
      if (!Hls.isSupported()) {
        advance();
        return;
      }
      hls = new Hls(HLS_CONFIG);
      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        if (!cancelled) begin();
      });
      hls.on(Hls.Events.ERROR, (_event, data) => {
        // Non-fatal errors are hls.js recovering on its own.
        if (data.fatal && !cancelled) advance();
      });
      hls.loadSource(source.url);
      hls.attachMedia(video);
    } else {
      begin();
    }

    return () => {
      cancelled = true;
      try {
        hls?.destroy();
      } catch {
        // Already torn down.
      }
    };
    // Keyed on the source's identity: a new list re-keys the component.
  }, [armed, source, onSound, advance]);

  // The setting changed mid-play: apply it without restarting the stream.
  useEffect(() => {
    mutedRef.current = muted;
    const video = videoRef.current;
    if (video && !forcedMute.current) video.muted = muted;
  }, [muted]);

  // Tear the decoder down properly on unmount or source change.
  useEffect(() => {
    const video = videoRef.current;
    return () => {
      if (!video) return;
      try {
        video.pause();
        video.removeAttribute("src");
        video.load();
      } catch {
        // Nothing useful to do if the element is already gone.
      }
    };
  }, [source, armed]);

  if (!armed || !source) {
    return poster ? <img src={poster} alt="" style={STILL_STYLE} draggable={false} /> : null;
  }

  return (
    <video
      // A fresh element per source: the teardown above clears the element
      // it was given, and reusing one across sources let it clear the
      // *new* source when a clip changed in place.
      key={`${source.kind}:${source.url}`}
      ref={videoRef}
      // A stream is attached by hls.js; only a file sets src directly.
      src={source.kind === "file" ? source.url : undefined}
      poster={poster ?? undefined}
      muted={muted}
      loop={loop}
      playsInline
      preload="none"
      disablePictureInPicture
      controls={false}
      style={STILL_STYLE}
      // A stream's errors come through hls.js, which recovers from what
      // it can; the element's own error means the source is unusable.
      onError={advance}
      onStalled={source.kind === "file" ? advance : undefined}
      onPlaying={() => {
        // Steam can un-mute media it did not create; hold the setting --
        // unless sound was refused, when silence is the fallback to keep.
        const video = videoRef.current;
        const want = muted || forcedMute.current;
        if (video && video.muted !== want) video.muted = want;
      }}
    />
  );
}

const STILL_STYLE: React.CSSProperties = {
  width: "100%",
  height: "100%",
  objectFit: "cover",
  display: "block",
  border: "none",
  background: "transparent",
};
