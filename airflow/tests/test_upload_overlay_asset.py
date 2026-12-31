from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from upload_overlay_asset import upload_overlay


class UploadOverlayAssetTests(unittest.TestCase):
    def test_installs_image_and_returns_repository_reference(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.png"
            content = b"\x89PNG\r\n\x1a\nimage"
            source.write_bytes(content)
            repo = root / "repo"
            repo.mkdir()
            reference = upload_overlay(source, repo)
            self.assertTrue(reference.startswith("clipper-editor/overlays/kick/uploads/"))
            self.assertEqual(content, (repo / reference).read_bytes())

    def test_rejects_bad_and_oversized_images(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.write_bytes(b"not an image")
            with self.assertRaisesRegex(ValueError, "PNG or JPEG"):
                upload_overlay(source, root)
            source.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * (4 * 1024 * 1024))
            with self.assertRaisesRegex(ValueError, "4 MiB"):
                upload_overlay(source, root)


if __name__ == "__main__":
    unittest.main()
