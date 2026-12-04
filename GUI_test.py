import sys
import time
import random
from PyQt6.QtWidgets import (
    QApplication, QWidget, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QHBoxLayout
)
from PyQt6.QtGui import QFont
from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal

from PyQt6.QtGui import QFont, QPalette, QColor   # add QPalette, QColor to the existing import

def apply_light_theme(app):
    app.setStyle("Fusion")   # Fusion respects custom palettes on every platform
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, QColor("white"))
    p.setColor(QPalette.ColorRole.WindowText, QColor("black"))
    p.setColor(QPalette.ColorRole.Base, QColor("white"))        # entry backgrounds
    p.setColor(QPalette.ColorRole.Text, QColor("black"))        # entry text
    p.setColor(QPalette.ColorRole.Button, QColor("#f0f0f0"))
    p.setColor(QPalette.ColorRole.ButtonText, QColor("black"))
    app.setPalette(p)

# =====================================================================
# LAPTOP TEST VERSION - no gpiozero / board / smbus2 / mlx90614 needed.
#   Keyboard replaces the hardware:
#     Up / Down       -> up_button / down_button (move selection)
#     Left / Right    -> encoder counter-clockwise / clockwise
#     Enter / Space   -> encoder push button
#     Esc             -> quit
#   Sensor readings are simulated (the fake oven heats toward the target while
#   preheating/holding/cooking) instead of read from SPI/I2C.
# =====================================================================

# ------ ENCODER INCREMENTS (per detent) -------
TEMP_TGT_INCREMENT = 5      # F
TIMER_INCREMENT = 1         # Minutes
COIL_RATIO_INCREMENT = 5    # %
# ----------------------------------------------

# ------------- MAXIMUMS ---------------
MAX_TGT_TEMP = 900          # F
MAX_TIMER_AMT = 180         # Minutes
# --------------------------------------

# ------------- SENSOR CONFIG -------------
# MAX31856 chip-select pins (BCM GPIO numbers). All three amps share the SPI0 bus
# (SCLK=GPIO11, MISO=GPIO9, MOSI=GPIO10); only CS is unique per amp.
# Pins already used elsewhere: 16/20/21 (buttons), 5/6 (encoder), 19/26 (PWM/coil select),
# 2/3 (I2C), 7-11 (SPI0).
TC_CS_PINS = {
    "oven": 8,      # CE0   -> "Temperature Reading"
    "top": 25,      # Physical pin 22 -> "Top Coil Temp"
    "bottom": 24,   # Physical pin 18 -> "Bottom Coil Temp"
}
IR_I2C_ADDR = 0x5A              # Check with: i2cdetect -y 1
SENSOR_POLL_MS = 500            # Delay between sensor sweeps
# -----------------------------------------

# ------------- SELECTION STYLES -------------
ENTRY_STYLE = "QLineEdit { border: 2px solid #999999; border-radius: 4px; }"
ENTRY_STYLE_SELECTED = (
    "QLineEdit { border: 5px solid #2980b9; border-radius: 4px; background-color: #eaf4fc; }"
)
DISPLAY_STYLE = "QLineEdit { border: none; background: transparent; }"

# Coil relay indicator dots: 0 = off, 1 = selected (dim), 2 = powered (bright)
DOT_SIZE = 18
DOT_COLORS = {0: "#d0d3d4", 1: "#f5b7b1", 2: "#e74c3c"}
START_STYLE = (
    "QPushButton { color: white; background-color: #27ae60; border-radius: 8px; border: 5px solid #27ae60; }"
    "QPushButton:disabled { background-color: #7f8c8d; border: 5px solid #7f8c8d; }"
)
START_STYLE_SELECTED = (
    "QPushButton { color: white; background-color: #27ae60; border-radius: 8px; border: 5px solid #2980b9; }"
    "QPushButton:disabled { background-color: #7f8c8d; border: 5px solid #2980b9; }"
)
STOP_STYLE = (
    "QPushButton { color: white; background-color: #c0392b; border-radius: 10px; border: 5px solid #c0392b; }"
    "QPushButton:pressed { background-color: #922b21; }"
)
STOP_STYLE_SELECTED = (
    "QPushButton { color: white; background-color: #c0392b; border-radius: 10px; border: 5px solid #2980b9; }"
    "QPushButton:pressed { background-color: #922b21; }"
)
# --------------------------------------------

# ------------- PREHEAT -------------
PREHEAT_TOLERANCE_F = 5     # F - oven and stone readings this close to (or above) the target count as "at temperature"
PREHEAT_HOLD_S = 5          # s - oven AND stone must stay at temperature this long before PREHEAT turns into START
# -----------------------------------

# Preheat button (orange). Disabled = grayed out, same look as START while it is disabled
PREHEAT_STYLE = (
    "QPushButton { color: white; background-color: #e67e22; border-radius: 8px; border: 5px solid #e67e22; }"
    "QPushButton:disabled { background-color: #7f8c8d; border: 5px solid #7f8c8d; }"
)
PREHEAT_STYLE_SELECTED = (
    "QPushButton { color: white; background-color: #e67e22; border-radius: 8px; border: 5px solid #2980b9; }"
    "QPushButton:disabled { background-color: #7f8c8d; border: 5px solid #2980b9; }"
)

# Oven states
#   IDLE       - heat off, button says PREHEAT
#   PREHEATING - PID heating to target, button says "Preheating..." (disabled)
#   READY      - at temperature, PID holds the target, button says START
#   COOKING    - timer counting down, PID holds the target
STATE_IDLE, STATE_PREHEATING, STATE_READY, STATE_COOKING = range(4)

# Indexes into the selection order (see PizzaOvenGUI.build_ui)
SEL_TEMP, SEL_TIMER, SEL_COIL, SEL_START, SEL_STOP = range(5)


def c_to_f(c):
    return c * 9 / 5 + 32


class SensorWorker(QThread):
    """SIMULATED sensors for laptop testing. Same signal/dict format as the real one:
        {"oven": f, "top": f, "bottom": f, "stone": f}   (None = no reading)
    The GUI sets sim_heating / sim_target, so the fake oven heats toward the target while
    preheating/holding/cooking and cools toward room temp otherwise.
    The pizza stone reads None for the first few sweeps to test the "-- F" display.
    """
    sig_readings = pyqtSignal(dict)

    SIM_ROOM_F = 75.0
    SIM_HEAT_GAIN = 0.12        # fraction of the remaining gap closed per sweep while heating
    SIM_STONE_GAIN = 0.08       # the stone heats more slowly than the air, so it is what preheat waits on
    SIM_MAX_RISE = 25.0         # F per sweep, max
    SIM_COOL_GAIN = 0.02        # fraction of the gap to room temp lost per sweep while off

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = True
        self._vals = {"oven": 75.0, "top": 75.0, "bottom": 75.0, "stone": 75.0}
        self.sim_heating = False    # set by the GUI
        self.sim_target = 500       # set by the GUI

    def stop(self):
        self._running = False

    def _step(self):
        if self.sim_heating:
            goals = {"oven": self.sim_target, "top": self.sim_target + 40,
                     "bottom": self.sim_target + 40, "stone": self.sim_target}
        else:
            goals = {name: self.SIM_ROOM_F for name in self._vals}

        for name, goal in goals.items():
            gap = goal - self._vals[name]
            if self.sim_heating:
                gain = self.SIM_STONE_GAIN if name == "stone" else self.SIM_HEAT_GAIN
                delta = min(self.SIM_MAX_RISE, gap * gain) if gap > 0 else gap * self.SIM_COOL_GAIN
            else:
                delta = gap * self.SIM_COOL_GAIN
            self._vals[name] = max(60.0, min(900.0, self._vals[name] + delta + random.uniform(-1, 1)))

    def run(self):
        sweep = 0
        while self._running:
            self._step()
            data = dict(self._vals)
            if sweep < 4:
                data["stone"] = None
            sweep += 1
            self.sig_readings.emit(data)
            self.msleep(SENSOR_POLL_MS)


class PizzaOvenGUI(QWidget):
    # On the Pi, hardware callbacks fire on a background thread, so the real GUI routes
    # them through these signals. Kept here so the test file behaves identically.
    sig_up = pyqtSignal()
    sig_down = pyqtSignal()
    sig_select = pyqtSignal()
    sig_rotate = pyqtSignal(int)    # +1 = clockwise, -1 = counter-clockwise

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Pizza Oven Controls (LAPTOP TEST)")
        self.setFixedSize(500, 800)     # NOTE: Set the the size to the display size

        # Control Variable
        self.temp_target = 500          # F
        self.temp_reading = None        # F - oven TC (None until first reading)
        self.top_coil_temp = None       # F - top coil TC
        self.bottom_coil_temp = None    # F - bottom coil TC
        self.stone_temp = None          # F - IR sensor (pizza stone)
        self.timer_preset = 30          # Start with 30 minutes
        self.timer_remaining = self.timer_preset * 60  # seconds
        self.top_coil = 50              # Percentages
        self.bottom_coil = 50
        self.sel_index = 0              # Which item is currently highlighted
        self.state = STATE_IDLE         # Oven state (see STATE_* above)
        self.at_temp_since = None       # time.monotonic() when the oven first reached the target band

        # Initalize the timer
        self.countdown = QTimer(self)
        self.countdown.setInterval(1000)    # Seconds
        self.countdown.timeout.connect(self.tick)

        self.build_ui()
        self.setup_hardware()
        self.refresh()
        self.apply_state()      # Sets the main button + highlight

        # Start reading sensors
        self.sensor_worker = SensorWorker(self)
        self.sensor_worker.sig_readings.connect(self.on_sensor_readings)
        self.sensor_worker.start()

    # ---------- UI helpers ----------
    def make_label(self, text): # Used for the entry labels
        lbl = QLabel(text)      # Set the text immediately when initalizing a label
        lbl.setFont(QFont("Arial", 14, QFont.Weight.Bold))
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return lbl

    def make_entry(self):       # Uneditable Entries for displays
        entry = QLineEdit()
        entry.setReadOnly(True)
        entry.setFocusPolicy(Qt.FocusPolicy.NoFocus)    # Selection is driven by the hardware buttons
        entry.setAlignment(Qt.AlignmentFlag.AlignCenter)
        entry.setFont(QFont("Arial", 20))
        entry.setFixedHeight(50)
        entry.setStyleSheet(ENTRY_STYLE)
        return entry

    # Make each control section: label on top, entry below it. Returns (layout, entry).
    # If dot_attr is given, a relay indicator dot is placed left of the title and stored as self.<dot_attr>
    def make_control(self, title, dot_attr=None):
        box = QVBoxLayout()     # Create a box to put this all into
        box.setSpacing(6)
        if dot_attr is None:
            box.addWidget(self.make_label(title))
        else:
            header = QHBoxLayout()
            header.setSpacing(8)
            dot = QLabel()
            dot.setFixedSize(DOT_SIZE, DOT_SIZE)
            setattr(self, dot_attr, dot)
            self.set_dot(dot, 0)
            header.addStretch()
            header.addWidget(dot)
            header.addWidget(self.make_label(title))
            header.addStretch()
            box.addLayout(header)
        entry = self.make_entry()
        box.addWidget(entry)
        return box, entry

    # Same as make_control, but for non-selectable display-only values (no border)
    def make_display_control(self, title, dot_attr=None):
        box, entry = self.make_control(title, dot_attr)
        entry.setCursor(Qt.CursorShape.ArrowCursor)
        entry.setStyleSheet(DISPLAY_STYLE)
        return box, entry

    def build_ui(self):
        layout = QVBoxLayout()
        layout.setContentsMargins(25, 20, 25, 25)
        layout.setSpacing(18)

        # 1) Title - Placed at the top of the page, purely decrotive
        title = QLabel("PIZZA OVEN CONTROLS")
        title.setFont(QFont("Arial", 24, QFont.Weight.Bold))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        # 2) Temperature target - Allows user to modify the PID temperature target
        box, self.target_entry = self.make_control("Temperature Target")
        layout.addLayout(box)

        # 3) Temperature reading (oven TC) and pizza stone (IR) - not selectable, side by side
        row = QHBoxLayout()
        row.setSpacing(12)
        box, self.reading_entry = self.make_display_control("Temperature Reading")
        row.addLayout(box)
        box, self.stone_entry = self.make_display_control("Pizza Stone")
        row.addLayout(box)
        layout.addLayout(row)

        # 4) Timer - Allows user to modify how much time to cook pizza
        box, self.timer_entry = self.make_control("Timer")
        layout.addLayout(box)

        # 5) Coils (linked) - Only the top coil % is selectable; the bottom coil follows (100 - top)
        #    Each row: coil power % on the left, that coil's TC temperature on the right
        row = QHBoxLayout()
        row.setSpacing(12)
        box, self.top_entry = self.make_control("Top Coil %", dot_attr="top_dot")
        row.addLayout(box)
        box, self.top_temp_entry = self.make_display_control("Top Coil Temp")
        row.addLayout(box)
        layout.addLayout(row)

        row = QHBoxLayout()
        row.setSpacing(12)
        box, self.bottom_entry = self.make_display_control("Bottom Coil %", dot_attr="bottom_dot")
        row.addLayout(box)
        box, self.bottom_temp_entry = self.make_display_control("Bottom Coil Temp")
        row.addLayout(box)
        layout.addLayout(row)

        layout.addStretch()

        # Main button - PREHEAT -> "Preheating..." (grayed out) -> START. See apply_state()
        self.start_btn = QPushButton("PREHEAT")
        self.start_btn.setFont(QFont("Arial", 18, QFont.Weight.Bold))
        self.start_btn.setFixedHeight(60)
        self.start_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.start_btn.setStyleSheet(PREHEAT_STYLE)
        self.start_btn.clicked.connect(self.on_main_button)
        layout.addWidget(self.start_btn)

        # 6) Stop button - LARGE for safety
        self.stop_btn = QPushButton("STOP")
        self.stop_btn.setFont(QFont("Arial", 36, QFont.Weight.Bold))
        self.stop_btn.setFixedHeight(120)
        self.stop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stop_btn.setStyleSheet(STOP_STYLE)
        self.stop_btn.clicked.connect(self.stop_timer)      # Cuts off heating (heating_active -> False)
        layout.addWidget(self.stop_btn)

        self.setLayout(layout)

        # Selection order (matches the SEL_* indexes). Each entry: (object, normal style, selected style)
        self.selectables = [
            (self.target_entry, ENTRY_STYLE, ENTRY_STYLE_SELECTED),     # SEL_TEMP
            (self.timer_entry, ENTRY_STYLE, ENTRY_STYLE_SELECTED),      # SEL_TIMER
            (self.top_entry, ENTRY_STYLE, ENTRY_STYLE_SELECTED),        # SEL_COIL
            (self.start_btn, PREHEAT_STYLE, PREHEAT_STYLE_SELECTED),    # SEL_START (swapped by apply_state)
            (self.stop_btn, STOP_STYLE, STOP_STYLE_SELECTED),           # SEL_STOP
        ]

    # ---------- Hardware ----------
    def setup_hardware(self):
        # Signals -> GUI-thread handlers (same as the Pi version)
        self.sig_up.connect(self.select_previous)
        self.sig_down.connect(self.select_next)
        self.sig_select.connect(self.activate_selected)
        self.sig_rotate.connect(self.on_rotate)

    # Keyboard stands in for the buttons and rotary encoder
    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Up:
            self.sig_up.emit()
        elif key == Qt.Key.Key_Down:
            self.sig_down.emit()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.sig_select.emit()
        elif key == Qt.Key.Key_Right:
            self.sig_rotate.emit(1)
        elif key == Qt.Key.Key_Left:
            self.sig_rotate.emit(-1)
        elif key == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def on_sensor_readings(self, data):
        # Runs on the GUI thread (signal from SensorWorker)
        self.temp_reading = data.get("oven")
        self.top_coil_temp = data.get("top")
        self.bottom_coil_temp = data.get("bottom")
        self.stone_temp = data.get("stone")
        self.check_preheat()
        self.sim_indicators()
        self.sensor_worker.sim_target = self.temp_target
        self.sensor_worker.sim_heating = self.heating_active
        self.refresh()

    # LAPTOP ONLY: steps through a fake PWM sequence each sensor sweep while heating
    SIM_DOT_SEQUENCE = [(0, 1), (0, 2), (0, 2), (0, 0), (0, 0), (1, 0), (2, 0), (2, 0), (0, 0), (0, 0)]

    def sim_indicators(self):
        if not self.heating_active:
            self._sim_dot_i = 0
            self.set_coil_indicators(0, 0)
            return
        i = getattr(self, "_sim_dot_i", 0)
        self.set_coil_indicators(*self.SIM_DOT_SEQUENCE[i % len(self.SIM_DOT_SEQUENCE)])
        self._sim_dot_i = i + 1

    def closeEvent(self, event):
        self.sensor_worker.stop()
        self.sensor_worker.wait(2000)
        super().closeEvent(event)

    # ---------- Selection ----------
    def select_previous(self):
        # "Up" moves toward the top of the screen; wraps to the last item
        if self.sel_index > 0:
            self.sel_index -= 1
            self.update_selection()
        else:
            self.sel_index = len(self.selectables) - 1
            self.update_selection()

    def select_next(self):
        # "Down" moves toward the bottom of the screen; wraps to the first item
        if self.sel_index < len(self.selectables) - 1:
            self.sel_index += 1
            self.update_selection()
        else:
            self.sel_index = 0
            self.update_selection()

    def update_selection(self):
        for i, (widget, normal, selected) in enumerate(self.selectables):
            widget.setStyleSheet(selected if i == self.sel_index else normal)

    def on_rotate(self, direction):
        # Turning the encoder adjusts whichever entry is highlighted
        if self.sel_index == SEL_TEMP:
            self.change_temp_target(direction * TEMP_TGT_INCREMENT)
        elif self.sel_index == SEL_TIMER:
            self.change_timer(direction * TIMER_INCREMENT)
        elif self.sel_index == SEL_COIL:
            self.change_coils(direction * COIL_RATIO_INCREMENT)
        # START / STOP highlighted: rotation does nothing

    def activate_selected(self):
        # Pressing the encoder only does something when PREHEAT/START or STOP is highlighted
        if self.sel_index == SEL_START:
            self.on_main_button()
        elif self.sel_index == SEL_STOP:
            self.stop_timer()

    # ---------- Relay indicators ----------
    @staticmethod
    def set_dot(dot, state):
        dot.setStyleSheet(
            f"background-color: {DOT_COLORS.get(state, DOT_COLORS[0])};"
            f"border: 2px solid #7f8c8d; border-radius: {DOT_SIZE // 2}px;"
        )

    def set_coil_indicators(self, top_state, bottom_state):
        # Slot for PWMWorker.sig_state (runs on the GUI thread). 0 = off, 1 = selected, 2 = powered
        self.set_dot(self.top_dot, top_state)
        self.set_dot(self.bottom_dot, bottom_state)

    # Format a temperature (F) for display; "--" if there's no valid reading yet
    @staticmethod
    def fmt_temp(value):
        return "-- °F" if value is None else f"{value:.0f} °F"

    # Refresh all labels with updated info when necessary
    def refresh(self):
        self.target_entry.setText(f"{self.temp_target} °F")
        self.reading_entry.setText(self.fmt_temp(self.temp_reading))
        self.stone_entry.setText(self.fmt_temp(self.stone_temp))
        mins, secs = divmod(self.timer_remaining, 60)
        self.timer_entry.setText(f"{mins:02d}:{secs:02d}")
        self.top_entry.setText(f"{self.top_coil}%")
        self.bottom_entry.setText(f"{self.bottom_coil}%")
        self.top_temp_entry.setText(self.fmt_temp(self.top_coil_temp))
        self.bottom_temp_entry.setText(self.fmt_temp(self.bottom_coil_temp))

    # ---------- Logic ----------
    def change_temp_target(self, delta):
        # Target temperature must be between 0 and MAX_TGT_TEMP
        self.temp_target = max(0, min(MAX_TGT_TEMP, self.temp_target + delta))
        self.refresh()

    def change_timer(self, delta):
        if self.countdown.isActive():
            return
        # Timer Count must be between 0 and MAX_TIMER_AMT
        self.timer_preset = max(0, min(MAX_TIMER_AMT, self.timer_preset + delta))
        self.timer_remaining = self.timer_preset * 60
        self.refresh()

    def change_coils(self, delta_top):
        new_top = self.top_coil + delta_top
        # Ensure the coil percentages still equal 100%
        if 0 <= new_top <= 100:
            self.top_coil = new_top
            self.bottom_coil = 100 - new_top
        self.refresh()

    # ---------- Oven state ----------
    @property
    def heating_active(self):
        # True whenever the PID/PWM is allowed to heat (preheating, holding, or cooking)
        return self.state in (STATE_PREHEATING, STATE_READY, STATE_COOKING)

    def apply_state(self):
        # Sets the main button's label / style / enabled state to match self.state
        if self.state == STATE_IDLE:
            text, normal, selected, enabled = "PREHEAT", PREHEAT_STYLE, PREHEAT_STYLE_SELECTED, True
        elif self.state == STATE_PREHEATING:
            text, normal, selected, enabled = "Preheating...", PREHEAT_STYLE, PREHEAT_STYLE_SELECTED, False
        elif self.state == STATE_READY:
            text, normal, selected, enabled = "START", START_STYLE, START_STYLE_SELECTED, True
        else:   # STATE_COOKING
            text, normal, selected, enabled = "START", START_STYLE, START_STYLE_SELECTED, False
        self.start_btn.setText(text)
        self.start_btn.setEnabled(enabled)
        self.selectables[SEL_START] = (self.start_btn, normal, selected)
        self.update_selection()

    def on_main_button(self):
        # The one button does PREHEAT or START depending on the state
        if self.state == STATE_IDLE:
            self.start_preheat()
        elif self.state == STATE_READY:
            self.start_timer()
        # PREHEATING / COOKING: ignored (button is disabled)

    def start_preheat(self):
        self.at_temp_since = None
        self.state = STATE_PREHEATING
        self.apply_state()

    def check_preheat(self):
        # Called with every new sensor sweep. Preheat is done once BOTH the oven (air) reading
        # and the pizza stone reading have been at/above (target - PREHEAT_TOLERANCE_F)
        # for PREHEAT_HOLD_S seconds in a row. A missing reading (None) counts as "not there yet".
        if self.state != STATE_PREHEATING:
            return
        floor = self.temp_target - PREHEAT_TOLERANCE_F
        oven_ok = self.temp_reading is not None and self.temp_reading >= floor
        stone_ok = self.stone_temp is not None and self.stone_temp >= floor
        if oven_ok and stone_ok:
            now = time.monotonic()
            if self.at_temp_since is None:
                self.at_temp_since = now
            elif now - self.at_temp_since >= PREHEAT_HOLD_S:
                self.state = STATE_READY
                self.apply_state()
        else:
            self.at_temp_since = None       # either sensor dropped out of the band (or bad reading): restart the hold

    # ---------- Logic ----------
    def change_temp_target(self, delta):
        # Target temperature must be between 0 and MAX_TGT_TEMP
        self.temp_target = max(0, min(MAX_TGT_TEMP, self.temp_target + delta))
        self.refresh()

    def change_timer(self, delta):
        if self.countdown.isActive():
            return
        # Timer Count must be between 0 and MAX_TIMER_AMT
        self.timer_preset = max(0, min(MAX_TIMER_AMT, self.timer_preset + delta))
        self.timer_remaining = self.timer_preset * 60
        self.refresh()

    def change_coils(self, delta_top):
        new_top = self.top_coil + delta_top
        # Ensure the coil percentages still equal 100%
        if 0 <= new_top <= 100:
            self.top_coil = new_top
            self.bottom_coil = 100 - new_top
        self.refresh()

    def start_timer(self):
        # Only allowed once preheating has finished, with a non-zero timer that is not already running
        if self.state == STATE_READY and self.timer_remaining > 0 and not self.countdown.isActive():
            self.state = STATE_COOKING
            self.countdown.start()
            self.apply_state()

    def stop_timer(self):
        # Cuts heat (main.py sees heating_active go False), resets the timer, and goes back to PREHEAT
        self.countdown.stop()
        self.state = STATE_IDLE
        self.at_temp_since = None
        self.timer_remaining = self.timer_preset * 60   # Reset the timer to its set amt
        self.apply_state()
        self.refresh()

    def tick(self):
        self.timer_remaining -= 1
        if self.timer_remaining <= 0:
            self.timer_remaining = 0
            self.stop_timer()       # Timer finished: cut heat, back to PREHEAT
        self.refresh()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = PizzaOvenGUI()
    apply_light_theme(app)
    window.show()          # Windowed for laptop testing
    sys.exit(app.exec())