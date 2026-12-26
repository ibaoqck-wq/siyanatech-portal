"""Regression coverage for accepted image formats and the Pillow advisory."""

import base64
import unittest

from siyana.core import APIError
from siyana.domain import image_bytes


class ImageFormatSecurityTests(unittest.TestCase):
    def test_tiff_upload_is_rejected_before_image_decoding(self):
        # TIFF is outside the portal's documented JPEG/PNG/WebP allowlist.
        tiff_header = b"II*\x00\x08\x00\x00\x00"
        value = "data:image/tiff;base64," + base64.b64encode(tiff_header).decode("ascii")
        with self.assertRaises(APIError) as error:
            image_bytes(value)
        self.assertEqual(error.exception.code, "invalid_image")


if __name__ == "__main__":
    unittest.main()
