import threading
import time

from PyQt6.QtCore import QThread, pyqtSignal
from gpiozero import DigitalOutputDevice


class PWMWorker(QThread):
    """Slow (burst-style) PWM on a background thread.

    Relay inputs are active-low: GPIO LOW energizes a relay; GPIO HIGH releases it.
    A cycle runs bottom coil, idle, top coil, idle. Total energized time is
    period * duty, split by the GUI's top/bottom percentage.

    Duty and coil split are latched at the start of each cycle. Disabling heat
    interrupts waits and releases all relays within about POLL_S. The relay
    settle delay is additional to the nominal cycle timing, so cycles with one
    or two active coil pulses run longer than `period` by that delay.
    """

    POLL_S = 0.05
    RELAY_SETTLE_S = 0.1

    # (top_state, bottom_state): 0 = off, 1 = selected, 2 = powered
    sig_state = pyqtSignal(int, int)

    def __init__(self, period, max_duty, pwm_pin, top_coil_pin, bot_coil_pin, parent=None):
        super().__init__(parent)

        self.period = period
        self.max_duty = max_duty
        self.pwm_pin = pwm_pin
        self.top_pin = top_coil_pin
        self.bot_pin = bot_coil_pin

        self._lock = threading.Lock()
        self._duty = 0.0
        self._top_pct = 50

        self._heat_on = threading.Event()
        self._running = True

    def update_from_pid(self, power):
        """Set normalized PID power (0.0–1.0), scaled by max_duty (%)."""
        power = max(0.0, min(1.0, power))
        with self._lock:
            self._duty = power * self.max_duty

    def set_coil_split(self, top_pct):
        """Set the percentage of energized time assigned to the top coil."""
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

    def run(self):
        # Active-low relay inputs: initialize HIGH so startup leaves relays off.
        pwm = DigitalOutputDevice(self.pwm_pin, initial_value=True)
        top = DigitalOutputDevice(self.top_pin, initial_value=True)
        bot = DigitalOutputDevice(self.bot_pin, initial_value=True)

        last_state = [None]

        def report():
            # LOW means selected/powered because these relay inputs are active-low.
            def state(select):
                if select.value:  # HIGH: select relay released
                    return 0
                return 2 if not pwm.value else 1  # LOW PWM means power relay energized

            current = (state(top), state(bot))
            if current != last_state[0]:
                last_state[0] = current
                self.sig_state.emit(*current)

        def all_off():
            # Release power first, then both coil-select relays (HIGH = off).
            pwm.on()
            top.on()
            bot.on()
            report()

        def wait(seconds):
            """Wait for seconds; return False if heating is disabled or quitting."""
            end = time.monotonic() + seconds
            while self._running and self._heat_on.is_set():
                remaining = end - time.monotonic()
                if remaining <= 0:
                    return True
                time.sleep(min(remaining, self.POLL_S))
            return False

        def pulse(select, seconds):
            if seconds <= 0:
                return True

            # LOW energizes the selected coil relay; select before applying power.
            select.off()
            report()
            if not wait(self.RELAY_SETTLE_S):
                all_off()
                return False

            # LOW energizes the main power relay.
            pwm.off()
            report()
            ok = wait(seconds)
            all_off()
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
