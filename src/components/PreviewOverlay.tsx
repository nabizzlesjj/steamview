/**
 * The preview overlay itself.
 *
 * Rendered through `routerHook.addGlobalComponent`, so it is a sibling
 * of Steam's UI rather than something spliced into it. It is
 * `pointer-events: none` and never focusable, so it cannot intercept
 * gamepad navigation no matter what state it is in.
 *
 * Its job is a fallback ladder: trailer, then screenshots, then hero
 * art, then nothing. Each stage can demote itself (a video that will not
 * play, images that will not load), so the overlay is never a blank box
 * and never a broken one.
 *
 * Beneath the media sits an info panel with the game's title, genres and
 * store blurb. Every row of it is optional -- a non-Steam shortcut with
 * no store match has a title and nothing else -- so the panel collapses
 * to fit rather than reserving empty space.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { getMediaFor, prefetch as prefetchEntries } from "../api";
import {
  FALLBACK_PANE_BOTTOM,
  cardWidth,
  edgeMargin,
  nextSide,
  paneInset,
  paneInsets,
  resolvePosition,
  typeScale,
  type PaneSide,
} from "../overlayGeometry";
import { peekAfterFocus, peekAfterPress } from "../peek";
import {
  measureFocusCentre,
  measureLibraryPane,
  onControllerButton,
  spWindow,
  type LibraryPane,
} from "../steam/bindings";
import { startFocusTracking } from "../steam/focus";
import {
  currentLanguage,
  getState,
  markOverlayMounted,
  setFocusStatus,
  setTrailerSound,
  setViewButtonStatus,
  usePluginState,
} from "../store";
import type { LibraryEntry, MediaResult, OverlayPosition } from "../types";
import { entryKey } from "../types";
import { ScreenshotReel } from "./ScreenshotReel";
import { TrailerPlayer } from "./TrailerPlayer";
import { pickTrailerSources, sourcesKey } from "../trailerSources";

/** Extra settle time before warming neighbours, which is never urgent. */
const PREFETCH_DELAY_MS = 1_200;

/** Element id of the portal host, so a reload cannot leave two behind. */
const HOST_ID = "steamview-overlay-root";

type Stage = "trailer" | "screenshots" | "hero";

export function PreviewOverlay() {
  const { settings, focus } = usePluginState();
  const [entry, setEntry] = useState<LibraryEntry | null>(null);
  const [settled, setSettled] = useState<LibraryEntry | null>(null);
  const [media, setMedia] = useState<MediaResult | null>(null);
  const [stageIndex, setStageIndex] = useState(0);

  /**
   * Monotonic token identifying the newest in-flight request. A response
   * carrying a stale token is dropped, so a fast scroll can never land
   * an earlier game's trailer on a later game's overlay.
   */
  const requestToken = useRef(0);

  /** What the user asked for, regardless of whether tracking is up. */
  const wanted = settings.enabled && settings.preview_mode !== "off";
  const active = wanted && focus.ok;

  /** Only show a preview when the user presses View on a game. */
  const viewMode = settings.trigger === "view_button";

  // --- portal host ----------------------------------------------------
  //
  // `position: fixed` resolves against the nearest ancestor carrying a
  // transform, and Steam's content area is transformed for its page
  // transitions. A card rendered where Decky mounts the component would
  // therefore be positioned inside -- and clipped by -- that region
  // rather than the screen. Portalling to the SP window's body escapes
  // it, so "fixed" means the viewport.

  const [host, setHost] = useState<HTMLElement | null>(null);
  const [pane, setPane] = useState<LibraryPane | null>(null);

  /**
   * Which half of the pane the highlight is in. Kept in a ref as well as
   * state because the hysteresis in `nextSide` needs the previous answer
   * at the moment of measurement, not at the next render.
   */
  const [side, setSide] = useState<PaneSide | null>(null);
  const sideRef = useRef<PaneSide | null>(null);

  // Proof of life for the settings panel: if Decky never renders this
  // component, the panel says so rather than leaving users guessing.
  useEffect(() => {
    markOverlayMounted();
  }, []);

  const hostRef = useRef<HTMLElement | null>(null);

  // Created when the preview is switched on, not just at mount: if Steam's
  // window could not be found the first time -- the plugin loaded while
  // the QAM had focus, say -- switching the preview on retries rather
  // than leaving it stuck rendering in place.
  useEffect(() => {
    if (!active) return;
    const existing = hostRef.current;
    if (existing?.isConnected) return;
    try {
      const doc = spWindow()?.document;
      if (!doc?.body) return;
      // A host left behind by a previous load of the plugin.
      doc.getElementById(HOST_ID)?.remove();
      const element = doc.createElement("div");
      element.id = HOST_ID;
      Object.assign(element.style, {
        position: "fixed",
        left: "0",
        right: "0",
        pointerEvents: "none",
        zIndex: "7000",
      });
      doc.body.appendChild(element);
      hostRef.current = element;
      setHost(element);
    } catch (error) {
      // Falling back to in-place rendering keeps the preview working,
      // just subject to whatever container Decky mounted us in.
      console.warn("[SteamView] could not create the overlay host:", error);
    }
  }, [active]);

  useEffect(
    () => () => {
      hostRef.current?.remove();
      hostRef.current = null;
    },
    [],
  );

  // --- pane measurement ------------------------------------------------
  //
  // Steam's chrome is a fixed CSS size, but Game Mode zooms its UI by
  // resolution, so those pixels differ between a Deck, a docked Deck and
  // a desktop running at 1080p or 4K. Measuring the library container
  // gets the pane right on all of them, and survives a layout change
  // that hardcoded numbers would not.

  const paneRef = useRef<LibraryPane | null>(null);

  const remeasure = useCallback((): LibraryPane | null => {
    try {
      const measured = measureLibraryPane(spWindow()?.document);
      // Only replace a good measurement with another good one: leaving
      // the library unmounts the container, and the last known pane is a
      // better answer than the fallback.
      if (measured) {
        paneRef.current = measured;
        setPane((current) => (samePane(current, measured) ? current : measured));
      }
    } catch (error) {
      console.warn("[SteamView] could not measure the library pane:", error);
    }
    return paneRef.current;
  }, []);

  useEffect(() => {
    if (!active) return;
    remeasure();
    const win = spWindow();
    // Docking, undocking and resolution changes all arrive as a resize.
    win?.addEventListener?.("resize", remeasure);
    return () => win?.removeEventListener?.("resize", remeasure);
  }, [active, remeasure]);

  // The host spans the library pane, so the card can only ever cover the
  // game grid. Measured insets when we have them; the Deck-tuned
  // constants only when the container could not be found at all.
  useEffect(() => {
    if (!host) return;
    const insets = paneInsets(pane);
    host.style.top = `${insets.top}px`;
    host.style.bottom = `${insets.bottom}px`;
  }, [host, pane]);

  // --- focus tracking -------------------------------------------------

  // Keyed on `wanted`, not `active`: `active` includes "tracking is up",
  // so keying on it would mean one failed start could never be retried.
  // As it is, switching the preview off and on again is a genuine retry,
  // which is what anyone would try first.
  useEffect(() => {
    if (!wanted) {
      setEntry(null);
      return;
    }
    const tracker = startFocusTracking(setEntry, (reason) => {
      setEntry(null);
      setFocusStatus({ ok: false, reason });
    });
    if (!tracker.ok) {
      setFocusStatus({ ok: false, reason: tracker.reason });
    } else if (!getState().focus.ok) {
      setFocusStatus({ ok: true });
    }
    return () => tracker.stop();
  }, [wanted]);

  // --- View button ----------------------------------------------------
  //
  // In View-button mode nothing appears on its own: a press shows the
  // highlighted game's preview, a second press or moving on hides it.
  // `peekKey` is the game it was summoned for; see `peek.ts`.

  const focusedKey = entryKey(entry);
  const [peekKey, setPeekKey] = useState<string | null>(null);

  /** The highlight as of now, for a button handler registered earlier. */
  const focusedKeyRef = useRef(focusedKey);
  useEffect(() => {
    focusedKeyRef.current = focusedKey;
    setPeekKey((current) => peekAfterFocus(current, focusedKey));
  }, [focusedKey]);

  useEffect(() => {
    if (!active || !viewMode) {
      setPeekKey(null);
      return;
    }
    // A press inside a game -- where View is often the map button --
    // never arrives: Steam stops passing buttons to its UI while a game
    // has focus. And a press only does anything with a library game
    // highlighted, which a game's page and Play button are not.
    //
    // 1.3.0 also ignored presses while Steam's window reported itself
    // hidden. Gamescope's reporting there is unverified, and an
    // always-"hidden" window would drop every press -- one explanation
    // for View doing nothing -- so that check is gone; the two guards
    // above already cover the case it was for.
    const unsubscribe = onControllerButton(settings.preview_button, () => {
      const key = focusedKeyRef.current;
      setPeekKey((current) => peekAfterPress(current, key));
    });
    setViewButtonStatus(unsubscribe ? "ok" : "unavailable");
    return () => unsubscribe?.();
  }, [active, viewMode, settings.preview_button]);

  // --- settle ---------------------------------------------------------

  /**
   * Measure what the card's placement depends on. Run at the moment the
   * preview is about to appear: focus is in the library, so the container
   * is mounted, and the highlight has stopped moving, so the focused
   * element really is the capsule the user landed on.
   */
  const place = useCallback(() => {
    const measured = remeasure();
    if (!settings.dynamic_position) return;
    const centre = measureFocusCentre(spWindow()?.document, measured);
    if (centre === null) return;
    const resolved = nextSide(sideRef.current, centre);
    if (resolved !== sideRef.current) {
      sideRef.current = resolved;
      setSide(resolved);
    }
  }, [remeasure, settings.dynamic_position]);

  useEffect(() => {
    // Which game, if any, should have a preview right now.
    const target = viewMode ? (entry && peekKey === focusedKey ? entry : null) : entry;
    if (!target) {
      setSettled(null);
      return;
    }
    // A View press is itself the signal that the user has stopped: no
    // reason to make them wait a debounce on top of it.
    if (viewMode) {
      place();
      setSettled(target);
      return;
    }
    const timer = setTimeout(() => {
      place();
      setSettled(target);
    }, settings.preview_delay_ms);
    return () => clearTimeout(timer);
    // Keyed on identity, so re-reporting the same game does not restart
    // the timer and stall the preview during continuous input.
  }, [focusedKey, entry, viewMode, peekKey, settings.preview_delay_ms, place]);

  // --- media resolution ----------------------------------------------

  const settledKey = entryKey(settled);

  useEffect(() => {
    if (!settled || !active) {
      setMedia(null);
      return;
    }

    const token = ++requestToken.current;
    let cancelled = false;

    setStageIndex(0);
    getMediaFor(settled, currentLanguage())
      .then((result) => {
        // Two guards: this effect being torn down, and a newer request
        // having started while we were waiting.
        if (cancelled || token !== requestToken.current) return;
        setMedia(result);
      })
      .catch((error) => {
        if (cancelled || token !== requestToken.current) return;
        console.warn("[SteamView] media lookup failed:", error);
        setMedia(null);
      });

    return () => {
      cancelled = true;
    };
    // `settings.language` is in the deps because changing it must
    // re-resolve what is on screen: the cache is keyed by language, so
    // this is a lookup, not a refetch.
  }, [settledKey, settled, active, settings.language]);

  // --- neighbour prefetch ---------------------------------------------

  useEffect(() => {
    if (!settled || !active) return;
    // Only once focus has been stable well past the debounce, so this
    // never competes with the request the user is actually waiting on.
    const timer = setTimeout(() => {
      void prefetchEntries([settled], currentLanguage());
    }, PREFETCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [settledKey, settled, active]);

  // --- the fallback ladder --------------------------------------------

  // Which trailers to try, in order. With sound on, Steam's stream (the
  // only trailer with audio since Steam stopped sending plain files)
  // comes first; muted, the small silent clip does. See trailerSources.ts.
  const trailerSources = useMemo(
    () => (media ? pickTrailerSources(media, settings.muted) : []),
    [media, settings.muted],
  );

  const stages = useMemo<Stage[]>(() => {
    if (!media) return [];
    const ladder: Stage[] = [];
    const wantsVideo = settings.preview_mode === "trailer" && !settings.data_saver;
    if (wantsVideo && trailerSources.length > 0) ladder.push("trailer");
    if (media.screenshot_urls.length > 0) ladder.push("screenshots");
    if (media.hero_url) ladder.push("hero");
    return ladder;
  }, [media, trailerSources, settings.preview_mode, settings.data_saver]);

  const demote = useCallback(() => setStageIndex((index) => index + 1), []);

  const stage = stages[stageIndex];

  if (!active || !media || !stage) return null;

  const width = cardWidth(settings.size, pane?.width ?? null);
  const scale = typeScale(settings.size, width);
  const position = resolvePosition(settings.position, side, settings.dynamic_position);
  // The title alone is worth a panel; a shortcut with no store match
  // still gets a labelled preview rather than an anonymous video.
  const hasInfo = Boolean(media.title || media.genres.length > 0 || media.short_description);

  const card = (
    <div
      style={containerStyle(position, width, scale, Boolean(host))}
      aria-hidden="true"
    >
      <style>{KEYFRAMES}</style>
      <div style={CARD_STYLE}>
        <div style={MEDIA_STYLE}>
          {stage === "trailer" && trailerSources.length > 0 ? (
            <TrailerPlayer
              // A new list (another game, or Muted toggled, which reorders
              // it) starts over from its first source.
              key={sourcesKey(trailerSources)}
              sources={trailerSources}
              poster={media.trailer_thumbnail ?? media.hero_url}
              muted={settings.muted}
              loop={settings.loop}
              delayMs={settings.autoplay_delay_ms}
              onUnplayable={demote}
              onSound={setTrailerSound}
            />
          ) : null}

          {stage === "screenshots" ? (
            <ScreenshotReel urls={media.screenshot_urls} onUnusable={demote} />
          ) : null}

          {stage === "hero" && media.hero_url ? (
            <img src={media.hero_url} alt="" style={FILL_STYLE} draggable={false} onError={demote} />
          ) : null}
        </div>

        {hasInfo ? (
          <div style={infoStyle(scale)}>
            {media.title ? <div style={titleStyle(scale)}>{media.title}</div> : null}

            {media.genres.length > 0 ? (
              <div style={genreStyle(scale)}>{media.genres.join(" · ")}</div>
            ) : null}

            {media.short_description ? (
              <div style={descriptionStyle(scale)}>{media.short_description}</div>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );

  return host ? createPortal(card, host) : card;
}

// ---------------------------------------------------------------------
// Presentation
// ---------------------------------------------------------------------

/**
 * True when a fresh measurement says nothing new. Avoids a state update
 * -- and the re-render behind it -- on every focus move, since the pane
 * only actually changes when the window does.
 */
function samePane(current: LibraryPane | null, measured: LibraryPane): boolean {
  return (
    current !== null &&
    current.top === measured.top &&
    current.bottom === measured.bottom &&
    current.left === measured.left &&
    current.width === measured.width &&
    current.height === measured.height
  );
}

/**
 * Where the card sits, and how far it is inset.
 *
 * `width` and `scale` come from `overlayGeometry`, which derives them
 * from the measured pane -- so the offsets here scale with the card
 * rather than staying at their Deck-tuned pixel values on a 4K display,
 * where a 20px margin would read as no margin at all.
 */
function containerStyle(
  position: OverlayPosition,
  width: number,
  scale: number,
  portalled: boolean,
): React.CSSProperties {
  const [vertical, horizontal] = position.split("-") as ["top" | "bottom", "left" | "right"];
  const inset = paneInset(scale);
  const margin = edgeMargin(scale);
  // Without the host there is no pane to sit inside, so the card clears
  // Steam's chrome by the fallback amount and hopes for the best.
  const unhosted = FALLBACK_PANE_BOTTOM + inset;

  return {
    // Inside the portal host (itself fixed, and spanning the pane)
    // absolute is enough, and is immune to any transform further up.
    position: portalled ? "absolute" : "fixed",
    // Inside the host the offset is from the pane edge, not the screen.
    [vertical]: portalled ? inset : unhosted,
    [horizontal]: margin,
    width,
    // On a Deck the pane is barely taller than a Large card, so this is
    // a real constraint rather than insurance: when it binds, the media
    // gives way (see MEDIA_STYLE) and the text stays intact.
    maxHeight: portalled ? `calc(100% - ${inset * 2}px)` : `calc(100% - ${unhosted * 2}px)`,
    display: "flex",
    flexDirection: "column",
    // Height is left to content: the media keeps its 16:9 ratio and the
    // info panel takes whatever it needs, so a game with no blurb gets a
    // shorter card instead of a gap.
    zIndex: 7000,
    // The overlay is decoration. It must never eat gamepad input.
    pointerEvents: "none",
    animation: "steamview-fade-in 240ms ease-out",
  };
}

const CARD_STYLE: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  minHeight: 0,
  maxHeight: "100%",
  overflow: "hidden",
  borderRadius: 8,
  // A hairline light border reads as a deliberate frame against both
  // Steam's dark chrome and a bright capsule behind it.
  border: "1px solid rgba(255, 255, 255, 0.18)",
  background: "rgba(14, 18, 24, 0.94)",
  boxShadow: "0 8px 28px rgba(0, 0, 0, 0.65)",
};

const MEDIA_STYLE: React.CSSProperties = {
  position: "relative",
  width: "100%",
  // If space ever runs short the picture gives way before the text does.
  minHeight: 0,
  flexShrink: 1,
  // Every Steam trailer, screenshot and header image is already 16:9.
  aspectRatio: "16 / 9",
  overflow: "hidden",
  background: "#000000",
};

const FILL_STYLE: React.CSSProperties = {
  width: "100%",
  height: "100%",
  objectFit: "cover",
  display: "block",
};

function infoStyle(scale: number): React.CSSProperties {
  return {
    // Never squeezed: the title and blurb are the point of the panel.
    flexShrink: 0,
    padding: `${Math.round(9 * scale)}px ${Math.round(11 * scale)}px ${Math.round(10 * scale)}px`,
    borderTop: "1px solid rgba(255, 255, 255, 0.10)",
    display: "flex",
    flexDirection: "column",
    gap: Math.round(3 * scale),
  };
}

function titleStyle(scale: number): React.CSSProperties {
  return {
    color: "#ffffff",
    fontSize: Math.round(15 * scale),
    fontWeight: 700,
    lineHeight: 1.25,
    // One line: a long title should not push the blurb off the card.
    whiteSpace: "nowrap",
    overflow: "hidden",
    textOverflow: "ellipsis",
  };
}

function genreStyle(scale: number): React.CSSProperties {
  return {
    color: "#8ba6c1",
    fontSize: Math.round(11 * scale),
    fontWeight: 600,
    letterSpacing: 0.3,
    lineHeight: 1.3,
    whiteSpace: "nowrap",
    overflow: "hidden",
    textOverflow: "ellipsis",
  };
}

function descriptionStyle(scale: number): React.CSSProperties {
  return {
    color: "rgba(255, 255, 255, 0.72)",
    fontSize: Math.round(12 * scale),
    lineHeight: 1.4,
    // Two lines, clamped. The backend caps the payload; this decides
    // what is actually shown, so it adapts to the chosen overlay size.
    display: "-webkit-box",
    WebkitLineClamp: 2,
    WebkitBoxOrient: "vertical",
    overflow: "hidden",
  };
}

const KEYFRAMES = `
@keyframes steamview-fade-in {
  from { opacity: 0; }
  to { opacity: 1; }
}
`;
