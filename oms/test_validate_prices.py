import unittest
from unittest.mock import patch

import validate_prices as validation


class PriceValidationTest(unittest.TestCase):
    def test_monthly_refits_purge_unfinished_outcomes_and_skip_gaps(self):
        days = validation.calendar(20454, 20560)
        prices = {str(i): {d: 100 + (-1)**i * j for j, d in enumerate(days)}
                  for i in range(10)}
        missing = days[40]
        del prices["0"][missing]
        months = set()

        def predict(train, batch):
            day = batch[0]["day"]
            self.assertLess(max(r["exit"] for r in train), day)
            months.add(validation.iso(day)[:7])
            for row in batch:
                if row["s"] == "0":
                    self.assertFalse(day <= missing <= row["exit"])
                self.assertEqual(row["x"][3:], [0, 0])
                row["p"] = [0] * 6

        with patch.object(validation, "fit", side_effect=lambda train: train) as fit, \
             patch.object(validation, "predict", side_effect=predict):
            report = validation.walk(prices, days, 5)
        self.assertGreater(len(months), 1)
        self.assertEqual(fit.call_count, len(months))
        self.assertLess(report["models"]["Momentum"]["n"], report["dates"] * 10)
