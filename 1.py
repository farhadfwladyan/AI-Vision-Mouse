import sys
import cv2
import mediapipe as mp
import pyautogui
import math
import time
import ctypes
import traceback
from pathlib import Path
from collections import deque

# ======================== توابع کمکی برای اجرای بی‌نقص EXE ========================
def show_error(title, message):
    print(f"{title}: {message}")
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)

def get_model_path(filename="hand_landmarker.task"):
    candidates = []
    if getattr(sys, "frozen", False):
        # ۱. داخل فایل EXE (اگر با --add-data اضافه شده باشد)
        if hasattr(sys, "_MEIPASS"):
            candidates.append(Path(sys._MEIPASS) / filename)
        # ۲. دقیقاً کنار فایل EXE
        candidates.append(Path(sys.executable).parent / filename)
    else:
        candidates.append(Path(__file__).parent / filename)

    candidates.append(Path.cwd() / filename)

    for path in candidates:
        if path.exists():
            return path
    return None

# ======================== تنظیمات اصلی ========================
APP_NAME = "ZENIX Vision X v2.0"
CAMERA_WIDTH = 1280
CAMERA_HEIGHT = 720
CAMERA_INDEX = 0

MIN_SMOOTHING = 0.14
MAX_SMOOTHING = 0.65
DEADZONE_PX = 2.5
FRAME_MARGIN = 0.10

PINCH_THRESHOLD = 0.36
FREEZE_THRESHOLD = 0.46
DRAG_DELAY = 0.45
SCROLL_SENSITIVITY = 950
DOUBLE_CLICK_COOLDOWN = 0.50
VOLUME_COOLDOWN = 0.08

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0
SCREEN_WIDTH, SCREEN_HEIGHT = pyautogui.size()

COLOR_NEON_GREEN = (120, 255, 0)
COLOR_NEON_CYAN = (255, 220, 0)
COLOR_NEON_ORANGE = (0, 140, 255)
COLOR_NEON_YELLOW = (0, 255, 255)
COLOR_NEON_PURPLE = (255, 80, 200)
COLOR_WHITE = (245, 245, 245)
COLOR_DARK = (20, 22, 25)


class Controller:
    def __init__(self):
        self.paused = False
        self.fullscreen = False
        self.show_hud = True
        self.show_zone = True

        self.dragging = False
        self.left_pinching = False
        self.right_pinching = False
        self.double_pinching = False

        self.left_start = 0.0
        self.right_start = 0.0
        self.last_double_click = 0.0
        self.last_volume_time = 0.0
        self.sensitivity = 1.0

        self.cursor_x = float(SCREEN_WIDTH // 2)
        self.cursor_y = float(SCREEN_HEIGHT // 2)
        self.previous_scroll_y = None
        self.previous_vol_dist = None

        self.fps_values = deque(maxlen=30)
        self.trail = deque(maxlen=14)
        self.last_frame_time = time.time()

        self.gesture = "WAITING"
        self.gesture_color = COLOR_NEON_GREEN
        self.drag_progress = 0.0
        self.pinch_center = None

    def update_fps(self):
        now = time.time()
        delta = now - self.last_frame_time
        self.last_frame_time = now
        if delta > 0:
            self.fps_values.append(1.0 / delta)
        return sum(self.fps_values) / len(self.fps_values) if self.fps_values else 0.0

    def move_cursor(self, point):
        margin = FRAME_MARGIN
        x = (point.x - margin) / (1.0 - 2.0 * margin)
        y = (point.y - margin) / (1.0 - 2.0 * margin)

        x = max(0.0, min(1.0, x))
        y = max(0.0, min(1.0, y))

        target_x = x * SCREEN_WIDTH
        target_y = y * SCREEN_HEIGHT

        dx = target_x - self.cursor_x
        dy = target_y - self.cursor_y
        distance = math.hypot(dx, dy)

        if distance < DEADZONE_PX:
            return

        speed_factor = min(1.0, distance / 180.0)
        alpha = (MIN_SMOOTHING + (MAX_SMOOTHING - MIN_SMOOTHING) * speed_factor) * self.sensitivity
        alpha = max(0.08, min(0.85, alpha))

        self.cursor_x += dx * alpha
        self.cursor_y += dy * alpha

        pyautogui.moveTo(int(self.cursor_x), int(self.cursor_y))

    def process_primary_hand(self, hand, frame_w, frame_h):
        thumb = hand[4]
        index = hand[8]
        middle = hand[12]
        ring = hand[16]
        pinky = hand[20]
        wrist = hand[0]
        palm_center = hand[9]

        palm_size = max(math.hypot(wrist.x - palm_center.x, wrist.y - palm_center.y), 0.001)

        index_up = index.y < hand[6].y
        middle_up = middle.y < hand[10].y
        ring_up = ring.y < hand[14].y
        pinky_up = pinky.y < hand[18].y

        self.trail.append((int(index.x * frame_w), int(index.y * frame_h)))

        # حالت مشت بسته (توقف موقت موس)
        if not index_up and not middle_up and not ring_up and not pinky_up:
            self.release_controls()
            self.gesture = "CLUTCH (PAUSED)"
            self.gesture_color = COLOR_NEON_PURPLE
            return

        left_dist = math.hypot(thumb.x - index.x, thumb.y - index.y) / palm_size
        right_dist = math.hypot(thumb.x - middle.x, thumb.y - middle.y) / palm_size
        double_dist = math.hypot(thumb.x - ring.x, thumb.y - ring.y) / palm_size

        left_pinch = left_dist < PINCH_THRESHOLD
        right_pinch = right_dist < PINCH_THRESHOLD
        double_pinch = double_dist < PINCH_THRESHOLD

        scrolling = (
            index_up and middle_up and not ring_up and not pinky_up
            and not left_pinch and not right_pinch
        )

        if scrolling:
            if self.previous_scroll_y is not None:
                delta = self.previous_scroll_y - index.y
                if abs(delta) > 0.007:
                    amount = int(delta * SCROLL_SENSITIVITY)
                    if amount:
                        pyautogui.scroll(amount)
            self.previous_scroll_y = index.y
            self.gesture = "SCROLL MODE"
            self.gesture_color = COLOR_NEON_CYAN
            self.drag_progress = 0.0
            self.pinch_center = None
            return

        self.previous_scroll_y = None

        is_about_to_click = (left_dist < FREEZE_THRESHOLD) and not self.dragging
        if (index_up and not middle_up) or self.dragging:
            if not is_about_to_click:
                self.move_cursor(index)
            if not self.dragging:
                self.gesture = "CURSOR MOVE"
                self.gesture_color = COLOR_NEON_GREEN

        if left_pinch:
            now = time.time()
            if not self.left_pinching:
                self.left_start = now

            elapsed = now - self.left_start
            self.drag_progress = min(1.0, elapsed / DRAG_DELAY)
            self.pinch_center = (
                int(((thumb.x + index.x) / 2) * frame_w),
                int(((thumb.y + index.y) / 2) * frame_h)
            )

            if not self.dragging and elapsed >= DRAG_DELAY:
                pyautogui.mouseDown()
                self.dragging = True

            self.gesture = "DRAGGING" if self.dragging else "LEFT PINCH"
            self.gesture_color = COLOR_NEON_ORANGE if self.dragging else COLOR_NEON_YELLOW

        elif self.left_pinching:
            if self.dragging:
                pyautogui.mouseUp()
                self.dragging = False
                self.gesture = "DROP"
            else:
                pyautogui.click()
                self.gesture = "LEFT CLICK"
            self.gesture_color = COLOR_NEON_YELLOW
            self.drag_progress = 0.0
            self.pinch_center = None
        else:
            self.drag_progress = 0.0
            self.pinch_center = None

        if right_pinch and not left_pinch:
            if not self.right_pinching:
                self.right_start = time.time()
            self.gesture = "RIGHT PINCH"
            self.gesture_color = COLOR_NEON_YELLOW
        elif self.right_pinching:
            if time.time() - self.right_start < DRAG_DELAY:
                pyautogui.click(button="right")
                self.gesture = "RIGHT CLICK"
                self.gesture_color = COLOR_NEON_YELLOW

        if double_pinch and not left_pinch and not right_pinch:
            now = time.time()
            if not self.double_pinching and (now - self.last_double_click > DOUBLE_CLICK_COOLDOWN):
                pyautogui.doubleClick()
                self.last_double_click = now
                self.gesture = "DOUBLE CLICK"
                self.gesture_color = COLOR_NEON_CYAN

        self.left_pinching = left_pinch
        self.right_pinching = right_pinch
        self.double_pinching = double_pinch

    def process_secondary_hand(self, hand):
        thumb = hand[4]
        index = hand[8]
        wrist = hand[0]
        palm_center = hand[9]
        palm_size = max(math.hypot(wrist.x - palm_center.x, wrist.y - palm_center.y), 0.001)

        dist = math.hypot(thumb.x - index.x, thumb.y - index.y) / palm_size
        now = time.time()

        if self.previous_vol_dist is not None and (now - self.last_volume_time > VOLUME_COOLDOWN):
            diff = dist - self.previous_vol_dist
            if diff > 0.06:
                pyautogui.press("volumeup")
                self.gesture = "VOLUME UP"
                self.gesture_color = COLOR_NEON_PURPLE
                self.last_volume_time = now
            elif diff < -0.06:
                pyautogui.press("volumedown")
                self.gesture = "VOLUME DOWN"
                self.gesture_color = COLOR_NEON_PURPLE
                self.last_volume_time = now

        self.previous_vol_dist = dist

    def release_controls(self):
        if self.dragging:
            pyautogui.mouseUp()
        self.dragging = False
        self.left_pinching = False
        self.right_pinching = False
        self.double_pinching = False
        self.previous_scroll_y = None
        self.previous_vol_dist = None
        self.drag_progress = 0.0
        self.pinch_center = None


def draw_active_zone(frame):
    h, w = frame.shape[:2]
    x1, y1 = int(w * FRAME_MARGIN), int(h * FRAME_MARGIN)
    x2, y2 = int(w * (1 - FRAME_MARGIN)), int(h * (1 - FRAME_MARGIN))
    corner_len = 35
    color = (0, 200, 100)

    corners = [
        ((x1, y1), (x1 + corner_len, y1), (x1, y1 + corner_len)),
        ((x2, y1), (x2 - corner_len, y1), (x2, y1 + corner_len)),
        ((x1, y2), (x1 + corner_len, y2), (x1, y2 - corner_len)),
        ((x2, y2), (x2 - corner_len, y2), (x2, y2 - corner_len)),
    ]
    for pt, h_end, v_end in corners:
        cv2.line(frame, pt, h_end, color, 2, cv2.LINE_AA)
        cv2.line(frame, pt, v_end, color, 2, cv2.LINE_AA)


def draw_hand(frame, hand, color=COLOR_NEON_GREEN):
    connections = mp.tasks.vision.HandLandmarksConnections.HAND_CONNECTIONS
    h, w = frame.shape[:2]

    for connection in connections:
        start = hand[connection.start]
        end = hand[connection.end]
        p1 = (int(start.x * w), int(start.y * h))
        p2 = (int(end.x * w), int(end.y * h))
        cv2.line(frame, p1, p2, color, 2, cv2.LINE_AA)

    for idx, point in enumerate(hand):
        x, y = int(point.x * w), int(point.y * h)
        radius = 6 if idx in (4, 8, 12, 16) else 4
        cv2.circle(frame, (x, y), radius, COLOR_WHITE, -1, cv2.LINE_AA)
        if idx in (4, 8):
            cv2.circle(frame, (x, y), radius + 3, color, 1, cv2.LINE_AA)


def draw_trail(frame, trail, color):
    for i in range(1, len(trail)):
        thickness = max(1, int((i / len(trail)) * 5))
        cv2.line(frame, trail[i - 1], trail[i], color, thickness, cv2.LINE_AA)


def draw_drag_ring(frame, center, progress, color):
    if center and progress > 0.05:
        angle = int(360 * progress)
        cv2.ellipse(frame, center, (24, 24), -90, 0, angle, color, 3, cv2.LINE_AA)


def draw_panel(frame, x1, y1, x2, y2, alpha=0.72):
    overlay = frame.copy()
    cv2.rectangle(overlay, (x1, y1), (x2, y2), COLOR_DARK, -1)
    cv2.addWeighted(overlay, alpha, frame, 1 - alpha, 0, frame)
    cv2.rectangle(frame, (x1, y1), (x2, y2), (60, 220, 120), 1, cv2.LINE_AA)


def draw_text(frame, text, pos, color=COLOR_NEON_GREEN, scale=0.65, thickness=2):
    cv2.putText(frame, text, pos, cv2.FONT_HERSHEY_SIMPLEX, scale, color, thickness, cv2.LINE_AA)


def draw_interface(frame, controller, fps, hand_count):
    h, w = frame.shape[:2]

    if controller.show_zone:
        draw_active_zone(frame)

    if controller.pinch_center:
        draw_drag_ring(frame, controller.pinch_center, controller.drag_progress, controller.gesture_color)

    if not controller.show_hud:
        return

    draw_panel(frame, 15, 15, 390, 185)
    draw_text(frame, APP_NAME, (30, 48), COLOR_NEON_GREEN, 0.85, 2)
    draw_text(frame, f"FPS: {fps:.1f}   |   SENS: {controller.sensitivity:.1f}x", (30, 82), COLOR_WHITE, 0.55, 1)
    draw_text(frame, f"HANDS DETECTED: {hand_count}", (30, 114), COLOR_WHITE, 0.55, 1)
    draw_text(frame, f"MODE: {controller.gesture}", (30, 152), controller.gesture_color, 0.65, 2)

    draw_panel(frame, 15, h - 55, w - 15, h - 15)
    draw_text(
        frame,
        "SPACE: PAUSE | F/N: SCREEN | +/-: SPEED | H: HUD | B: ZONE | ESC: EXIT",
        (30, h - 28), COLOR_WHITE, 0.52, 1
    )

    if controller.paused:
        draw_panel(frame, w // 2 - 170, h // 2 - 45, w // 2 + 170, h // 2 + 45, alpha=0.85)
        draw_text(frame, "SYSTEM PAUSED", (w // 2 - 125, h // 2 + 10), COLOR_NEON_ORANGE, 0.95, 2)


def main():
    model_path = get_model_path("hand_landmarker.task")
    if model_path is None:
        show_error(
            "Model Not Found",
            "فایل hand_landmarker.task پیدا نشد!\nلطفاً این فایل را دقیقاً کنار فایل EXE قرار دهید."
        )
        return

    try:
        # خواندن مدل به صورت بایت برای جلوگیری از کرش در مسیرهای فارسی ویندوز
        model_bytes = model_path.read_bytes()
        BaseOptions = mp.tasks.BaseOptions
        HandLandmarker = mp.tasks.vision.HandLandmarker
        HandLandmarkerOptions = mp.tasks.vision.HandLandmarkerOptions
        RunningMode = mp.tasks.vision.RunningMode

        options = HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_buffer=model_bytes),
            running_mode=RunningMode.VIDEO,
            num_hands=2,
            min_hand_detection_confidence=0.65,
            min_hand_presence_confidence=0.65,
            min_tracking_confidence=0.65
        )
    except Exception as e:
        show_error("MediaPipe Error", f"خطا در بارگذاری مدل:\n{e}")
        return

    controller = Controller()

    # باز کردن سریع‌تر دوربین در ویندوز
    camera = cv2.VideoCapture(CAMERA_INDEX, cv2.CAP_DSHOW) if sys.platform == "win32" else cv2.VideoCapture(CAMERA_INDEX)
    if not camera.isOpened():
        camera = cv2.VideoCapture(CAMERA_INDEX)

    if not camera.isOpened():
        show_error("Camera Error", "وب‌کم باز نشد! مطمئن شوید دوربین وصل است و برنامه‌ی دیگری از آن استفاده نمی‌کند.")
        return

    camera.set(cv2.CAP_PROP_FRAME_WIDTH, CAMERA_WIDTH)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMERA_HEIGHT)

    cv2.namedWindow(APP_NAME, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(APP_NAME, 1280, 720)

    try:
        with HandLandmarker.create_from_options(options) as landmarker:
            timestamp = 0
            while True:
                success, frame = camera.read()
                if not success:
                    break

                frame = cv2.flip(frame, 1)
                frame = cv2.resize(frame, (CAMERA_WIDTH, CAMERA_HEIGHT))
                h, w = frame.shape[:2]

                fps = controller.update_fps()
                hand_count = 0

                if not controller.paused:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                    timestamp = max(timestamp + 1, time.monotonic_ns() // 1_000_000)

                    result = landmarker.detect_for_video(mp_image, timestamp)

                    if result.hand_landmarks:
                        hand_count = len(result.hand_landmarks)

                        controller.process_primary_hand(result.hand_landmarks[0], w, h)
                        draw_hand(frame, result.hand_landmarks[0], controller.gesture_color)
                        draw_trail(frame, controller.trail, controller.gesture_color)

                        if hand_count > 1:
                            controller.process_secondary_hand(result.hand_landmarks[1])
                            draw_hand(frame, result.hand_landmarks[1], COLOR_NEON_PURPLE)
                        else:
                            controller.previous_vol_dist = None
                    else:
                        controller.gesture = "NO HAND"
                        controller.gesture_color = COLOR_WHITE
                        controller.trail.clear()
                        controller.release_controls()

                draw_interface(frame, controller, fps, hand_count)
                cv2.imshow(APP_NAME, frame)

                key = cv2.waitKey(1) & 0xFF
                if key == 27:
                    break
                elif key == 32:
                    controller.paused = not controller.paused
                    controller.release_controls()
                elif key == ord("f"):
                    cv2.setWindowProperty(APP_NAME, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
                elif key == ord("n"):
                    cv2.setWindowProperty(APP_NAME, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_NORMAL)
                    cv2.resizeWindow(APP_NAME, 1280, 720)
                elif key == ord("h"):
                    controller.show_hud = not controller.show_hud
                elif key == ord("b"):
                    controller.show_zone = not controller.show_zone
                elif key in (ord("+"), ord("=")):
                    controller.sensitivity = min(2.0, round(controller.sensitivity + 0.1, 1))
                elif key == ord("-"):
                    controller.sensitivity = max(0.5, round(controller.sensitivity - 0.1, 1))

    except Exception:
        show_error("Runtime Error", traceback.format_exc())
    finally:
        controller.release_controls()
        camera.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()