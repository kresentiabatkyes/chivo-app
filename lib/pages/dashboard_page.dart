import 'dart:async';
import 'dart:io';
import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:firebase_database/firebase_database.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';

class DashboardPage extends StatefulWidget {
  final String userEmail;
  final String userName;

  const DashboardPage({
    super.key,
    required this.userEmail,
    required this.userName,
  });

  @override
  State<DashboardPage> createState() => _DashboardPageState();
}

class _DashboardPageState extends State<DashboardPage> {
  int _currentIndex = 0;
  bool _isCameraConnected = true;

  // Alamat IPv4 aktif laptop (10.174.195.79) untuk live stream Flask
  final String _streamUrl = 'http://10.174.195.79:5000/video_feed';

  final DatabaseReference _sensorRef = FirebaseDatabase.instanceFor(
    app: FirebaseDatabase.instance.app,
    databaseURL: 'https://chivo-996da-default-rtdb.asia-southeast1.firebasedatabase.app',
  ).ref('sensor_data');

  final DatabaseReference _notifRef = FirebaseDatabase.instanceFor(
    app: FirebaseDatabase.instance.app,
    databaseURL: 'https://chivo-996da-default-rtdb.asia-southeast1.firebasedatabase.app',
  ).ref('notifikasi');

  final FlutterLocalNotificationsPlugin _localNotif = FlutterLocalNotificationsPlugin();
  StreamSubscription<DatabaseEvent>? _notifSubscription;
  final Set<String> _knownNotifKeys = {};
  bool _isInitialLoad = true;

  @override
  void initState() {
    super.initState();
    _initNotification();
  }

  Future<void> _initNotification() async {
    const AndroidInitializationSettings androidSettings =
        AndroidInitializationSettings('@mipmap/ic_launcher');

    const InitializationSettings initSettings =
        InitializationSettings(android: androidSettings);

    await _localNotif.initialize(settings: initSettings);

    await _localNotif
        .resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>()
        ?.requestNotificationsPermission();

    _listenForNewAlerts();
  }

  void _listenForNewAlerts() {
    _notifSubscription = _notifRef.limitToLast(15).onValue.listen((event) {
      if (event.snapshot.value == null) {
        _isInitialLoad = false;
        return;
      }

      final data = event.snapshot.value as Map;

      if (_isInitialLoad) {
        data.forEach((key, _) => _knownNotifKeys.add(key.toString()));
        _isInitialLoad = false;
        return;
      }

      data.forEach((key, value) {
        String keyStr = key.toString();
        if (!_knownNotifKeys.contains(keyStr) && value is Map) {
          _knownNotifKeys.add(keyStr);

          String judul = (value['judul'] ?? 'Peringatan Kandang A').toString();
          String pesan = (value['pesan'] ?? 'Terdeteksi anomali pada kandang!').toString();

          _showBannerNotification(judul, pesan);
        }
      });
    });
  }

  Future<void> _showBannerNotification(String judul, String pesan) async {
    const AndroidNotificationDetails androidDetails = AndroidNotificationDetails(
      'chivo_alert_channel',
      'Peringatan Kandang CHIVO',
      channelDescription: 'Notifikasi otomatis kondisi kandang dan kamera CHIVO',
      importance: Importance.max,
      priority: Priority.high,
      playSound: true,
      enableVibration: true,
    );

    const NotificationDetails details = NotificationDetails(android: androidDetails);

    await _localNotif.show(
      id: DateTime.now().millisecondsSinceEpoch ~/ 1000,
      title: judul,
      body: pesan,
      notificationDetails: details,
    );
  }

  String _formatWaktuSekarang() {
    final now = DateTime.now();
    String twoDigits(int n) => n.toString().padLeft(2, '0');
    return "${twoDigits(now.hour)}:${twoDigits(now.minute)}:${twoDigits(now.second)} - ${twoDigits(now.day)}/${twoDigits(now.month)}/${now.year}";
  }

  // Dipanggil otomatis saat MjpegStreamView mendeteksi kamera/stream terputus
  void _handleCameraStatusChanged(bool isConnected) {
    if (_isCameraConnected != isConnected) {
      setState(() {
        _isCameraConnected = isConnected;
      });

      if (!isConnected) {
        const judul = 'Koneksi Kamera Terputus';
        const pesan = 'Kamera belum terhubung. Cek koneksi Wi-Fi, IP laptop, atau perangkat kamera!';

        // 1. Tampilkan banner notifikasi di HP
        _showBannerNotification(judul, pesan);

        // 2. Simpan ke Firebase agar langsung muncul di halaman RIWAYAT PERINGATAN
        final newRef = _notifRef.push();
        if (newRef.key != null) {
          _knownNotifKeys.add(newRef.key!);
        }
        newRef.set({
          'tipe': 'Critical Alert',
          'judul': judul,
          'pesan': pesan,
          'waktu': _formatWaktuSekarang(),
        });
      }
    }
  }

  @override
  void dispose() {
    _notifSubscription?.cancel();
    super.dispose();
  }

  void _showLogoutDialog(BuildContext context) {
    showDialog(
      context: context,
      builder: (BuildContext context) {
        return AlertDialog(
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
          title: const Text(
            "Konfirmasi Keluar",
            style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
          ),
          content: const Text(
            "Apakah kamu yakin ingin keluar dari aplikasi?",
            style: TextStyle(fontSize: 14, color: Colors.black87),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text(
                "Tidak",
                style: TextStyle(color: Colors.grey, fontWeight: FontWeight.bold),
              ),
            ),
            ElevatedButton(
              style: ElevatedButton.styleFrom(
                backgroundColor: Colors.red,
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
              ),
              onPressed: () {
                Navigator.pop(context);
                Navigator.pushNamedAndRemoveUntil(context, '/', (route) => false);
              },
              child: const Text(
                "Ya, Keluar",
                style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold),
              ),
            ),
          ],
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    String displayName = widget.userName.isNotEmpty ? widget.userName : 'Peternak CHIVO';

    return Scaffold(
      backgroundColor: const Color(0xFFF9FAF7),
      appBar: AppBar(
        title: const Text(
          "CHIVO",
          style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 20),
        ),
        backgroundColor: const Color(0xFF2E7D32),
        iconTheme: const IconThemeData(color: Colors.white),
        elevation: 0,
      ),
      drawer: Drawer(
        child: ListView(
          padding: EdgeInsets.zero,
          children: [
            UserAccountsDrawerHeader(
              accountName: Text(
                displayName,
                style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 16, color: Colors.white),
              ),
              accountEmail: Text(
                widget.userEmail,
                style: const TextStyle(fontSize: 13, color: Colors.white70),
              ),
              currentAccountPicture: const CircleAvatar(
                backgroundColor: Colors.white,
                child: Icon(Icons.pets, size: 40, color: Color(0xFF2E7D32)),
              ),
              decoration: const BoxDecoration(
                color: Color(0xFF2E7D32),
              ),
            ),
            ListTile(
              leading: const Icon(Icons.home, color: Color(0xFF2E7D32)),
              title: const Text('Home', style: TextStyle(fontWeight: FontWeight.w500, color: Colors.black87)),
              onTap: () {
                Navigator.pop(context);
                setState(() => _currentIndex = 0);
              },
            ),
            ListTile(
              leading: const Icon(Icons.logout, color: Colors.red),
              title: const Text('Keluar', style: TextStyle(color: Colors.red, fontWeight: FontWeight.w500)),
              onTap: () {
                Navigator.pop(context);
                _showLogoutDialog(context);
              },
            ),
          ],
        ),
      ),
      body: IndexedStack(
        index: _currentIndex,
        children: [
          // ==========================================
          // TAB 0: DASHBOARD MONITORING & LIVE STREAM
          // ==========================================
          StreamBuilder<DatabaseEvent>(
            stream: _sensorRef.onValue,
            builder: (context, snapshot) {
              if (snapshot.connectionState == ConnectionState.waiting) {
                return const Center(child: CircularProgressIndicator(color: Color(0xFF2E7D32)));
              }

              String statusKandang = "NYAMAN";
              int totalAyam = 0;
              int ayamAktif = 0;
              int ayamPasif = 0;
              String persentaseAktif = "0%";

              if (snapshot.hasData && snapshot.data!.snapshot.value != null) {
                final dataValue = snapshot.data!.snapshot.value;
                if (dataValue is Map) {
                  totalAyam = int.tryParse(dataValue['total_ayam']?.toString() ?? '0') ?? 0;
                  ayamAktif = int.tryParse(dataValue['jumlah_ayam_aktif']?.toString() ?? '0') ?? 0;
                  ayamPasif = int.tryParse(dataValue['jumlah_ayam_pasif']?.toString() ?? '0') ?? 0;

                  if (dataValue['status_kandang'] != null) {
                    statusKandang = dataValue['status_kandang'].toString();
                  }

                  if (totalAyam == 0 && (ayamAktif > 0 || ayamPasif > 0)) {
                    totalAyam = ayamAktif + ayamPasif;
                  }
                  if (totalAyam > 0) {
                    double p = (ayamAktif / totalAyam) * 100;
                    persentaseAktif = "${p.toStringAsFixed(0)}%";
                  }
                }
              }

              // Jika stream kamera terputus, otomatis tampilkan status KAMERA MATI
              if (!_isCameraConnected) {
                statusKandang = "KAMERA MATI";
              }

              bool isNyaman = statusKandang.trim().toUpperCase() == "NYAMAN";
              Color statusColor = isNyaman ? const Color(0xFF2E7D32) : Colors.red;
              Color dotColor = isNyaman ? Colors.green : Colors.red;

              return SingleChildScrollView(
                child: Column(
                  children: [
                    // Kotak Live Stream Video MJPEG (Layar abu-abu gelap saat terputus)
                    Container(
                      width: double.infinity,
                      height: 220,
                      color: const Color(0xFF262626),
                      child: Stack(
                        fit: StackFit.expand,
                        children: [
                          MjpegStreamView(
                            streamUrl: _streamUrl,
                            onStatusChanged: _handleCameraStatusChanged,
                          ),
                          Positioned(
                            top: 12,
                            left: 12,
                            child: Container(
                              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                              decoration: BoxDecoration(
                                color: _isCameraConnected ? Colors.red : Colors.grey.shade700,
                                borderRadius: BorderRadius.circular(4),
                              ),
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Icon(
                                    Icons.circle,
                                    size: 8,
                                    color: _isCameraConnected ? Colors.white : Colors.white54,
                                  ),
                                  const SizedBox(width: 4),
                                  Text(
                                    _isCameraConnected ? "LIVE" : "OFFLINE",
                                    style: const TextStyle(
                                      color: Colors.white,
                                      fontSize: 12,
                                      fontWeight: FontWeight.bold,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 16),

                    // Card Status Kenyamanan
                    Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 16.0),
                      child: Container(
                        padding: const EdgeInsets.all(16),
                        decoration: BoxDecoration(
                          color: Colors.white,
                          borderRadius: BorderRadius.circular(12),
                          boxShadow: [
                            BoxShadow(
                              color: Colors.black.withOpacity(0.05),
                              blurRadius: 5,
                              offset: const Offset(0, 2),
                            ),
                          ],
                        ),
                        child: Row(
                          mainAxisAlignment: MainAxisAlignment.spaceBetween,
                          children: [
                            Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                const Text("Real-time Status", style: TextStyle(color: Colors.black54, fontSize: 12)),
                                const SizedBox(height: 4),
                                Row(
                                  children: [
                                    Text(
                                      statusKandang,
                                      style: TextStyle(color: statusColor, fontWeight: FontWeight.bold, fontSize: 20),
                                    ),
                                    const SizedBox(width: 8),
                                    Container(
                                      width: 10,
                                      height: 10,
                                      decoration: BoxDecoration(color: dotColor, shape: BoxShape.circle),
                                    ),
                                  ],
                                ),
                                const SizedBox(height: 2),
                                const Text("Status Kenyamanan Kandang", style: TextStyle(color: Colors.black45, fontSize: 11)),
                              ],
                            ),
                            Column(
                              children: [
                                Text(persentaseAktif, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.bold, color: Colors.black87)),
                                const Text("Aktif", style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: Colors.black54)),
                              ],
                            ),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 12),

                    // Card Statistik Ayam
                    Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 16.0),
                      child: Container(
                        padding: const EdgeInsets.symmetric(vertical: 16, horizontal: 8),
                        decoration: BoxDecoration(
                          color: Colors.white,
                          borderRadius: BorderRadius.circular(12),
                          boxShadow: [
                            BoxShadow(
                              color: Colors.black.withOpacity(0.05),
                              blurRadius: 5,
                              offset: const Offset(0, 2),
                            ),
                          ],
                        ),
                        child: Row(
                          mainAxisAlignment: MainAxisAlignment.spaceAround,
                          children: [
                            Column(
                              children: [
                                const Text("Total Ayam", style: TextStyle(color: Colors.black54, fontSize: 12)),
                                const SizedBox(height: 6),
                                Text("$totalAyam", style: const TextStyle(fontSize: 20, fontWeight: FontWeight.bold, color: Colors.black87)),
                              ],
                            ),
                            Container(height: 30, width: 1, color: Colors.black12),
                            Column(
                              children: [
                                const Text("Ayam Aktif", style: TextStyle(color: Colors.black54, fontSize: 12)),
                                const SizedBox(height: 6),
                                Text("$ayamAktif", style: const TextStyle(fontSize: 20, fontWeight: FontWeight.bold, color: Colors.black87)),
                              ],
                            ),
                            Container(height: 30, width: 1, color: Colors.black12),
                            Column(
                              children: [
                                const Text("Ayam Pasif", style: TextStyle(color: Colors.black54, fontSize: 12)),
                                const SizedBox(height: 6),
                                Text("$ayamPasif", style: const TextStyle(fontSize: 20, fontWeight: FontWeight.bold, color: Colors.black87)),
                              ],
                            ),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 20),
                  ],
                ),
              );
            },
          ),

          // ==========================================
          // TAB 1: RIWAYAT NOTIFIKASI (KAMERA & KANDANG)
          // ==========================================
          StreamBuilder<DatabaseEvent>(
            stream: _notifRef.limitToLast(20).onValue,
            builder: (context, snapshot) {
              if (snapshot.connectionState == ConnectionState.waiting) {
                return const Center(child: CircularProgressIndicator(color: Color(0xFF2E7D32)));
              }

             var notifList = [];
              if (snapshot.hasData && snapshot.data!.snapshot.value != null) {
                final data = snapshot.data!.snapshot.value as Map;
                final sortedKeys = data.keys.toList()..sort();
                for (var key in sortedKeys) {
                  final value = data[key];
                  if (value is Map) {
                    notifList.add({
                      'judul': (value['judul'] ?? 'Peringatan Kandang A').toString(),
                      'pesan': (value['pesan'] ?? '').toString(),
                      'waktu': (value['waktu'] ?? '').toString(),
                    });
                  }
                }
              }
              final reversedList = notifList.reversed.toList();

              return ListView(
                padding: const EdgeInsets.all(16),
                children: [
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      const Text(
                        "RIWAYAT PERINGATAN",
                        style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold, color: Colors.black54),
                      ),
                      if (reversedList.isNotEmpty)
                        GestureDetector(
                          onTap: () => _notifRef.remove(),
                          child: const Text(
                            "Bersihkan",
                            style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold, color: Colors.red),
                          ),
                        ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  if (reversedList.isEmpty)
                    Container(
                      padding: const EdgeInsets.all(14),
                      decoration: BoxDecoration(
                        color: Colors.green.shade50,
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(color: Colors.green.shade200),
                      ),
                      child: const Row(
                        children: [
                          Icon(Icons.check_circle_outline, color: Color(0xFF2E7D32), size: 20),
                          SizedBox(width: 8),
                          Expanded(
                            child: Text(
                              "Kondisi kandang aman. Belum ada peringatan anomali.",
                              style: TextStyle(fontSize: 13, color: Colors.black87),
                            ),
                          ),
                        ],
                      ),
                    )
                  else
                    ...reversedList.map(
                      (item) => Container(
                        margin: const EdgeInsets.only(bottom: 12),
                        padding: const EdgeInsets.all(14),
                        decoration: BoxDecoration(
                          color: Colors.red.shade50,
                          borderRadius: BorderRadius.circular(12),
                          border: Border.all(color: Colors.red.shade200),
                        ),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            const Row(
                              children: [
                                Icon(Icons.warning_amber_rounded, color: Colors.red, size: 20),
                                SizedBox(width: 8),
                                Text(
                                  "Critical Alert",
                                  style: TextStyle(color: Colors.red, fontWeight: FontWeight.bold, fontSize: 14),
                                ),
                              ],
                            ),
                            const SizedBox(height: 8),
                            Text(
                              item['judul'] ?? '',
                              style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 15, color: Colors.black87),
                            ),
                            const SizedBox(height: 4),
                            Text(
                              item['pesan'] ?? '',
                              style: const TextStyle(fontSize: 13, color: Colors.black54),
                            ),
                            const SizedBox(height: 8),
                            Text(
                              item['waktu'] ?? '',
                              style: const TextStyle(fontSize: 11, color: Colors.black38),
                            ),
                          ],
                        ),
                      ),
                    ),
                ],
              );
            },
          ),
        ],
      ),
      bottomNavigationBar: BottomNavigationBar(
        currentIndex: _currentIndex,
        selectedItemColor: const Color(0xFF2E7D32),
        unselectedItemColor: Colors.grey,
        onTap: (index) {
          setState(() {
            _currentIndex = index;
          });
        },
        items: const [
          BottomNavigationBarItem(
            icon: Icon(Icons.home),
            label: 'Utama',
          ),
          BottomNavigationBarItem(
            icon: Icon(Icons.notifications),
            label: 'Notifikasi',
          ),
        ],
      ),
    );
  }
}

// ============================================================
// WIDGET PEMUTAR LIVE STREAM MJPEG DENGAN WATCHDOG 3 DETIK
// ============================================================
class MjpegStreamView extends StatefulWidget {
  final String streamUrl;
  final ValueChanged<bool>? onStatusChanged;

  const MjpegStreamView({
    super.key,
    required this.streamUrl,
    this.onStatusChanged,
  });

  @override
  State<MjpegStreamView> createState() => _MjpegStreamViewState();
}

class _MjpegStreamViewState extends State<MjpegStreamView> {
  Uint8List? _currentFrame;
  bool _hasError = false;
  HttpClient? _httpClient;
  bool _isDisposed = false;
  DateTime _lastFrameTime = DateTime.now();
  Timer? _watchdogTimer;

  @override
  void initState() {
    super.initState();
    _startWatchdog();
    _startStream();
  }

  void _setOfflineState() {
    if (mounted && !_isDisposed) {
      if (_currentFrame != null || !_hasError) {
        setState(() {
          _currentFrame = null;
          _hasError = true;
        });
      }
      widget.onStatusChanged?.call(false);
    }
  }

  void _startWatchdog() {
    _watchdogTimer = Timer.periodic(const Duration(seconds: 1), (timer) {
      if (_isDisposed) {
        timer.cancel();
        return;
      }

      final selisihDetik = DateTime.now().difference(_lastFrameTime).inSeconds;
      if (selisihDetik >= 3) {
        _httpClient?.close(force: true);
        _setOfflineState();
      }
    });
  }

  Future<void> _startStream() async {
    while (!_isDisposed) {
      try {
        _httpClient = HttpClient();
        _httpClient!.connectionTimeout = const Duration(seconds: 3);
        final request = await _httpClient!.getUrl(Uri.parse(widget.streamUrl));
        final response = await request.close().timeout(const Duration(seconds: 3));

        final List<int> buffer = [];
        await for (final chunk in response.timeout(const Duration(seconds: 3))) {
          if (_isDisposed) break;
          buffer.addAll(chunk);

          while (true) {
            int start = -1;
            for (int i = 0; i < buffer.length - 1; i++) {
              if (buffer[i] == 0xFF && buffer[i + 1] == 0xD8) {
                start = i;
                break;
              }
            }
            if (start == -1) {
              if (buffer.length > 200000) buffer.clear();
              break;
            }

            int end = -1;
            for (int i = start + 2; i < buffer.length - 1; i++) {
              if (buffer[i] == 0xFF && buffer[i + 1] == 0xD9) {
                end = i + 2;
                break;
              }
            }
            if (end == -1) break;

            final frameBytes = Uint8List.fromList(buffer.sublist(start, end));
            buffer.removeRange(0, end);

            _lastFrameTime = DateTime.now();

            if (mounted && !_isDisposed) {
              setState(() {
                _currentFrame = frameBytes;
                _hasError = false;
              });
              widget.onStatusChanged?.call(true);
            }
          }
        }
      } catch (_) {
        _setOfflineState();
        await Future.delayed(const Duration(seconds: 2));
      } finally {
        _httpClient?.close(force: true);
      }
    }
  }

  @override
  void dispose() {
    _isDisposed = true;
    _watchdogTimer?.cancel();
    _httpClient?.close(force: true);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (_currentFrame != null && !_hasError) {
      return Image.memory(
        _currentFrame!,
        fit: BoxFit.cover,
        gaplessPlayback: true,
      );
    }

    if (_hasError) {
      return const Center(
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Icon(Icons.videocam_off, size: 50, color: Colors.white70),
            SizedBox(height: 8),
            Text(
              "Kamera belum terhubung (Cek IP / Wi-Fi)",
              style: TextStyle(color: Colors.white70, fontSize: 13),
            ),
          ],
        ),
      );
    }

    return const Center(
      child: CircularProgressIndicator(color: Colors.white),
    );
  }
}