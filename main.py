import time
import numpy as np
import cv2
import torch
import logging
import win32gui
import win32api
import ctypes
import random
import math
import keyboard
import multiprocessing
import traceback
from queue import Empty
from ultralytics import YOLO

# --- ВАЖНО: Импорты для OBS из оригинального проекта ---
from uutils.grabbers.obs_vc import Grabber
from pygrabber.dshow_graph import FilterGraph

# --- ВАШ КОД: Функции для человекоподобного движения мыши ---
PUL = ctypes.POINTER(ctypes.c_ulong)
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long),("dy", ctypes.c_long),("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),("time", ctypes.c_ulong),("dwExtraInfo", PUL)]
class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("mi", MOUSEINPUT)]

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

def move_mouse_rel(dx, dy):
    mi = MOUSEINPUT(int(dx), int(dy), 0, MOUSEEVENTF_MOVE, 0, None)
    inp = INPUT(ctypes.c_ulong(0), mi)
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))

sqrt3 = np.sqrt(3)
sqrt5 = np.sqrt(5)
def wind_mouse(sx, sy, tx, ty, G_0, W_0, M_0, D_0, move_mouse=lambda dx, dy: None):
    cx, cy = sx, sy
    v_x = v_y = W_x = W_y = 0
    while (dist := np.hypot(tx - sx, ty - sy)) >= 1:
        W_mag = min(W_0, dist)
        if dist >= D_0:
            W_x = W_x / sqrt3 + (2*np.random.random()-1)*W_mag / sqrt5
            W_y = W_y / sqrt3 + (2*np.random.random()-1)*W_mag / sqrt5
        else:
            W_x /= sqrt3; W_y /= sqrt3
            if M_0 < 3: M_0 = np.random.random()*3 + 3
            else: M_0 /= sqrt5
        v_x += W_x + G_0*(tx - sx) / dist
        v_y += W_y + G_0*(ty - sy) / dist
        v_mag = np.hypot(v_x, v_y)
        if v_mag > M_0:
            v_clip = M_0/2 + np.random.random()*M_0/2
            v_x = (v_x / v_mag) * v_clip
            v_y = (v_y / v_mag) * v_clip
        sx += v_x; sy += v_y
        mx, my = int(np.round(sx)), int(np.round(sy))
        if cx != mx or cy != my:
            move_mouse(mx - cx, my - cy)
            cx, cy = mx, my
        time.sleep(0.001)
    return cx, cy

def human_like_move(cx, cy, tx, ty, config, move_mouse=move_mouse_rel):
    tx += random.randint(-2, 2)
    ty += random.randint(-2, 2)
    dist = math.hypot(tx - cx, ty - cy)
    
    aim_cfg = config['aiming']
    if dist > 300:
        G, W, M = aim_cfg['G_far'], aim_cfg['W_far'], aim_cfg['M_far']
    elif dist > 100:
        G, W, M = aim_cfg['G_mid'], aim_cfg['W_mid'], aim_cfg['M_mid']
    else:
        G, W, M = aim_cfg['G_close'], aim_cfg['W_close'], aim_cfg['M_close']

    D = 10
    if dist < 5: time.sleep(0.002)
    wind_mouse(cx, cy, tx, ty, G, W, M, D, move_mouse)

def is_key_pressed(vk_code):
    return win32api.GetAsyncKeyState(vk_code) & 0x8000

# --- КОНФИГУРАЦИЯ И ЛОГИРОВАНИЕ ---
from configurator import config
logging.basicConfig(level=logging.INFO, format='[%(asctime)s] %(levelname)s: %(message)s')
logger = logging.getLogger(__name__)

# --- АРХИТЕКТУРА ИЗ МНОГОПРОЦЕССНОГО ПРОЕКТА ---

# ПРОЦЕСС 1: Захват экрана (OBS)
def grab_process(q, cv_q):
    logger.info("Процесс захвата запущен (режим OBS)")
    try:
        grabber = Grabber()
        graph = FilterGraph()
        device_name = config['grabber']['obs_vc_device_name']
        grabber.obs_vc_init(graph.get_input_devices().index(device_name))
        logger.info(f"OBS Virtual Camera '{device_name}' успешно инициализирована.")
    except Exception as e:
        logger.error(f"КРИТИЧЕСКАЯ ОШИБКА: Не удалось найти или инициализировать OBS Virtual Camera.")
        logger.error(f"Убедитесь, что OBS запущен и виртуальная камера АКТИВНА.")
        logger.error(f"Ошибка: {e}")
        return

    while True:
        try:
            hwnd = win32gui.FindWindow(None, "Counter-Strike 2")
            if not hwnd:
                time.sleep(1)
                continue
            
            rect = win32gui.GetWindowRect(hwnd)
            grab_area = {"left": 0, "top": 0, "width": 1920, "height": 1080}
            img = grabber.get_image(grab_area)

            if img is None:
                continue

            if img.shape[1] != (rect[2] - rect[0]) or img.shape[0] != (rect[3] - rect[1]):
                img = cv2.resize(img, (rect[2] - rect[0], rect[3] - rect[1]))

            data_packet = {'frame': img, 'rect': rect}
            
            while not q.empty():
                q.get_nowait()
            q.put_nowait(data_packet)

        except Exception as e:
            logger.error(f"Ошибка в цикле захвата: {e}")
            time.sleep(1)

# ПРОЦЕСС 2: Детекция и управление (мозг)
def detection_process(q, cv_q):
    logger.info("Процесс детекции запущен")
    
    device = '0' if torch.cuda.is_available() else 'cpu'
    model = YOLO(config['yolov8']['weights'])
    logger.info(f"Модель загружена на устройство: {device}")

    team = "ct"
    enemy_classes = []
    
    def id_enemy_classes():
        nonlocal enemy_classes
        if team == "ct":
            enemy_classes = [2, 3] 
        else:
            enemy_classes = [0, 1]
        logger.info(f"Текущая команда: {team.upper()}. Вражеские классы: {enemy_classes}")
    
    def change_team():
        nonlocal team
        team = "t" if team == "ct" else "ct"
        id_enemy_classes()

    keyboard.add_hotkey("ctrl+t", change_team)
    id_enemy_classes()
    
    last_shot_time = 0

    while True:
        try:
            data_packet = q.get()
            frame, rect = data_packet['frame'], data_packet['rect']
            
            results = model.predict(
                source=frame,
                conf=config['detection']['confidence'],
                iou=config['detection']['iou'],
                classes=enemy_classes,
                imgsz=config['detection']['inference_size'],
                device=device,
                half=(device != 'cpu'),
                verbose=False
            )
            
            boxes = results[0].boxes
            if boxes and is_key_pressed(config['aiming']['hotkey']):
                detected_boxes = boxes.xyxy.cpu().numpy()
                
                win_w = rect[2] - rect[0]
                win_h = rect[3] - rect[1]
                center_x, center_y = win_w // 2, win_h // 2
                
                distances = []
                for i, box in enumerate(detected_boxes):
                    cx = (box[0] + box[2]) / 2
                    cy = (box[1] + box[3]) / 2
                    dist = np.hypot(center_x - cx, center_y - cy)
                    distances.append((dist, i))
                
                distances.sort(key=lambda x: x[0])
                
                min_dist, best_idx = distances[0]
                if min_dist > win_w / 2:
                    continue

                target_box = detected_boxes[best_idx]
                target_x = (target_box[0] + target_box[2]) / 2
                target_y = (target_box[1] + target_box[3]) / 2
                
                human_like_move(center_x, center_y, target_x, target_y, config)
                
                now = time.perf_counter()
                if keyboard.is_pressed(config['aiming']['shoot_hotkey']) and \
                   np.hypot(center_x - target_x, center_y - target_y) < 20:
                    if now - last_shot_time > config['aiming']['shoot_cooldown']:
                        ctypes.windll.user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                        time.sleep(0.01)
                        ctypes.windll.user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                        last_shot_time = now

            if config['cv2']['show_window']:
                # --- ГЛАВНОЕ ИСПРАВЛЕНИЕ ---
                # 1. Создаем кадр с рамками прямо здесь
                plotted_frame = results[0].plot()
                # 2. Создаем пакет данных ТОЛЬКО с простыми объектами
                cv_data = {'frame': plotted_frame, 'team': team}
                # 3. Кладем его в очередь
                while not cv_q.empty():
                    cv_q.get_nowait()
                cv_q.put_nowait(cv_data)

        except Empty:
            continue
        except Exception as e:
            logger.error(f"Ошибка в процессе детекции: {e}")
            traceback.print_exc()

# ПРОЦЕСС 3: Визуализация
def cv2_process(cv_q):
    logger.info("Процесс визуализации запущен")
    fps_start_time = time.perf_counter()
    fps_frames = 0
    fps = 0

    while True:
        try:
            # --- ГЛАВНОЕ ИСПРАВЛЕНИЕ ---
            # 1. Получаем пакет с уже ГОТОВЫМ кадром
            cv_data = cv_q.get(timeout=1)
            frame_to_show, team = cv_data['frame'], cv_data['team']
            
            # 2. Нам больше не нужно вызывать .plot() здесь
            frame_to_show = cv2.cvtColor(frame_to_show, cv2.COLOR_RGB2BGR)

            fps_frames += 1
            if time.perf_counter() - fps_start_time > 1:
                fps = fps_frames / (time.perf_counter() - fps_start_time)
                fps_start_time = time.perf_counter()
                fps_frames = 0
            
            if config['cv2']['show_fps']:
                cv2.putText(frame_to_show, f"FPS: {fps:.1f}", (10, 30), 
                            cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)
            if config['cv2']['show_current_team']:
                cv2.putText(frame_to_show, f"Team: {team.upper()}", (10, 70), 
                            cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 200, 0), 2)

            cv2.imshow(config['cv2']['title'], frame_to_show)
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break
            
        except Empty:
            continue
        except Exception as e:
            logger.error(f"Ошибка в процессе визуализации: {e}")
            break
    cv2.destroyAllWindows()

# --- ТОЧКА ВХОДА ---
if __name__ == "__main__":
    q = multiprocessing.Queue()
    cv_q = multiprocessing.Queue()
    
    multiprocessing.freeze_support()
    
    p1 = multiprocessing.Process(target=grab_process, args=(q, cv_q), daemon=True)
    p2 = multiprocessing.Process(target=detection_process, args=(q, cv_q), daemon=True)
    
    p1.start()
    p2.start()
    
    if config['cv2']['show_window']:
        cv2_process(cv_q)
    else:
        try:
            p1.join()
            p2.join()
        except KeyboardInterrupt:
            logger.info("Программа завершается.")