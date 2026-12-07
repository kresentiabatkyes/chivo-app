import cv2
import time
import math
import threading
import numpy as np
import requests
from datetime import datetime
from flask import Flask, Response

# ==========================================
# KONFIGURASI SISTEM CHIVO
# ==========================================
FIREBASE_BASE_URL = "https://chivo-996da-default-rtdb.asia-southeast1.firebasedatabase.app"
CAMERA_INDEX = 1              # Webcam eksternal USB

PASSIVE_TIME_LIMIT = 30.0     # Batas waktu diam (detik) sebelum dianggap PASIF
MOVEMENT_THRESHOLD = 14.0     # Jarak piksel minimal agar pergerakan dihitung AKTIF
FIREBASE_SYNC_INTERVAL = 2.0  # Kirim data ke Firebase setiap 2 detik
ALERT_COOLDOWN = 60.0         # Jeda antar notifikasi (detik) untuk ID ayam yang sama

# ==========================================
# INISIALISASI FLASK & VARIABEL GLOBAL
# ==========================================
app = Flask(__name__)
output_frame = None
frame_lock = threading.Lock()

tracked_chicks = {}
next_chick_id = 1
last_firebase_sync = 0.0


# ==========================================
# DETEKSI & PEMISAH ANAK AYAM BERDEMPETAN
# ==========================================
def detect_yellow_chicks(frame):
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

    lower_yellow = np.array([18, 65, 130])
    upper_yellow = np.array([42, 255, 255])
    mask = cv2.inRange(hsv, lower_yellow, upper_yellow)

    kernel_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    kernel_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel_open)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel_close)

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    detections = []
    frame_h, frame_w = frame.shape[:2]
    frame_area = frame_h * frame_w

    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < (frame_area * 0.0035) or area > (frame_area * 0.25):
            continue

        x, y, w, h = cv2.boundingRect(cnt)

        local_mask = np.zeros((h, w), dtype=np.uint8)
        shifted_cnt = cnt - [x, y]
        cv2.drawContours(local_mask, [shifted_cnt], -1, 255, -1)

        dist_transform = cv2.distanceTransform(local_mask, cv2.DIST_L2, 5)
        max_dist = dist_transform.max()

        _, sure_fg = cv2.threshold(dist_transform, 0.62 * max_dist, 255, 0)
        sure_fg = np.uint8(sure_fg)

        sub_contours, _ = cv2.findContours(sure_fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        valid_centers = []
        for sc in sub_contours:
            if cv2.contourArea(sc) >= 18:
                M = cv2.moments(sc)
                if M["m00"] > 0:
                    scx = int(M["m10"] / M["m00"]) + x
                    scy = int(M["m01"] / M["m00"]) + y
                    valid_centers.append((scx, scy))

        if len(valid_centers) > 1:
            radius = int(max_dist * 1.35)
            for (scx, scy) in valid_centers:
                bx1 = max(0, scx - radius)
                by1 = max(0, scy - radius)
                bx2 = min(frame_w, scx + radius)
                by2 = min(frame_h, scy + radius)
                detections.append((bx1, by1, bx2, by2, float(scx), float(scy)))
        else:
            if area > (frame_area * 0.048):
                if w >= h:
                    mid_x = x + w // 2
                    detections.append((x, y, mid_x, y + h, float(x + w * 0.25), float(y + h * 0.5)))
                    detections.append((mid_x, y, x + w, y + h, float(x + w * 0.75), float(y + h * 0.5)))
                else:
                    mid_y = y + h // 2
                    detections.append((x, y, x + w, mid_y, float(x + w * 0.5), float(y + h * 0.25)))
                    detections.append((x, mid_y, x + w, y + h, float(x + w * 0.5), float(y + h * 0.75)))
            else:
                cx = x + w / 2.0
                cy = y + h / 2.0
                detections.append((x, y, x + w, y + h, cx, cy))

    return detections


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
    global output_frame, last_firebase_sync, next_chick_id

    cap = cv2.VideoCapture(CAMERA_INDEX)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

    failed_reads = 0
    camera_offline_notified = False

    if not cap.isOpened():
        print(f"[ERROR] Kamera indeks {CAMERA_INDEX} tidak dapat dibuka!")
        with frame_lock:
            output_frame = None
        send_to_firebase(0, 0, 0, "KAMERA MATI")
        send_notification_to_firebase(
            "Kamera Kandang Tidak Terdeteksi",
            "Perangkat kamera tidak dapat dibuka oleh sistem. Periksa koneksi kabel USB kamera!",
        )
        camera_offline_notified = True
    else:
        print(f"[INFO] Kamera indeks {CAMERA_INDEX} aktif. Memulai pemantauan Aktif-Pasif anak ayam...")

    while True:
        ret, frame = cap.read()

        # Jika kamera terputus / dicabut di tengah jalan
        if not ret or frame is None:
            failed_reads += 1
            if failed_reads >= 10:
                with frame_lock:
                    output_frame = None  # Hentikan stream agar layar HP langsung abu-abu OFFLINE

                if not camera_offline_notified:
                    print("[ALERT] Koneksi kamera terputus!")
                    send_to_firebase(0, 0, 0, "KAMERA MATI")
                    send_notification_to_firebase(
                        "Koneksi Kamera Terputus",
                        "Kamera terputus atau mati. Segera periksa kabel USB kamera pada laptop!",
                    )
                    camera_offline_notified = True

                # Coba hubungkan ulang kamera secara berkala
                cap.release()
                time.sleep(1.5)
                cap = cv2.VideoCapture(CAMERA_INDEX)
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            else:
                time.sleep(0.05)
            continue

        # Kamera kembali normal
        if failed_reads > 0 or camera_offline_notified:
            print("[INFO] Kamera kembali terhubung!")
            failed_reads = 0
            camera_offline_notified = False

        current_time = time.time()
        annotated_frame = frame.copy()

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        mode_cahaya = "MALAM" if np.mean(gray) < 95 else "SIANG"

        detections = detect_yellow_chicks(frame)

        matched_ids = set()
        current_boxes = []

        for (x1, y1, x2, y2, cx, cy) in detections:
            best_id = None
            best_dist = 80.0

            for cid, info in tracked_chicks.items():
                if cid in matched_ids:
                    continue
                d = math.hypot(cx - info["cx"], cy - info["cy"])
                if d < best_dist:
                    best_dist = d
                    best_id = cid

            if best_id is None:
                best_id = next_chick_id
                next_chick_id += 1
                tracked_chicks[best_id] = {
                    "cx": cx,
                    "cy": cy,
                    "anchor_cx": cx,
                    "anchor_cy": cy,
                    "last_move_time": current_time,
                    "last_seen": current_time,
                    "last_alert_time": 0.0,
                }
            else:
                tracked_chicks[best_id]["cx"] = cx
                tracked_chicks[best_id]["cy"] = cy
                tracked_chicks[best_id]["last_seen"] = current_time

                move_dist = math.hypot(
                    cx - tracked_chicks[best_id]["anchor_cx"],
                    cy - tracked_chicks[best_id]["anchor_cy"],
                )
                if move_dist >= MOVEMENT_THRESHOLD:
                    tracked_chicks[best_id]["anchor_cx"] = cx
                    tracked_chicks[best_id]["anchor_cy"] = cy
                    tracked_chicks[best_id]["last_move_time"] = current_time

            matched_ids.add(best_id)
            current_boxes.append((best_id, x1, y1, x2, y2))

        expired_ids = [
            cid for cid, info in tracked_chicks.items()
            if (current_time - info["last_seen"]) > 2.5
        ]
        for cid in expired_ids:
            del tracked_chicks[cid]

        total_ayam = len(current_boxes)
        ayam_aktif = 0
        ayam_pasif = 0

        for (cid, x1, y1, x2, y2) in current_boxes:
            idle_duration = current_time - tracked_chicks[cid]["last_move_time"]

            if idle_duration >= PASSIVE_TIME_LIMIT:
                ayam_pasif += 1
                status_ayam = "PASIF"
                box_color = (0, 0, 255)

                if (current_time - tracked_chicks[cid]["last_alert_time"]) >= ALERT_COOLDOWN:
                    tracked_chicks[cid]["last_alert_time"] = current_time
                    send_notification_to_firebase(
                        f"Ayam ID {cid} Terdeteksi Lemas / Pasif",
                        f"Ayam ID {cid} tidak bergerak selama {int(idle_duration)} detik. Segera cek kondisi kandang!",
                    )
            else:
                ayam_aktif += 1
                status_ayam = "AKTIF"
                box_color = (0, 220, 0)

            label = f"ID {cid}: {status_ayam} ({int(idle_duration)}s/{int(PASSIVE_TIME_LIMIT)}s)"
            cv2.rectangle(annotated_frame, (x1, y1), (x2, y2), box_color, 2)
            cv2.putText(
                annotated_frame,
                label,
                (x1, max(22, y1 - 8)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.52,
                box_color,
                2,
            )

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

        with frame_lock:
            output_frame = annotated_frame.copy()

        if (current_time - last_firebase_sync) >= FIREBASE_SYNC_INTERVAL:
            last_firebase_sync = current_time
            send_to_firebase(total_ayam, ayam_aktif, ayam_pasif, status_kandang)

        cv2.imshow("CHIVO - AI Monitoring Kandang Ayam", annotated_frame)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    cap.release()
    cv2.destroyAllWindows()


# ==========================================
# ENDPOINT FLASK VIDEO STREAM MJPEG
# ==========================================
def generate_mjpeg():
    global output_frame
    while True:
        with frame_lock:
            if output_frame is None:
                time.sleep(0.05)
                continue
            ret, buffer = cv2.imencode(".jpg", output_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if not ret:
                continue
            frame_bytes = buffer.tobytes()

        yield (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n\r\n" + frame_bytes + b"\r\n"
        )
        time.sleep(0.03)


@app.route("/video_feed")
def video_feed():
    return Response(
        generate_mjpeg(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )


if __name__ == "__main__":
    flask_thread = threading.Thread(
        target=lambda: app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False),
        daemon=True,
    )
    flask_thread.start()
    print("[INFO] Stream MJPEG berjalan di http://10.126.114.24:5000/video_feed")

    detection_loop()