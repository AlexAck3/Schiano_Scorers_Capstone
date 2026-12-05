import board
import digitalio
import time


gpio4 = digitalio.DigitalInOut(board.D18)
gpio4.direction = digitalio.Direction.OUTPUT


try:
    while True:
        gpio4.value = True
        print("GPIO4 ON")
        time.sleep(7)

        # Turn GPIO4 OFF
        gpio4.value = False
        print("GPIO4 OFF")
        time.sleep(7)

except KeyboardInterrupt:
    print("Program stopped")


finally:
    gpio4.value = False
    gpio4.deinit()
