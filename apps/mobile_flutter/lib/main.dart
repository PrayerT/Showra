import 'package:flutter/material.dart';
import 'navigation.dart';
import 'batch_capture.dart';
import 'products_screen.dart';
import 'prototype_screens.dart';
import 'root_screens.dart';
import 'screens.dart';
import 'theme.dart';
import 'showra_api.dart';

const _deviceTestBatchCapture = bool.fromEnvironment(
  'SHOWRA_DEVICE_TEST_BATCH_CAPTURE',
);

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final configurationError = validateApiConfiguration();
  if (configurationError != null) {
    runApp(_ConfigurationErrorApp(message: configurationError));
    return;
  }
  await showraState.initialize();
  if (_deviceTestBatchCapture &&
      showraState.accessToken != null &&
      showraState.organizationId != null) {
    showraState.setBatchCapture(true);
  }
  runApp(const ShowraApp());
}

class _ConfigurationErrorApp extends StatelessWidget {
  const _ConfigurationErrorApp({required this.message});

  final String message;

  @override
  Widget build(BuildContext context) => MaterialApp(
    debugShowCheckedModeBanner: false,
    theme: showraTheme,
    home: Scaffold(
      body: SafeArea(
        child: Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const Icon(Icons.cloud_off_outlined, size: 48),
                const SizedBox(height: 16),
                const Text(
                  'Showra 配置不完整',
                  style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 8),
                Text(message, textAlign: TextAlign.center),
              ],
            ),
          ),
        ),
      ),
    ),
  );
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
          : _deviceTestBatchCapture
          ? AppRoutes.capture
          : AppRoutes.home,
      routes: {
        AppRoutes.login: (_) => const PrototypeLoginScreen(),
        AppRoutes.home: (_) => const PrototypeCaptureHomeScreen(),
        AppRoutes.tasks: (_) => const TaskCenterScreen(),
        AppRoutes.profile: (_) => const ProfileScreen(),
        AppRoutes.mode: (_) => const PrototypeModeSelectionScreen(),
        AppRoutes.capture: (_) => showraState.batchCaptureEnabled
            ? const BatchCaptureScreen()
            : const PrototypeCaptureScreen(),
        AppRoutes.confirm: (_) => const ConfirmationScreen(),
        AppRoutes.processing: (_) => const PrototypeIntakeCompleteScreen(),
        AppRoutes.session: (_) => const PrototypeProductDetailScreen(),
        AppRoutes.products: (_) => const ProductManagementScreen(),
      },
    );
  }
}
