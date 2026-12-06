"""Tests for OvenCSVLogger. Run with: python test_oven_csv_logger.py"""

import csv
import tempfile
import unittest
from pathlib import Path

from oven_csv_logger import OvenCSVLogger


class TestOvenCSVLogger(unittest.TestCase):
    def test_writes_samples_and_creates_distinct_run_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            first_logger = OvenCSVLogger(output_dir=temp_dir)
            first_path = first_logger.path
            first_logger.log_sample(
                target_f=500,
                oven_air_f=420.5,
                top_coil_f=700,
                bottom_coil_f=680,
                stone_f=475.2,
                power_command_fraction=0.8,
                top_bias_percent=60,
                heating_active=True,
                max_duty_cycle_percent=85,
            )
            first_logger.log_sample(
                target_f=500,
                oven_air_f=None,
                top_coil_f=710,
                bottom_coil_f=690,
                stone_f=480,
                power_command_fraction=0,
                top_bias_percent=50,
                heating_active=False,
            )
            # Confirm rows are flushed while the logger is still open.
            with first_path.open(newline="", encoding="utf-8") as csv_file:
                self.assertEqual(len(list(csv.DictReader(csv_file))), 2)
            first_logger.close()

            second_logger = OvenCSVLogger(output_dir=temp_dir)
            second_path = second_logger.path
            second_logger.close()

            self.assertNotEqual(first_path, second_path)
            self.assertTrue(first_path.exists())
            self.assertTrue(second_path.exists())

            with first_path.open(newline="", encoding="utf-8") as csv_file:
                reader = csv.DictReader(csv_file)
                rows = list(reader)
                self.assertEqual(reader.fieldnames, OvenCSVLogger.COLUMNS)

            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["target_F"], "500")
            self.assertEqual(rows[0]["oven_air_F"], "420.5")
            self.assertEqual(rows[0]["stone_F"], "475.2")
            self.assertEqual(rows[0]["power_command_fraction"], "0.8")
            self.assertEqual(rows[0]["max_duty_cycle_percent"], "85.0")
            self.assertEqual(rows[0]["effective_power_fraction"], "0.68")
            self.assertAlmostEqual(
                float(rows[0]["top_power_command_fraction"]), 0.408
            )
            self.assertAlmostEqual(
                float(rows[0]["bottom_power_command_fraction"]), 0.272
            )
            self.assertEqual(rows[0]["heating_active"], "True")
            self.assertEqual(rows[1]["oven_air_F"], "")
            self.assertEqual(rows[1]["heating_active"], "False")

            # The logger flushes each sample, so rows are available before close.
            self.assertGreaterEqual(float(rows[0]["elapsed_s"]), 0.0)
            self.assertTrue(rows[0]["timestamp"])


if __name__ == "__main__":
    unittest.main(verbosity=2)