import 'package:flutter/material.dart';

const ink = Color(0xFF0F172A);
const slate = Color(0xFF334155);
const muted = Color(0xFF64748B);
const canvas = Color(0xFFF8FAFC);
const border = Color(0xFFE2E8F0);
const emerald = Color(0xFF059669);
const emeraldDark = Color(0xFF047857);
const surfaceDark = Color(0xFF172033);
const warning = Color(0xFFD97706);
const danger = Color(0xFFDC2626);

abstract final class ShowraMotion {
  static const fast = Duration(milliseconds: 140);
  static const standard = Duration(milliseconds: 220);
  static const slow = Duration(milliseconds: 320);
  static const enterCurve = Curves.easeOutCubic;
  static const exitCurve = Curves.easeInCubic;
  static const standardCurve = Curves.easeInOutCubic;
}

Duration showraMotionDuration(BuildContext context, Duration duration) =>
    MediaQuery.disableAnimationsOf(context) ? Duration.zero : duration;

class ShowraMotionSwitcher extends StatelessWidget {
  const ShowraMotionSwitcher({super.key, required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) => AnimatedSwitcher(
    duration: showraMotionDuration(context, ShowraMotion.standard),
    reverseDuration: showraMotionDuration(context, ShowraMotion.fast),
    switchInCurve: ShowraMotion.enterCurve,
    switchOutCurve: ShowraMotion.exitCurve,
    transitionBuilder: (child, animation) => FadeTransition(
      opacity: animation,
      child: SlideTransition(
        position: Tween<Offset>(
          begin: const Offset(0.025, 0),
          end: Offset.zero,
        ).animate(animation),
        child: child,
      ),
    ),
    child: child,
  );
}

class ShowraPageTransitionsBuilder extends PageTransitionsBuilder {
  const ShowraPageTransitionsBuilder();

  @override
  Widget buildTransitions<T>(
    PageRoute<T> route,
    BuildContext context,
    Animation<double> animation,
    Animation<double> secondaryAnimation,
    Widget child,
  ) {
    if (MediaQuery.disableAnimationsOf(context)) return child;
    final curved = CurvedAnimation(
      parent: animation,
      curve: ShowraMotion.enterCurve,
      reverseCurve: ShowraMotion.exitCurve,
    );
    return FadeTransition(
      opacity: curved,
      child: SlideTransition(
        position: Tween<Offset>(
          begin: const Offset(0.04, 0),
          end: Offset.zero,
        ).animate(curved),
        child: child,
      ),
    );
  }
}

final showraTheme = ThemeData(
  useMaterial3: true,
  scaffoldBackgroundColor: canvas,
  colorScheme: const ColorScheme.light(
    primary: emerald,
    onPrimary: Colors.white,
    secondary: slate,
    surface: Colors.white,
    onSurface: ink,
    error: danger,
  ),
  fontFamily: 'PingFang SC',
  pageTransitionsTheme: const PageTransitionsTheme(
    builders: {
      TargetPlatform.android: ShowraPageTransitionsBuilder(),
      TargetPlatform.iOS: ShowraPageTransitionsBuilder(),
      TargetPlatform.macOS: ShowraPageTransitionsBuilder(),
      TargetPlatform.windows: ShowraPageTransitionsBuilder(),
      TargetPlatform.linux: ShowraPageTransitionsBuilder(),
      TargetPlatform.fuchsia: ShowraPageTransitionsBuilder(),
    },
  ),
  textTheme: const TextTheme(
    headlineLarge: TextStyle(
      fontSize: 32,
      height: 1.12,
      fontWeight: FontWeight.w800,
      letterSpacing: -1.1,
    ),
    headlineMedium: TextStyle(
      fontSize: 25,
      height: 1.15,
      fontWeight: FontWeight.w800,
      letterSpacing: -.7,
    ),
    titleLarge: TextStyle(fontSize: 18, fontWeight: FontWeight.w700),
    titleMedium: TextStyle(fontSize: 15, fontWeight: FontWeight.w700),
    bodyLarge: TextStyle(fontSize: 15, height: 1.6),
    bodyMedium: TextStyle(fontSize: 13, height: 1.55),
    bodySmall: TextStyle(fontSize: 11, height: 1.45, color: muted),
    labelLarge: TextStyle(fontSize: 13, fontWeight: FontWeight.w700),
  ),
  appBarTheme: const AppBarTheme(
    elevation: 0,
    scrolledUnderElevation: 0,
    centerTitle: false,
    backgroundColor: canvas,
    foregroundColor: ink,
    titleTextStyle: TextStyle(
      color: ink,
      fontSize: 17,
      fontWeight: FontWeight.w700,
    ),
  ),
  filledButtonTheme: FilledButtonThemeData(
    style: FilledButton.styleFrom(
      minimumSize: const Size(48, 50),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
      textStyle: const TextStyle(fontSize: 13, fontWeight: FontWeight.w700),
    ),
  ),
  outlinedButtonTheme: OutlinedButtonThemeData(
    style: OutlinedButton.styleFrom(
      minimumSize: const Size(48, 48),
      foregroundColor: slate,
      side: const BorderSide(color: Color(0xFFCBD5E1)),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
      textStyle: const TextStyle(fontSize: 13, fontWeight: FontWeight.w700),
    ),
  ),
  inputDecorationTheme: InputDecorationTheme(
    filled: true,
    fillColor: Colors.white,
    contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 13),
    border: OutlineInputBorder(
      borderRadius: BorderRadius.circular(9),
      borderSide: const BorderSide(color: border),
    ),
    enabledBorder: OutlineInputBorder(
      borderRadius: BorderRadius.circular(9),
      borderSide: const BorderSide(color: border),
    ),
    focusedBorder: OutlineInputBorder(
      borderRadius: BorderRadius.circular(9),
      borderSide: const BorderSide(color: emerald, width: 1.5),
    ),
    labelStyle: const TextStyle(color: muted, fontSize: 13),
  ),
);
