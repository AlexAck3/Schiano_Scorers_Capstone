import threading
import time

from PyQt6.QtCore import QThread
from gpiozero import DigitalOutputDevice

class PWMWorker(QThread):
    """Slow (burst-style) PWM on a background thread.

    One period looks like this (same scheme as sensors.py Run_PWM):
        bottom coil ON  -> OFF (half of off time) -> top coil ON -> OFF (half of off time)
    Total ON time = period * duty, split between the coils by the GUI's top/bottom %.

    duty / coil split are latched at the start of each period, so a change takes effect
    on the next period. Disabling heat is NOT latched: outputs go low within ~50 ms.
    """
    POLL_S = 0.05

    def __init__(self, period, max_duty, pwm_pin, top_coil_pin, bot_coil_pin, parent=None):
        super().__init__(parent)
        self.period = period
        self.max_duty = max_duty
        self.pwm_pin = pwm_pin
        self.top_pin = top_coil_pin
        self.bot_pin = bot_coil_pin
        self._lock = threading.Lock()
        self._duty = 0.0                    # %
        self._top_pct = 50                  # % of the ON time given to the top coil
        self._heat_on = threading.Event()   # set = heating allowed
        self._running = True

    # ---------- called from the GUI thread ----------
    def update_from_pid(self, power):
        """power: PID output, 0.0 - 1.0. 1.0 maps to max_duty."""
        power = max(0.0, min(1.0, power))
        with self._lock:
            self._duty = power * self.max_duty

    def set_coil_split(self, top_pct):
        with self._lock:
            self._top_pct = max(0, min(100, top_pct))

    def enable(self):
        self._heat_on.set()

    def disable(self):
        self._heat_on.clear()

    def shutdown(self):
        self._running = False
        self._heat_on.clear()
        self.wait(2000)

    # ---------- background thread ----------
    def run(self):
        pwm = DigitalOutputDevice(self.pwm_pin, initial_value=False)
        top = DigitalOutputDevice(self.top_pin, initial_value=False)
        bot = DigitalOutputDevice(self.bot_pin, initial_value=False)

        def all_off():
            # PWM first, so the select lines never change while power is applied
            pwm.off()
            top.off()
            bot.off()

        def wait(seconds):
            """Sleep, but bail out early (False) if heat is disabled or we're quitting."""
            end = time.monotonic() + seconds
            while self._running and self._heat_on.is_set():
                remaining = end - time.monotonic()
                if remaining <= 0:
                    return True
                time.sleep(min(remaining, self.POLL_S))
            return False

        # Construction prevents two coils from being on at once
        def pulse(select, seconds):
            if seconds <= 0:
                return True
            select.on()         # Turn on the selected coil
            pwm.on()            # Turn on the main's power
            ok = wait(seconds)
            all_off()           # After the provided amount of seconds, kill all power and coils
            return ok

        try:
            while self._running:
                if not self._heat_on.is_set():
                    all_off()
                    self.msleep(50)
                    continue

                with self._lock:
                    duty, top_pct = self._duty, self._top_pct

                on_time = self.period * duty / 100
                off_time = self.period - on_time
                top_time = on_time * top_pct / 100
                bot_time = on_time - top_time

                if not pulse(bot, bot_time):
                    continue
                if not wait(off_time / 2):
                    continue
                if not pulse(top, top_time):
                    continue
                wait(off_time / 2)
        finally:
            all_off()
            pwm.close()
            top.close()
            bot.close()
