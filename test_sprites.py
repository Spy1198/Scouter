"""Unit tests for sprites.py."""

import io
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, call, patch

from PIL import Image

import requests
from sprites import (
    BLANK_PNG_BYTES,
    base_species_id,
    get_candidate_urls,
    get_sprite_path,
    split_species_forme,
    sprite_id,
)


class TestSprites(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.dummy_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRdummy"

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_sprite_id_examples(self):
        """Verify sprite_id normalization matches all required examples."""
        expected_mappings = {
            "Landorus-Therian": "landorus-therian",
            "Urshifu-Rapid-Strike": "urshifu-rapidstrike",
            "Tapu Koko": "tapukoko",
            "Mr. Mime-Galar": "mrmime-galar",
            "Porygon-Z": "porygonz",
            "Ho-Oh": "hooh",
            "Wo-Chien": "wochien",
            "Chien-Pao": "chienpao",
            "Ting-Lu": "tinglu",
            "Chi-Yu": "chiyu",
            "Jangmo-o": "jangmoo",
            "Hakamo-o": "hakamoo",
            "Kommo-o": "kommoo",
            "Nidoran-F": "nidoranf",
            "Nidoran-M": "nidoranm",
        }
        for species, expected in expected_mappings.items():
            with self.subTest(species=species):
                self.assertEqual(sprite_id(species), expected)

    def test_base_species_id(self):
        """Verify base_species_id extracts the correct base identifier."""
        self.assertEqual(base_species_id("Landorus-Therian"), "landorus")
        self.assertEqual(base_species_id("Urshifu-Rapid-Strike"), "urshifu")
        self.assertEqual(base_species_id("Mr. Mime-Galar"), "mrmime")
        self.assertEqual(base_species_id("Porygon-Z"), "porygonz")
        self.assertEqual(base_species_id("Tapu Koko"), "tapukoko")

    def test_get_candidate_urls_order(self):
        """Verify get_candidate_urls generates URLs in the expected fallback order."""
        urls_forme = get_candidate_urls("Urshifu-Rapid-Strike")
        self.assertEqual(
            urls_forme,
            [
                "https://play.pokemonshowdown.com/sprites/dex/urshifu-rapidstrike.png",
                "https://play.pokemonshowdown.com/sprites/gen5/urshifu-rapidstrike.png",
                "https://play.pokemonshowdown.com/sprites/dex/urshifu.png",
                "https://play.pokemonshowdown.com/sprites/gen5/urshifu.png",
            ],
        )

        urls_base = get_candidate_urls("Tapu Koko")
        self.assertEqual(
            urls_base,
            [
                "https://play.pokemonshowdown.com/sprites/dex/tapukoko.png",
                "https://play.pokemonshowdown.com/sprites/gen5/tapukoko.png",
            ],
        )

    @patch("requests.get")
    def test_dex_hit(self, mock_get):
        """Candidate 1 (dex/<id>.png) returns 200: downloaded and cached."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.content = self.dummy_png
        mock_get.return_value = mock_response

        path = get_sprite_path("Landorus-Therian", cache_dir=self.temp_dir, delay=0)

        expected_path = os.path.join(self.temp_dir, "landorus-therian.png")
        self.assertEqual(path, expected_path)
        self.assertTrue(os.path.exists(path))
        with open(path, "rb") as f:
            self.assertEqual(f.read(), self.dummy_png)

        mock_get.assert_called_once()
        called_url = mock_get.call_args[0][0]
        self.assertEqual(
            called_url,
            "https://play.pokemonshowdown.com/sprites/dex/landorus-therian.png",
        )

    @patch("requests.get")
    def test_dex_404_then_gen5_hit(self, mock_get):
        """Candidate 1 (dex) returns 404, candidate 2 (gen5) returns 200."""
        resp_404 = MagicMock()
        resp_404.status_code = 404

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.content = self.dummy_png

        mock_get.side_effect = [resp_404, resp_200]

        path = get_sprite_path("Urshifu", cache_dir=self.temp_dir, delay=0)

        expected_path = os.path.join(self.temp_dir, "urshifu.png")
        self.assertEqual(path, expected_path)
        self.assertTrue(os.path.exists(path))
        with open(path, "rb") as f:
            self.assertEqual(f.read(), self.dummy_png)

        self.assertEqual(mock_get.call_count, 2)
        urls_called = [call_item[0][0] for call_item in mock_get.call_args_list]
        self.assertEqual(
            urls_called,
            [
                "https://play.pokemonshowdown.com/sprites/dex/urshifu.png",
                "https://play.pokemonshowdown.com/sprites/gen5/urshifu.png",
            ],
        )

    @patch("requests.get")
    def test_forme_missing_in_both_then_base_sprite(self, mock_get):
        """Forme missing in dex and gen5, falls back to base sprite in dex."""
        resp_404 = MagicMock()
        resp_404.status_code = 404

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.content = self.dummy_png

        # Candidate order: dex/<id> (404), gen5/<id> (404), dex/<base> (200)
        mock_get.side_effect = [resp_404, resp_404, resp_200]

        path = get_sprite_path(
            "Urshifu-Rapid-Strike", cache_dir=self.temp_dir, delay=0
        )

        expected_path = os.path.join(self.temp_dir, "urshifu-rapidstrike.png")
        self.assertEqual(path, expected_path)
        self.assertTrue(os.path.exists(path))

        self.assertEqual(mock_get.call_count, 3)
        urls_called = [call_item[0][0] for call_item in mock_get.call_args_list]
        self.assertEqual(
            urls_called,
            [
                "https://play.pokemonshowdown.com/sprites/dex/urshifu-rapidstrike.png",
                "https://play.pokemonshowdown.com/sprites/gen5/urshifu-rapidstrike.png",
                "https://play.pokemonshowdown.com/sprites/dex/urshifu.png",
            ],
        )

    @patch("requests.get")
    def test_everything_404_then_placeholder(self, mock_get):
        """All candidates return 404: returns blank placeholder PNG."""
        resp_404 = MagicMock()
        resp_404.status_code = 404
        mock_get.return_value = resp_404

        path = get_sprite_path("NonexistentMon-Forme", cache_dir=self.temp_dir, delay=0)

        expected_placeholder = os.path.join(self.temp_dir, "placeholder.png")
        self.assertEqual(path, expected_placeholder)
        self.assertTrue(os.path.exists(path))

        with open(path, "rb") as f:
            data = f.read()
            self.assertEqual(data, BLANK_PNG_BYTES)

        # Verify it is a valid 1x1 image readable by PIL
        img = Image.open(io.BytesIO(data))
        self.assertEqual(img.size, (1, 1))
        self.assertEqual(img.format, "PNG")

    @patch("requests.get")
    def test_cache_hit_makes_zero_requests(self, mock_get):
        """If sprite exists in cache_dir, returns it without making HTTP requests."""
        cached_file = os.path.join(self.temp_dir, "tapukoko.png")
        with open(cached_file, "wb") as f:
            f.write(self.dummy_png)

        path = get_sprite_path("Tapu Koko", cache_dir=self.temp_dir, delay=0)

        self.assertEqual(path, cached_file)
        mock_get.assert_not_called()

    @patch("time.sleep")
    @patch("requests.get")
    def test_retry_on_server_error(self, mock_get, mock_sleep):
        """Retries on 500 error before succeeding on second attempt."""
        resp_500 = MagicMock()
        resp_500.status_code = 500

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.content = self.dummy_png

        mock_get.side_effect = [resp_500, resp_200]

        path = get_sprite_path("Pikachu", cache_dir=self.temp_dir, delay=0)

        expected_path = os.path.join(self.temp_dir, "pikachu.png")
        self.assertEqual(path, expected_path)
        self.assertEqual(mock_get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
