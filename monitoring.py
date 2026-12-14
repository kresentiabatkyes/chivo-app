import cv2
import time
import math
import threading
import numpy as np
import requests
from collections import deque, Counter
from datetime import datetime
from flask import Flask, Response
from ultralytics import YOLO

# ==========================================
# KONFIGURASI SISTEM CHIVO (IDENTITY-LOCKED ID 1..5)
# ==========================================
FIREBASE_BASE_URL = "https://chivo-996da-default-rtdb.asia-southeast1.firebasedatabase.app"
PREFERRED_CAMERA_INDICES = [1, 2, 0]  # Prioritaskan USB Webcam (1/2) sebelum kamera laptop (0)
MODEL_PATH = "best.pt"                # Model YOLO terlatih di folder proyek

MAX_CHICKS_IN_COOP = 5        # 5 ID permanen (ID 1 s.d. ID 5)
CONF_THRESHOLD = 0.30         # Turunkan ke 0.30 agar 5 ayam selalu terdeteksi meski menunduk
IOU_THRESHOLD = 0.45          # Menggabungkan kotak bertumpuk liar otomatis lewat NMS YOLO
MAX_ATTACHED_PER_HOST = 1     # 1 ayam induk maksimal ditempeli 1 kotak sembunyi (anti numpuk 4 kotak!)
ATTACH_MAX_DIST = 95.0        # Hanya tempelkan jika jaraknya memang dekat (< 95 px)

# Parameter Perilaku Fisiologis Anak Ayam (Siang vs Malam)
DAY_PASSIVE_LIMIT = 180.0     # Siang hari: diam >= 3 menit (180s) -> PASIF (Lemas/Sakit)
NIGHT_PASSIVE_LIMIT = 600.0   # Malam hari: diam >= 10 menit (600s) & menyendiri -> PASIF
ISOLATION_DISTANCE = 110.0    # Jarak minimal (piksel) dari ayam lain untuk dianggap menyendiri
MOVEMENT_THRESHOLD = 14.0     # Jarak piksel minimal agar pergerakan dihitung AKTIF

FIREBASE_SYNC_INTERVAL = 2.0  # Kirim data ke Firebase setiap 2 detik
ALERT_COOLDOWN = 120.0        # Jeda antar notifikasi (detik) untuk ID ayam yang sama

# Optimasi Stream Cloudflare Tunnel (Mulus & Ringan)
STREAM_WIDTH = 480
STREAM_HEIGHT = 360
STREAM_JPEG_QUALITY = 55
STREAM_FPS_DELAY = 0.05

# ==========================================
# INISIALISASI FLASK, YOLO & VARIABEL GLOBAL
# ==========================================
app = Flask(__name__)
latest_jpeg_bytes = None
frame_lock = threading.Lock()

print(f"[INFO] Memuat model YOLO dari {MODEL_PATH}...")
model = YOLO(MODEL_PATH)

chick_identities = {}
last_firebase_sync = 0.0
active_camera_index = None

count_history = deque(maxlen=15)
active_history = deque(maxlen=15)
passive_history = deque(maxlen=15)


# ==========================================
# HELPER PEMBUKA KAMERA EKSTERNAL OTOMATIS
# ==========================================
def open_external_camera():
    global active_camera_index
    for idx in PREFERRED_CAMERA_INDICES:
        cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW)
        if cap.isOpened():
            ret, test_frame = cap.read()
            if ret and test_frame is not None:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                active_camera_index = idx
                return cap
        cap.release()
    active_camera_index = None
    return cv2.VideoCapture()


# ==========================================
# EKSTRAKSI SIDIK WARNA & UKURAN TIAP AYAM
# ==========================================
def extract_chick_signature(frame, x1, y1, x2, y2):
    roi = frame[max(0, y1):min(frame.shape[0], y2), max(0, x1):min(frame.shape[1], x2)]
    area = max(1.0, float((x2 - x1) * (y2 - y1)))
    if roi.size == 0:
        return None, area

    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [16, 16], [0, 180, 0, 256])
    cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)
    return hist, area


def compare_signatures(hist_a, area_a, hist_b, area_b):
    color_sim = 0.5
    if hist_a is not None and hist_b is not None:
        corr = cv2.compareHist(hist_a, hist_b, cv2.HISTCMP_CORREL)
        color_sim = max(0.0, min(1.0, (corr + 1.0) / 2.0))

    size_ratio = min(area_a, area_b) / max(area_a, area_b)
    return (0.65 * color_sim) + (0.35 * size_ratio)


# ==========================================
# VALIDASI BENTUK KOTAK (TOLAK DINDING KARDUS / WADAH)
# ==========================================
def is_valid_chick_box(x1, y1, x2, y2, frame_w, frame_h):
    w = x2 - x1
    h = y2 - y1
    if w < 32 or h < 32:
        return False
    if w > frame_w * 0.45 or h > frame_h * 0.50:
        return False
    aspect = w / float(h)
    if aspect > 2.3 or aspect < 0.38:
        return False
    if y2 < 60 or y1 > (frame_h - 35):
        return False
    return True


def has_chick_color(frame, x1, y1, x2, y2):
    roi = frame[max(0, y1):min(frame.shape[0], y2), max(0, x1):min(frame.shape[1], x2)]
    if roi.size == 0:
        return False
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask_yellow = cv2.inRange(hsv, np.array([12, 55, 110]), np.array([42, 255, 255]))
    mask_white = cv2.inRange(hsv, np.array([0, 0, 195]), np.array([180, 45, 255]))
    chick_pixels = cv2.countNonZero(cv2.bitwise_or(mask_yellow, mask_white))
    return (chick_pixels / float(roi.shape[0] * roi.shape[1])) >= 0.25


# ==========================================
# DETEKSI HYBRID: YOLO (best.pt) + AYAM BESAR PUTIH-ORANYE
# ==========================================
def detect_chicks_hybrid(frame):
    frame_h, frame_w = frame.shape[:2]
    results = model.predict(
        frame,
        conf=CONF_THRESHOLD,
        iou=IOU_THRESHOLD,
        imgsz=480,
        verbose=False,
    )

    raw_dets = []
    if results and len(results) > 0 and results[0].boxes is not None:
        boxes = results[0].boxes
        xyxy_list = boxes.xyxy.cpu().numpy()
        conf_list = boxes.conf.cpu().numpy()

        for (box, conf) in zip(xyxy_list, conf_list):
            x1, y1, x2, y2 = map(int, box)
            if not is_valid_chick_box(x1, y1, x2, y2, frame_w, frame_h):
                continue
            if not has_chick_color(frame, x1, y1, x2, y2):
                continue
            cx = (x1 + x2) / 2.0
            cy = (y1 + y2) / 2.0
            raw_dets.append((x1, y1, x2, y2, cx, cy, float(conf)))

    # Detektor cadangan khusus ayam berbulu putih-oranye (ayam besar & ayam kuning-putih)
    blurred = cv2.GaussianBlur(frame, (7, 7), 0)
    hsv = cv2.cvtColor(blurred, cv2.COLOR_BGR2HSV)
    mask_white = cv2.inRange(hsv, np.array([0, 0, 195]), np.array([180, 45, 255]))
    mask_orange = cv2.inRange(hsv, np.array([10, 75, 130]), np.array([26, 255, 255]))
    mask_big = cv2.bitwise_or(mask_white, mask_orange)

    mask_big = cv2.morphologyEx(mask_big, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    mask_big = cv2.morphologyEx(mask_big, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))

    contours, _ = cv2.findContours(mask_big, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for cnt in contours:
        area = cv2.contourArea(cnt)
        # Turunkan batas minimal ke 0.018 agar ayam besar di segala sudut selalu tertangkap
        if area < (frame_w * frame_h * 0.018) or area > (frame_w * frame_h * 0.18):
            continue
        x, y, w, h = cv2.boundingRect(cnt)
        x1, y1, x2, y2 = x, y, x + w, y + h
        if not is_valid_chick_box(x1, y1, x2, y2, frame_w, frame_h):
            continue
        cx = x1 + w / 2.0
        cy = y1 + h / 2.0
        if all(math.hypot(cx - d[4], cy - d[5]) > 52.0 for d in raw_dets):
            raw_dets.append((x1, y1, x2, y2, cx, cy, 0.35))

    raw_dets = sorted(raw_dets, key=lambda d: d[6], reverse=True)
    kept = []
    for det in raw_dets:
        x1, y1, x2, y2, cx, cy, conf = det
        area_a = max(1, (x2 - x1) * (y2 - y1))
        duplicate = False
        for k in kept:
            kx1, ky1, kx2, ky2, kcx, kcy, _, _, _ = k
            if math.hypot(cx - kcx, cy - kcy) < 42.0:
                duplicate = True
                break
            ix1, iy1 = max(x1, kx1), max(y1, ky1)
            ix2, iy2 = min(x2, kx2), min(y2, ky2)
            if ix2 > ix1 and iy2 > iy1:
                inter = (ix2 - ix1) * (iy2 - iy1)
                area_b = max(1, (kx2 - kx1) * (ky2 - ky1))
                if (inter / float(min(area_a, area_b))) > 0.42:
                    duplicate = True
                    break
        if not duplicate:
            hist, area = extract_chick_signature(frame, x1, y1, x2, y2)
            kept.append((x1, y1, x2, y2, cx, cy, conf, hist, area))

    return kept[:MAX_CHICKS_IN_COOP]


# ==========================================
# SINKRONISASI DATA & NOTIFIKASI KE FIREBASE
# ==========================================
def send_to_firebase(total_ayam, ayam_aktif, ayam_pasif, status_kandang):
    def _worker():
        try:
            now_str = datetime.now().strftime("%H:%M:%S - %d/%m/%Y")
            payload = {
                "total_ayam": total_ayam,
                "jumlah_ayam_aktif": ayam_aktif,
                "jumlah_ayam_pasif": ayam_pasif,
                "status_kandang": status_kandang,
                "waktu_update": now_str,
            }
            requests.put(
                f"{FIREBASE_BASE_URL}/sensor_data.json",
                json=payload,
                timeout=3,
            )
        except Exception as e:
            print(f"[WARNING] Gagal kirim sensor_data ke Firebase: {e}")

    threading.Thread(target=_worker, daemon=True).start()


def send_notification_to_firebase(judul, pesan):
    def _worker():
        try:
            now_str = datetime.now().strftime("%H:%M:%S - %d/%m/%Y")
            payload = {
                "tipe": "Critical Alert",
                "judul": judul,
                "pesan": pesan,
                "waktu": now_str,
            }
            requests.post(
                f"{FIREBASE_BASE_URL}/notifikasi.json",
                json=payload,
                timeout=3,
            )
            print(f"[NOTIFIKASI] {judul} -> {pesan}")
        except Exception as e:
            print(f"[WARNING] Gagal kirim notifikasi ke Firebase: {e}")

    threading.Thread(target=_worker, daemon=True).start()


# ==========================================
# LOOP UTAMA PEMROSESAN KAMERA & AI
# ==========================================
def detection_loop():
    global latest_jpeg_bytes, last_firebase_sync

    cap = open_external_camera()

    failed_reads = 0
    camera_offline_notified = False

    if not cap.isOpened():
        print("[ERROR] Tidak ada perangkat kamera yang dapat dibuka!")
        with frame_lock:
            latest_jpeg_bytes = None
        send_to_firebase(0, 0, 0, "KAMERA MATI")
        send_notification_to_firebase(
            "Kamera Kandang Tidak Terdeteksi",
            "Perangkat kamera tidak dapat dibuka oleh sistem. Periksa koneksi kabel USB kamera!",
        )
        camera_offline_notified = True
    else:
        print(f"[INFO] Kamera indeks {active_camera_index} aktif. Memulai Identity-Locked Tracking (ID 1..5)...")

    while True:
        ret, frame = cap.read()

        if not ret or frame is None:
            failed_reads += 1
            if failed_reads >= 10:
                with frame_lock:
                    latest_jpeg_bytes = None

                if not camera_offline_notified:
                    print("[ALERT] Koneksi kamera terputus!")
                    send_to_firebase(0, 0, 0, "KAMERA MATI")
                    send_notification_to_firebase(
                        "Koneksi Kamera Terputus",
                        "Kamera terputus atau mati. Segera periksa kabel USB kamera pada laptop!",
                    )
                    camera_offline_notified = True

                cap.release()
                time.sleep(1.5)
                cap = open_external_camera()
            else:
                time.sleep(0.05)
            continue

        if failed_reads > 0 or camera_offline_notified:
            print(f"[INFO] Kamera indeks {active_camera_index} kembali terhubung!")
            failed_reads = 0
            camera_offline_notified = False

        current_time = time.time()
        annotated_frame = frame.copy()

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        jam_sekarang = datetime.now().hour
        is_night = (np.mean(gray) < 95) or (jam_sekarang >= 18 or jam_sekarang < 6)
        mode_cahaya = "MALAM" if is_night else "SIANG"
        active_passive_limit = NIGHT_PASSIVE_LIMIT if is_night else DAY_PASSIVE_LIMIT

        detections = detect_chicks_hybrid(frame)

        # ==============================================================================
        # TAHAP 1: PENUGASAN BERBASIS ID PERMANEN (JARAK + SIDIK WARNA & UKURAN TUBUH)
        # ==============================================================================
        candidate_pairs = []
        for det_idx, (x1, y1, x2, y2, cx, cy, conf, det_hist, det_area) in enumerate(detections):
            for cid, info in chick_identities.items():
                dist = math.hypot(cx - info["cx"], cy - info["cy"])
                if dist > 240.0:
                    continue

                sim = compare_signatures(det_hist, det_area, info["hist"], info["area"])
                hidden_penalty = 45.0 if info["attached_to"] is not None else 0.0
                appearance_penalty = (1.0 - sim) * 90.0
                score = dist + appearance_penalty + hidden_penalty
                candidate_pairs.append((score, det_idx, cid))

        candidate_pairs.sort(key=lambda item: item[0])

        matched_dets = set()
        visible_ids = set()

        for score, det_idx, cid in candidate_pairs:
            if det_idx in matched_dets or cid in visible_ids:
                continue

            matched_dets.add(det_idx)
            visible_ids.add(cid)

            x1, y1, x2, y2, cx, cy, conf, det_hist, det_area = detections[det_idx]
            info = chick_identities[cid]
            ox1, oy1, ox2, oy2 = info["box"]

            info["box"] = (
                int(0.30 * ox1 + 0.70 * x1),
                int(0.30 * oy1 + 0.70 * y1),
                int(0.30 * ox2 + 0.70 * x2),
                int(0.30 * oy2 + 0.70 * y2),
            )
            info["cx"] = cx
            info["cy"] = cy
            info["last_seen"] = current_time
            info["attached_to"] = None

            info["area"] = 0.85 * info["area"] + 0.15 * det_area
            if det_hist is not None and info["hist"] is not None:
                info["hist"] = cv2.addWeighted(info["hist"], 0.85, det_hist, 0.15, 0)

            if math.hypot(cx - info["anchor_cx"], cy - info["anchor_cy"]) >= MOVEMENT_THRESHOLD:
                info["anchor_cx"] = cx
                info["anchor_cy"] = cy
                info["last_move_time"] = current_time

        # Daftarkan ID permanen baru (1 s.d. 5) jika slot belum penuh
        for det_idx, (x1, y1, x2, y2, cx, cy, conf, det_hist, det_area) in enumerate(detections):
            if det_idx in matched_dets:
                continue
            if len(chick_identities) < MAX_CHICKS_IN_COOP:
                used_ids = set(chick_identities.keys())
                new_id = next(i for i in range(1, MAX_CHICKS_IN_COOP + 1) if i not in used_ids)
                visible_ids.add(new_id)
                chick_identities[new_id] = {
                    "box": (x1, y1, x2, y2),
                    "cx": cx,
                    "cy": cy,
                    "hist": det_hist,
                    "area": det_area,
                    "anchor_cx": cx,
                    "anchor_cy": cy,
                    "last_move_time": current_time,
                    "last_seen": current_time,
                    "last_alert_time": 0.0,
                    "attached_to": None,
                }

        # ==============================================================================
        # TAHAP 2: TUMPUK MAKSIMAL 1 ID SEMBUNYI DI ATAS AYAM INDUK TERDEKAT (< 95 PX)
        # ==============================================================================
        # Hitung berapa ID sembunyi yang sudah menempel pada tiap induk agar tidak menumpuk 3-4 kotak!
        attached_count = {vid: 0 for vid in visible_ids}
        for cid, info in chick_identities.items():
            if cid not in visible_ids and info["attached_to"] in visible_ids:
                attached_count[info["attached_to"]] += 1

        for cid, info in chick_identities.items():
            if cid in visible_ids:
                continue

            host_id = info["attached_to"]
            # Jika induk lama tidak valid, cari induk terdekat dalam radius 95 px yang slot tempelnya masih kosong (< 1)
            if host_id not in visible_ids:
                eligible_hosts = [
                    vid for vid in visible_ids
                    if attached_count[vid] < MAX_ATTACHED_PER_HOST
                    and math.hypot(info["cx"] - chick_identities[vid]["cx"], info["cy"] - chick_identities[vid]["cy"]) <= ATTACH_MAX_DIST
                ]
                if len(eligible_hosts) > 0:
                    nearest_host = min(
                        eligible_hosts,
                        key=lambda vid: math.hypot(
                            info["cx"] - chick_identities[vid]["cx"],
                            info["cy"] - chick_identities[vid]["cy"],
                        ),
                    )
                    info["attached_to"] = nearest_host
                    attached_count[nearest_host] += 1
                else:
                    # Tidak ada induk yang tersedia di dekatnya -> tahan kotak diam di posisi terakhirnya!
                    info["attached_to"] = None

            host_id = info["attached_to"]
            if host_id in chick_identities:
                host_info = chick_identities[host_id]
                hx1, hy1, hx2, hy2 = host_info["box"]
                bx1, by1, bx2, by2 = info["box"]
                w = max(36, bx2 - bx1)
                h = max(36, by2 - by1)

                # Geser +14px agar kedua kotak terlihat jelas bertumpuk (double box)
                nx1 = max(0, min(frame.shape[1] - w, hx1 + 14))
                ny1 = max(0, min(frame.shape[0] - h, hy1 + 14))
                nx2 = min(frame.shape[1], nx1 + w)
                ny2 = min(frame.shape[0], ny1 + h)

                new_cx = (nx1 + nx2) / 2.0
                new_cy = (ny1 + ny2) / 2.0

                info["box"] = (nx1, ny1, nx2, ny2)
                info["cx"] = new_cx
                info["cy"] = new_cy

                if math.hypot(new_cx - info["anchor_cx"], new_cy - info["anchor_cy"]) >= MOVEMENT_THRESHOLD:
                    info["anchor_cx"] = new_cx
                    info["anchor_cy"] = new_cy
                    info["last_move_time"] = current_time

        raw_total = len(chick_identities)
        raw_aktif = 0
        raw_pasif = 0

        for cid in sorted(chick_identities.keys()):
            info = chick_identities[cid]
            x1, y1, x2, y2 = info["box"]
            idle_duration = current_time - info["last_move_time"]

            min_neighbor_dist = float("inf")
            for other_id, other_info in chick_identities.items():
                if other_id != cid:
                    dist = math.hypot(info["cx"] - other_info["cx"], info["cy"] - other_info["cy"])
                    if dist < min_neighbor_dist:
                        min_neighbor_dist = dist

            is_isolated = (len(chick_identities) > 1) and (min_neighbor_dist > ISOLATION_DISTANCE)

            if is_night:
                is_passive = (idle_duration >= NIGHT_PASSIVE_LIMIT) and is_isolated
            else:
                is_passive = (idle_duration >= DAY_PASSIVE_LIMIT)

            if is_passive:
                raw_pasif += 1
                status_ayam = "PASIF"
                box_color = (0, 0, 255)
                label = f"ID {cid}: {status_ayam} ({int(idle_duration)}s/{int(active_passive_limit)}s)"

                if (current_time - info["last_alert_time"]) >= ALERT_COOLDOWN:
                    info["last_alert_time"] = current_time
                    alasan = (
                        f"menyendiri dan tidak bergerak selama {int(idle_duration)} detik pada malam hari"
                        if is_night
                        else f"diam tidak aktif selama {int(idle_duration)} detik pada siang hari"
                    )
                    send_notification_to_firebase(
                        f"Ayam ID {cid} Terdeteksi Lemas / Pasif",
                        f"Ayam ID {cid} {alasan}. Segera cek kondisi kandang!",
                    )
            else:
                raw_aktif += 1
                if is_night and idle_duration >= 30.0:
                    status_ayam = "AKTIF (TIDUR)"
                    label = f"ID {cid}: {status_ayam}"
                else:
                    status_ayam = "AKTIF"
                    label = f"ID {cid}: {status_ayam} ({int(idle_duration)}s/{int(active_passive_limit)}s)"

                box_color = (0, 220, 0)

            cv2.rectangle(annotated_frame, (x1, y1), (x2, y2), box_color, 2)
            label_y = max(22, y1 - 8) if info["attached_to"] is None else min(frame.shape[0] - 8, y2 + 16)
            cv2.putText(
                annotated_frame,
                label,
                (x1, label_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.48,
                box_color,
                2,
            )

        count_history.append(raw_total)
        active_history.append(raw_aktif)
        passive_history.append(raw_pasif)

        total_ayam = Counter(count_history).most_common(1)[0][0]
        ayam_aktif = Counter(active_history).most_common(1)[0][0]
        ayam_pasif = Counter(passive_history).most_common(1)[0][0]

        if (ayam_aktif + ayam_pasif) != total_ayam:
            ayam_pasif = min(ayam_pasif, total_ayam)
            ayam_aktif = max(0, total_ayam - ayam_pasif)

        if total_ayam > 0 and (ayam_pasif / float(total_ayam)) > 0.5:
            status_kandang = "TIDAK NYAMAN"
        else:
            status_kandang = "NYAMAN"

        cv2.rectangle(annotated_frame, (0, 0), (annotated_frame.shape[1], 36), (25, 25, 25), -1)
        header_text = (
            f"Mode: {mode_cahaya} | Ayam: {total_ayam} | "
            f"Status: {status_kandang} | Aktif: {ayam_aktif} | Pasif: {ayam_pasif}"
        )
        cv2.putText(
            annotated_frame,
            header_text,
            (10, 24),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (255, 255, 255),
            2,
        )

        stream_frame = cv2.resize(annotated_frame, (STREAM_WIDTH, STREAM_HEIGHT))
        ret_jpg, buffer = cv2.imencode(
            ".jpg", stream_frame, [int(cv2.IMWRITE_JPEG_QUALITY), STREAM_JPEG_QUALITY]
        )
        if ret_jpg:
            with frame_lock:
                latest_jpeg_bytes = buffer.tobytes()

        if (current_time - last_firebase_sync) >= FIREBASE_SYNC_INTERVAL:
            last_firebase_sync = current_time
            send_to_firebase(total_ayam, ayam_aktif, ayam_pasif, status_kandang)

        cv2.imshow("CHIVO - AI Monitoring Kandang Ayam", annotated_frame)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    cap.release()
    cv2.destroyAllWindows()


# ==========================================
# ENDPOINT FLASK VIDEO STREAM MJPEG + CORS
# ==========================================
def generate_mjpeg():
    last_sent = None
    while True:
        with frame_lock:
            frame_bytes = latest_jpeg_bytes

        if frame_bytes is None or frame_bytes is last_sent:
            time.sleep(0.02)
            continue

        last_sent = frame_bytes
        yield (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n\r\n" + frame_bytes + b"\r\n"
        )
        time.sleep(STREAM_FPS_DELAY)


@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


@app.route("/video_feed")
def video_feed():
    resp = Response(
        generate_mjpeg(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


if __name__ == "__main__":
    flask_thread = threading.Thread(
        target=lambda: app.run(
            host="0.0.0.0", port=5000, debug=False, use_reloader=False, threaded=True
        ),
        daemon=True,
    )
    flask_thread.start()
    print("[INFO] Stream MJPEG berjalan di http://localhost:5000/video_feed")

    detection_loop()