import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:showra_mobile/navigation.dart';
import 'package:showra_mobile/widgets.dart';

void main() {
  testWidgets('saving a capture removes the camera from back history', (
    tester,
  ) async {
    await tester.pumpWidget(_navigationHarness());

    await tester.tap(find.text('new capture'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('start camera'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('save and exit'));
    await tester.pumpAndSettle();

    expect(find.text('session detail'), findsOneWidget);
    await tester.tap(find.byIcon(Icons.arrow_back));
    await tester.pumpAndSettle();
    expect(find.text('home'), findsOneWidget);
    expect(find.text('camera'), findsNothing);
    expect(find.text('mode'), findsNothing);
  });

  testWidgets('submitting clears every completed capture step', (tester) async {
    await tester.pumpWidget(_navigationHarness());

    await tester.tap(find.text('new capture'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('start camera'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('review information'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('submit'));
    await tester.pumpAndSettle();

    expect(find.text('processing'), findsOneWidget);
    await tester.tap(find.byIcon(Icons.arrow_back));
    await tester.pumpAndSettle();
    expect(find.text('home'), findsOneWidget);
    expect(find.text('confirmation'), findsNothing);
    expect(find.text('camera'), findsNothing);
    expect(find.text('mode'), findsNothing);
  });

  testWidgets('bottom navigation switches between stable root destinations', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        initialRoute: AppRoutes.home,
        routes: {
          AppRoutes.home: (_) => const Scaffold(
            body: Text('home root'),
            bottomNavigationBar: MobileBottomNav(current: 0),
          ),
          AppRoutes.tasks: (_) => Scaffold(
            body: Builder(
              builder: (context) => Text(
                Navigator.canPop(context) ? 'tasks can pop' : 'tasks root',
              ),
            ),
            bottomNavigationBar: const MobileBottomNav(current: 1),
          ),
          AppRoutes.profile: (_) => const Scaffold(body: Text('profile root')),
        },
      ),
    );

    await tester.tap(find.byKey(const ValueKey('bottom-nav-1')));
    await tester.pumpAndSettle();
    expect(find.text('tasks root'), findsOneWidget);
  });

  test('session statuses have one explicit continuation route', () {
    expect(continuationRouteForSessionStatus('DRAFT'), AppRoutes.capture);
    expect(continuationRouteForSessionStatus('CAPTURING'), AppRoutes.capture);
    expect(continuationRouteForSessionStatus('UPLOADING'), AppRoutes.capture);
    expect(continuationRouteForSessionStatus('NEEDS_INPUT'), AppRoutes.confirm);
    expect(
      continuationRouteForSessionStatus('PROCESSING'),
      AppRoutes.processing,
    );
    expect(continuationRouteForSessionStatus('REVIEW_READY'), isNull);
    expect(continuationRouteForSessionStatus('COMPLETED'), isNull);
    expect(continuationRouteForSessionStatus('FAILED'), isNull);
  });
}

Widget _navigationHarness() => MaterialApp(
  initialRoute: AppRoutes.home,
  routes: {
    AppRoutes.home: (_) => Scaffold(
      body: Column(
        children: [
          const Text('home'),
          Builder(
            builder: (context) => TextButton(
              onPressed: () => Navigator.pushNamed(context, AppRoutes.mode),
              child: const Text('new capture'),
            ),
          ),
        ],
      ),
    ),
    AppRoutes.mode: (_) => Scaffold(
      body: Column(
        children: [
          const Text('mode'),
          Builder(
            builder: (context) => TextButton(
              onPressed: () => Navigator.pushNamed(context, AppRoutes.capture),
              child: const Text('start camera'),
            ),
          ),
        ],
      ),
    ),
    AppRoutes.capture: (_) => Scaffold(
      body: Column(
        children: [
          const Text('camera'),
          Builder(
            builder: (context) => TextButton(
              onPressed: () => exitCaptureToSession(context),
              child: const Text('save and exit'),
            ),
          ),
          Builder(
            builder: (context) => TextButton(
              onPressed: () => Navigator.pushNamed(context, AppRoutes.confirm),
              child: const Text('review information'),
            ),
          ),
        ],
      ),
    ),
    AppRoutes.confirm: (_) => Scaffold(
      body: Column(
        children: [
          const Text('confirmation'),
          Builder(
            builder: (context) => TextButton(
              onPressed: () => finishCaptureFlow(context),
              child: const Text('submit'),
            ),
          ),
        ],
      ),
    ),
    AppRoutes.processing: (_) => Scaffold(
      appBar: AppBar(
        leading: Builder(
          builder: (context) => IconButton(
            onPressed: () => backOrHome(context),
            icon: const Icon(Icons.arrow_back),
          ),
        ),
      ),
      body: const Text('processing'),
    ),
    AppRoutes.session: (_) => Scaffold(
      appBar: AppBar(
        leading: Builder(
          builder: (context) => IconButton(
            onPressed: () => backOrHome(context),
            icon: const Icon(Icons.arrow_back),
          ),
        ),
      ),
      body: const Text('session detail'),
    ),
  },
);
