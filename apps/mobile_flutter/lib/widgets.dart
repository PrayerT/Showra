import 'dart:ui' as ui;

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'navigation.dart';
import 'theme.dart';

class Brand extends StatelessWidget {
  const Brand({super.key, this.light = false});
  final bool light;
  @override
  Widget build(BuildContext context) => Row(
    mainAxisSize: MainAxisSize.min,
    children: [
      Container(
        width: 34,
        height: 34,
        alignment: Alignment.center,
        decoration: BoxDecoration(
          color: emerald,
          borderRadius: BorderRadius.circular(9),
        ),
        child: const Text(
          'S',
          style: TextStyle(
            color: Colors.white,
            fontSize: 17,
            fontWeight: FontWeight.w800,
          ),
        ),
      ),
      const SizedBox(width: 9),
      Text(
        'Showra',
        style: TextStyle(
          color: light ? Colors.white : ink,
          fontSize: 22,
          fontWeight: FontWeight.w800,
          letterSpacing: -.8,
        ),
      ),
    ],
  );
}

class PageIntro extends StatelessWidget {
  const PageIntro({
    super.key,
    required this.eyebrow,
    required this.title,
    required this.description,
  });
  final String eyebrow, title, description;
  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(
        eyebrow.toUpperCase(),
        style: const TextStyle(
          color: emeraldDark,
          fontSize: 10,
          fontWeight: FontWeight.w800,
          letterSpacing: 1.2,
        ),
      ),
      const SizedBox(height: 7),
      Text(title, style: Theme.of(context).textTheme.headlineMedium),
      const SizedBox(height: 8),
      Text(
        description,
        style: Theme.of(context).textTheme.bodyMedium?.copyWith(color: muted),
      ),
    ],
  );
}

class SurfaceCard extends StatelessWidget {
  const SurfaceCard({
    super.key,
    required this.child,
    this.padding = const EdgeInsets.all(16),
    this.color = Colors.white,
    this.borderColor = border,
    this.onTap,
  });
  final Widget child;
  final EdgeInsets padding;
  final Color color, borderColor;
  final VoidCallback? onTap;
  @override
  Widget build(BuildContext context) => Material(
    color: color,
    borderRadius: BorderRadius.circular(12),
    child: InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(12),
      child: Container(
        padding: padding,
        decoration: BoxDecoration(
          border: Border.all(color: borderColor),
          borderRadius: BorderRadius.circular(12),
        ),
        child: child,
      ),
    ),
  );
}

class StatusChip extends StatelessWidget {
  const StatusChip(this.label, {super.key, this.tone = emerald});
  final String label;
  final Color tone;
  @override
  Widget build(BuildContext context) => AnimatedContainer(
    duration: showraMotionDuration(context, ShowraMotion.fast),
    curve: ShowraMotion.standardCurve,
    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 5),
    decoration: BoxDecoration(
      color: tone.withValues(alpha: .1),
      borderRadius: BorderRadius.circular(20),
    ),
    child: Text(
      label,
      style: TextStyle(color: tone, fontSize: 10, fontWeight: FontWeight.w700),
    ),
  );
}

class MobileBottomNav extends StatefulWidget {
  const MobileBottomNav({super.key, required this.current});
  final int current;

  @override
  State<MobileBottomNav> createState() => _MobileBottomNavState();
}

class _MobileBottomNavState extends State<MobileBottomNav> {
  late int selectedIndex = widget.current;
  bool switching = false;

  bool get isApplePlatform =>
      !kIsWeb &&
      (defaultTargetPlatform == TargetPlatform.iOS ||
          defaultTargetPlatform == TargetPlatform.macOS);

  Future<void> _select(int index, String route) async {
    if (index == selectedIndex || switching) return;
    final duration = showraMotionDuration(context, ShowraMotion.standard);
    if (!kIsWeb) HapticFeedback.selectionClick();
    setState(() {
      selectedIndex = index;
      switching = true;
    });
    if (duration > Duration.zero) await Future<void>.delayed(duration);
    if (mounted) switchPrimaryDestination(context, route);
  }

  @override
  Widget build(BuildContext context) => SafeArea(
    top: false,
    minimum: const EdgeInsets.fromLTRB(16, 8, 16, 12),
    child: Container(
      height: 58,
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(29),
        boxShadow: const [
          BoxShadow(
            color: Color(0x240F172A),
            blurRadius: 24,
            offset: Offset(0, 8),
          ),
        ],
      ),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(29),
        child: BackdropFilter(
          filter: ui.ImageFilter.blur(
            sigmaX: isApplePlatform ? 22 : 14,
            sigmaY: isApplePlatform ? 22 : 14,
          ),
          child: DecoratedBox(
            decoration: BoxDecoration(
              gradient: LinearGradient(
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
                colors: [
                  Colors.white.withValues(alpha: isApplePlatform ? .66 : .84),
                  const Color(
                    0xFFEFFCF7,
                  ).withValues(alpha: isApplePlatform ? .52 : .76),
                ],
              ),
              borderRadius: BorderRadius.circular(29),
              border: Border.all(color: Colors.white.withValues(alpha: .78)),
            ),
            child: Padding(
              padding: const EdgeInsets.all(6),
              child: Stack(
                children: [
                  AnimatedAlign(
                    duration: showraMotionDuration(
                      context,
                      ShowraMotion.standard,
                    ),
                    curve: ShowraMotion.enterCurve,
                    alignment: Alignment((selectedIndex * 2 - 3) / 3, 0),
                    child: FractionallySizedBox(
                      widthFactor: 1 / 4,
                      heightFactor: 1,
                      child: Padding(
                        padding: const EdgeInsets.symmetric(horizontal: 2),
                        child: DecoratedBox(
                          decoration: BoxDecoration(
                            gradient: LinearGradient(
                              begin: Alignment.topLeft,
                              end: Alignment.bottomRight,
                              colors: [
                                Colors.white.withValues(alpha: .88),
                                const Color(0xFFBBF7D0).withValues(alpha: .64),
                              ],
                            ),
                            borderRadius: BorderRadius.circular(23),
                            border: Border.all(
                              color: Colors.white.withValues(alpha: .92),
                            ),
                            boxShadow: const [
                              BoxShadow(
                                color: Color(0x1F059669),
                                blurRadius: 14,
                                offset: Offset(0, 4),
                              ),
                              BoxShadow(
                                color: Color(0x99FFFFFF),
                                blurRadius: 4,
                                offset: Offset(-1, -1),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
                  Row(
                    children: [
                      _item(
                        context,
                        Icons.home_outlined,
                        '首页',
                        0,
                        AppRoutes.home,
                      ),
                      _item(context, Icons.tune, '任务', 1, AppRoutes.tasks),
                      _item(
                        context,
                        Icons.inventory_2_outlined,
                        '商品',
                        2,
                        AppRoutes.products,
                      ),
                      _item(
                        context,
                        Icons.person_outline,
                        '我的',
                        3,
                        AppRoutes.profile,
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    ),
  );

  Widget _item(
    BuildContext context,
    IconData icon,
    String label,
    int index,
    String route,
  ) {
    final active = selectedIndex == index;
    return Expanded(
      child: Semantics(
        button: true,
        selected: active,
        label: label,
        child: InkWell(
          key: ValueKey('bottom-nav-$index'),
          onTap: active || switching ? null : () => _select(index, route),
          borderRadius: BorderRadius.circular(22),
          child: AnimatedScale(
            duration: showraMotionDuration(context, ShowraMotion.standard),
            curve: ShowraMotion.enterCurve,
            scale: active ? 1 : .96,
            child: SizedBox(
              height: 46,
              child: Column(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  TweenAnimationBuilder<Color?>(
                    tween: ColorTween(end: active ? emerald : muted),
                    duration: showraMotionDuration(
                      context,
                      ShowraMotion.standard,
                    ),
                    builder: (_, color, _) =>
                        Icon(icon, size: 18, color: color),
                  ),
                  const SizedBox(height: 2),
                  AnimatedDefaultTextStyle(
                    duration: showraMotionDuration(
                      context,
                      ShowraMotion.standard,
                    ),
                    curve: ShowraMotion.standardCurve,
                    style: TextStyle(
                      color: active ? emeraldDark : muted,
                      fontSize: 9,
                      fontWeight: active ? FontWeight.w700 : FontWeight.w500,
                    ),
                    child: Text(label),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class CaptureProgress extends StatelessWidget {
  const CaptureProgress({super.key, required this.current});
  final int current;
  @override
  Widget build(BuildContext context) {
    final labels = ['模式', '采集', '确认', '处理'];
    return Row(
      children: List.generate(labels.length * 2 - 1, (i) {
        if (i.isOdd) {
          return Expanded(
            child: AnimatedContainer(
              duration: showraMotionDuration(context, ShowraMotion.standard),
              curve: ShowraMotion.standardCurve,
              height: 2,
              color: i ~/ 2 < current ? emerald : border,
            ),
          );
        }
        final index = i ~/ 2;
        final active = index <= current;
        return Column(
          children: [
            AnimatedContainer(
              duration: showraMotionDuration(context, ShowraMotion.standard),
              curve: ShowraMotion.standardCurve,
              width: 28,
              height: 28,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                color: active ? emerald : Colors.white,
                border: Border.all(color: active ? emerald : border),
                shape: BoxShape.circle,
              ),
              child: AnimatedSwitcher(
                duration: showraMotionDuration(context, ShowraMotion.fast),
                switchInCurve: ShowraMotion.enterCurve,
                switchOutCurve: ShowraMotion.exitCurve,
                transitionBuilder: (child, animation) => ScaleTransition(
                  scale: animation,
                  child: FadeTransition(opacity: animation, child: child),
                ),
                child: index < current
                    ? const Icon(
                        Icons.check,
                        key: ValueKey('done'),
                        size: 14,
                        color: Colors.white,
                      )
                    : Text(
                        '${index + 1}',
                        key: ValueKey('step-$index-$active'),
                        style: TextStyle(
                          color: active ? Colors.white : muted,
                          fontSize: 10,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
              ),
            ),
            const SizedBox(height: 4),
            AnimatedDefaultTextStyle(
              duration: showraMotionDuration(context, ShowraMotion.fast),
              style: TextStyle(
                color: active ? ink : muted,
                fontSize: 9,
                fontWeight: active ? FontWeight.w700 : FontWeight.w500,
              ),
              child: Text(labels[index]),
            ),
          ],
        );
      }),
    );
  }
}

class ProductSketch extends StatelessWidget {
  const ProductSketch({super.key, this.compact = false});
  final bool compact;
  @override
  Widget build(BuildContext context) => SizedBox(
    width: compact ? 70 : 180,
    height: compact ? 70 : 185,
    child: Stack(
      children: [
        Positioned(
          left: compact ? 8 : 15,
          top: compact ? 8 : 18,
          child: Transform.rotate(
            angle: -.08,
            child: Container(
              width: compact ? 45 : 115,
              height: compact ? 18 : 42,
              decoration: BoxDecoration(
                color: const Color(0xFF6D9C94),
                border: Border.all(
                  color: const Color(0xFF294D49),
                  width: compact ? 3 : 6,
                ),
                borderRadius: BorderRadius.circular(3),
              ),
            ),
          ),
        ),
        Positioned(
          left: compact ? 38 : 95,
          top: compact ? 27 : 62,
          child: Container(
            width: compact ? 4 : 8,
            height: compact ? 38 : 104,
            color: const Color(0xFF334B4C),
          ),
        ),
        Positioned(
          left: compact ? 42 : 104,
          top: compact ? 28 : 66,
          child: Transform.rotate(
            angle: .2,
            child: Container(
              width: compact ? 24 : 65,
              height: compact ? 5 : 8,
              decoration: BoxDecoration(
                color: const Color(0xFF334B4C),
                borderRadius: BorderRadius.circular(4),
              ),
            ),
          ),
        ),
        Positioned(
          right: compact ? 2 : 0,
          top: compact ? 29 : 65,
          child: Transform.rotate(
            angle: .2,
            child: Container(
              width: compact ? 20 : 48,
              height: compact ? 11 : 23,
              decoration: BoxDecoration(
                color: const Color(0xFF213A3C),
                borderRadius: BorderRadius.circular(4),
              ),
            ),
          ),
        ),
        Positioned(
          left: compact ? 27 : 73,
          bottom: compact ? 3 : 7,
          child: Container(
            width: compact ? 26 : 58,
            height: compact ? 5 : 9,
            decoration: BoxDecoration(
              color: const Color(0xFF263E40),
              borderRadius: BorderRadius.circular(3),
            ),
          ),
        ),
      ],
    ),
  );
}

class SectionTitle extends StatelessWidget {
  const SectionTitle(this.title, {super.key, this.action});
  final String title;
  final Widget? action;
  @override
  Widget build(BuildContext context) => Row(
    mainAxisAlignment: MainAxisAlignment.spaceBetween,
    children: [
      Text(title, style: Theme.of(context).textTheme.titleMedium),
      if (action != null) action!,
    ],
  );
}
