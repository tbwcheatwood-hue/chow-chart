import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.units import ConversionError, convert  # noqa: E402


class UnitTests(unittest.TestCase):
    def test_weight_and_volume_stay_in_family(self):
        self.assertAlmostEqual(convert(1, "kg", "g"), 1000)
        self.assertAlmostEqual(convert(1, "cup", "ml"), 240)
        self.assertAlmostEqual(convert(1, "tbsp", "ml"), 15)

    def test_cups_do_not_become_grams_without_a_reviewed_density(self):
        with self.assertRaises(ConversionError):
            convert(2, "cup", "g", {"id": "spinach", "name": "spinach"})

    def test_reviewed_density_is_explicit(self):
        oil = {"grams_per_ml": 0.91}
        self.assertAlmostEqual(convert(10, "ml", "g", oil), 9.1)

    def test_a_can_is_not_grams_unless_the_package_is_known(self):
        with self.assertRaises(ConversionError):
            convert(1, "can", "g", {"name": "chickpeas"})
        packed = {"packages": {"can": 400}}
        self.assertAlmostEqual(convert(1, "can", "g", packed), 400)

    def test_each_does_not_match_clove(self):
        with self.assertRaises(ConversionError):
            convert(2, "clove", "each", {"name": "garlic"})


if __name__ == "__main__":
    unittest.main()
