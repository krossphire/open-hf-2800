"""Pure checks for Windows packaging helpers. Safe to run outside Windows."""

from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from build_windows import create_portable_zip, to_numeric_version
from stage_licenses import (
    VENDORED_DIR,
    VENDORED_SHA256,
    license_is_mpl_only,
    license_requires_copyleft,
    normalize_newlines,
    sha256_text_file,
)


class VersionTests(unittest.TestCase):
    def test_win_revision_becomes_file_version(self) -> None:
        self.assertEqual(to_numeric_version("0.3.2-beta-win.1"), "0.3.2.1")
        self.assertEqual(to_numeric_version("0.3.2-beta-win.2"), "0.3.2.2")

    def test_plain_version_uses_zero_revision(self) -> None:
        self.assertEqual(to_numeric_version("0.3.2"), "0.3.2.0")
        self.assertEqual(to_numeric_version("0.3.2-dev.abc1234"), "0.3.2.0")


class PortableZipTests(unittest.TestCase):
    def test_pre_1980_crate_timestamp_is_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "stage" / "licenses"
            stage.mkdir(parents=True)
            src = stage / "LICENSE"
            src.write_bytes(b"mit\n")
            os.utime(src, (1, 1))
            out = Path(tmp) / "out.zip"
            create_portable_zip(stage.parent, "bundle", out)
            with zipfile.ZipFile(out) as zf:
                self.assertEqual(zf.read("bundle/licenses/LICENSE"), b"mit\n")
                self.assertGreaterEqual(zf.getinfo("bundle/licenses/LICENSE").date_time[0], 1980)


class LicenseExpressionTests(unittest.TestCase):
    def test_dual_mit_apache_is_accepted(self) -> None:
        self.assertFalse(license_requires_copyleft("MIT OR Apache-2.0"))
        self.assertFalse(license_requires_copyleft("Apache-2.0 OR MIT"))
        self.assertFalse(license_requires_copyleft("MIT/Apache-2.0"))

    def test_mit_or_gpl_is_accepted(self) -> None:
        self.assertFalse(license_requires_copyleft("MIT OR GPL-3.0-only"))

    def test_gpl_only_is_rejected(self) -> None:
        self.assertTrue(license_requires_copyleft("GPL-2.0-or-later"))
        self.assertTrue(license_requires_copyleft("LGPL-2.1-or-later"))
        self.assertTrue(license_requires_copyleft("MIT AND GPL-3.0-only"))
        self.assertTrue(license_requires_copyleft(""))

    def test_font_and_expression_is_accepted(self) -> None:
        spdx = "(MIT OR Apache-2.0) AND OFL-1.1 AND Ubuntu-font-1.0"
        self.assertFalse(license_requires_copyleft(spdx))

    def test_mpl_only(self) -> None:
        self.assertTrue(license_is_mpl_only("MPL-2.0"))
        self.assertFalse(license_is_mpl_only("MIT OR MPL-2.0"))
        self.assertFalse(license_requires_copyleft("MPL-2.0"))

    def test_crlf_checkout_matches_lf_license_hash(self) -> None:
        rel = "portaudio/LICENSE.txt"
        path = VENDORED_DIR / rel
        self.assertEqual(sha256_text_file(path), VENDORED_SHA256[rel])
        crlf = path.read_bytes().replace(b"\n", b"\r\n")
        self.assertEqual(hashlib.sha256(normalize_newlines(crlf)).hexdigest(), VENDORED_SHA256[rel])


if __name__ == "__main__":
    unittest.main()
