import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.units import ConversionError, convert, sum_compatible  # noqa: E402


class UnitTests(unittest.TestCase):
    def test_compatible_kitchen_units_add(self):
        total, unit = sum_compatible([(1, "tbsp"), (0.25, "cup")])
        self.assertEqual(unit, "cup")
        self.assertAlmostEqual(total, 0.3125)
        total, unit = sum_compatible([(8, "oz"), (1, "lb")])
        self.assertEqual(unit, "lb")
        self.assertAlmostEqual(total, 1.5)
        total, unit = sum_compatible([(500, "g"), (0.5, "kg")])
        self.assertEqual((total, unit), (1000, "g"))

    def test_mixed_dimensions_and_different_counts_do_not_add(self):
        with self.assertRaises(ConversionError):
            sum_compatible([(1, "cup"), (100, "g")])
        with self.assertRaises(ConversionError):
            sum_compatible([(1, "can"), (2, "clove")])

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
