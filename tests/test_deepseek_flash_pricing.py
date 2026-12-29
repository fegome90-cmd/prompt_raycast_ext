"""Offline regression tests for Flash alias peak cost estimates."""
import unittest

from hemdov.domain.metrics.evaluators import calculate_cost

FLASH_ALIASES = ("deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp")


class DeepSeekFlashPricingTests(unittest.TestCase):
    def test_flash_aliases_share_current_peak_nonzero_estimate(self):
        for model in FLASH_ALIASES:
            with self.subTest(model=model):
                self.assertAlmostEqual(calculate_cost("deepseek", model, 1000, 1000), 0.0015)

    def test_flash_aliases_same_cache_and_reasoning_estimate(self):
        for model in FLASH_ALIASES:
            with self.subTest(model=model):
                self.assertAlmostEqual(
                    calculate_cost("deepseek", model, 1000, 500, 600, 400, 100),
                    0.0000036 + 0.00012 + 0.00072,
                )

    def test_unrelated_and_unknown_pricing_unchanged(self):
        self.assertAlmostEqual(calculate_cost("deepseek", "deepseek-chat", 1000, 1000), 0.00042)
        self.assertAlmostEqual(calculate_cost("deepseek", "deepseek-v4-pro", 1000, 1000), 0.001305)
        self.assertEqual(calculate_cost("deepseek", "unknown-testing-model", 1000, 1000), 0.0)


if __name__ == "__main__":
    unittest.main()
