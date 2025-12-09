from flask import Flask, render_template, Response, request, jsonify, redirect, url_for
import cv2, threading, time, json, os
import paho.mqtt.client as mqtt
import hand_detector
import atexit
import numpy as np # hand_detector에서 np.ones를 사용하기 위해 추가

app = Flask(__name__)

# 설정 불러오기
try:
    with open("config.json", "r") as f:
        cfg = json.load(f)
except FileNotFoundError:
    print("Error: config.json file not found.")
    exit() # 설정 파일 없으면 종료

# MQTT 설정 값
MQTT_HOST = cfg["mqtt"]["host"]
MQTT_PORT = cfg["mqtt"]["port"]
TOPIC_PREFIX = cfg["mqtt"]["topic_prefix"]
TOPIC_VIOL = f"{TOPIC_PREFIX}/violation" # 위반 로그 전송/수신 토픽
TOPIC_ROI = f"{TOPIC_PREFIX}/roi" # ROI 설정 정보 전송 토픽
TOPIC_STATE = f"{TOPIC_PREFIX}/state" # 게임 상태 정보 전송/수신 토픽

# 상태 변수
state_lock = threading.Lock() # 상태 변수 접근 시 동시성 문제 방지용 락
state = {
    "current_turn": cfg.get("current_turn", "Left Player"), # 현재 턴 플레이어
    "left_score": 0, # 왼쪽 플레이어 점수
    "right_score": 0, # 오른쪽 플레이어 점수
    "remaining_time": cfg.get("turn_time", 30) # 남은 턴 시간
}

violation_log = [] # 위반 로그 리스트

# MQTT 클라이언트
def on_connect(client, userdata, flags, rc):
    print("app.py: MQTT connected")
    # 모든 관련 토픽 구독
    client.subscribe(f"{TOPIC_PREFIX}/#")

def on_message(client, userdata, msg):
    global violation_log
    topic = msg.topic
    try:
        payload = msg.payload.decode()
        
        # 위반 로그 토픽 처리
        if topic == TOPIC_VIOL:
            entry = json.loads(payload)
            violation_log.append(entry)
            violation_log = violation_log[-30:]
            # 클라이언트가 /get_state를 요청했을 때 로그가 업데이트
        
        # 게임 상태 토픽 처리
        elif topic == TOPIC_STATE:
            data = json.loads(payload)
            with state_lock:
                # 승리 신호 처리
                # 점수 갱신
                if data.get("game_status") == "finished" and data.get("winner"):
                    winner = data["winner"]
                    
                    if winner == "Left Player":
                        state["left_score"] += 1
                        print("[WIN SYNC] Left score increased.")
                    elif winner == "Right Player":
                        state["right_score"] += 1
                        print("[WIN SYNC] Right score increased.")
                        
                # 수신된 데이터로 상태 전체 업데이트
                state.update(data)
    except Exception as e:
        print(f"app on_message error on topic {topic}:", e)

# MQTT 클라이언트 인스턴스 생성 및 연결
mqttc = mqtt.Client()
mqttc.on_connect = on_connect
mqttc.on_message = on_message
mqttc.connect(MQTT_HOST, MQTT_PORT, 60)
mqttc.loop_start()

# 카메라
try:
    camera = cv2.VideoCapture(0)
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    if not camera.isOpened():
        raise IOError("Cannot open webcam")
except Exception as e:
    print(f"Camera Initialization Error: {e}")
    camera = None

# 비디오 스트림 프레임 생성 함수
def generate_frames():
    if camera is None:
        # 카메라 오류 시 빈 프레임 반환
        dummy_frame = cv2.putText(255 * np.ones((480, 640, 3), dtype=np.uint8), 
                                  "Camera Error", (100, 240), 
                                  cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 255), 3)
        ret, buffer = cv2.imencode('.jpg', dummy_frame)
        jpeg_bytes = buffer.tobytes()
        # MJPEG 스트리밍 형식에 맞춰 반환
        yield (b'--frame\r\n'
               b'Content-Type: image/jpeg\r\n\r\n' + jpeg_bytes + b'\r\n')
        return

    while True:
        success, frame = camera.read() # 웹캠에서 프레임 읽기
        if not success:
            break
        
        # 현재 턴 정보를 가져와 hand_detector에 전달
        with state_lock:
            current_turn = state.get("current_turn", "Left Player")
        
        # hand_detector.py로 프레임 처리
        processed_frame = hand_detector.process_frame(frame, current_turn)
        
        # 처리된 프레임을 JPEG로 인코딩
        ret, buffer = cv2.imencode('.jpg', processed_frame)
        if not ret:
            continue
            
        jpeg_bytes = buffer.tobytes()

        yield (b'--frame\r\n'
               b'Content-Type: image/jpeg\r\n\r\n' + jpeg_bytes + b'\r\n')

# 라우팅

# 비디오 스트리밍 엔드포인트
@app.route('/video_feed')
def video_feed():
    return Response(generate_frames(), mimetype='multipart/x-mixed-replace; boundary=frame')

# 메인 페이지
@app.route('/')
def index():
    with state_lock:
        s = state.copy()
    recent = violation_log[-10:]
    return render_template('index.html', current_turn=s["current_turn"],
                           remaining_time=s["remaining_time"],
                           left_score=s["left_score"],
                           right_score=s["right_score"],
                           violations=recent) 

# Polling API 추가
@app.route('/get_state')
def get_state():
    # 클라이언트의 Polling 요청에 현재 게임 상태를 JSON으로 반환
    with state_lock:
        s = state.copy()
    
    recent_violations = violation_log[-10:] # 최근 10개 로그 반환
    
    return jsonify({
        "status": s,
        "violations": recent_violations
    })

# 설정 화면
@app.route('/roi')
def roi_page():
    return render_template('roi.html')

# 설정 저장
@app.route('/save_roi', methods=['POST'])
def save_roi():
    data = request.get_json()
    if not data:
        return "No ROI data", 400
    with open("roi.json", "w") as f:
        json.dump(data, f, indent=2)
    mqttc.publish(TOPIC_ROI, json.dumps(data))
    return "ROI 저장 완료"

# 자원 해제 함수
def cleanup():
    print("App shutting down...")
    if camera is not None:
        camera.release()
    mqttc.loop_stop()

atexit.register(cleanup)

# 실행
if __name__ == "__main__":
    app.run(host='0.0.0.0', port=8080, threaded=True)