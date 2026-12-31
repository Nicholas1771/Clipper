import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clipsourcer import downloads


class ConversionSkipTests(unittest.TestCase):
    def convert(self, codec: str, name: str = "clip.mp4") -> list[str]:
        commands = []

        def run(command, **_):
            commands.append(Path(command[0]).name)
            return subprocess.CompletedProcess(command, 0 if command[0] == "ffprobe" else 1, f"{codec}\n", "")

        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / name
            video.write_bytes(b"video")
            with patch.object(downloads.shutil, "which", side_effect=lambda tool: tool), \
                 patch.object(downloads.subprocess, "run", side_effect=run):
                self.assertEqual(downloads.normalize_video_to_mp4(video), video)
        return commands

    def test_formats_the_editor_reads_are_not_converted(self):
        for codec in ("h264", "hevc"):
            with self.subTest(codec=codec):
                self.assertEqual(self.convert(codec), ["ffprobe"])

    def test_other_codecs_and_containers_are_converted(self):
        self.assertEqual(self.convert("vp9"), ["ffprobe", "ffmpeg"])
        self.assertEqual(self.convert("h264", "clip.webm"), ["ffmpeg"])


if __name__ == "__main__":
    unittest.main()
