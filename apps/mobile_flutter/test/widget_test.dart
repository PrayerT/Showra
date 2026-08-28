import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:showra_mobile/main.dart';
import 'package:showra_mobile/batch_capture.dart';
import 'package:showra_mobile/login_defaults.dart';
import 'package:showra_mobile/prototype_screens.dart';
import 'package:showra_mobile/root_screens.dart';
import 'package:showra_mobile/screens.dart';
import 'package:showra_mobile/showra_api.dart';
import 'package:showra_mobile/theme.dart';

void main() {
  test('release login defaults are empty without injected credentials', () {
    final defaults = loginDefaults(debug: false, release: true);
    expect(defaults.email, isEmpty);
    expect(defaults.password, isEmpty);
  });

  test('production web does not use the local debug fallback', () {
    final defaults = loginDefaults(debug: true, release: true);
    expect(defaults.email, isEmpty);
    expect(defaults.password, isEmpty);
  });

  test('production web accepts explicitly injected demo credentials', () {
    final defaults = loginDefaults(
      debug: false,
      release: true,
      injectedEmail: 'factory@example.com',
      injectedPassword: 'factory-password',
    );
    expect(defaults.email, 'factory@example.com');
    expect(defaults.password, 'factory-password');
  });

  test('production web requires an HTTPS API', () {
    expect(
      validateApiConfiguration(
        baseUrl: 'http://showra-api.example/api/v1',
        web: true,
        release: true,
      ),
      isNotNull,
    );
    expect(
      validateApiConfiguration(
        baseUrl: 'https://showra-api.example/api/v1',
        web: true,
        release: true,
      ),
      isNull,
    );
  });

  testWidgets('renders the real login form', (tester) async {
    await tester.pumpWidget(const ShowraApp());
    expect(find.text('登录 Showra'), findsOneWidget);
    expect(find.text('工作邮箱'), findsOneWidget);
    expect(find.text('密码'), findsOneWidget);
    expect(find.text('登录'), findsOneWidget);
    expect(find.text('测试工厂'), findsOneWidget);
  });

  testWidgets('demo credentials prefill without logging in', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: PrototypeLoginScreen(
          testFactoryCredentials: LoginDefaults(
            email: 'factory@example.com',
            password: 'factory-password',
          ),
        ),
      ),
    );

    final fields = tester.widgetList<TextField>(find.byType(TextField));
    expect(fields.elementAt(0).controller?.text, 'factory@example.com');
    expect(fields.elementAt(1).controller?.text, 'factory-password');
    expect(find.text('已填入测试工厂账号'), findsOneWidget);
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
      expect(find.text('批量拍摄入库'), findsOneWidget);
      expect(find.text('精细采集'), findsOneWidget);

      await pumpAt(const Size(667, 375), textScale: 1.5);
    },
  );

  test('batch group bounds contain every same-product box', () {
    final bounds = groupBounds([
      BatchBox(
        objectId: 'one',
        hintLabel: '泵候选',
        groupId: 'A',
        left: .1,
        top: .2,
        right: .4,
        bottom: .5,
        confidence: .9,
      ),
      BatchBox(
        objectId: 'two',
        hintLabel: '泵候选',
        groupId: 'A',
        left: .5,
        top: .1,
        right: .9,
        bottom: .8,
        confidence: .9,
      ),
    ]);

    expect(bounds.left, .1);
    expect(bounds.top, .1);
    expect(bounds.right, .9);
    expect(bounds.bottom, .8);
  });

  testWidgets(
    'live batch capture remains usable on small and landscape phones',
    (tester) async {
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      tester.view.devicePixelRatio = 1;

      Future<void> pumpAt(Size size, {double textScale = 1}) async {
        tester.view.physicalSize = size;
        await tester.pumpWidget(
          MaterialApp(
            theme: showraTheme,
            builder: (context, child) => MediaQuery(
              data: MediaQuery.of(context).copyWith(
                textScaler: TextScaler.linear(textScale),
                disableAnimations: true,
              ),
              child: child!,
            ),
            home: const BatchCaptureScreen(),
          ),
        );
        await tester.pump();
        expect(tester.takeException(), isNull);
        expect(find.text('实时批量识别'), findsOneWidget);
        expect(find.text('拍摄后严格合并完全同款'), findsOneWidget);
      }

      await pumpAt(const Size(375, 667));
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
