import cv2
import time
import math
import threading
from datetime import datetime
import winsound
from flask import Flask, Response
from ultralytics import YOLO
import firebase_admin
from firebase_admin import credentials, db

# ==========================================
# 1. KONFIGURASI SISTEM & THRESHOLD
# ==========================================
MODEL_PATH = "best.pt"
CAMERA_INDEX = 1              # Ganti ke 0 jika menggunakan kamera internal/utama
CONFIDENCE_THRESHOLD = 0.52   # Disesuaikan ke 0.52 agar ayam yang sebagian tertutup temannya tetap terdeteksi
BATAS_GERAK_PIXEL = 22        # Toleransi pergeseran (pixel) agar getaran napas saat tidur tidak me-reset timer
BATAS_WAKTU_DIAM = 120        # Siang hari: 120 detik diam sebelum dianggap PASIF (WASPADA)
BATAS_WAKTU_DIAM_MALAM = 30   # Malam hari: 30 detik diam masuk ke hitungan PASIF
BATAS_LEMAS_MALAM = 600       # Malam hari: 600 detik (10 menit) diam tanpa geser = WASPADA (indikasi lemas)
JAM_MULAI_MALAM = 18          # Mode Malam otomatis mulai pukul 18:00
JAM_SELESAI_MALAM = 6         # Mode Malam otomatis berakhir pukul 06:00
INTERVAL_FIREBASE = 2.0       # Kirim data ke Firebase setiap 2 detik

# ==========================================
# 2. INISIALISASI FIREBASE & FLASK STREAMING
# ==========================================
cred = credentials.Certificate("firebase-key.json")
firebase_admin.initialize_app(cred, {
    'databaseURL': 'https://chivo-996da-default-rtdb.asia-southeast1.firebasedatabase.app'
})
ref_sensor = db.reference('sensor_data')
ref_notif = db.reference('notifikasi')

app = Flask(__name__)
output_frame = None
frame_lock = threading.Lock()

def generate_mjpeg():
    global output_frame
    while True:
        with frame_lock:
            if output_frame is None:
                time.sleep(0.03)
                continue
            ret, buffer = cv2.imencode('.jpg', output_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
            if not ret:
                continue
            frame_bytes = buffer.tobytes()

        yield (b'--frame\r\n'
               b'Content-Type: image/jpeg\r\n\r\n' + frame_bytes + b'\r\n')
        time.sleep(0.04)  # ~25 FPS agar ringan di HP

@app.route('/video_feed')
def video_feed():
    return Response(generate_mjpeg(), mimetype='multipart/x-mixed-replace; boundary=frame')

def run_flask():
    app.run(host='0.0.0.0', port=5000, debug=False, use_reloader=False)

# Jalankan server streaming di background thread
threading.Thread(target=run_flask, daemon=True).start()

# ==========================================
# 3. INISIALISASI MODEL & KAMERA
# ==========================================
model = YOLO(MODEL_PATH)
print("Daftar Kelas Model:", model.names)

cap = cv2.VideoCapture(CAMERA_INDEX)

if not cap.isOpened():
    print(f"Gagal membuka kamera index {CAMERA_INDEX}, mencoba index 0...")
    cap = cv2.VideoCapture(0)

# Menyimpan riwayat posisi & waktu diam setiap ID ayam
tracker_ayam = {}

waktu_kirim_terakhir = 0
waktu_alarm_terakhir = 0
status_sebelumnya = "NYAMAN"
kamera_terputus_mendadak = False

print("Sistem Monitoring CHIVO & Live Stream berjalan di port 5000. Tekan 'q' untuk keluar.")

try:
    while cap.isOpened():
        ret, frame = cap.read()
        if not ret:
            print("Gagal membaca frame: Koneksi kamera terputus!")
            kamera_terputus_mendadak = True
            with frame_lock:
                output_frame = None
            try:
                ref_notif.push({
                    'tipe': 'Critical Alert',
                    'judul': 'Koneksi Kamera Terputus',
                    'pesan': 'Kamera kandang mati atau kabel terlepas. Segera periksa perangkat!',
                    'waktu': datetime.now().strftime("%H:%M:%S - %d/%m/%Y")
                })
            except Exception as e:
                print(f"Gagal kirim notifikasi putus ke Firebase: {e}")
            break

        sekarang = time.time()
        jam_sekarang = datetime.now().hour
        mode_malam = (jam_sekarang >= JAM_MULAI_MALAM) or (jam_sekarang < JAM_SELESAI_MALAM)

        # Tentukan batas waktu diam sesuai mode siang/malam
        ambang_diam = BATAS_WAKTU_DIAM_MALAM if mode_malam else BATAS_WAKTU_DIAM

        # Jalankan deteksi dan pelacakan dengan ByteTrack (iou=0.85 untuk ayam berdempetan)
        results = model.track(
            frame,
            persist=True,
            tracker="bytetrack.yaml",
            conf=CONFIDENCE_THRESHOLD,
            iou=0.85,
            imgsz=640,
            classes=[0],
            verbose=False
        )

        daftar_deteksi = []

        # Langkah A: Kumpulkan posisi semua ayam yang terdeteksi
        if results[0].boxes is not None and results[0].boxes.id is not None:
            boxes = results[0].boxes.xyxy.cpu().numpy()
            track_ids = results[0].boxes.id.int().cpu().tolist()

            for box, track_id in zip(boxes, track_ids):
                x1, y1, x2, y2 = map(int, box)
                cx = (x1 + x2) // 2
                cy = (y1 + y2) // 2

                if track_id not in tracker_ayam:
                    tracker_ayam[track_id] = {
                        'x': cx,
                        'y': cy,
                        'last_move': sekarang
                    }
                else:
                    jarak = math.hypot(cx - tracker_ayam[track_id]['x'], cy - tracker_ayam[track_id]['y'])
                    if jarak > BATAS_GERAK_PIXEL:
                        tracker_ayam[track_id]['x'] = cx
                        tracker_ayam[track_id]['y'] = cy
                        tracker_ayam[track_id]['last_move'] = sekarang

                durasi_diam = sekarang - tracker_ayam[track_id]['last_move']

                daftar_deteksi.append({
                    'id': track_id,
                    'box': (x1, y1, x2, y2),
                    'durasi_diam': durasi_diam
                })

        total_terdeteksi = len(daftar_deteksi)
        jumlah_aktif = 0
        jumlah_pasif = 0

        # Langkah B: Klasifikasi status masing-masing ayam (Malam >=30s & Siang >=120s masuk ke PASIF)
        for item in daftar_deteksi:
            x1, y1, x2, y2 = item['box']
            track_id = item['id']
            durasi_diam = item['durasi_diam']

            if durasi_diam < ambang_diam:
                status_ayam = "AKTIF"
                warna = (0, 200, 0)      # Hijau
                jumlah_aktif += 1
            else:
                status_ayam = "PASIF"
                warna = (0, 0, 255)      # Merah
                jumlah_pasif += 1

            # Pada malam hari tampilkan target alert 600s jika sudah melewati 30s
            target_waktu = BATAS_LEMAS_MALAM if (mode_malam and durasi_diam >= ambang_diam) else ambang_diam
            label = f"ID {track_id}: {status_ayam} ({int(durasi_diam)}s/{target_waktu}s)"
            cv2.rectangle(frame, (x1, y1), (x2, y2), warna, 2)
            cv2.putText(frame, label, (x1, max(20, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, warna, 2)

        # Langkah C: Penentuan status kandang & alarm suara laptop
        ada_lemas_malam = any(item['durasi_diam'] >= BATAS_LEMAS_MALAM for item in daftar_deteksi)

        if not mode_malam:
            status_kandang = "WASPADA" if jumlah_pasif > 0 else "NYAMAN"
        else:
            # Di malam hari, WASPADA aktif jika ada ayam diam >= 10 menit (indikasi lemas)
            status_kandang = "WASPADA" if ada_lemas_malam else "NYAMAN"

        if status_kandang == "WASPADA" and (sekarang - waktu_alarm_terakhir >= 15.0):
            try:
                winsound.Beep(1000, 300)
            except Exception:
                pass
            waktu_alarm_terakhir = sekarang

        # Tampilkan ringkasan status di pojok kiri atas layar kamera
        mode_teks = "MALAM" if mode_malam else "SIANG"
        info_header = f"Mode: {mode_teks} | Status: {status_kandang} | Aktif: {jumlah_aktif} | Pasif: {jumlah_pasif}"
        cv2.rectangle(frame, (0, 0), (frame.shape[1], 36), (30, 30, 30), -1)
        cv2.putText(frame, info_header, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)

        # Simpan frame terbaru untuk dipancarkan ke aplikasi Flutter
        with frame_lock:
            output_frame = frame.copy()

        # ==========================================
        # 4. KIRIM DATA KE FIREBASE SETIAP 2 DETIK
        # ==========================================
        if sekarang - waktu_kirim_terakhir >= INTERVAL_FIREBASE:
            try:
                ref_sensor.set({
                    'total_ayam': total_terdeteksi,
                    'jumlah_ayam_aktif': jumlah_aktif,
                    'jumlah_ayam_pasif': jumlah_pasif,
                    'status_kandang': status_kandang,
                    'last_updated': datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                })

                # Kirim riwayat notifikasi otomatis hanya saat status berubah menjadi WASPADA
                if status_kandang == "WASPADA" and status_sebelumnya != "WASPADA":
                    pesan_alert = (
                        'Terdeteksi anak ayam diam >10 menit pada malam hari (indikasi lemas). Segera periksa kandang!'
                        if mode_malam else
                        f'Terdeteksi {jumlah_pasif} anak ayam pasif (>120 detik). Segera periksa kandang!'
                    )
                    ref_notif.push({
                        'tipe': 'Critical Alert',
                        'judul': 'Peringatan Kandang A',
                        'pesan': pesan_alert,
                        'waktu': datetime.now().strftime("%H:%M:%S - %d/%m/%Y")
                    })

                status_sebelumnya = status_kandang
                waktu_kirim_terakhir = sekarang
            except Exception as e:
                print(f"Gagal kirim ke Firebase: {e}")

        cv2.imshow("CHIVO - AI Monitoring Kandang Ayam", frame)

        if cv2.waitKey(1) & 0xFF == ord('q'):
            break

except KeyboardInterrupt:
    print("\nProgram dihentikan oleh pengguna (Ctrl+C).")

finally:
    # Pastikan status di Firebase selalu diperbarui ke KAMERA MATI saat program berhenti
    try:
        ref_sensor.set({
            'total_ayam': 0,
            'jumlah_ayam_aktif': 0,
            'jumlah_ayam_pasif': 0,
            'status_kandang': 'KAMERA MATI',
            'last_updated': datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        })
    except Exception:
        pass

    cap.release()
    cv2.destroyAllWindows()
    print("Kamera dan jendela monitoring ditutup.")