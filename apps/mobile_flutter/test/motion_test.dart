import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:showra_mobile/theme.dart';

void main() {
  test('theme maps every supported platform to the Showra page transition', () {
    final builders = showraTheme.pageTransitionsTheme.builders;
    for (final platform in TargetPlatform.values) {
      expect(builders[platform], isA<ShowraPageTransitionsBuilder>());
    }
  });

  testWidgets('motion switcher exposes a fade and slide intermediate frame', (
    tester,
  ) async {
    await tester.pumpWidget(const _SwitcherHarness());

    await tester.tap(find.text('toggle'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 60));

    expect(find.byType(FadeTransition), findsWidgets);
    expect(find.byType(SlideTransition), findsWidgets);
    await tester.pumpAndSettle();
    expect(find.text('second'), findsOneWidget);
  });

  testWidgets('reduced motion resolves animation duration to zero', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(context).copyWith(disableAnimations: true),
          child: child!,
        ),
        home: Builder(
          builder: (context) => Text(
            '${showraMotionDuration(context, ShowraMotion.standard).inMilliseconds}',
          ),
        ),
      ),
    );

    expect(find.text('0'), findsOneWidget);
  });
}

class _SwitcherHarness extends StatefulWidget {
  const _SwitcherHarness();

  @override
  State<_SwitcherHarness> createState() => _SwitcherHarnessState();
}

class _SwitcherHarnessState extends State<_SwitcherHarness> {
  bool second = false;

  @override
  Widget build(BuildContext context) => MaterialApp(
    home: Scaffold(
      body: Column(
        children: [
          TextButton(
            onPressed: () => setState(() => second = !second),
            child: const Text('toggle'),
          ),
          ShowraMotionSwitcher(
            child: Text(second ? 'second' : 'first', key: ValueKey(second)),
          ),
        ],
      ),
    ),
  );
}
