import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:showra_mobile/main.dart';
import 'package:showra_mobile/login_defaults.dart';
import 'package:showra_mobile/prototype_screens.dart';
import 'package:showra_mobile/root_screens.dart';
import 'package:showra_mobile/screens.dart';

void main() {
  test('release login defaults are always empty', () {
    final defaults = loginDefaults(debug: false);
    expect(defaults.email, isEmpty);
    expect(defaults.password, isEmpty);
  });

  testWidgets('renders the real login form', (tester) async {
    await tester.pumpWidget(const ShowraApp());
    expect(find.text('登录 Showra'), findsOneWidget);
    expect(find.text('工作邮箱'), findsOneWidget);
    expect(find.text('密码'), findsOneWidget);
    expect(find.text('登录'), findsOneWidget);
  });

  testWidgets('fast intake is the default and adapts to small screens', (
    tester,
  ) async {
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    tester.view.devicePixelRatio = 1;

    Future<void> pumpAt(Size size, {double textScale = 1}) async {
      tester.view.physicalSize = size;
      await tester.pumpWidget(
        MaterialApp(
          builder: (context, child) => MediaQuery(
            data: MediaQuery.of(context).copyWith(
              textScaler: TextScaler.linear(textScale),
              disableAnimations: true,
            ),
            child: child!,
          ),
          home: const ModeSelectionScreen(),
        ),
      );
      await tester.pump();
      expect(tester.takeException(), isNull);
    }

    await pumpAt(const Size(375, 667));
    expect(find.text('极速入库'), findsOneWidget);
    expect(find.text('约 10 秒'), findsOneWidget);
    expect(find.text('无需质检 · 无需回答问题 · 信息稍后补充'), findsOneWidget);

    await pumpAt(const Size(667, 375), textScale: 2);
  });

  testWidgets(
    'prototype mode page remains usable on small and landscape phones',
    (tester) async {
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      tester.view.devicePixelRatio = 1;

      Future<void> pumpAt(Size size, {double textScale = 1}) async {
        tester.view.physicalSize = size;
        await tester.pumpWidget(
          MaterialApp(
            builder: (context, child) => MediaQuery(
              data: MediaQuery.of(context).copyWith(
                textScaler: TextScaler.linear(textScale),
                disableAnimations: true,
              ),
              child: child!,
            ),
            home: const PrototypeModeSelectionScreen(),
          ),
        );
        await tester.pump();
        expect(tester.takeException(), isNull);
      }

      await pumpAt(const Size(375, 667));
      expect(find.text('拍一张，立即入库'), findsOneWidget);
      expect(find.text('开始拍摄'), findsOneWidget);
      expect(find.text('精细采集'), findsOneWidget);

      await pumpAt(const Size(667, 375), textScale: 1.5);
    },
  );

  testWidgets('root task and profile pages adapt to phone layouts', (
    tester,
  ) async {
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    tester.view.devicePixelRatio = 1;

    Future<void> pumpPage(
      Widget page,
      Size size, {
      double textScale = 1,
    }) async {
      tester.view.physicalSize = size;
      await tester.pumpWidget(
        MaterialApp(
          builder: (context, child) => MediaQuery(
            data: MediaQuery.of(context).copyWith(
              textScaler: TextScaler.linear(textScale),
              disableAnimations: true,
            ),
            child: child!,
          ),
          home: page,
        ),
      );
      await tester.pump();
      expect(tester.takeException(), isNull);
    }

    await pumpPage(const TaskCenterScreen(), const Size(375, 667));
    expect(find.text('会话与后台任务'), findsOneWidget);

    await pumpPage(const ProfileScreen(), const Size(667, 375), textScale: 2);
    expect(find.text('账号与工作空间'), findsOneWidget);
  });
}
