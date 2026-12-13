import 'package:flutter/material.dart';
import 'package:firebase_core/firebase_core.dart';
import 'firebase_options.dart';
import 'pages/login_page.dart';
import 'pages/dashboard_page.dart';

void main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await Firebase.initializeApp(
    options: DefaultFirebaseOptions.currentPlatform,
  );
  runApp(const ChivoApp());
}

class ChivoApp extends StatelessWidget {
  const ChivoApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'CHIVO App',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        primarySwatch: Colors.green,
        scaffoldBackgroundColor: const Color(0xFFF9FAF7),
      ),
      initialRoute: '/',
      routes: {
        '/': (context) => const LoginPage(),
        '/expo': (context) => const DashboardPage(
              userEmail: 'pengunjung@expo-chivo.id',
              userName: 'Pengunjung Expo CHIVO',
              isVisitor: true, // Mode Read-Only (Tanpa CRUD)
            ),
      },
    );
  }
}