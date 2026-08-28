import 'package:flutter/material.dart';

abstract final class AppRoutes {
  static const login = '/login';
  static const home = '/home';
  static const tasks = '/tasks';
  static const profile = '/profile';
  static const mode = '/mode';
  static const capture = '/capture';
  static const confirm = '/confirm';
  static const processing = '/processing';
  static const session = '/session';
  static const products = '/products';
}

void switchPrimaryDestination(BuildContext context, String route) {
  final current = ModalRoute.of(context)?.settings.name;
  if (current == route) return;
  Navigator.pushNamedAndRemoveUntil(context, route, (_) => false);
}

void startFromHome(BuildContext context, String route) {
  final navigator = Navigator.of(context);
  navigator.pushNamedAndRemoveUntil(AppRoutes.home, (_) => false);
  navigator.pushNamed(route);
}

void openAfterHome(BuildContext context, String route) {
  Navigator.pushNamedAndRemoveUntil(
    context,
    route,
    (candidate) => candidate.settings.name == AppRoutes.home,
  );
}

void exitCaptureToSession(BuildContext context) {
  openAfterHome(context, AppRoutes.session);
}

void finishCaptureFlow(BuildContext context) {
  openAfterHome(context, AppRoutes.processing);
}

void backOrHome(BuildContext context) {
  final navigator = Navigator.of(context);
  if (navigator.canPop()) {
    navigator.pop();
    return;
  }
  navigator.pushReplacementNamed(AppRoutes.home);
}

String? continuationRouteForSessionStatus(String status) => switch (status) {
  'DRAFT' || 'CAPTURING' || 'UPLOADING' => AppRoutes.capture,
  'NEEDS_INPUT' => AppRoutes.confirm,
  'PROCESSING' => AppRoutes.processing,
  _ => null,
};
