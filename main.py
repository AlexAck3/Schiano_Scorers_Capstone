import sys
import time

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from gui import *
from PWM import *

from PID.oven import PID, plot_response, evaluate_response
from PID.oven_csv_logger import OvenCSVLogger
import random
import matplotlib.pyplot as plt

# ------------------ PWM CONFIG ------------------
PWM_PERIOD = 60          # s  - length of one full PWM cycle (change me)
MAX_DUTY_CYCLE = 85         # %  - duty cycle reached when the PID asks for 100% power

PWM_PIN = 4                # GPIO4 - power output
TOP_COIL_SELECT_PIN = 13    # GPIO13 - top coil select
BOTTOM_COIL_SELECT_PIN = 18 # GPIO18 - bottom coil select

PID_INTERVAL_MS = 1000      # How often the PID runs
SAFETY_CHECK_MS = 100       # How often we make sure heat is cut after STOP / timer end
# ------------------------------------------------


app = QApplication(sys.argv)
window = PizzaOvenGUI()

# Set up PID system
pid = PID(kp=0.01, ki=0, kd=0.05)
dt = PID_INTERVAL_MS / 1000

# Set up PWM
pwm = PWMWorker(PWM_PERIOD, MAX_DUTY_CYCLE, PWM_PIN, TOP_COIL_SELECT_PIN, BOTTOM_COIL_SELECT_PIN)
pwm.sig_state.connect(window.set_coil_indicators)   # relay indicator dots in the GUI
pwm.start()
app.aboutToQuit.connect(pwm.shutdown)

# Set up the logging file
csv_logger = OvenCSVLogger(output_dir="oven_logs")
app.aboutToQuit.connect(csv_logger.close)
last_pid_print_time = time.time()
top_bias = 50                      # top bias is the percentage to the top coil

#------------------ PID Config -------------------
PID_PRINT_INTERVAL = 5.0            # interval in seconds to print PID related information
PID_PRINT_ENABLE = False             # boolean value for whether the PID loop prints updates
#-------------------------------------------------


# PID update function
def update_pid():
    """
    Control Variables
        window.temp_target = 500          # F
        window.temp_reading = None        # F - oven TC (None until first reading)
        window.top_coil_temp = None       # F - top coil TC
        window.bottom_coil_temp = None    # F - bottom coil TC
        window.stone_temp = None          # F - IR sensor (pizza stone)
        window.timer_preset = 30          # Start with 30 minutes
        window.timer_remaining = self.timer_preset * 60  # seconds
        window.top_coil = 50              # Percentages
        window.bottom_coil = 50
        window.sel_index = 0              # Which item is currently highlighted
        window.state = STATE_IDLE         # Oven state (STATE_IDLE, STATE_PREHEATING, STATE_READY, STATE_COOKING)
        window.at_temp_since = None       # time.monotonic() when the oven first reached the target band
    """
    #for the bias, allow the PID to control the bias, unless the bias is currently set, then forcefully set the bias

    target_temp = window.temp_target        # the current target temperature to reach
    measured_temp = window.temp_reading     # F, None if the oven TC failed to read
    if window.top_coil is not None:         # user's top/bottom bias choice
        top_bias = window.top_coil  
    else:
        top_bias = 50                       # PID's top/bottom bias choice
    power = 0

    # Heat during preheat, the hold after preheat, and cooking
    if window.heating_active and measured_temp is not None:
        pwm.set_coil_split(top_bias)                         # percent of power to send to the top coil (bottom is 1 minus this)
        power = pid.update(target_temp, measured_temp, dt)   # live target from the GUI
        print(f"POWER LEVEL: {power*100:2F}%")
        pwm.update_from_pid(power)
        pwm.enable()
    else:
        # Idle/stopped (or no valid reading): heat off, PID reset
        pwm.disable()
        pid.integral = 0.0
        pid.previous_error = 0.0

    # Update the log
    csv_logger.log_sample(
        target_f=window.temp_target,
        oven_air_f=window.temp_reading,
        top_coil_f=window.top_coil_temp,
        bottom_coil_f=window.bottom_coil_temp,
        stone_f=window.stone_temp,
        power_command_fraction=power,
        top_bias_percent=top_bias,
        heating_active=window.heating_active,
        max_duty_cycle_percent=MAX_DUTY_CYCLE,
    )
  

    #print out the measured temperatures every 10 seconds
    if (PID_PRINT_ENABLE == True) and ((time.time() - last_pid_print_time) > PID_PRINT_INTERVAL):
        print(f"{time.time}s " f"Measured={measured_temp:.1f}F | "f"Power={power:.2f}")
        last_pid_print_time = time.time()




# Cuts heat quickly when STOP is pressed or the timer ends,
# without waiting for the next PID tick
def safety_check():
    if not window.heating_active:
        pwm.disable()


# Create timers
pid_timer = QTimer()
pid_timer.timeout.connect(update_pid)
pid_timer.start(PID_INTERVAL_MS)

safety_timer = QTimer()
safety_timer.timeout.connect(safety_check)
safety_timer.start(SAFETY_CHECK_MS)

window.showFullScreen()

sys.exit(app.exec())

#GITHUB TEST