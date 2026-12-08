# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for the What's new feed: shaping, sanitizing, versions and caching."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from board_control import news


def _feed(*items):
    return {"version": "https://jsonfeed.org/version/1.1", "items": list(items)}


def _item(**kw):
    base = {
        "id": "x",
        "url": "https://example.com/x",
        "title": "Title",
        "summary": "Summary.",
        "date_published": "2026-10-05T00:00:00Z",
        "tags": ["entry"],
    }
    base.update(kw)
    return base


def _response(body=b"", status=200, headers=None):
    """A stand-in for a streamed requests.Response used as a context manager."""
    resp = MagicMock()
    resp.status_code = status
    resp.headers = headers or {}
    resp.iter_content.side_effect = lambda size: (
        body[i : i + size] for i in range(0, len(body), size)
    )
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class ShapeTests(unittest.TestCase):
    def test_strips_html_and_never_passes_content_html(self):
        items = news.shape(
            _feed(
                _item(
                    title="<b>tt-smi</b> v6.7.0",
                    summary="<p>Faster <script>alert(1)</script>telemetry &amp; more.</p>",
                    content_html="<script>x</script>",
                )
            )
        )
        self.assertEqual(items[0]["title"], "tt-smi v6.7.0")
        self.assertEqual(items[0]["summary"], "Faster telemetry & more.")
        self.assertNotIn("content_html", items[0])

    def test_unlinks_markdown_and_tidies_whitespace(self):
        items = news.shape(
            _feed(_item(summary="usage ([#32](https://github.com/x/y/pull/32))   now"))
        )
        self.assertEqual(items[0]["summary"], "usage (#32) now")

    def test_drops_non_https_links(self):
        items = news.shape(
            _feed(
                _item(id="a", url="javascript:alert(1)"),
                _item(id="b", url="http://example.com/plain"),
                _item(id="c", url="data:text/html,hi"),
                _item(id="d", url=42),
                _item(id="e", url="https://example.com/ok"),
            )
        )
        self.assertEqual([i["id"] for i in items], ["e"])

    def test_trims_overlong_text(self):
        long = "word " * 500
        item = news.shape(_feed(_item(title=long, summary=long)))[0]
        self.assertLessEqual(len(item["title"]), news.TITLE_CHARS + 1)
        self.assertLessEqual(len(item["summary"]), news.SUMMARY_CHARS + 1)
        self.assertTrue(item["summary"].endswith("…"))
        self.assertFalse(item["summary"].endswith(" …"))

    def test_kind_official_topics(self):
        item = news.shape(
            _feed(
                _item(
                    tags=[
                        "dev-tools",
                        "official",
                        "article",
                        "Kernels",
                        "<bad>",
                        "x" * 60,
                    ]
                )
            )
        )[0]
        self.assertEqual(item["kind"], "article")
        self.assertTrue(item["official"])
        self.assertEqual(item["topics"], ["dev-tools", "kernels"])

    def test_defaults_and_bad_values(self):
        items = news.shape(
            _feed(
                _item(id="a", tags=None, date_published="not a date"),
                _item(id="b", title=""),  # nothing to show
                "not an object",
                _item(id="a"),  # duplicate id
            )
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "entry")
        self.assertIsNone(items[0]["date"])
        self.assertFalse(items[0]["official"])

    def test_release_project_and_version(self):
        item = news.shape(
            _feed(
                _item(
                    url="https://github.com/tenstorrent/tt-smi/releases/tag/v6.7.0",
                    tags=["release"],
                )
            )
        )[0]
        self.assertEqual(item["project"], "tenstorrent/tt-smi")
        self.assertEqual(item["version"], "v6.7.0")
        self.assertIsNone(item["update"])

    def test_flags_newer_tt_studio_releases(self):
        feed = _feed(
            _item(
                id="new",
                url="https://github.com/tenstorrent/tt-studio/releases/tag/v2.14.0",
                tags=["release"],
            ),
            _item(
                id="same",
                url="https://github.com/tenstorrent/tt-studio/releases/tag/v2.13.0",
                tags=["release"],
            ),
            _item(
                id="other",
                url="https://github.com/tenstorrent/tt-smi/releases/tag/v9.0.0",
                tags=["release"],
            ),
        )
        by_id = {i["id"]: i for i in news.shape(feed, "v2.13.0")}
        self.assertIs(by_id["new"]["update"], True)
        self.assertIs(by_id["same"]["update"], False)
        self.assertIsNone(by_id["other"]["update"])
        # an unofficial build has no version to compare against
        by_id = {i["id"]: i for i in news.shape(feed, "")}
        self.assertIsNone(by_id["new"]["update"])


class ReleaseOfTests(unittest.TestCase):
    def test_reads_release_urls(self):
        self.assertEqual(
            news.release_of(
                "https://github.com/tenstorrent/tt-smi/releases/tag/v6.7.0"
            ),
            ("tenstorrent/tt-smi", "v6.7.0"),
        )
        self.assertEqual(
            news.release_of("https://github.com/o/r/releases/tag/1.0%2Bbuild"),
            ("o/r", "1.0+build"),
        )

    def test_rejects_other_urls(self):
        for url in (
            "https://github.com/tenstorrent/tt-operator",
            "https://github.com/o/r/releases",
            "https://github.com/o/r/releases/tag/",
            "http://github.com/o/r/releases/tag/v1",
            "https://evil.example/github.com/o/r/releases/tag/v1",
            None,
        ):
            self.assertIsNone(news.release_of(url), url)


class VersionTests(unittest.TestCase):
    def test_compares_versions(self):
        self.assertIs(news.is_behind("v2.13.0", "v2.14.0"), True)
        self.assertIs(news.is_behind("2.13.0", "v2.13.0"), False)
        self.assertIs(news.is_behind("v2.13.1", "v2.13.0"), False)
        self.assertIs(news.is_behind("0.13.10", "v0.13.5"), False)
        self.assertIs(news.is_behind("1.0", "1.0.1"), True)
        self.assertIs(news.is_behind("2.11", "ttkmd-2.11.0"), False)

    def test_prereleases_sort_before_the_release(self):
        self.assertIs(news.is_behind("2.13.0-rc1", "v2.13.0"), True)
        self.assertIs(news.is_behind("v2.13.0-rc1", "v2.13.0-rc2"), True)
        self.assertIs(news.is_behind("v2.13.0", "v2.13.0-rc2"), False)
        self.assertIs(news.is_behind("2.13.0.dev3+gabc123", "v2.13.0"), True)
        # a local build suffix is not a pre-release
        self.assertIs(news.is_behind("2.13.0+local", "v2.13.0"), False)

    def test_non_versions(self):
        self.assertIsNone(news.is_behind("x", "v1"))
        self.assertIsNone(news.is_behind("v1", ""))
        self.assertIsNone(news.is_behind(None, "v1"))


class FetchAndCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(
            os.environ,
            {
                "INTERNAL_PERSISTENT_STORAGE_VOLUME": self.tmp.name,
                "VITE_APP_VERSION": "v2.13.0",
            },
        )
        self.env.start()
        os.environ.pop(news.FEED_URL_ENV, None)
        news._clear_cache()

    def tearDown(self):
        news._clear_cache()
        self.env.stop()
        self.tmp.cleanup()

    def _body(self):
        return json.dumps(
            _feed(
                _item(
                    id="r",
                    url="https://github.com/tenstorrent/tt-studio/releases/tag/v2.14.0",
                    tags=["release", "official"],
                )
            )
            | {"home_page_url": "https://example.com/awesome/"}
        ).encode()

    @patch("board_control.news.requests.get")
    def test_fetches_shapes_and_caches(self, get):
        get.return_value = _response(self._body())
        first = news.get_news()
        self.assertFalse(first["stale"])
        self.assertEqual(first["items"][0]["update"], True)
        self.assertEqual(first["source"], "https://example.com/awesome/")
        self.assertEqual(first["current_version"], "v2.13.0")
        self.assertNotIn("error", first)
        self.assertTrue(news.cache_file().exists())
        # the second call is served from memory
        self.assertEqual(news.get_news(), first)
        self.assertEqual(get.call_count, 1)
        _, kwargs = get.call_args
        self.assertEqual(kwargs["timeout"], news.TIMEOUT_SECONDS)
        self.assertFalse(kwargs["allow_redirects"])

    @patch("board_control.news.requests.get")
    def test_falls_back_to_the_last_good_copy(self, get):
        get.return_value = _response(self._body())
        news.get_news()
        news._clear_cache()
        get.side_effect = requests.ConnectionError("offline")
        stale = news.get_news()
        self.assertTrue(stale["stale"])
        self.assertEqual(len(stale["items"]), 1)
        self.assertIsInstance(stale["updated"], int)
        self.assertIn("error", stale)

    @patch("board_control.news.requests.get")
    def test_no_copy_and_offline_is_empty_not_an_exception(self, get):
        get.side_effect = requests.Timeout("slow")
        result = news.get_news()
        self.assertEqual(result["items"], [])
        self.assertTrue(result["stale"])
        self.assertIsNone(result["updated"])
        self.assertEqual(result["error"], "Couldn't reach the news feed.")
        # failures are retried after a short pause, not on every request
        news.get_news()
        self.assertEqual(get.call_count, 1)

    @patch("board_control.news.requests.get")
    def test_disabled_feed_makes_no_request(self, get):
        with patch.dict(os.environ, {news.FEED_URL_ENV: ""}):
            result = news.get_news()
        self.assertTrue(result["disabled"])
        self.assertEqual(result["items"], [])
        get.assert_not_called()

    @patch("board_control.news.requests.get")
    def test_feed_url_override_must_be_https(self, get):
        with patch.dict(
            os.environ, {news.FEED_URL_ENV: "http://mirror.example/feed.json"}
        ):
            result = news.get_news()
        self.assertIn("https", result["error"])
        get.assert_not_called()

    @patch("board_control.news.requests.get")
    def test_oversized_body_is_rejected(self, get):
        get.return_value = _response(b" " * (news.MAX_BODY_BYTES + 10))
        self.assertEqual(news.get_news()["error"], "The news feed is too large.")
        news._clear_cache()
        get.return_value = _response(
            b"{}", headers={"Content-Length": str(news.MAX_BODY_BYTES + 1)}
        )
        self.assertEqual(news.get_news()["error"], "The news feed is too large.")

    @patch("board_control.news.requests.get")
    def test_invalid_bodies_are_rejected(self, get):
        cases = [
            (_response(b"<html>not json</html>"), "The news feed isn't valid JSON."),
            (
                _response(b'{"items": "nope"}'),
                "The news feed isn't in the expected format.",
            ),
            (_response(b"[]"), "The news feed isn't in the expected format."),
            (_response(b"", status=500), "The news feed returned HTTP 500."),
            (_response(b"", status=302), "The news feed returned HTTP 302."),
        ]
        for resp, error in cases:
            news._clear_cache()
            get.return_value = resp
            result = news.get_news()
            self.assertEqual(result["error"], error)
            self.assertEqual(result["items"], [])
        self.assertFalse(news.cache_file().exists())

    def test_corrupt_disk_copy_is_ignored(self):
        path = Path(news.cache_file())
        path.parent.mkdir(parents=True)
        path.write_text("{not json")
        self.assertEqual(news._load(), (None, None))


if __name__ == "__main__":
    unittest.main()
