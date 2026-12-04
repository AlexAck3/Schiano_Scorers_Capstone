import threading
import time

from PyQt6.QtCore import QThread, pyqtSignal
from gpiozero import DigitalOutputDevice


class PWMWorker(QThread):
    """Slow (burst-style) PWM on a background thread.

    One period looks like this (same scheme as sensors.py Run_PWM):
        bottom coil ON  -> OFF (half of off time) -> top coil ON -> OFF (half of off time)
    Total ON time = period * duty, split between the coils by the GUI's top/bottom %.

    duty / coil split are latched at the start of each period, so a change takes effect
    on the next period. Disabling heat is NOT latched: outputs go low within ~50 ms.
    """

    # How often (seconds) the wait loop wakes up to check whether heat was disabled
    # or the thread is quitting. This is the worst-case shutdown latency (~50 ms).
    POLL_S = 0.05

    # Delay between selecting a coil and applying power. Lets the select relay settle
    # so power is never switched onto a moving contact. Also gives the GUI's "selected"
    # (dim) light a visible moment before it goes "powered" (bright). Set to 0 to disable.
    RELAY_SETTLE_S = 0.1

    # Emitted whenever a coil's state changes: (top_state, bottom_state)
    #   0 = off, 1 = selected (select relay on, no power), 2 = powered (selected AND PWM on)
    sig_state = pyqtSignal(int, int)

    def __init__(self, period, max_duty, pwm_pin, top_coil_pin, bot_coil_pin, parent=None):
        super().__init__(parent)

        # --- Configuration (fixed after construction) ---
        self.period = period        # Length of one full PWM cycle, in seconds
        self.max_duty = max_duty    # Duty cap in %, so a PID output of 1.0 never exceeds this
        self.pwm_pin = pwm_pin      # GPIO that switches the main power on/off
        self.top_pin = top_coil_pin # GPIO that selects the top coil
        self.bot_pin = bot_coil_pin # GPIO that selects the bottom coil

        # --- Shared state between the GUI thread and this worker thread ---
        # The lock keeps duty and the coil split consistent: the worker reads both
        # together, so a GUI write can't land between the two reads.
        self._lock = threading.Lock()
        self._duty = 0.0                    # %, current requested duty (already capped by max_duty)
        self._top_pct = 50                  # % of the ON time given to the top coil

        # An Event is thread-safe by itself, so it needs no lock. Set = heating allowed.
        # It is deliberately separate from the latched values so disabling is immediate.
        self._heat_on = threading.Event()
        self._running = True                # Cleared by shutdown() to end the run() loop

    # ---------- called from the GUI thread ----------
    def update_from_pid(self, power):
        """power: PID output, 0.0 - 1.0. 1.0 maps to max_duty."""
        # Clamp first: a PID can overshoot its range, and we must never exceed max_duty
        power = max(0.0, min(1.0, power))
        with self._lock:
            # Scale the normalized power into a duty percentage
            self._duty = power * self.max_duty

    def set_coil_split(self, top_pct):
        # Clamp to 0-100 so a bad GUI value can't produce negative on-times
        with self._lock:
            self._top_pct = max(0, min(100, top_pct))

    def enable(self):
        # Allow the worker loop to start (or resume) heating
        self._heat_on.set()

    def disable(self):
        # Stop heating; the worker notices within POLL_S and turns everything off
        self._heat_on.clear()

    def shutdown(self):
        # Order matters: tell the loop to exit and drop heat so any in-progress
        # wait() returns immediately, then block until the thread has finished.
        self._running = False
        self._heat_on.clear()
        self.wait(2000)  # QThread.wait: up to 2 s (ms) for run() to return

    # ---------- background thread ----------
    def run(self):
        # Create the GPIO devices inside the worker thread so it owns them for its
        # whole life. All start LOW so nothing energizes at startup.
        pwm = DigitalOutputDevice(self.pwm_pin, initial_value=False)
        top = DigitalOutputDevice(self.top_pin, initial_value=False)
        bot = DigitalOutputDevice(self.bot_pin, initial_value=False)

        last_state = [None]     # list so the nested functions can modify it

        def report():
            # Derive the state from the actual pin values and tell the GUI, but only on change
            def state(sel):
                if not sel.value:
                    return 0
                return 2 if pwm.value else 1
            current = (state(top), state(bot))
            if current != last_state[0]:
                last_state[0] = current
                self.sig_state.emit(*current)

        def all_off():
            # PWM first, so the select lines never change while power is applied
            # (switching a coil select under load could arc or stress the relays).
            pwm.off()
            top.off()
            bot.off()
            report()

        def wait(seconds):
            """Sleep, but bail out early (False) if heat is disabled or we're quitting."""
            # Use a monotonic clock so system clock changes can't stretch or shorten the wait
            end = time.monotonic() + seconds
            # Sleep in short slices rather than one long sleep, so a disable()
            # or shutdown() is noticed within POLL_S instead of at the end of the wait
            while self._running and self._heat_on.is_set():
                remaining = end - time.monotonic()
                if remaining <= 0:
                    return True  # Full duration elapsed normally
                time.sleep(min(remaining, self.POLL_S))
            return False  # Interrupted: heat disabled or thread quitting

        # Construction prevents two coils from being on at once
        # (each pulse selects exactly one coil and always ends with all_off())
        def pulse(select, seconds):
            if seconds <= 0:
                return True  # Nothing to do (e.g. 0% duty or 0% split); not an interruption
            # Select the coil BEFORE applying power, matching all_off()'s reverse order
            select.on()         # Turn on the selected coil
            report()            # GUI: this coil's light goes dim (selected)
            if not wait(self.RELAY_SETTLE_S):   # Let the select relay settle
                all_off()
                return False
            pwm.on()            # Turn on the main's power
            report()            # GUI: this coil's light goes bright (powered)
            ok = wait(seconds)  # Hold for the requested time (or until interrupted)
            all_off()           # After the provided amount of seconds, kill all power and coils
            return ok           # False tells the caller to abandon the rest of the period

        try:
            while self._running:
                # Heating disabled: hold everything off and idle. Re-checking every
                # 50 ms keeps the loop responsive without spinning the CPU.
                if not self._heat_on.is_set():
                    all_off()
                    self.msleep(50)
                    continue

                # Latch duty and coil split once per period. Reading both under
                # the lock gives a consistent snapshot, and later GUI changes
                # only take effect on the next period.
                with self._lock:
                    duty, top_pct = self._duty, self._top_pct

                # Break the period into its time slices
                on_time = self.period * duty / 100      # Total time power is applied
                off_time = self.period - on_time        # Remaining time, spent idle
                top_time = on_time * top_pct / 100      # Share for the top coil
                bot_time = on_time - top_time           # The rest goes to the bottom coil

                # Sequence: bottom ON -> idle -> top ON -> idle. Splitting the off time
                # in half and putting an idle gap between the pulses spreads the heat
                # more evenly across the period. If any step is interrupted
                # (returns False), `continue` restarts the loop, which re-checks the
                # heat flag and goes straight to the all-off idle branch.
                if not pulse(bot, bot_time):
                    continue
                if not wait(off_time / 2):
                    continue
                if not pulse(top, top_time):
                    continue
                wait(off_time / 2)
        finally:
            # Always runs, even if an exception escapes the loop: leave the hardware
            # in a safe (off) state and release the GPIO pins.
            all_off()
            pwm.close()
            top.close()
            bot.close()