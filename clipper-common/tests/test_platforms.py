import unittest

from common.platforms import INSTAGRAM, YOUTUBE, normalize_platforms


class PlatformTests(unittest.TestCase):
    def test_normalize_requires_a_valid_assignment(self):
        self.assertEqual([INSTAGRAM, YOUTUBE], normalize_platforms(["youtube", "instagram"]))
        for value in (None, [], ["unknown"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_platforms(value)


if __name__ == "__main__":
    unittest.main()
