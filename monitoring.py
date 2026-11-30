import cv2
import time
import math
import winsound
from datetime import datetime
from ultralytics import YOLO

# ================= PENGATURAN UTAMA =================
MODEL_PATH = "best.pt"
SUMBER_KAMERA = 1          # Coba ganti ke 1 jika kamera laptop tertutup/tidak muncul
TARGET_AYAM = 5            # Jumlah standar ayam di kandang
BATAS_WAKTU_DIAM = 15      # Detik (ubah ke 180 atau 300 untuk 3-5 menit di kandang asli)
TOLERANSI_GERAK = 15       # Piksel
JAM_MULAI_MALAM = 23       # Jam mulai mode malam (ubah ke 18 untuk jam 6 sore)
JAM_SELESAI_MALAM = 6      # Jam 06:00 pagi selesai mode malam
# ====================================================

model = YOLO(MODEL_PATH)
cap = cv2.VideoCapture(SUMBER_KAMERA, cv2.CAP_DSHOW)  # CAP_DSHOW mempercepat kamera di Windows

if not cap.isOpened():
    print("ERROR: Kamera tidak dapat dibuka! Coba ubah SUMBER_KAMERA = 1.")
    exit()

# Siapkan jendela video di paling depan sebelum loop dimulai
NAMA_JENDELA = "Monitoring Kandang Ayam - CHIVO PROJECT"
cv2.namedWindow(NAMA_JENDELA, cv2.WINDOW_NORMAL)
cv2.resizeWindow(NAMA_JENDELA, 960, 540)
cv2.setWindowProperty(NAMA_JENDELA, cv2.WND_PROP_TOPMOST, 1)

data_ayam = {}
print("Kamera aktif! Klik jendela video lalu tekan 'q' atau 'ESC' untuk berhenti.")

while True:
    ret, frame = cap.read()
    if not ret:
        print("Gagal menangkap gambar dari kamera.")
        break

    waktu_sekarang = time.time()
    jam_sekarang = datetime.now().hour
    mode_malam = (jam_sekarang >= JAM_MULAI_MALAM or jam_sekarang < JAM_SELESAI_MALAM)

    # Gunakan tracker='bytetrack.yaml' agar tidak muncul WARNING not enough matching points
    results = model.track(frame, conf=0.5, persist=True, tracker="bytetrack.yaml", verbose=False)
    annotated_frame = frame.copy()

    daftar_deteksi = []
    jumlah_diam_kandidat = 0

    if results[0].boxes.id is not None:
        boxes = results[0].boxes.xyxy.cpu().numpy()
        track_ids = results[0].boxes.id.int().cpu().tolist()
        clss = results[0].boxes.cls.int().cpu().tolist()

        for box, track_id, cls_id in zip(boxes, track_ids, clss):
            x1, y1, x2, y2 = map(int, box)
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            nama_kelas = model.names[cls_id]

            if track_id not in data_ayam:
                data_ayam[track_id] = {"pos": (cx, cy), "mulai_diam": waktu_sekarang}
            else:
                prev_cx, prev_cy = data_ayam[track_id]["pos"]
                jarak = math.hypot(cx - prev_cx, cy - prev_cy)

                if jarak > TOLERANSI_GERAK:
                    data_ayam[track_id]["pos"] = (cx, cy)
                    data_ayam[track_id]["mulai_diam"] = waktu_sekarang

            durasi_diam = waktu_sekarang - data_ayam[track_id]["mulai_diam"]
            sedang_diam = (nama_kelas == "pasif" or durasi_diam >= BATAS_WAKTU_DIAM)

            if sedang_diam:
                jumlah_diam_kandidat += 1

            daftar_deteksi.append({
                "box": (x1, y1, x2, y2),
                "id": track_id,
                "durasi": durasi_diam,
                "sedang_diam": sedang_diam
            })

    tidur_berkelompok = (len(daftar_deteksi) >= 4 and jumlah_diam_kandidat >= len(daftar_deteksi) - 1)

    jumlah_aktif = 0
    jumlah_tidur = 0
    jumlah_pasif = 0

    for item in daftar_deteksi:
        x1, y1, x2, y2 = item["box"]
        track_id = item["id"]
        durasi = item["durasi"]

        if not item["sedang_diam"]:
            jumlah_aktif += 1
            warna = (0, 255, 0)
            label_teks = f"ID:{track_id} AKTIF"
        elif mode_malam or tidur_berkelompok:
            jumlah_tidur += 1
            warna = (255, 200, 0)
            label_teks = f"ID:{track_id} TIDUR ({int(durasi)}d)"
        else:
            jumlah_pasif += 1
            warna = (0, 140, 255)
            label_teks = f"ID:{track_id} PASIF ({int(durasi)}d)"

        cv2.rectangle(annotated_frame, (x1, y1), (x2, y2), warna, 2)
        cv2.putText(annotated_frame, label_teks, (x1, y1 - 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, warna, 2)

    total_ayam = len(daftar_deteksi)
    status_waktu = "MODE MALAM" if mode_malam else "MODE SIANG"

    cv2.putText(annotated_frame, f"Total Ayam: {total_ayam}/{TARGET_AYAM} [{status_waktu}]", (20, 35),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
    cv2.putText(annotated_frame, f"Aktif: {jumlah_aktif} | Tidur: {jumlah_tidur} | Pasif: {jumlah_pasif}", (20, 70),
                cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 0), 2)

    if jumlah_pasif > 0:
        cv2.putText(annotated_frame, f"INFO: {jumlah_pasif} AYAM PASIF/MENYENDIRI", (20, 105),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 140, 255), 2)

    if total_ayam < TARGET_AYAM:
        cv2.putText(annotated_frame, "PERINGATAN: JUMLAH AYAM KURANG!", (20, 145),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 3)
        winsound.Beep(1000, 200)

    cv2.imshow(NAMA_JENDELA, annotated_frame)

    # Bisa keluar dengan menekan tombol 'q' atau 'ESC'
    tombol = cv2.waitKey(1) & 0xFF
    if tombol == ord('q') or tombol == 27:
        break

cap.release()
cv2.destroyAllWindows()