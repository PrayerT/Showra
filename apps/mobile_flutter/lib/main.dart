import 'package:flutter/material.dart';
import 'navigation.dart';
import 'prototype_screens.dart';
import 'root_screens.dart';
import 'screens.dart';
import 'theme.dart';
import 'showra_api.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await showraState.initialize();
  runApp(const ShowraApp());
}

class ShowraApp extends StatelessWidget {
  const ShowraApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Showra',
      debugShowCheckedModeBanner: false,
      theme: showraTheme,
      initialRoute: showraState.accessToken == null
          ? AppRoutes.login
          : showraState.organizationId == null
          ? AppRoutes.login
          : AppRoutes.home,
      routes: {
        AppRoutes.login: (_) => const PrototypeLoginScreen(),
        AppRoutes.home: (_) => const PrototypeCaptureHomeScreen(),
        AppRoutes.tasks: (_) => const TaskCenterScreen(),
        AppRoutes.profile: (_) => const ProfileScreen(),
        AppRoutes.mode: (_) => const PrototypeModeSelectionScreen(),
        AppRoutes.capture: (_) => const PrototypeCaptureScreen(),
        AppRoutes.confirm: (_) => const ConfirmationScreen(),
        AppRoutes.processing: (_) => const PrototypeIntakeCompleteScreen(),
        AppRoutes.session: (_) => const PrototypeProductDetailScreen(),
      },
    );
  }
}
