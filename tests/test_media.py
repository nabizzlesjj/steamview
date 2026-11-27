"""appdetails parsing, trailer selection and microtrailer URL derivation."""

from __future__ import annotations

import pytest

from steamview import media
from steamview.media import (
    MICROTRAILER_HOSTS,
    MediaResult,
    build_from_appdetails,
    build_from_art,
    extract_screenshots,
    https,
    microtrailer_candidates,
    resolve_trailer,
)


class TestHttps:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("http://cdn/a.jpg", "https://cdn/a.jpg"),
            ("https://cdn/a.jpg", "https://cdn/a.jpg"),
            ("//cdn/a.jpg", "https://cdn/a.jpg"),
            ("  https://cdn/a.jpg  ", "https://cdn/a.jpg"),
        ],
    )
    def test_scheme_is_normalised(self, raw, expected):
        assert https(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "   ", 42, {}, "ftp://cdn/a.jpg", "/local/path.jpg"])
    def test_unusable_values_are_dropped(self, raw):
        assert https(raw) is None


class TestMicrotrailerCandidates:
    def test_one_candidate_per_cdn_host(self):
        candidates = microtrailer_candidates(256811033)
        assert len(candidates) == len(MICROTRAILER_HOSTS)
        assert all(url.endswith("/steam/apps/256811033/microtrailer.webm") for url in candidates)

    def test_cloudflare_is_tried_first(self):
        assert microtrailer_candidates(1)[0].startswith("https://cdn.cloudflare.steamstatic.com/")

    def test_numeric_strings_are_accepted(self):
        assert microtrailer_candidates("256811033") == microtrailer_candidates(256811033)

    @pytest.mark.parametrize("bad", [None, 0, -1, "", "abc", {}, []])
    def test_unusable_movie_ids_yield_nothing(self, bad):
        assert microtrailer_candidates(bad) == []


class TestResolveTrailer:
    def test_probe_confirmed_microtrailer_wins(self, appdetails_payload):
        movie = appdetails_payload["movies"][0]
        url, kind = resolve_trailer(movie, probe=lambda _: True)
        assert kind == "microtrailer"
        assert url == microtrailer_candidates(movie["id"])[0]

    def test_falls_through_to_the_next_cdn_host(self, appdetails_payload):
        movie = appdetails_payload["movies"][0]
        url, kind = resolve_trailer(movie, probe=lambda u: "akamai" in u)
        assert kind == "microtrailer"
        assert "akamai" in url

    def test_failed_probe_falls_back_to_the_published_webm(self, appdetails_payload):
        movie = appdetails_payload["movies"][0]
        url, kind = resolve_trailer(movie, probe=lambda _: False)
        assert (kind, url) == ("webm", "https://cdn.akamai.steamstatic.com/steam/apps/256811033/movie480_vp9.webm")

    def test_no_probe_skips_derivation_entirely(self, appdetails_payload):
        # Data-saver / zero-extra-request callers pass probe=None.
        _, kind = resolve_trailer(appdetails_payload["movies"][0], probe=None)
        assert kind == "webm"

    def test_a_throwing_probe_never_breaks_resolution(self, appdetails_payload):
        def explode(_):
            raise RuntimeError("network on fire")

        _, kind = resolve_trailer(appdetails_payload["movies"][0], probe=explode)
        assert kind == "webm"

    def test_mp4_is_used_when_there_is_no_webm(self):
        movie = {"id": 1, "mp4": {"480": "http://cdn/movie480.mp4"}}
        assert resolve_trailer(movie) == ("https://cdn/movie480.mp4", "mp4")

    def test_max_quality_is_used_when_480p_is_missing(self):
        movie = {"id": 1, "webm": {"max": "http://cdn/max.webm"}}
        assert resolve_trailer(movie) == ("https://cdn/max.webm", "webm")

    @pytest.mark.parametrize(
        "movie",
        [None, {}, "not a dict", {"id": 1}, {"id": 1, "webm": "not a dict"}, {"id": 1, "webm": {}}],
    )
    def test_unusable_movies_yield_no_trailer(self, movie):
        assert resolve_trailer(movie) == (None, None)


class TestMoviePicking:
    def test_the_highlight_movie_is_preferred_over_the_first(self):
        payload = {
            "movies": [
                {"id": 1, "webm": {"480": "https://cdn/one.webm"}},
                {"id": 2, "webm": {"480": "https://cdn/two.webm"}, "highlight": True},
            ]
        }
        result = build_from_appdetails(payload, key="k", kind="steam", resolved_appid=1)
        assert result.trailer_url == "https://cdn/two.webm"

    def test_first_movie_is_used_when_none_is_highlighted(self):
        payload = {"movies": [{"id": 1, "webm": {"480": "https://cdn/one.webm"}}]}
        result = build_from_appdetails(payload, key="k", kind="steam", resolved_appid=1)
        assert result.trailer_url == "https://cdn/one.webm"


class TestScreenshots:
    def test_full_size_paths_are_collected(self, appdetails_payload):
        assert extract_screenshots(appdetails_payload) == [
            "https://cdn/ss_0.1920x1080.jpg",
            "https://cdn/ss_1.1920x1080.jpg",
        ]

    def test_thumbnail_is_used_when_full_size_is_missing(self):
        assert extract_screenshots({"screenshots": [{"path_thumbnail": "https://cdn/t.jpg"}]}) == [
            "https://cdn/t.jpg"
        ]

    def test_duplicates_are_dropped(self):
        payload = {"screenshots": [{"path_full": "https://cdn/a.jpg"}] * 3}
        assert extract_screenshots(payload) == ["https://cdn/a.jpg"]

    def test_the_reel_is_capped(self):
        payload = {"screenshots": [{"path_full": f"https://cdn/{i}.jpg"} for i in range(50)]}
        assert len(extract_screenshots(payload)) == media.MAX_SCREENSHOTS

    def test_limit_is_overridable(self):
        payload = {"screenshots": [{"path_full": f"https://cdn/{i}.jpg"} for i in range(50)]}
        assert len(extract_screenshots(payload, limit=3)) == 3

    @pytest.mark.parametrize(
        "payload",
        [None, {}, "junk", {"screenshots": None}, {"screenshots": "junk"}, {"screenshots": [None, 1, "x"]}],
    )
    def test_malformed_payloads_yield_an_empty_reel(self, payload):
        assert extract_screenshots(payload) == []


class TestBuildFromAppdetails:
    def test_full_payload(self, appdetails_payload):
        result = build_from_appdetails(
            appdetails_payload, key="app:1145360", kind="steam", resolved_appid=1145360
        )
        assert result.title == "Hades"
        assert result.source == media.SOURCE_APPDETAILS
        assert result.resolved_appid == 1145360
        assert result.trailer_kind == "webm"
        assert len(result.screenshot_urls) == 2
        assert result.hero_url.endswith("/header.jpg")
        assert result.trailer_thumbnail.startswith("https://")
        assert result.is_empty is False

    def test_client_hero_is_used_when_the_payload_has_none(self):
        result = build_from_appdetails(
            {}, key="k", kind="steam", resolved_appid=1, fallback_hero="https://cdn/client-hero.jpg"
        )
        assert result.hero_url == "https://cdn/client-hero.jpg"

    def test_store_name_wins_over_the_client_name(self, appdetails_payload):
        result = build_from_appdetails(
            appdetails_payload, key="k", kind="steam", resolved_appid=1, fallback_title="Hades (Epic)"
        )
        assert result.title == "Hades"

    def test_client_name_is_used_when_the_payload_has_none(self):
        result = build_from_appdetails({}, key="k", kind="steam", resolved_appid=1, fallback_title="Hades (Epic)")
        assert result.title == "Hades (Epic)"

    @pytest.mark.parametrize("payload", [None, {}, "junk", 42, []])
    def test_a_junk_payload_produces_an_empty_but_valid_result(self, payload):
        result = build_from_appdetails(payload, key="k", kind="steam", resolved_appid=1)
        assert result.is_empty is True
        assert result.to_dict()["key"] == "k"


class TestBuildFromArt:
    def test_hero_only(self):
        result = build_from_art(
            key="shortcut:abc", kind="shortcut", title="Epic Game", hero_url="https://cdn/hero.jpg"
        )
        assert result.source == media.SOURCE_FALLBACK_ART
        assert result.hero_url == "https://cdn/hero.jpg"
        assert result.screenshot_urls == []
        assert result.is_empty is False

    def test_extra_art_becomes_the_reel(self):
        result = build_from_art(
            key="k",
            kind="shortcut",
            title="Game",
            hero_url=None,
            extra_art=["http://cdn/a.jpg", "http://cdn/a.jpg", "https://cdn/b.jpg"],
        )
        assert result.screenshot_urls == ["https://cdn/a.jpg", "https://cdn/b.jpg"]

    def test_client_local_asset_paths_survive(self):
        # SteamGridDB art applied to a shortcut can be a client-local path
        # rather than an http URL; the frontend can still render it.
        result = build_from_art(key="k", kind="shortcut", title="G", hero_url="/assets/hero.png")
        assert result.hero_url == "/assets/hero.png"

    def test_no_art_at_all_is_marked_empty(self):
        result = build_from_art(key="k", kind="shortcut", title="G", hero_url=None, note="no-confident-match")
        assert result.source == media.SOURCE_EMPTY
        assert result.is_empty is True
        assert result.note == "no-confident-match"


class TestSerialisation:
    def test_round_trip(self, appdetails_payload):
        original = build_from_appdetails(appdetails_payload, key="k", kind="steam", resolved_appid=7)
        restored = MediaResult.from_dict(original.to_dict())
        assert restored.to_dict() == original.to_dict()

    def test_to_dict_has_every_key_the_frontend_reads(self):
        keys = set(MediaResult(key="k", kind="steam").to_dict())
        assert keys == {
            "key",
            "kind",
            "title",
            "source",
            "resolved_appid",
            "trailer_url",
            "trailer_kind",
            "trailer_thumbnail",
            "trailer_audio_url",
            "trailer_stream_url",
            "screenshot_urls",
            "hero_url",
            "short_description",
            "genres",
            "note",
        }

    @pytest.mark.parametrize("raw", [None, {}, "junk", {"kind": "steam"}, 42])
    def test_from_dict_rejects_unusable_records(self, raw):
        assert MediaResult.from_dict(raw) is None

    def test_from_dict_sanitises_a_corrupted_record(self):
        restored = MediaResult.from_dict(
            {"key": "k", "screenshot_urls": ["https://a.jpg", None, 7], "resolved_appid": "not an int"}
        )
        assert restored.screenshot_urls == ["https://a.jpg"]
        assert restored.resolved_appid is None


class TestCleanDescription:
    """Steam's blurb is authored for a web page, so it arrives with markup
    and entities. The overlay renders text, so both have to go."""

    def test_html_entities_are_decoded(self):
        assert media.clean_description("Supergiant&#39;s &quot;best&quot; game") == "Supergiant's \"best\" game"

    def test_tags_are_stripped(self):
        assert media.clean_description("A <strong>great</strong> game") == "A great game"

    def test_line_breaks_become_spaces(self):
        assert media.clean_description("One line.<br>Another line.") == "One line. Another line."

    def test_whitespace_is_collapsed(self):
        assert media.clean_description("  lots   of\n\nspace  ") == "lots of space"

    def test_short_text_is_untouched(self):
        assert media.clean_description("A short blurb.") == "A short blurb."

    def test_long_text_is_truncated_with_an_ellipsis(self):
        result = media.clean_description("word " * 200)
        assert len(result) <= media.MAX_DESCRIPTION_CHARS + 1
        assert result.endswith("…")

    def test_truncation_lands_on_a_word_boundary(self):
        result = media.clean_description("alpha bravo charlie delta echo foxtrot golf hotel", limit=20)
        assert result == "alpha bravo charlie…"

    def test_trailing_punctuation_is_trimmed_before_the_ellipsis(self):
        assert media.clean_description("alpha bravo, charlie delta", limit=14) == "alpha bravo…"

    def test_a_limit_longer_than_the_text_does_nothing(self):
        assert media.clean_description("short", limit=500) == "short"

    @pytest.mark.parametrize("raw", [None, "", "   ", 42, {}, [], "<br><br>", "<p></p>"])
    def test_unusable_input_returns_none(self, raw):
        assert media.clean_description(raw) is None


class TestExtractGenres:
    def test_genre_names_are_extracted_in_order(self):
        payload = {"genres": [{"id": "1", "description": "Action"}, {"id": "2", "description": "Indie"}]}
        assert media.extract_genres(payload) == ["Action", "Indie"]

    def test_the_list_is_capped(self):
        payload = {"genres": [{"description": f"G{i}"} for i in range(10)]}
        assert len(media.extract_genres(payload)) == media.MAX_GENRES

    def test_duplicates_are_dropped(self):
        payload = {"genres": [{"description": "Action"}, {"description": "Action"}, {"description": "Indie"}]}
        assert media.extract_genres(payload) == ["Action", "Indie"]

    def test_names_are_trimmed(self):
        assert media.extract_genres({"genres": [{"description": "  Action  "}]}) == ["Action"]

    @pytest.mark.parametrize(
        "payload",
        [None, {}, "junk", 42, {"genres": None}, {"genres": "junk"}, {"genres": [None, 1, "x"]}, {"genres": [{}]}],
    )
    def test_malformed_payloads_yield_nothing(self, payload):
        assert media.extract_genres(payload) == []


class TestInfoPanelFields:
    def test_appdetails_populates_description_and_genres(self, appdetails_payload):
        payload = {
            **appdetails_payload,
            "short_description": "Hades is a <strong>rogue-like</strong> dungeon crawler.",
            "genres": [{"description": "Action"}, {"description": "Indie"}],
        }
        result = build_from_appdetails(payload, key="k", kind="steam", resolved_appid=1)
        assert result.short_description == "Hades is a rogue-like dungeon crawler."
        assert result.genres == ["Action", "Indie"]

    def test_a_payload_without_them_is_still_valid(self, appdetails_payload):
        result = build_from_appdetails(appdetails_payload, key="k", kind="steam", resolved_appid=1)
        assert result.short_description is None
        assert result.genres == []

    def test_art_fallback_has_no_description_or_genres(self):
        result = build_from_art(key="k", kind="shortcut", title="Game", hero_url="https://cdn/h.jpg")
        assert result.short_description is None
        assert result.genres == []

    def test_the_new_fields_survive_a_round_trip(self):
        original = build_from_appdetails(
            {"name": "Hades", "short_description": "A blurb.", "genres": [{"description": "Action"}]},
            key="k",
            kind="steam",
            resolved_appid=1,
        )
        assert MediaResult.from_dict(original.to_dict()).to_dict() == original.to_dict()

    def test_from_dict_sanitises_corrupt_genres(self):
        restored = MediaResult.from_dict({"key": "k", "genres": ["Action", None, 7], "short_description": ""})
        assert restored.genres == ["Action"]
        assert restored.short_description is None

    def test_to_dict_contains_the_new_keys(self):
        assert {"short_description", "genres"} <= set(MediaResult(key="k", kind="steam").to_dict())


class TestUrlSchemeRestriction:
    """Media URLs are handed straight to <img> and <video> elements, so
    only schemes that belong there may survive. Artwork on a non-Steam
    shortcut is user-supplied, which makes this a real boundary rather
    than a formality."""

    @pytest.mark.parametrize(
        "hostile",
        [
            "javascript:alert(1)",
            "JavaScript:alert(1)",
            "  javascript:alert(1)  ",
            "data:text/html,<script>alert(1)</script>",
            "file:///etc/passwd",
            "vbscript:msgbox(1)",
            "about:blank",
            "chrome://settings",
            "ftp://example.com/x.jpg",
        ],
    )
    def test_hostile_schemes_are_rejected(self, hostile):
        assert media.https(hostile) is None
        assert media.client_art_url(hostile) is None

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("https://cdn/a.jpg", "https://cdn/a.jpg"),
            ("http://cdn/a.jpg", "https://cdn/a.jpg"),
            ("//cdn/a.jpg", "https://cdn/a.jpg"),
        ],
    )
    def test_remote_urls_survive_both(self, raw, expected):
        assert media.https(raw) == expected
        assert media.client_art_url(raw) == expected

    def test_client_local_paths_survive_only_client_art_url(self):
        # Steam serves some artwork from its own client, by absolute path.
        assert media.client_art_url("/assets/hero.png") == "/assets/hero.png"
        assert media.https("/assets/hero.png") is None

    def test_a_control_character_rejects_the_url(self):
        assert media.https("https://cdn/a.jpg\nX-Injected: 1") is None
        assert media.client_art_url("/assets/a\x00.png") is None

    def test_art_fallback_drops_hostile_urls(self):
        result = build_from_art(
            key="k",
            kind="shortcut",
            title="Game",
            hero_url="javascript:alert(1)",
            extra_art=["file:///etc/passwd", "https://cdn/ok.jpg"],
        )
        assert result.hero_url is None
        assert result.screenshot_urls == ["https://cdn/ok.jpg"]


class TestTrailerWithSound:
    """With Muted off, the overlay plays the full trailer, not the hover clip."""

    def test_the_full_trailer_is_offered_beside_a_microtrailer(self, appdetails_payload):
        result = build_from_appdetails(
            appdetails_payload, key="k", kind="steam", resolved_appid=7, probe=lambda url: True
        )
        assert result.trailer_kind == "microtrailer"
        assert result.trailer_audio_url is not None
        assert result.trailer_audio_url != result.trailer_url
        assert result.trailer_audio_url.endswith((".webm", ".mp4"))

    def test_without_a_microtrailer_both_are_the_same_full_trailer(self, appdetails_payload):
        result = build_from_appdetails(
            appdetails_payload, key="k", kind="steam", resolved_appid=7, probe=lambda url: False
        )
        assert result.trailer_kind in ("webm", "mp4")
        assert result.trailer_audio_url == result.trailer_url

    def test_mp4_is_used_when_there_is_no_webm(self):
        movie = {"id": 1, "mp4": {"480": "http://cdn/movie480.mp4"}}
        assert media.resolve_audio_trailer(movie) == "https://cdn/movie480.mp4"

    @pytest.mark.parametrize("movie", [None, {}, {"id": 1}, "junk", {"webm": "not a dict"}])
    def test_no_usable_movie_means_no_audio_trailer(self, movie):
        assert media.resolve_audio_trailer(movie) is None

    def test_it_survives_the_cache_round_trip(self, appdetails_payload):
        original = build_from_appdetails(
            appdetails_payload, key="k", kind="steam", resolved_appid=7, probe=lambda url: True
        )
        restored = MediaResult.from_dict(original.to_dict())
        assert restored.trailer_audio_url == original.trailer_audio_url


#: One movie as Steam sends it since about October 2026: streaming
#: manifests only, no webm or mp4 (shape from a real payload published by
#: the steam_api Ruby client's fixtures).
CURRENT_MOVIE = {
    "id": 256698790,
    "name": "Jungle Inferno",
    "thumbnail": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/256698790/movie.293x165.jpg?t=1682961253",
    "dash_av1": "https://video.akamai.steamstatic.com/store_trailers/440/129304/a9d97f/1749861261/dash_av1.mpd?t=1682961253",
    "dash_h264": "https://video.akamai.steamstatic.com/store_trailers/440/129304/a9d97f/1749861261/dash_h264.mpd?t=1682961253",
    "hls_h264": "https://video.akamai.steamstatic.com/store_trailers/440/129304/a9d97f/1749861261/hls_264_master.m3u8?t=1682961253",
    "highlight": True,
}


class TestStreamedTrailers:
    """Steam's current payloads carry streams, not files."""

    def payload(self, **movie_changes):
        return {"name": "Team Fortress 2", "movies": [{**CURRENT_MOVIE, **movie_changes}]}

    def test_the_stream_is_the_trailer_with_sound(self):
        result = build_from_appdetails(self.payload(), key="k", kind="steam", resolved_appid=440)
        assert result.trailer_stream_url == CURRENT_MOVIE["hls_h264"]
        # No files any more: this is why 1.3.3's first fix gave no sound.
        assert result.trailer_audio_url is None

    def test_without_a_microtrailer_the_stream_is_the_only_trailer(self):
        result = build_from_appdetails(
            self.payload(), key="k", kind="steam", resolved_appid=440, probe=lambda url: False
        )
        assert result.trailer_url is None
        assert result.trailer_stream_url is not None
        assert result.is_empty is False

    def test_with_a_microtrailer_both_are_offered(self):
        result = build_from_appdetails(
            self.payload(), key="k", kind="steam", resolved_appid=440, probe=lambda url: True
        )
        assert result.trailer_kind == "microtrailer"
        assert result.trailer_stream_url == CURRENT_MOVIE["hls_h264"]

    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.example/hls_264_master.m3u8",
            "https://steamstatic.com.evil.example/x.m3u8",
            "https://notsteamstatic.com/x.m3u8",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "",
            None,
            42,
        ],
    )
    def test_a_stream_off_steams_media_hosts_is_refused(self, url):
        assert media.resolve_trailer_stream({"hls_h264": url}) is None

    def test_a_protocol_relative_or_http_stream_is_upgraded(self):
        url = "//video.akamai.steamstatic.com/store_trailers/1/2/h/3/hls_264_master.m3u8"
        assert media.resolve_trailer_stream({"hls_h264": url}) == "https:" + url

    @pytest.mark.parametrize("movie", [None, {}, "junk", {"dash_h264": "https://video.akamai.steamstatic.com/a.mpd"}])
    def test_no_hls_stream_means_none(self, movie):
        assert media.resolve_trailer_stream(movie) is None

    def test_it_survives_the_cache_round_trip(self):
        original = build_from_appdetails(self.payload(), key="k", kind="steam", resolved_appid=440)
        assert MediaResult.from_dict(original.to_dict()).trailer_stream_url == original.trailer_stream_url
