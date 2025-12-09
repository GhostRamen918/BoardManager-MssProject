import time
import RPi.GPIO as GPIO

# 플레이어 LED 핀 목록
players = [5, 6, 13, 19]    # 4명 예시
curr_turn = 0
player_count = len(players)

button = 21

# 턴 변경
def next_turn():
    global curr_turn
    curr_turn = (curr_turn + 1) % player_count
    update_led()

# LED 표시 갱신
def update_led():
    for i, pin in enumerate(players):
        GPIO.output(pin, 1 if i == curr_turn else 0)

# 버튼 콜백
def button_pressed(pin):
    next_turn()

GPIO.setmode(GPIO.BCM)
GPIO.setwarnings(False)

# LED 핀 초기화
for pin in players:
    GPIO.setup(pin, GPIO.OUT)
    GPIO.output(pin, 0)

GPIO.setup(button, GPIO.IN, GPIO.PUD_DOWN)
GPIO.add_event_detect(button, GPIO.RISING, callback=button_pressed, bouncetime=30)

update_led()

print("턴 시스템 시작. Ctrl+C로 종료하세요.")

try:
    while True:
        time.sleep(0.1)

except KeyboardInterrupt:
    print("종료.")

finally:
    for pin in players:
        GPIO.output(pin, 0)
    GPIO.cleanup()
