import RPi.GPIO as GPIO
import time
import paho.mqtt.client as mqtt
import json

# 설정 파일 로드
try:
    with open("config.json", "r") as f:
        cfg = json.load(f)
except FileNotFoundError:
    print("Error: config.json file not found.")
    exit()

# 설정값 사용
MQTT_BROKER = cfg["mqtt"]["host"]
TOPIC_PREFIX = cfg["mqtt"]["topic_prefix"]
TOPIC_VIOL = f"{TOPIC_PREFIX}/violation"
TOPIC_STATE = f"{TOPIC_PREFIX}/state"
TURN_DURATION = cfg.get("turn_time", 30) # config.json에서 턴 시간 로드

# GPIO PIN 설정
BUTTON_TURN = 21            # 턴 변경 버튼 + 게임 시작 + 게임 재시작
BUTTON_WIN_LEFT = 12       # 왼쪽 플레이어 승리 버튼
BUTTON_WIN_RIGHT = 13      # 오른쪽 플레이어 승리 버튼

LED_LEFT = 5 # green
LED_RIGHT = 6 # red
BUZZER = 22

# 전역 상태 변수
game_state = "waiting"   # waiting / playing / finished
# config.json 값으로 초기화
current_turn = cfg.get("current_turn", "Left Player")
last_turn_start_time = time.time() # 턴 시작 시간 기록용
last_timer_publish_time = 0        # 타이머 발행 주기 제어용 


# GPIO 설정
GPIO.setmode(GPIO.BCM)
GPIO.setwarnings(False) # 경고 메시지 비활성화

GPIO.setup(BUTTON_TURN, GPIO.IN, GPIO.PUD_DOWN)
GPIO.setup(BUTTON_WIN_LEFT, GPIO.IN, GPIO.PUD_DOWN)
GPIO.setup(BUTTON_WIN_RIGHT, GPIO.IN, GPIO.PUD_DOWN)

GPIO.setup(LED_LEFT, GPIO.OUT)
GPIO.setup(LED_RIGHT, GPIO.OUT)
GPIO.setup(BUZZER, GPIO.OUT)

# LED/Buzzer 함수
def led_update():
    # 현재 턴 또는 게임 상태에 따른 LED 제어
    if game_state != "playing":
        GPIO.output(LED_LEFT, False)
        GPIO.output(LED_RIGHT, False)
        return

    # 통일된 턴 값을 사용하여 LED 제어
    # 문자열이 특정 문자로 시작하는지 확인하는 메소드
    GPIO.output(LED_LEFT, current_turn.startswith("Left"))
    GPIO.output(LED_RIGHT, current_turn.startswith("Right"))


def beep():
    # 부저 짧게 울리기
    GPIO.output(BUZZER, True)
    time.sleep(0.1)
    GPIO.output(BUZZER, False)
    

# MQTT 콜백
client = mqtt.Client()

def on_message(client, userdata, msg):
    global game_state
    topic = msg.topic

    if topic == TOPIC_VIOL: 
        # 위반 메시지 수신 시 부저 울림
        if game_state == "playing":
            beep()
            
    elif topic == TOPIC_STATE:
        # 웹에서 턴 변경이 발생하면 circuit.py의 상태도 동기화
        try:
            data = json.loads(msg.payload.decode())
            if data.get("current_turn") and data["current_turn"] != current_turn:
                current_turn = data["current_turn"]
                last_turn_start_time = time.time() # 웹에서 턴 넘김이 발생하면 타이머 리셋
                print(f"[SYNC] Turn changed to: {current_turn} (by Web)")
            
            if data.get("game_status") == "finished":
                game_state = "finished"
                
            led_update()
        except Exception as e:
            print(f"[MQTT] State sync error: {e}")

def on_connect(client, userdata, flags, rc):
    client.subscribe(TOPIC_VIOL) 
    print("[MQTT] Connected and listening.")


client.on_connect = on_connect
client.on_message = on_message
try:
    client.connect(MQTT_BROKER, 1883, 60)
    client.loop_start()
except Exception as e:
    print(f"circuit.py: MQTT Connection Error: {e}")

print("[SYSTEM] Ready.")


# 버튼 처리 함수들

def handle_turn_button(is_timeout=False):
    # 게임 시작 / 턴 변경 / 게임 재시작
    global game_state, current_turn, last_turn_start_time

    if game_state == "waiting" or game_state == "finished":
        # 게임 시작 또는 재시작
        game_state = "playing"
        current_turn = cfg.get("current_turn", "Left Player") # Left Player로 초기화
        
        # 타이머 리셋 및 시작
        last_turn_start_time = time.time()
        
        # app.py에 JSON 형태로 상태 발행 (재시작 및 턴 초기화)
        payload = {
            "current_turn": current_turn,
            "remaining_time": TURN_DURATION, # 초기값으로 설정
        }
        if game_state == "waiting": # 최초 게임 시작 경우
            payload["left_score"] = 0
            payload["right_score"] = 0
             
        client.publish(TOPIC_STATE, json.dumps(payload))
        print(f"[GAME] Game {'restarted' if game_state == 'finished' else 'started'}! Turn:", current_turn)

    elif game_state == "playing":
        # 턴 변경
        current_turn = "Right Player" if current_turn == "Left Player" else "Left Player"
        
        # 타이머 리셋 및 시작
        last_turn_start_time = time.time()
        
        # app.py와 동기화되는 JSON 형태로 TOPIC_STATE에 발행
        payload = {
            "current_turn": current_turn, 
            "remaining_time": cfg.get("turn_time", 30) # 타이머도 초기화
        }
        client.publish(TOPIC_STATE, json.dumps(payload))
        
        if is_timeout:
             print("[TIMEOUT] Turn changed to:", current_turn)
        else:
             print("[TURN BUTTON] Turn changed to:", current_turn)

    led_update()

# 승리 처리 함수
def handle_win(winner_name):
    # 승리 신호 처리 및 MQTT 발행
    global game_state

    if game_state == "playing":
        game_state = "finished"
        
        # 승리 신호 페이로드 구성
        payload = {
            "game_status": "finished",
            "current_turn": "Finished",
            "winner": winner_name
        }
        client.publish(TOPIC_STATE, json.dumps(payload))
        
        print(f"[WIN] {winner_name} wins!")
        led_update()

# 하드웨어 메인 루프
try:
    while True:
        current_time = time.time()
        
        #  자동 턴 넘김 타이머 체크
        if game_state == "playing":
            elapsed = current_time - last_turn_start_time
            remaining = int(TURN_DURATION - elapsed)
            
            # 남은 시간 주기적으로 발행 (UI 갱신용)
            if remaining >= 0 and current_time - last_timer_publish_time >= 1.0: # 1초마다 발행
                payload = {"remaining_time": remaining}
                client.publish(TOPIC_STATE, json.dumps(payload))
                last_timer_publish_time = current_time
            
            # 타임아웃 체크: 시간이 0초 이하로 떨어지면 턴 변경
            if remaining < 0:
                handle_turn_button(is_timeout=True)
        
        # 버튼 눌림 감지
        if GPIO.input(BUTTON_TURN) == GPIO.HIGH:
            time.sleep(0.05) # 바운싱 방지
            if GPIO.input(BUTTON_TURN) == GPIO.HIGH:
                handle_turn_button()
                while GPIO.input(BUTTON_TURN) == GPIO.HIGH: # 버튼이 떼어질 때까지 대기
                    time.sleep(0.01)

        if GPIO.input(BUTTON_WIN_LEFT) == GPIO.HIGH:
            time.sleep(0.05)
            if GPIO.input(BUTTON_WIN_LEFT) == GPIO.HIGH:
                handle_win("Left Player") # 통합 함수 호출
                while GPIO.input(BUTTON_WIN_LEFT) == GPIO.HIGH:
                    time.sleep(0.01)

        if GPIO.input(BUTTON_WIN_RIGHT) == GPIO.HIGH:
            time.sleep(0.05)
            if GPIO.input(BUTTON_WIN_RIGHT) == GPIO.HIGH:
                handle_win("Right Player") # 통합 함수 호출
                while GPIO.input(BUTTON_WIN_RIGHT) == GPIO.HIGH:
                    time.sleep(0.01)

        time.sleep(0.01)

except KeyboardInterrupt:
    print("[SYSTEM] Shutdown initiated.")
    beep()
finally:
    # 종료 시 모든 LED 끄고 자원 해제
    GPIO.output(LED_LEFT, False)
    GPIO.output(LED_RIGHT, False)
    GPIO.output(BUZZER, False)
    GPIO.cleanup()
    client.loop_stop()
    print("[SYSTEM] Shutdown complete.")