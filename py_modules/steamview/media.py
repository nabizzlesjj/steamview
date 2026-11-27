"""Turn a Steam ``appdetails`` payload into the media object the UI renders.

The frontend is deliberately dumb: it receives a fully-resolved
:class:`MediaResult` and just plays whatever is in it, in order. All the
judgement about which URL to prefer lives here.

Trailer selection, best first:

1. The **microtrailer** -- a ~6 second silent loop Steam generates for
   every movie. Its URL is *derived* from the movie id rather than
   published in the API, so it is only used after a HEAD probe confirms
   it exists. This is the ideal source: tiny, loops naturally, no audio.
2. The movie's own 480p ``webm``, which *is* published in the payload and
   therefore always correct when present.
3. The movie's 480p ``mp4``, for the rare entry with no webm variant.

Steam stopped sending 2 and 3 around October 2026: the appdetails
payload now carries only streaming manifests (``dash_av1``,
``dash_h264``, ``hls_h264``), so for current payloads both are ``None``
and step 1 is the only file left. :attr:`MediaResult.trailer_stream_url`
is the ``hls_h264`` manifest, which the frontend plays through hls.js;
it is the only source of a trailer *with sound* now, and the only trailer
at all for a game with no microtrailer. 2 and 3 are still read, for any
payload that carries them.

Separately, :attr:`MediaResult.trailer_audio_url` is always the full
trailer file (2, else 3), whatever step 1 found. The microtrailer exists to be
a silent hover loop, so with the user's **Muted** setting off it is the
wrong clip: someone who turned sound on wants to hear the trailer, and
the full one is the clip that has its audio. The frontend picks between
the two by that setting, which keeps this cached result valid either way.

Because step 1 is a guess about a CDN path Valve has never documented, it
is written as a probe over a candidate list. If Valve moves or removes
microtrailers the probe simply fails and step 2 takes over -- no code
change, no broken preview.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import urlsplit

#: CDN hosts that serve Steam's app media, in preference order.
#: All three front the same origin; listing several survives one of them
#: being unreachable or DNS-blocked on a given network.
MICROTRAILER_HOSTS: tuple[str, ...] = (
    "https://cdn.cloudflare.steamstatic.com",
    "https://cdn.akamai.steamstatic.com",
    "https://shared.fastly.steamstatic.com",
)

#: Path template for the derived microtrailer. Valve does not publish
#: this path, so it is probed rather than assumed; see `resolve_trailer`.
MICROTRAILER_PATH = "/steam/apps/{movie_id}/microtrailer.webm"

#: More than this and the reel is longer than anyone will ever watch.
MAX_SCREENSHOTS = 12

#: The overlay clamps the blurb to two lines in CSS, which adapts to the
#: chosen overlay size. This cap just keeps the payload sane.
MAX_DESCRIPTION_CHARS = 300

#: Steam tags most games with three or four genres; beyond three they
#: stop being informative and start wrapping.
MAX_GENRES = 3

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

SOURCE_APPDETAILS = "appdetails"
SOURCE_NAME_MATCH = "name-match"
SOURCE_FALLBACK_ART = "fallback-art"
SOURCE_EMPTY = "empty"


@dataclass
class MediaResult:
    """Everything the overlay needs to render one library entry."""

    key: str
    kind: str
    title: str = ""
    source: str = SOURCE_EMPTY
    resolved_appid: int | None = None
    trailer_url: str | None = None
    trailer_kind: str | None = None
    trailer_thumbnail: str | None = None
    #: The full trailer, which carries the game's audio; see the module
    #: docstring. Equal to ``trailer_url`` when no microtrailer was used.
    trailer_audio_url: str | None = None
    #: Steam's HLS manifest for the trailer, with sound; see the module
    #: docstring. Only ever on a ``*.steamstatic.com`` host.
    trailer_stream_url: str | None = None
    screenshot_urls: list[str] = field(default_factory=list)
    hero_url: str | None = None
    short_description: str | None = None
    genres: list[str] = field(default_factory=list)
    note: str | None = None

    @property
    def is_empty(self) -> bool:
        return not (
            self.trailer_url or self.trailer_stream_url or self.screenshot_urls or self.hero_url
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "title": self.title,
            "source": self.source,
            "resolved_appid": self.resolved_appid,
            "trailer_url": self.trailer_url,
            "trailer_kind": self.trailer_kind,
            "trailer_thumbnail": self.trailer_thumbnail,
            "trailer_audio_url": self.trailer_audio_url,
            "trailer_stream_url": self.trailer_stream_url,
            "screenshot_urls": list(self.screenshot_urls),
            "hero_url": self.hero_url,
            "short_description": self.short_description,
            "genres": list(self.genres),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "MediaResult | None":
        if not isinstance(raw, dict) or not raw.get("key"):
            return None
        screenshots = raw.get("screenshot_urls")
        return cls(
            key=str(raw["key"]),
            kind=str(raw.get("kind") or ""),
            title=str(raw.get("title") or ""),
            source=str(raw.get("source") or SOURCE_EMPTY),
            resolved_appid=raw.get("resolved_appid") if isinstance(raw.get("resolved_appid"), int) else None,
            trailer_url=raw.get("trailer_url") or None,
            trailer_kind=raw.get("trailer_kind") or None,
            trailer_thumbnail=raw.get("trailer_thumbnail") or None,
            trailer_audio_url=raw.get("trailer_audio_url") or None,
            trailer_stream_url=raw.get("trailer_stream_url") or None,
            screenshot_urls=[str(url) for url in screenshots if isinstance(url, str)]
            if isinstance(screenshots, list)
            else [],
            hero_url=raw.get("hero_url") or None,
            short_description=raw.get("short_description") or None,
            genres=[str(g) for g in raw.get("genres") or [] if isinstance(g, str)]
            if isinstance(raw.get("genres"), list)
            else [],
            note=raw.get("note") or None,
        )


#: Anything with a control character is malformed for our purposes and is
#: rejected rather than sanitised, since there is no legitimate source for
#: one in a media URL.
_CONTROL_CHARS = frozenset(chr(c) for c in range(0x20)) | {"\x7f"}


def _is_clean(text: str) -> bool:
    return not any(char in _CONTROL_CHARS for char in text)


def https(url: Any) -> str | None:
    """Force a remote media URL to https, or drop it if it is not usable.

    Only http, https and protocol-relative URLs survive. Everything else
    -- ``javascript:``, ``data:``, ``file:`` and friends -- is rejected,
    because the result is handed straight to an ``<img>`` or ``<video>``
    element and those schemes have no business there.
    """
    if not isinstance(url, str):
        return None
    text = url.strip()
    if not text or not _is_clean(text):
        return None
    if text.startswith("//"):
        return "https:" + text
    if text.startswith("http://"):
        return "https://" + text[len("http://") :]
    if text.startswith("https://"):
        return text
    return None


def client_art_url(url: Any) -> str | None:
    """Sanitise an artwork URL that came from the Steam client.

    Same rules as :func:`https`, plus client-local absolute paths, which
    Steam does legitimately hand out for artwork it serves itself. A
    non-Steam shortcut's custom artwork is user-supplied data, so it gets
    the same treatment as anything else that reaches the DOM.
    """
    if not isinstance(url, str):
        return None
    text = url.strip()
    if not text or not _is_clean(text):
        return None
    remote = https(text)
    if remote:
        return remote
    # A single leading slash is a client-local path; "//" was already
    # handled above as protocol-relative.
    if text.startswith("/") and not text.startswith("//"):
        return text
    return None


def microtrailer_candidates(movie_id: Any) -> list[str]:
    """Every CDN URL the microtrailer for ``movie_id`` might live at."""
    try:
        identifier = int(movie_id)
    except (TypeError, ValueError):
        return []
    if identifier <= 0:
        return []
    path = MICROTRAILER_PATH.format(movie_id=identifier)
    return [host + path for host in MICROTRAILER_HOSTS]


def clean_description(raw: Any, limit: int = MAX_DESCRIPTION_CHARS) -> str | None:
    """Flatten Steam's store blurb into plain text.

    ``short_description`` is authored for a web page, so it arrives with
    markup (``<br>``, ``<strong>``) and HTML entities. The overlay renders
    it as text, so both have to go -- otherwise the user reads a literal
    "&quot;" on their TV.

    Truncation lands on a word boundary so the ellipsis does not cut a
    word in half. The overlay clamps to two lines anyway; this is just a
    payload cap.
    """
    if not isinstance(raw, str):
        return None
    text = _HTML_TAG_RE.sub(" ", raw)
    text = html.unescape(text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if not text:
        return None
    if len(text) <= limit:
        return text
    cut = text[:limit]
    boundary = cut.rfind(" ")
    if boundary > limit * 0.6:
        cut = cut[:boundary]
    return cut.rstrip(" .,;:-\u2013\u2014") + "\u2026"


def extract_genres(payload: Any, limit: int = MAX_GENRES) -> list[str]:
    """Genre names from an appdetails payload, in Steam's own order."""
    genres = payload.get("genres") if isinstance(payload, dict) else None
    if not isinstance(genres, list):
        return []
    names: list[str] = []
    for entry in genres:
        if not isinstance(entry, dict):
            continue
        description = entry.get("description")
        if isinstance(description, str) and description.strip():
            name = description.strip()
            if name not in names:
                names.append(name)
        if len(names) >= limit:
            break
    return names


def _pick_movie(movies: Any) -> dict[str, Any] | None:
    """Steam's own highlight movie, else the first one."""
    if not isinstance(movies, list):
        return None
    usable = [movie for movie in movies if isinstance(movie, dict)]
    if not usable:
        return None
    for movie in usable:
        if movie.get("highlight"):
            return movie
    return usable[0]


def _variant(movie: dict[str, Any], container: str) -> str | None:
    """The 480p variant of ``container``, falling back to ``max``."""
    block = movie.get(container)
    if not isinstance(block, dict):
        return None
    for quality in ("480", "max"):
        url = https(block.get(quality))
        if url:
            return url
    return None


def resolve_trailer(
    movie: dict[str, Any] | None,
    probe: Callable[[str], bool] | None = None,
) -> tuple[str | None, str | None]:
    """Pick the best playable trailer URL and label its kind.

    ``probe`` is called only for the derived microtrailer candidates. Pass
    ``None`` to skip probing entirely (data saver, or callers that would
    rather spend zero extra requests).
    """
    if not isinstance(movie, dict):
        return None, None

    if probe is not None:
        for candidate in microtrailer_candidates(movie.get("id")):
            try:
                if probe(candidate):
                    return candidate, "microtrailer"
            except Exception:  # noqa: BLE001 - a probe must never break resolution
                continue

    webm = _variant(movie, "webm")
    if webm:
        return webm, "webm"
    mp4 = _variant(movie, "mp4")
    if mp4:
        return mp4, "mp4"
    return None, None


def resolve_audio_trailer(movie: dict[str, Any] | None) -> str | None:
    """The full trailer, which has the game's audio, or ``None``.

    Needs no probe: the webm and mp4 variants are published in the
    payload, so this costs nothing beyond the request already made.
    """
    if not isinstance(movie, dict):
        return None
    return _variant(movie, "webm") or _variant(movie, "mp4")


#: The only hosts a trailer stream may come from. hls.js fetches the
#: manifest and every segment it lists, so a stream pointing anywhere else
#: would break the promise that SteamView only talks to Steam.
STREAM_HOST_SUFFIX = ".steamstatic.com"


def resolve_trailer_stream(movie: dict[str, Any] | None) -> str | None:
    """The trailer's HLS manifest, on a Steam media host, or ``None``."""
    if not isinstance(movie, dict):
        return None
    url = https(movie.get("hls_h264"))
    if not url:
        return None
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return None
    return url if host.endswith(STREAM_HOST_SUFFIX) else None


def extract_screenshots(payload: Any, limit: int = MAX_SCREENSHOTS) -> list[str]:
    """Full-size screenshot URLs from an appdetails payload."""
    screenshots = payload.get("screenshots") if isinstance(payload, dict) else None
    if not isinstance(screenshots, list):
        return []
    urls: list[str] = []
    for item in screenshots:
        if not isinstance(item, dict):
            continue
        url = https(item.get("path_full")) or https(item.get("path_thumbnail"))
        if url and url not in urls:
            urls.append(url)
        if len(urls) >= limit:
            break
    return urls


def build_from_appdetails(
    payload: Any,
    *,
    key: str,
    kind: str,
    resolved_appid: int,
    source: str = SOURCE_APPDETAILS,
    fallback_hero: str | None = None,
    fallback_title: str = "",
    probe: Callable[[str], bool] | None = None,
) -> MediaResult:
    """Assemble a :class:`MediaResult` from one appdetails ``data`` dict."""
    data = payload if isinstance(payload, dict) else {}
    movie = _pick_movie(data.get("movies"))
    trailer_url, trailer_kind = resolve_trailer(movie, probe=probe)

    return MediaResult(
        key=key,
        kind=kind,
        title=str(data.get("name") or fallback_title or ""),
        source=source,
        resolved_appid=resolved_appid,
        trailer_url=trailer_url,
        trailer_kind=trailer_kind,
        trailer_thumbnail=https(movie.get("thumbnail")) if isinstance(movie, dict) else None,
        trailer_audio_url=resolve_audio_trailer(movie),
        trailer_stream_url=resolve_trailer_stream(movie),
        screenshot_urls=extract_screenshots(data),
        hero_url=https(data.get("header_image")) or fallback_hero,
        short_description=clean_description(data.get("short_description")),
        genres=extract_genres(data),
    )


def build_from_art(
    *,
    key: str,
    kind: str,
    title: str,
    hero_url: str | None,
    extra_art: Sequence[str] | Iterable[str] = (),
    note: str | None = None,
) -> MediaResult:
    """The Path B floor: whatever artwork the client already had."""
    reel: list[str] = []
    for url in extra_art or ():
        clean = client_art_url(url)
        if clean and clean not in reel:
            reel.append(clean)
        if len(reel) >= MAX_SCREENSHOTS:
            break

    hero = client_art_url(hero_url)
    return MediaResult(
        key=key,
        kind=kind,
        title=title,
        source=SOURCE_FALLBACK_ART if (hero or reel) else SOURCE_EMPTY,
        screenshot_urls=reel,
        hero_url=hero,
        note=note,
    )
