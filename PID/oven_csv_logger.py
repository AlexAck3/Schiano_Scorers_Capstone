"""Write timestamped pizza-oven sensor readings to one CSV file per run."""

import csv
from datetime import datetime
from pathlib import Path
import time


class OvenCSVLogger:
    """Append oven readings to a uniquely named CSV file.

    The file is created in the current working directory by default. A row is
    flushed after each sample so recent data is retained if the app exits
    unexpectedly.
    """

    COLUMNS = [
        "timestamp",
        "elapsed_s",
        "target_F",
        "oven_air_F",
        "top_coil_F",
        "bottom_coil_F",
        "stone_F",
        "power_command_fraction",
        "max_duty_cycle_percent",
        "effective_power_fraction",
        "top_bias_percent",
        "top_power_command_fraction",
        "bottom_power_command_fraction",
        "heating_active",
    ]

    def __init__(self, output_dir=".", prefix="oven_run"):
        """Create a new CSV file for this run.

        Args:
            output_dir (str | Path): Directory where the CSV will be created.
            prefix (str): Filename prefix for the run.
        """
        directory = Path(output_dir)
        directory.mkdir(parents=True, exist_ok=True)
        run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.path = directory / f"{prefix}_{run_stamp}.csv"
        self._start_monotonic = time.monotonic()
        self._file = self.path.open("x", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._file, fieldnames=self.COLUMNS)
        self._writer.writeheader()
        self._file.flush()

    def log_sample(
        self,
        *,
        target_f,
        oven_air_f,
        top_coil_f,
        bottom_coil_f,
        stone_f,
        power_command_fraction,
        top_bias_percent,
        heating_active,
        max_duty_cycle_percent=100.0,
    ):
        """Write one timestamped sensor and command sample.

        Missing sensor values may be passed as None and are written as empty
        CSV fields. The raw PID request is recorded separately from the
        effective power after applying the PWM maximum duty cycle.
        """
        power = float(power_command_fraction or 0.0)
        # Match PWMWorker.update_from_pid(), which clamps normalized PID power.
        bounded_power = max(0.0, min(1.0, power))
        max_duty = float(max_duty_cycle_percent)
        effective_power = bounded_power * max_duty / 100.0
        # Match PWMWorker.set_coil_split(), which clamps the top percentage.
        bias = max(0.0, min(100.0, float(top_bias_percent or 0.0)))
        top_fraction = effective_power * bias / 100.0
        bottom_fraction = effective_power * (100.0 - bias) / 100.0

        self._writer.writerow({
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            "elapsed_s": f"{time.monotonic() - self._start_monotonic:.3f}",
            "target_F": target_f,
            "oven_air_F": oven_air_f,
            "top_coil_F": top_coil_f,
            "bottom_coil_F": bottom_coil_f,
            "stone_F": stone_f,
            "power_command_fraction": power,
            "max_duty_cycle_percent": max_duty,
            "effective_power_fraction": effective_power,
            "top_bias_percent": bias,
            "top_power_command_fraction": top_fraction,
            "bottom_power_command_fraction": bottom_fraction,
            "heating_active": bool(heating_active),
        })
        self._file.flush()

    def close(self):
        """Flush and close the CSV file; safe to call more than once."""
        if not self._file.closed:
            self._file.flush()
            self._file.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()