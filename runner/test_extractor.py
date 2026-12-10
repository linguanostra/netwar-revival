#!/usr/bin/env python3
"""Tests for the pure-Python Wise installer and ISO-9660 extractor."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from extractor import (
    extract_game,
    extract_wise_installer_bytes,
    is_valid_game_dir,
    read_installer_from_iso,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ISO_PATH = os.path.join(REPO_ROOT, "netWAR.iso")


class ExtractorTests(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(ISO_PATH), "Local netWAR.iso not present")
    def test_extract_retail_iso(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            summary = extract_game(ISO_PATH, tmp)
            self.assertEqual(summary.source_kind, "ISO")
            self.assertEqual(summary.edition, "Full Version")
            self.assertEqual(summary.files_extracted, 261)
            self.assertTrue(is_valid_game_dir(tmp))

            for req in (
                "netwar.exe",
                "NetWarApp.exe",
                "Netwar.dll",
                "NWChat.dll",
                "Chatsock.dll",
                "netwar.cfg",
                "Asp/Bigtank.asp",
                "Tiles/City_v1.map",
                "Pcx/Title.pcx",
                "Sounds/War.tad",
            ):
                p = os.path.join(tmp, req)
                self.assertTrue(os.path.isfile(p), f"Missing extracted file: {req}")
                self.assertGreater(os.path.getsize(p), 0)

    @unittest.skipUnless(os.path.exists(ISO_PATH), "Local netWAR.iso not present")
    def test_extract_already_installed_folder(self) -> None:
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            extract_game(ISO_PATH, src_dir)
            summary = extract_game(src_dir, dst_dir)
            self.assertEqual(summary.source_kind, "Installed Folder")
            self.assertTrue(is_valid_game_dir(dst_dir))


if __name__ == "__main__":
    unittest.main(verbosity=2)
