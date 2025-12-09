import cv2
import mediapipe as mp # 손 감지 모듈
import paho.mqtt.client as mqtt # MQTT 통신 라이브러리 (메시지 브로커와 통신)
import json # JSON 데이터 처리
import threading # 스레드 처리 (MQTT 구독과 주 처리 루프 분리)
import os # 파일 시스템 접근 (ROI 설정 파일 확인)
from datetime import datetime # 위반 시간 기록
import numpy as np # OpenCV 이미지 처리에 사용되는 배열 라이브러리

# 설정 파일 로드
CFG_PATH = "config.json"
ROI_PATH = "roi.json"
try:
    with open(CFG_PATH, "r") as f:
        cfg = json.load(f)
except FileNotFoundError:
    print("Error: config.json file not found.")
    exit()

# MQTT 설정 
MQTT_HOST = cfg["mqtt"]["host"]
MQTT_PORT = cfg["mqtt"]["port"]
TOPIC_PREFIX = cfg["mqtt"]["topic_prefix"]
TOPIC_VIOL = f"{TOPIC_PREFIX}/violation" # 위반 메시지를 보낼 토픽
TOPIC_ROI = f"{TOPIC_PREFIX}/roi"       # 웹 등에서 ROI를 변경하기 위해 구독할 토픽

# ROI 전역 변수 (roi.json 또는 기본값)
# ROI는 x, y, w, h (좌상단 x좌표, 좌상단 y좌표, 너비, 높이)
ROI = {"x": 213, "y": 0, "w": 214, "h": 480}
# 기존 ROI 설정 파일이 있으면 로드
if os.path.exists(ROI_PATH):
    try:
        with open(ROI_PATH, "r") as f:
            ROI = json.load(f)
    except Exception as e:
        print(f"Error loading {ROI_PATH}: {e}")

# ROI 접근 시 동기화를 위한 Lock
roi_lock = threading.Lock()

# key: 손 ID (예: 0, 1), value: {"cx": 마지막 x좌표, "cy": 마지막 y좌표, "side": "Left" 또는 "Right"}
tracked_hands = {} 
TRACKING_DISTANCE_THRESHOLD = 50 # 픽셀: 두 프레임 사이의 손 위치가 이 값보다 가까우면 동일한 손으로 간주

# MQTT 클라이언트 설정 및 처리
# MQTT 구독 (web에서 roi를 변경)
def on_connect(client, userdata, flags, rc):
    print("hand_detector: MQTT connected")
    client.subscribe(TOPIC_ROI) # ROI 변경 토픽 구독

def on_message(client, userdata, msg):
    global ROI
    try:
        if msg.topic == TOPIC_ROI:
            new_roi = json.loads(msg.payload.decode())
            # 여러 스레드가 동시에 접근하는 것을 막기 위해 Lock 사용
            with roi_lock:
                ROI = new_roi # ROI 전역 변수 업데이트
            # 업데이트된 ROI를 파일로 저장하여 재시작 시 유지
            with open(ROI_PATH, "w") as f:
                json.dump(ROI, f, indent=2)
            print("hand_detector: ROI updated via MQTT:", ROI)
    except Exception as e:
        print("hand_detector on_message error:", e)

# MQTT 클라이언트 초기화 및 연결
mqtt_client = mqtt.Client()
mqtt_client.on_connect = on_connect
mqtt_client.on_message = on_message
try:
    mqtt_client.connect(MQTT_HOST, MQTT_PORT, 60)
    mqtt_client.loop_start() # 백그라운드 스레드에서 MQTT 메시지 루프 시작
except Exception as e:
    print(f"hand_detector: MQTT Connection Error: {e}")

# MediaPipe Hand Detection 설정
mp_hands = mp.solutions.hands # MediaPipe Hands 모듈
mp_draw = mp.solutions.drawing_utils # 랜드마크를 그리는 유틸리티
# Hand Detection 객체 초기화
hands = mp_hands.Hands(max_num_hands=2, # 최대 2개의 손 감지
                       min_detection_confidence=0.6, # 감지 최소 신뢰도
                       min_tracking_confidence=0.5) # 추적 최소 신뢰도

# 유틸리티 함수
def is_inside_roi(cx, cy, roi):
    # 손의 중심점 (cx, cy)가 ROI 영역 내에 있는지 확인
    return (roi["x"] <= cx <= roi["x"] + roi["w"]) and (roi["y"] <= cy <= roi["y"] + roi["h"])

def approximate_hand_side(cx, frame_width):
    # 손의 X 좌표를 기준으로 화면의 왼쪽/오른쪽 절반을 판정
    return "Left" if cx < frame_width // 2 else "Right"

# 핵심 처리 함수
def process_frame(frame, current_turn):
    """
    frame: BGR 이미지 (OpenCV 기본 형식)
    current_turn: 현재 활성 플레이어 ("Left Player" 또는 "Right Player")
    returns: 주석이 추가된 프레임 (BGR)
    """
    
    if frame is None:
        # 프레임이 없으면 검은색 빈 프레임 반환
        return np.zeros((480, 640, 3), dtype=np.uint8)

    # 1. MediaPipe 처리를 위해 BGR -> RGB로 변환
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    # 2. 손 감지 및 랜드마크 추출
    res = hands.process(rgb)
    h, w, _ = frame.shape
    violator = None
    global tracked_hands

    # 3. ROI 영역을 프레임에 그리기
    with roi_lock:
        r = ROI.copy() # Lock을 사용하여 현재 ROI 설정 복사
    cv2.rectangle(frame, (r["x"], r["y"]), (r["x"]+r["w"], r["y"]+r["h"]), (0, 255, 255), 2)
    cv2.putText(frame, "ROI", (r["x"]+4, r["y"]+20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0,255,255), 2)

    # 4. 감지된 손 랜드마크 처리 및 추적
    if res.multi_hand_landmarks:
        current_frame_landmarks = []
        for hand_landmarks in res.multi_hand_landmarks:
            cx = int(hand_landmarks.landmark[0].x * w)
            cy = int(hand_landmarks.landmark[0].y * h)
            current_frame_landmarks.append({"cx": cx, "cy": cy, "lm": hand_landmarks})
            
        new_tracked_hands = {}
        
        # 4-1. 기존 손 추적
        for new_hand in current_frame_landmarks:
            best_match_id = None
            min_dist = float('inf')
            
            # 기존에 추적 중인 손들 중 가장 가까운 손 찾기
            for hand_id, old_hand_data in tracked_hands.items():
                dist = np.sqrt((new_hand["cx"] - old_hand_data["cx"])**2 + (new_hand["cy"] - old_hand_data["cy"])**2)
                
                # 동일한 손으로 간주될 만큼 충분히 가까운 경우
                if dist < TRACKING_DISTANCE_THRESHOLD and dist < min_dist:
                    min_dist = dist
                    best_match_id = hand_id
            
            # 4-2. 매칭되는 손이 있는 경우: 기존 방향 유지 및 업데이트
            if best_match_id is not None:
                hand_id = best_match_id
                # 이미 지정된 방향(side)을 유지합니다.
                hand_side = tracked_hands[hand_id]["side"] 
                
            # 4-3. 매칭되는 손이 없는 경우: 새로운 손으로 간주 및 방향 판정
            else:
                # ID 할당
                hand_id = 0
                while hand_id in new_tracked_hands or hand_id in [k for k in tracked_hands.keys() if k not in new_tracked_hands]:
                    hand_id += 1
                    
                # 처음 감지되었을 때의 위치로 방향 판정
                hand_side = approximate_hand_side(new_hand["cx"], w) 
            
            # 현재 프레임의 결과에 사용할 손 정보 업데이트 및 저장
            new_tracked_hands[hand_id] = {
                "cx": new_hand["cx"], 
                "cy": new_hand["cy"], 
                "side": hand_side, # 유지될 방향 값
                "lm": new_hand["lm"]
            }
            
            # 4-4. 프레임에 주석 추가 및 ROI 침입 판정
            
            # 랜드마크와 연결선을 프레임에 그리기
            mp_draw.draw_landmarks(frame, new_hand["lm"], mp_hands.HAND_CONNECTIONS)
            cv2.circle(frame, (new_hand["cx"], new_hand["cy"]), 6, (0,255,0), -1) # 손목 중심점 표시

            # 손의 위치 (Left/Right side) 판정 결과 표시 (유지되는 값)
            text_to_show = f"{hand_side}"
            cv2.putText(frame, text_to_show, (new_hand["cx"]-20, new_hand["cy"]-30), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (200,200,0), 2)
            if current_turn.startswith("Left"):
                inactive_side = "Right" # 현재 좌측 플레이어 차례면 우측이 비활성
            elif current_turn.startswith("Right"):
                inactive_side = "Left"  # 현재 우측 플레이어 차례면 좌측이 비활성
            else:
                # 게임 대기 중이거나 종료 상태
                inactive_side = None

            # 6. ROI 침입 판정 (비활성 플레이어가 ROI에 손을 넣었는지 확인)
            if inactive_side and is_inside_roi(new_hand["cx"], new_hand["cy"], r) and hand_side == inactive_side:
                violator = inactive_side + " Player" # 위반자 지정
                
                # 7. MQTT를 통해 위반 메시지 전송
                payload = {
                    "violator": violator,
                    "turn": current_turn,
                    "cx": cx,
                    "cy": cy,
                    "time": datetime.utcnow().isoformat() + "Z"
                }
                mqtt_client.publish(TOPIC_VIOL, json.dumps(payload))
                
                # 프레임에 위반 경고 표시
                cv2.putText(frame, "VIOLATION!", (50,50), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0,0,255), 3)
                
        # 4-5. 다음 프레임을 위해 추적 중인 손 목록 업데이트
        tracked_hands = new_tracked_hands

    return frame # 처리된 프레임 반환

def get_roi():
    # 현재 ROI 설정 반환 (외부에서 접근할 때 사용)
    return ROI