
import sys
import time
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from gui import *
from PID.oven import Oven, PID

app = QApplication(sys.argv)
window = PizzaOvenGUI()

# Set up PID system
oven_obj = Oven(air_temp=window.temp_reading)
pid = PID(kp=0.01, ki=0, kd=0.05)

dt = 1.0
setpoint = window.temp_target

time_log = []
actual_log = []
measured_log = []
power_log = []

# PID update function
def update_pid():
    if not window.countdown.isActive():
        pid_timer.stop()
    else:
        measured_temp = window.temp_reading

        power = pid.update(setpoint, measured_temp, dt)
        oven_obj.set_heat(power, 0.5)
        oven_obj.update(dt)

        power = pid.update(setpoint, measured_temp, dt)
        oven_obj.set_heat(power, 0.5)
        oven_obj.update(dt)

    # Update the log no matter what
    time_log.append(time.ctime())
    actual_log.append(measured_temp)
    measured_log.append(measured_temp)
    power_log.append(power)

# Create timer
pid_timer = QTimer()
pid_timer.timeout.connect(update_pid)
pid_timer.start(1000)  # Run every 1000 ms

window.showFullScreen()

sys.exit(app.exec())
