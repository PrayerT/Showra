import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:audioplayers/audioplayers.dart';
import 'package:app_links/app_links.dart';
import 'package:camera/camera.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:image_picker/image_picker.dart';
import 'package:record/record.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import 'capture_audio.dart';
import 'navigation.dart';
import 'login_defaults.dart';
import 'product_edit_screen.dart';
import 'registration_flow.dart';
import 'showra_api.dart';
import 'theme.dart';
import 'widgets.dart';
import 'wms_screen.dart';

const _dark = Color(0xFF0F172A);
const _darkPanel = Color(0xFF111C32);
const _softGreen = Color(0xFFD1FAE5);
const _softBlue = Color(0xFFEFF6FF);

String _factValue(dynamic value, [String fallback = '待补充']) {
  if (value is Map) {
    final raw = value['value'];
    if (raw == null) return fallback;
    final text = raw.toString().trim();
    return text.isEmpty ? fallback : text;
  }
  final text = value?.toString().trim() ?? '';
  return text.isEmpty ? fallback : text;
}

class _CircleAction extends StatelessWidget {
  const _CircleAction({
    required this.icon,
    this.onPressed,
    this.background = Colors.white,
    this.foreground = ink,
    this.tooltip,
  });

  final IconData icon;
  final VoidCallback? onPressed;
  final Color background;
  final Color foreground;
  final String? tooltip;

  @override
  Widget build(BuildContext context) => Semantics(
    button: true,
    label: tooltip,
    child: IconButton(
      tooltip: tooltip,
      onPressed: onPressed,
      icon: Icon(icon, size: 20),
      color: foreground,
      style: IconButton.styleFrom(
        backgroundColor: background,
        minimumSize: const Size(44, 44),
        maximumSize: const Size(44, 44),
        shape: const CircleBorder(),
      ),
    ),
  );
}

class _Pill extends StatelessWidget {
  const _Pill(this.label, {this.color = emerald});
  final String label;
  final Color color;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 5),
    decoration: BoxDecoration(
      color: color.withValues(alpha: .1),
      borderRadius: BorderRadius.circular(999),
    ),
    child: Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(
          label,
          style: TextStyle(
            color: color,
            fontSize: 10,
            fontWeight: FontWeight.w700,
          ),
        ),
      ],
    ),
  );
}

class _AuthenticatedImage extends StatefulWidget {
  const _AuthenticatedImage({
    required this.url,
    required this.fallback,
    this.fit = BoxFit.cover,
  });

  final String url;
  final Widget fallback;
  final BoxFit fit;

  @override
  State<_AuthenticatedImage> createState() => _AuthenticatedImageState();
}

class _AuthenticatedImageState extends State<_AuthenticatedImage> {
  late Future<Uint8List> image;

  @override
  void initState() {
    super.initState();
    image = showraState.fetchAuthenticatedImage(widget.url);
  }

  @override
  void didUpdateWidget(covariant _AuthenticatedImage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.url != widget.url) {
      image = showraState.fetchAuthenticatedImage(widget.url);
    }
  }

  @override
  Widget build(BuildContext context) => FutureBuilder<Uint8List>(
    future: image,
    builder: (context, snapshot) {
      if (snapshot.hasData) {
        return Image.memory(
          snapshot.data!,
          fit: widget.fit,
          gaplessPlayback: true,
          filterQuality: FilterQuality.medium,
        );
      }
      if (snapshot.hasError) return widget.fallback;
      return const ColoredBox(
        color: Color(0xFFF1F5F9),
        child: Center(
          child: SizedBox(
            width: 20,
            height: 20,
            child: CircularProgressIndicator(strokeWidth: 2),
          ),
        ),
      );
    },
  );
}

class PrototypeLoginScreen extends StatefulWidget {
  const PrototypeLoginScreen({super.key, this.testFactoryCredentials});

  final LoginDefaults? testFactoryCredentials;

  @override
  State<PrototypeLoginScreen> createState() => _PrototypeLoginScreenState();
}

class _PrototypeLoginScreenState extends State<PrototypeLoginScreen> {
  final AppLinks _appLinks = AppLinks();
  final email = TextEditingController();
  final password = TextEditingController();
  StreamSubscription<Uri>? _registrationLinks;
  String? selectedId;
  String testFactoryStatus = '';
  bool showLogin = showraState.accessToken == null;

  @override
  void initState() {
    super.initState();
    _registrationLinks = _appLinks.uriLinkStream.listen(
      _handleRegistrationReturn,
    );
    selectedId = showraState.organizationId;
    if (showLogin) {
      final credentials = widget.testFactoryCredentials ?? loginDefaults();
      if (credentials.email.isNotEmpty && credentials.password.isNotEmpty) {
        email.text = credentials.email;
        password.text = credentials.password;
        testFactoryStatus = '已填入测试工厂账号';
      }
    }
    _handleRegistrationReturn(Uri.base);
    if (!showLogin && showraState.organizations.isNotEmpty) {
      selectedId ??= showraState.organizations.first['id']?.toString();
    }
  }

  @override
  void dispose() {
    _registrationLinks?.cancel();
    email.dispose();
    password.dispose();
    super.dispose();
  }

  void _handleRegistrationReturn(Uri uri) {
    final registeredEmail = registrationEmailFromUri(uri);
    if (registeredEmail == null) return;
    void apply() {
      if (registeredEmail.isNotEmpty) email.text = registeredEmail;
      showLogin = true;
      testFactoryStatus = '统一账号已创建，请使用刚设置的密码登录';
    }

    if (mounted) {
      setState(apply);
    } else {
      apply();
    }
  }

  Future<void> _openRegistration() async {
    final launched = await launchUrl(
      unifiedRegistrationUri(isWeb: kIsWeb),
      mode: kIsWeb
          ? LaunchMode.platformDefault
          : LaunchMode.externalApplication,
      webOnlyWindowName: kIsWeb ? '_self' : null,
    );
    if (!launched && mounted) {
      setState(() => testFactoryStatus = '无法打开注册页面，请稍后重试');
    }
  }

  Future<void> _login() async {
    try {
      await showraState.login(email.text.trim(), password.text);
      if (!mounted) return;
      setState(() {
        showLogin = false;
        selectedId = showraState.organizations.isEmpty
            ? null
            : showraState.organizations.first['id']?.toString();
      });
    } catch (_) {
      if (mounted) setState(() {});
    }
  }

  void _fillTestFactory() {
    final credentials = widget.testFactoryCredentials ?? loginDefaults();
    if (credentials.email.isEmpty || credentials.password.isEmpty) {
      setState(() => testFactoryStatus = '当前安装包未配置测试工厂账号');
      return;
    }
    email.text = credentials.email;
    password.text = credentials.password;
    FocusScope.of(context).unfocus();
    setState(() => testFactoryStatus = '已填入测试工厂账号');
  }

  Future<void> _enterWorkspace() async {
    if (selectedId == null) return;
    try {
      await showraState.selectOrganization(selectedId!);
      if (mounted) switchPrimaryDestination(context, AppRoutes.home);
    } catch (_) {
      if (mounted) setState(() {});
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    body: SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(20, 20, 20, 24),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Container(
              width: 48,
              height: 48,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                color: _dark,
                borderRadius: BorderRadius.circular(12),
              ),
              child: const Text(
                'S',
                style: TextStyle(
                  color: Colors.white,
                  fontSize: 24,
                  fontWeight: FontWeight.w800,
                ),
              ),
            ),
            const SizedBox(height: 24),
            const Text(
              '欢迎回来',
              style: TextStyle(fontSize: 28, fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 8),
            Text(
              showLogin ? '登录后选择今天要工作的企业空间。' : '选择今天要工作的企业空间。产品、证据与询价将严格隔离。',
              style: const TextStyle(color: slate, fontSize: 14, height: 1.6),
            ),
            const SizedBox(height: 24),
            Expanded(
              child: ShowraMotionSwitcher(
                child: KeyedSubtree(
                  key: ValueKey(showLogin),
                  child: showLogin ? _loginForm() : _organizationList(),
                ),
              ),
            ),
            AnimatedSize(
              duration: showraMotionDuration(context, ShowraMotion.standard),
              curve: ShowraMotion.enterCurve,
              child: showLogin
                  ? const SizedBox.shrink()
                  : Column(
                      key: const ValueKey('workspace-actions'),
                      children: [
                        SizedBox(
                          width: double.infinity,
                          child: FilledButton.icon(
                            onPressed: selectedId == null || showraState.busy
                                ? null
                                : _enterWorkspace,
                            iconAlignment: IconAlignment.end,
                            icon: const Icon(Icons.arrow_forward, size: 18),
                            label: Text(showraState.busy ? '正在进入…' : '进入企业空间'),
                          ),
                        ),
                        const SizedBox(height: 12),
                        Center(
                          child: TextButton(
                            onPressed: () async {
                              await showraState.logout();
                              if (mounted) setState(() => showLogin = true);
                            },
                            child: Text(
                              '${showraState.userEmail} · 切换账号',
                              style: const TextStyle(
                                color: muted,
                                fontSize: 11,
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
            ),
          ],
        ),
      ),
    ),
  );

  Widget _loginForm() => ListView(
    children: [
      const Text(
        '登录 Showra',
        style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700),
      ),
      const SizedBox(height: 16),
      TextField(
        controller: email,
        keyboardType: TextInputType.emailAddress,
        decoration: const InputDecoration(labelText: '工作邮箱'),
      ),
      const SizedBox(height: 12),
      TextField(
        controller: password,
        obscureText: true,
        decoration: const InputDecoration(labelText: '密码'),
      ),
      const SizedBox(height: 18),
      FilledButton(
        onPressed: showraState.busy ? null : _login,
        child: Text(showraState.busy ? '正在登录…' : '登录'),
      ),
      const SizedBox(height: 10),
      OutlinedButton.icon(
        onPressed: showraState.busy ? null : _openRegistration,
        icon: const Icon(Icons.person_add_alt_1_outlined, size: 18),
        label: const Text('创建统一账号'),
      ),
      const SizedBox(height: 10),
      OutlinedButton.icon(
        key: const Key('test-factory-button'),
        onPressed: showraState.busy ? null : _fillTestFactory,
        icon: const Icon(Icons.factory_outlined, size: 18),
        label: const Text('测试工厂'),
      ),
      if (testFactoryStatus.isNotEmpty) ...[
        const SizedBox(height: 8),
        Text(
          testFactoryStatus,
          style: const TextStyle(color: muted, fontSize: 12),
        ),
      ],
      if (showraState.error.isNotEmpty) ...[
        const SizedBox(height: 12),
        Text(showraState.error, style: const TextStyle(color: danger)),
      ],
    ],
  );

  Widget _organizationList() => ListView(
    children: [
      const Text(
        '我的企业',
        style: TextStyle(
          color: muted,
          fontSize: 13,
          fontWeight: FontWeight.w600,
        ),
      ),
      const SizedBox(height: 10),
      ...showraState.organizations.map((organization) {
        final id = organization['id']?.toString();
        final active = selectedId == id;
        return Padding(
          padding: const EdgeInsets.only(bottom: 10),
          child: InkWell(
            onTap: () => setState(() => selectedId = id),
            borderRadius: BorderRadius.circular(12),
            child: AnimatedContainer(
              duration: showraMotionDuration(context, ShowraMotion.standard),
              curve: ShowraMotion.standardCurve,
              constraints: const BoxConstraints(minHeight: 72),
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(
                color: Colors.white,
                borderRadius: BorderRadius.circular(12),
                border: Border.all(
                  color: active ? emerald : border,
                  width: active ? 2 : 1,
                ),
              ),
              child: Row(
                children: [
                  Container(
                    width: 40,
                    height: 40,
                    alignment: Alignment.center,
                    decoration: BoxDecoration(
                      color: active ? _softGreen : const Color(0xFFF1F5F9),
                      borderRadius: BorderRadius.circular(9),
                    ),
                    child: Icon(
                      Icons.business_outlined,
                      color: active ? emerald : muted,
                      size: 20,
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          organization['name']?.toString() ?? '未命名企业',
                          style: const TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                        Text(
                          organization['role']?.toString() ?? '企业成员',
                          style: const TextStyle(color: muted, fontSize: 10),
                        ),
                      ],
                    ),
                  ),
                  Icon(
                    active ? Icons.check_circle : Icons.chevron_right,
                    color: active ? emerald : muted,
                    size: 19,
                  ),
                ],
              ),
            ),
          ),
        );
      }),
    ],
  );
}

class PrototypeCaptureHomeScreen extends StatefulWidget {
  const PrototypeCaptureHomeScreen({super.key});

  @override
  State<PrototypeCaptureHomeScreen> createState() =>
      _PrototypeCaptureHomeScreenState();
}

class _PrototypeCaptureHomeScreenState
    extends State<PrototypeCaptureHomeScreen> {
  Future<void> _refresh() async {
    try {
      await showraState.loadWorkspace();
    } finally {
      if (mounted) setState(() {});
    }
  }

  @override
  Widget build(BuildContext context) {
    final pending = showraState.sessions
        .where((s) => ['NEEDS_INPUT', 'FAILED'].contains(s['status']))
        .length;
    final stocked = showraState.sessions
        .where((s) => ['REVIEW_READY', 'COMPLETED'].contains(s['status']))
        .length;
    final processing = showraState.sessions
        .where((s) => s['status'] == 'PROCESSING')
        .length;
    final name = showraState.userEmail.split('@').first;
    return Scaffold(
      extendBody: true,
      bottomNavigationBar: const MobileBottomNav(current: 0),
      body: SafeArea(
        bottom: false,
        child: RefreshIndicator(
          onRefresh: _refresh,
          child: ListView(
            padding: const EdgeInsets.fromLTRB(20, 18, 20, 112),
            children: [
              Row(
                children: [
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          '${DateTime.now().month}月${DateTime.now().day}日 · 采集空间',
                          style: const TextStyle(color: muted, fontSize: 11),
                        ),
                        const SizedBox(height: 4),
                        Text(
                          '今天录入什么产品？',
                          style: Theme.of(context).textTheme.headlineMedium,
                        ),
                      ],
                    ),
                  ),
                  CircleAvatar(
                    radius: 20,
                    backgroundColor: _dark,
                    child: Text(
                      name.isEmpty ? 'S' : name.characters.first.toUpperCase(),
                      style: const TextStyle(
                        color: Colors.white,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 20),
              InkWell(
                onTap: () => Navigator.pushNamed(context, AppRoutes.mode),
                borderRadius: BorderRadius.circular(16),
                child: Container(
                  height: 184,
                  padding: const EdgeInsets.all(20),
                  decoration: BoxDecoration(
                    color: _dark,
                    borderRadius: BorderRadius.circular(16),
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          Container(
                            width: 44,
                            height: 44,
                            alignment: Alignment.center,
                            decoration: BoxDecoration(
                              color: emerald,
                              borderRadius: BorderRadius.circular(11),
                            ),
                            child: const Icon(
                              Icons.camera_alt_outlined,
                              color: Colors.white,
                            ),
                          ),
                          const Row(
                            children: [
                              Text(
                                '点击开始',
                                style: TextStyle(
                                  color: Color(0xFF6EE7B7),
                                  fontSize: 11,
                                  fontWeight: FontWeight.w700,
                                ),
                              ),
                              SizedBox(width: 3),
                              Icon(
                                Icons.arrow_forward,
                                color: Color(0xFF6EE7B7),
                                size: 15,
                              ),
                            ],
                          ),
                        ],
                      ),
                      const Spacer(),
                      const Text(
                        '拍照录入产品',
                        style: TextStyle(
                          color: Colors.white,
                          fontSize: 22,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                      const SizedBox(height: 8),
                      const Text(
                        '对准商品拍一张，确认后立即入库。',
                        style: TextStyle(
                          color: Color(0xFFCBD5E1),
                          fontSize: 13,
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              const SizedBox(height: 10),
              Row(
                children: [
                  _summary('需处理', pending, warning),
                  const SizedBox(width: 10),
                  _summary('已入库', stocked, emerald),
                  const SizedBox(width: 10),
                  _summary('后台完善', processing, const Color(0xFF2563EB)),
                ],
              ),
              const SizedBox(height: 22),
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  const Text(
                    '继续处理',
                    style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700),
                  ),
                  TextButton(
                    onPressed: () =>
                        Navigator.pushNamed(context, AppRoutes.tasks),
                    child: const Text('查看全部'),
                  ),
                ],
              ),
              if (showraState.sessions.isEmpty)
                const Padding(
                  padding: EdgeInsets.symmetric(vertical: 28),
                  child: Center(
                    child: Text('还没有采集记录', style: TextStyle(color: muted)),
                  ),
                )
              else
                ...showraState.sessions
                    .take(2)
                    .map((session) => _sessionTile(context, session)),
            ],
          ),
        ),
      ),
    );
  }

  Widget _summary(String label, int value, Color color) => Expanded(
    child: Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '$value',
            style: TextStyle(
              color: color,
              fontSize: 16,
              fontWeight: FontWeight.w700,
            ),
          ),
          const SizedBox(height: 5),
          Text(label, style: const TextStyle(color: muted, fontSize: 10)),
        ],
      ),
    ),
  );

  Widget _sessionTile(BuildContext context, Map<String, dynamic> session) {
    final media = List<Map<String, dynamic>>.from(session['media'] ?? const []);
    final status = session['status']?.toString() ?? 'DRAFT';
    final title = session['product_name']?.toString().trim();
    final label = (title == null || title.isEmpty)
        ? '${session['profile'] == 'FAST' ? '极速' : '精细'}采集 ${session['id'].toString().substring(0, 6)}'
        : title;
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: InkWell(
        onTap: () async {
          await showraState.openSession(session);
          if (context.mounted) Navigator.pushNamed(context, AppRoutes.session);
        },
        borderRadius: BorderRadius.circular(10),
        child: Container(
          constraints: const BoxConstraints(minHeight: 70),
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(
            color: Colors.white,
            borderRadius: BorderRadius.circular(10),
          ),
          child: Row(
            children: [
              _CaptureThumbnail(
                media: media,
                sessionId: session['id']?.toString(),
                size: 46,
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      label,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(
                        fontSize: 12,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      '${media.length} 个素材',
                      style: const TextStyle(color: muted, fontSize: 10),
                    ),
                  ],
                ),
              ),
              _Pill(
                switch (status) {
                  'PROCESSING' => '完善中',
                  'NEEDS_INPUT' || 'FAILED' => '需处理',
                  'REVIEW_READY' || 'COMPLETED' => '已入库',
                  _ => '采集中',
                },
                color: ['NEEDS_INPUT', 'FAILED'].contains(status)
                    ? warning
                    : status == 'PROCESSING'
                    ? const Color(0xFF2563EB)
                    : emerald,
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class PrototypeModeSelectionScreen extends StatefulWidget {
  const PrototypeModeSelectionScreen({super.key});

  @override
  State<PrototypeModeSelectionScreen> createState() =>
      _PrototypeModeSelectionScreenState();
}

class _PrototypeModeSelectionScreenState
    extends State<PrototypeModeSelectionScreen> {
  bool busy = false;
  String error = '';

  Future<void> _start(String profile) async {
    setState(() {
      busy = true;
      error = '';
    });
    try {
      showraState.setBatchCapture(false);
      await showraState.createSession(profile);
      if (mounted) Navigator.pushNamed(context, AppRoutes.capture);
    } catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _startBatch() async {
    setState(() {
      busy = true;
      error = '';
    });
    try {
      showraState.setBatchCapture(true);
      await showraState.createSession('FAST');
      if (mounted) Navigator.pushNamed(context, AppRoutes.capture);
    } catch (e) {
      showraState.setBatchCapture(false);
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    body: SafeArea(
      child: ListView(
        padding: const EdgeInsets.fromLTRB(20, 10, 20, 24),
        children: [
          Row(
            children: [
              _CircleAction(
                icon: Icons.arrow_back,
                onPressed: () => Navigator.pop(context),
                tooltip: '返回',
              ),
              const SizedBox(width: 12),
              const Text(
                '采集方式',
                style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700),
              ),
            ],
          ),
          const SizedBox(height: 24),
          const Text(
            '拍一张，立即入库',
            style: TextStyle(fontSize: 28, fontWeight: FontWeight.w700),
          ),
          const SizedBox(height: 8),
          const Text(
            '默认使用极速入库，缺失信息可以稍后补充。',
            style: TextStyle(color: slate, fontSize: 14),
          ),
          const SizedBox(height: 24),
          InkWell(
            onTap: busy ? null : () => _start('FAST'),
            borderRadius: BorderRadius.circular(16),
            child: Container(
              height: 180,
              padding: const EdgeInsets.all(20),
              decoration: BoxDecoration(
                color: _dark,
                borderRadius: BorderRadius.circular(16),
              ),
              child: const Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      CircleAvatar(
                        radius: 22,
                        backgroundColor: emerald,
                        child: Icon(
                          Icons.camera_alt_outlined,
                          color: Colors.white,
                        ),
                      ),
                      Spacer(),
                      Text(
                        '推荐',
                        style: TextStyle(
                          color: Color(0xFF6EE7B7),
                          fontSize: 11,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ],
                  ),
                  Spacer(),
                  Text(
                    '开始拍摄',
                    style: TextStyle(
                      color: Colors.white,
                      fontSize: 18,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  SizedBox(height: 7),
                  Text(
                    '1 张照片立即入库 · 确认后立即保存',
                    style: TextStyle(color: Color(0xFFCBD5E1), fontSize: 11),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 22),
          InkWell(
            onTap: busy ? null : _startBatch,
            borderRadius: BorderRadius.circular(12),
            child: Container(
              constraints: const BoxConstraints(minHeight: 96),
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
              decoration: BoxDecoration(
                color: const Color(0xFFECFDF5),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: const Color(0xFFA7F3D0)),
              ),
              child: const Row(
                children: [
                  CircleAvatar(
                    radius: 22,
                    backgroundColor: emerald,
                    child: Icon(Icons.view_in_ar_outlined, color: Colors.white),
                  ),
                  SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          '批量拍摄入库',
                          style: TextStyle(
                            fontSize: 14,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                        SizedBox(height: 4),
                        Text(
                          '一张图识别多件产品 · 可语音、删除、合并同款',
                          style: TextStyle(color: muted, fontSize: 10),
                        ),
                      ],
                    ),
                  ),
                  Icon(Icons.chevron_right, color: emeraldDark),
                ],
              ),
            ),
          ),
          const SizedBox(height: 22),
          const Text(
            '需要记录更多细节？',
            style: TextStyle(
              color: slate,
              fontSize: 13,
              fontWeight: FontWeight.w600,
            ),
          ),
          const SizedBox(height: 10),
          InkWell(
            onTap: busy ? null : () => _start('QUALITY'),
            borderRadius: BorderRadius.circular(12),
            child: Container(
              constraints: const BoxConstraints(minHeight: 84),
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
              decoration: BoxDecoration(
                color: Colors.white,
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: border),
              ),
              child: const Row(
                children: [
                  CircleAvatar(
                    radius: 22,
                    backgroundColor: _softBlue,
                    child: Icon(
                      Icons.auto_awesome_outlined,
                      color: Color(0xFF2563EB),
                      size: 20,
                    ),
                  ),
                  SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          '精细采集',
                          style: TextStyle(
                            fontSize: 14,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                        SizedBox(height: 4),
                        Text(
                          '多角度拍摄并补充产品信息',
                          style: TextStyle(color: muted, fontSize: 10),
                        ),
                      ],
                    ),
                  ),
                  Icon(Icons.chevron_right, color: muted),
                ],
              ),
            ),
          ),
          if (busy) ...[
            const SizedBox(height: 20),
            const LinearProgressIndicator(),
          ],
          if (error.isNotEmpty) ...[
            const SizedBox(height: 12),
            Text(error, style: const TextStyle(color: danger, fontSize: 11)),
          ],
        ],
      ),
    ),
  );
}

class _CaptureThumbnail extends StatelessWidget {
  const _CaptureThumbnail({
    required this.media,
    this.sessionId,
    this.size = 56,
  });
  final List<Map<String, dynamic>> media;
  final String? sessionId;
  final double size;

  @override
  Widget build(BuildContext context) {
    final image = media.cast<Map<String, dynamic>?>().firstWhere(
      (item) => item?['media_type'] == 'IMAGE',
      orElse: () => null,
    );
    return ClipRRect(
      borderRadius: BorderRadius.circular(9),
      child: SizedBox(
        width: size,
        height: size,
        child: image == null
            ? const ColoredBox(
                color: Color(0xFFF1F5F9),
                child: Icon(Icons.image_outlined, color: muted),
              )
            : _AuthenticatedImage(
                url: showraState.captureMediaUrl(
                  image['id'].toString(),
                  sessionId: sessionId,
                ),
                fallback: const ColoredBox(
                  color: Color(0xFFF1F5F9),
                  child: Icon(Icons.broken_image_outlined, color: muted),
                ),
              ),
      ),
    );
  }
}

class PrototypeCaptureScreen extends StatefulWidget {
  const PrototypeCaptureScreen({super.key});

  @override
  State<PrototypeCaptureScreen> createState() => _PrototypeCaptureScreenState();
}

class _PrototypeCaptureScreenState extends State<PrototypeCaptureScreen>
    with WidgetsBindingObserver {
  final picker = ImagePicker();
  final recorder = AudioRecorder();
  final player = AudioPlayer();
  CameraController? camera;
  List<CameraDescription> cameras = [];
  int cameraIndex = 0;
  bool cameraLoading = true;
  bool flashEnabled = false;
  String cameraError = '';
  XFile? photo;
  Uint8List? photoBytes;
  bool savingQualityPhoto = false;
  int qualityAngle = 0;

  bool recording = false;
  bool cancelArmed = false;
  bool playing = false;
  int recordSeconds = 0;
  double recordStartY = 0;
  Uint8List? audioBytes;
  Timer? recordTimer;
  StreamSubscription<void>? playerComplete;
  StreamSubscription<Uint8List>? audioSubscription;
  WebSocketChannel? asr;
  final BytesBuilder recordedAudio = BytesBuilder(copy: false);
  String liveTranscript = '';
  Future<String>? intakeSession;

  static const qualityAngles = [
    ('FRONT', '正面'),
    ('LEFT', '左侧'),
    ('RIGHT', '右侧'),
    ('BACK', '背面'),
    ('NAMEPLATE', '铭牌'),
    ('DETAIL', '细节'),
    ('PACKAGING', '包装'),
  ];

  bool get isFast => showraState.currentSession?['profile'] != 'QUALITY';
  (String, String) get activeAngle =>
      isFast ? ('MAIN', '主图') : qualityAngles[qualityAngle];

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    playerComplete = player.onPlayerComplete.listen((_) {
      if (mounted) setState(() => playing = false);
    });
    WidgetsBinding.instance.addPostFrameCallback((_) => _initialize());
  }

  Future<void> _initialize() async {
    try {
      await showraState.refreshSession();
    } catch (_) {}
    final sessionId = showraState.currentSessionId;
    if (sessionId != null) intakeSession = Future.value(sessionId);
    await _initializeCamera();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    recordTimer?.cancel();
    playerComplete?.cancel();
    audioSubscription?.cancel();
    asr?.sink.close();
    recorder.dispose();
    player.dispose();
    camera?.dispose();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    final current = camera;
    if (current == null || !current.value.isInitialized) return;
    if (state == AppLifecycleState.inactive) {
      camera = null;
      unawaited(current.dispose());
    } else if (state == AppLifecycleState.resumed) {
      unawaited(_initializeCamera(preferred: current.description));
    }
  }

  Future<void> _initializeCamera({CameraDescription? preferred}) async {
    if (!mounted) return;
    setState(() {
      cameraLoading = true;
      cameraError = '';
    });
    if (kIsWeb &&
        Uri.base.scheme != 'https' &&
        !{'localhost', '127.0.0.1', '::1'}.contains(Uri.base.host)) {
      setState(() {
        cameraLoading = false;
        cameraError = '浏览器需要 HTTPS 才能启用实时相机';
      });
      return;
    }
    try {
      cameras = await availableCameras();
      if (cameras.isEmpty) throw CameraException('noCamera', '未检测到摄像头');
      final selected =
          preferred ??
          cameras.firstWhere(
            (item) => item.lensDirection == CameraLensDirection.back,
            orElse: () => cameras.first,
          );
      cameraIndex = cameras.indexOf(selected);
      final previous = camera;
      final controller = CameraController(
        selected,
        ResolutionPreset.high,
        enableAudio: false,
        imageFormatGroup: ImageFormatGroup.jpeg,
      );
      camera = controller;
      await previous?.dispose();
      await controller.initialize();
      if (!mounted) {
        await controller.dispose();
        return;
      }
      setState(() {
        cameraLoading = false;
        flashEnabled = false;
      });
    } on CameraException catch (e) {
      if (!mounted) return;
      setState(() {
        cameraLoading = false;
        cameraError = e.code.contains('Denied')
            ? '请在系统设置中允许 Showra 使用相机'
            : '无法启动实时相机：${e.description ?? e.code}';
      });
    } catch (e) {
      if (mounted) {
        setState(() {
          cameraLoading = false;
          cameraError = '无法启动实时相机：$e';
        });
      }
    }
  }

  Future<void> _toggleFlash() async {
    final controller = camera;
    if (controller == null || !controller.value.isInitialized) return;
    try {
      flashEnabled = !flashEnabled;
      await controller.setFlashMode(
        flashEnabled ? FlashMode.torch : FlashMode.off,
      );
      if (mounted) setState(() {});
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('当前摄像头不支持补光灯')));
      }
    }
  }

  Future<void> _switchCamera() async {
    if (cameras.length < 2 || cameraLoading) return;
    await _initializeCamera(
      preferred: cameras[(cameraIndex + 1) % cameras.length],
    );
  }

  Future<void> _takePicture() async {
    final controller = camera;
    if (controller == null ||
        !controller.value.isInitialized ||
        controller.value.isTakingPicture) {
      return;
    }
    try {
      final file = await controller.takePicture();
      await _stagePhoto(file);
    } on CameraException catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('拍摄失败：${e.description ?? e.code}')),
        );
      }
    }
  }

  Future<void> _pickPhoto() async {
    final file = await picker.pickImage(
      source: ImageSource.gallery,
      imageQuality: 92,
    );
    if (file != null) await _stagePhoto(file);
  }

  Future<void> _stagePhoto(XFile file) async {
    final bytes = await file.readAsBytes();
    if (!mounted) return;
    HapticFeedback.mediumImpact();
    setState(() {
      photo = file;
      photoBytes = bytes;
    });
  }

  Future<void> _discardPhoto() async {
    if (recording) await _finishRecording(cancel: true);
    await asr?.sink.close();
    asr = null;
    await player.stop();
    setState(() {
      photo = null;
      photoBytes = null;
      audioBytes = null;
      playing = false;
      recordSeconds = 0;
      liveTranscript = '';
    });
  }

  Future<void> _startRecording(PointerDownEvent event) async {
    if (recording || audioBytes != null) return;
    await asr?.sink.close();
    asr = null;
    if (!await recorder.hasPermission()) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('请允许麦克风权限后重试')));
      }
      return;
    }
    try {
      recordedAudio.clear();
      final stream = await recorder.startStream(
        const RecordConfig(
          encoder: AudioEncoder.pcm16bits,
          sampleRate: 16000,
          numChannels: 1,
        ),
      );
      audioSubscription = stream.listen((chunk) {
        recordedAudio.add(chunk);
        asr?.sink.add(chunk);
      });
      unawaited(_connectRealtimeAsr());
      recordStartY = event.position.dy;
      HapticFeedback.lightImpact();
      setState(() {
        recording = true;
        cancelArmed = false;
        recordSeconds = 0;
        liveTranscript = '';
      });
      recordTimer = Timer.periodic(const Duration(seconds: 1), (_) {
        if (mounted) setState(() => recordSeconds++);
      });
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('无法开始录音：$e')));
      }
    }
  }

  void _moveRecording(PointerMoveEvent event) {
    if (!recording) return;
    final next = event.position.dy <= recordStartY - 76;
    if (next != cancelArmed) {
      HapticFeedback.selectionClick();
      setState(() => cancelArmed = next);
    }
  }

  Future<void> _finishRecording({bool? cancel}) async {
    if (!recording) return;
    recordTimer?.cancel();
    await recorder.stop();
    await audioSubscription?.cancel();
    audioSubscription = null;
    asr?.sink.add(jsonEncode({'type': 'stop'}));
    final shouldCancel = cancel ?? cancelArmed;
    Uint8List? completedAudio;
    if (!shouldCancel && recordedAudio.length > 0) {
      completedAudio = pcm16ToWav(recordedAudio.takeBytes(), sampleRate: 16000);
    } else {
      recordedAudio.clear();
    }
    HapticFeedback.lightImpact();
    if (!mounted) return;
    setState(() {
      recording = false;
      cancelArmed = false;
      audioBytes = completedAudio;
      if (shouldCancel) {
        recordSeconds = 0;
        liveTranscript = '';
      }
    });
  }

  Future<void> _connectRealtimeAsr() async {
    final target = intakeSession;
    if (target == null) return;
    try {
      final sessionId = await target;
      final ticket = await showraState.createRealtimeAsrTicket(sessionId);
      final wsBase = apiBase
          .replaceFirst(RegExp(r'^http'), 'ws')
          .replaceFirst('/api/v1', '');
      final uri = Uri.parse(
        '$wsBase/ws/v1/capture-sessions/$sessionId/asr?ticket=${Uri.encodeQueryComponent(ticket)}',
      );
      final channel = WebSocketChannel.connect(uri);
      await channel.ready;
      if (!recording) {
        await channel.sink.close();
        return;
      }
      asr = channel;
      final bufferedAudio = recordedAudio.toBytes();
      if (bufferedAudio.isNotEmpty) channel.sink.add(bufferedAudio);
      channel.stream.listen(
        (event) {
          final data = jsonDecode(event.toString());
          final text = data['text']?.toString().trim() ?? '';
          if (text.isNotEmpty && mounted) setState(() => liveTranscript = text);
        },
        onDone: () {
          if (identical(asr, channel)) asr = null;
        },
        onError: (_) {
          if (identical(asr, channel)) asr = null;
        },
      );
    } catch (_) {
      // 实时转写是增强能力，连接失败时仍保留本地录音并允许立即入库。
    }
  }

  Future<void> _togglePlayback() async {
    final bytes = audioBytes;
    if (bytes == null) return;
    if (playing) {
      await player.pause();
      setState(() => playing = false);
    } else {
      await player.play(BytesSource(bytes));
      setState(() => playing = true);
    }
  }

  Future<void> _confirmDeleteRecording() async {
    final confirmed = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (context) => AlertDialog(
        title: const Text('删除这条录音？'),
        content: const Text('删除后无法恢复，需要重新录制。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(backgroundColor: danger),
            onPressed: () => Navigator.pop(context, true),
            child: const Text('删除'),
          ),
        ],
      ),
    );
    if (confirmed != true) return;
    await player.stop();
    if (mounted) {
      setState(() {
        audioBytes = null;
        playing = false;
        recordSeconds = 0;
        liveTranscript = '';
      });
    }
  }

  Future<void> _submitFast() async {
    final currentPhoto = photo;
    if (currentPhoto == null || savingQualityPhoto) return;
    final audio = audioBytes == null
        ? null
        : XFile.fromData(audioBytes!, name: '现场语音.wav', mimeType: 'audio/wav');
    final targetSession =
        intakeSession ?? showraState.createDetachedSession('FAST');
    setState(() => savingQualityPhoto = true);
    try {
      await showraState.beginFastIntake(
        targetSession,
        currentPhoto,
        audio: audio,
      );
      intakeSession = showraState.createDetachedSession('FAST');
      HapticFeedback.mediumImpact();
      if (!mounted) return;
      setState(() {
        photo = null;
        photoBytes = null;
        audioBytes = null;
        playing = false;
        recordSeconds = 0;
        liveTranscript = '';
      });
      ScaffoldMessenger.of(context)
        ..hideCurrentSnackBar()
        ..showSnackBar(
          const SnackBar(
            content: Text('已安全保存到入库队列'),
            duration: Duration(milliseconds: 900),
          ),
        );
    } catch (exception) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('暂存失败：$exception')));
      }
    } finally {
      if (mounted) setState(() => savingQualityPhoto = false);
    }
  }

  Future<void> _submitFastAndExit() async {
    await _submitFast();
    if (mounted && photo == null) {
      switchPrimaryDestination(context, AppRoutes.home);
    }
  }

  Future<void> _saveQualityPhoto() async {
    final currentPhoto = photo;
    if (currentPhoto == null || savingQualityPhoto) return;
    setState(() => savingQualityPhoto = true);
    try {
      await showraState.uploadMedia(
        currentPhoto,
        captureAngle: activeAngle.$1,
        subjectX: .5,
        subjectY: .5,
      );
      if (audioBytes != null) {
        await showraState.uploadMedia(
          XFile.fromData(audioBytes!, name: '现场语音.wav', mimeType: 'audio/wav'),
          mediaType: 'AUDIO',
        );
      }
      if (qualityAngle == qualityAngles.length - 1) {
        await showraState.finalize();
        if (mounted) {
          switchPrimaryDestination(context, AppRoutes.home);
          ScaffoldMessenger.of(
            context,
          ).showSnackBar(const SnackBar(content: Text('商品已入库，资料将在后台完善')));
        }
      } else if (mounted) {
        setState(() {
          qualityAngle++;
          photo = null;
          photoBytes = null;
          audioBytes = null;
          playing = false;
          recordSeconds = 0;
          liveTranscript = '';
        });
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(e.toString())));
      }
    } finally {
      if (mounted) setState(() => savingQualityPhoto = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final darkIcons = photo == null ? Brightness.light : Brightness.light;
    return AnnotatedRegion<SystemUiOverlayStyle>(
      value: SystemUiOverlayStyle(
        statusBarBrightness: darkIcons,
        statusBarIconBrightness: Brightness.light,
      ),
      child: Scaffold(
        backgroundColor: _darkPanel,
        body: SafeArea(
          child: ShowraMotionSwitcher(
            child: KeyedSubtree(
              key: ValueKey(photo == null ? 'camera' : 'review'),
              child: photo == null ? _cameraPage() : _reviewPage(),
            ),
          ),
        ),
      ),
    );
  }

  Widget _cameraPage() => Column(
    children: [
      _darkHeader(
        title: '拍摄商品',
        left: _CircleAction(
          icon: Icons.close,
          tooltip: '退出拍摄',
          background: Colors.white.withValues(alpha: .1),
          foreground: Colors.white,
          onPressed: () => exitCaptureToSession(context),
        ),
        right: _CircleAction(
          icon: flashEnabled ? Icons.flash_on : Icons.flash_off,
          tooltip: flashEnabled ? '关闭补光灯' : '开启补光灯',
          background: Colors.white.withValues(alpha: .1),
          foreground: Colors.white,
          onPressed: kIsWeb ? null : _toggleFlash,
        ),
      ),
      Expanded(child: _cameraPreview()),
      Container(
        height: isFast ? 154 : 198,
        padding: const EdgeInsets.fromLTRB(18, 14, 18, 14),
        child: Column(
          children: [
            if (!isFast) ...[
              SizedBox(
                height: 42,
                child: ListView.separated(
                  scrollDirection: Axis.horizontal,
                  itemCount: qualityAngles.length,
                  separatorBuilder: (_, __) => const SizedBox(width: 7),
                  itemBuilder: (_, i) => Container(
                    width: 50,
                    alignment: Alignment.center,
                    decoration: BoxDecoration(
                      color: i == qualityAngle
                          ? _softGreen
                          : const Color(0xFF1E293B),
                      borderRadius: BorderRadius.circular(8),
                    ),
                    child: Text(
                      qualityAngles[i].$2,
                      style: TextStyle(
                        color: i == qualityAngle ? emeraldDark : Colors.white70,
                        fontSize: 10,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                ),
              ),
              const SizedBox(height: 10),
            ],
            Expanded(
              child: Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  _CircleAction(
                    icon: Icons.photo_library_outlined,
                    tooltip: '从相册导入',
                    background: const Color(0xFF1E293B),
                    foreground: Colors.white,
                    onPressed: _pickPhoto,
                  ),
                  Semantics(
                    button: true,
                    label: '拍摄${activeAngle.$2}',
                    child: GestureDetector(
                      onTap: camera?.value.isInitialized == true
                          ? _takePicture
                          : null,
                      child: Container(
                        width: 76,
                        height: 76,
                        padding: const EdgeInsets.all(6),
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          border: Border.all(color: Colors.white, width: 4),
                        ),
                        child: const DecoratedBox(
                          decoration: BoxDecoration(
                            color: Colors.white,
                            shape: BoxShape.circle,
                          ),
                        ),
                      ),
                    ),
                  ),
                  SizedBox(
                    width: 44,
                    child: cameras.length > 1
                        ? _CircleAction(
                            icon: Icons.cameraswitch_outlined,
                            tooltip: '切换摄像头',
                            background: const Color(0xFF1E293B),
                            foreground: Colors.white,
                            onPressed: _switchCamera,
                          )
                        : null,
                  ),
                ],
              ),
            ),
            Text(
              isFast ? '拍一张即可' : '正在拍摄${activeAngle.$2}',
              style: const TextStyle(color: Color(0xFFCBD5E1), fontSize: 11),
            ),
          ],
        ),
      ),
    ],
  );

  Widget _cameraPreview() => Stack(
    fit: StackFit.expand,
    children: [
      ColoredBox(
        color: const Color(0xFF07101F),
        child: cameraLoading
            ? const Center(
                child: CircularProgressIndicator(color: Colors.white),
              )
            : camera?.value.isInitialized == true
            ? _coverPreview(camera!)
            : _cameraUnavailable(),
      ),
      Positioned(
        top: 18,
        left: 54,
        right: 54,
        child: Center(
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
            decoration: BoxDecoration(
              color: _dark.withValues(alpha: .82),
              borderRadius: BorderRadius.circular(22),
            ),
            child: const Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(
                  Icons.center_focus_strong,
                  color: Color(0xFF6EE7B7),
                  size: 17,
                ),
                SizedBox(width: 7),
                Text(
                  '商品放在准星中央',
                  style: TextStyle(
                    color: Colors.white,
                    fontSize: 12,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
      const IgnorePointer(child: Center(child: _Crosshair())),
    ],
  );

  Widget _coverPreview(CameraController controller) => LayoutBuilder(
    builder: (_, constraints) {
      final size = controller.value.previewSize;
      if (size == null) return CameraPreview(controller);
      final portrait = constraints.maxHeight >= constraints.maxWidth;
      return ClipRect(
        child: FittedBox(
          fit: BoxFit.cover,
          child: SizedBox(
            width: portrait ? size.height : size.width,
            height: portrait ? size.width : size.height,
            child: CameraPreview(controller),
          ),
        ),
      );
    },
  );

  Widget _cameraUnavailable() => Center(
    child: Padding(
      padding: const EdgeInsets.all(28),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          const Icon(
            Icons.videocam_off_outlined,
            color: Colors.white70,
            size: 38,
          ),
          const SizedBox(height: 12),
          Text(
            cameraError,
            textAlign: TextAlign.center,
            style: const TextStyle(
              color: Colors.white,
              fontSize: 12,
              height: 1.5,
            ),
          ),
          const SizedBox(height: 12),
          OutlinedButton.icon(
            onPressed: _initializeCamera,
            icon: const Icon(Icons.refresh),
            label: const Text('重新检测'),
            style: OutlinedButton.styleFrom(foregroundColor: Colors.white),
          ),
        ],
      ),
    ),
  );

  Widget _reviewPage() => Column(
    children: [
      _darkHeader(
        title: '确认照片',
        left: _CircleAction(
          icon: Icons.replay,
          tooltip: '重拍',
          background: Colors.white.withValues(alpha: .1),
          foreground: Colors.white,
          onPressed: _discardPhoto,
        ),
        right: const SizedBox(width: 44),
      ),
      Expanded(
        child: Stack(
          fit: StackFit.expand,
          children: [
            Image.memory(photoBytes!, fit: BoxFit.cover, gaplessPlayback: true),
            Positioned(
              top: 18,
              left: 56,
              right: 56,
              child: Center(
                child: Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 13,
                    vertical: 8,
                  ),
                  decoration: BoxDecoration(
                    color: _dark.withValues(alpha: .82),
                    borderRadius: BorderRadius.circular(20),
                  ),
                  child: const Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Icon(
                        Icons.center_focus_strong,
                        color: Color(0xFF6EE7B7),
                        size: 16,
                      ),
                      SizedBox(width: 6),
                      Flexible(
                        child: Text(
                          '准星内是要录入的商品吗？',
                          style: TextStyle(
                            color: Colors.white,
                            fontSize: 11,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
            const IgnorePointer(child: Center(child: _Crosshair())),
          ],
        ),
      ),
      _reviewFooter(),
    ],
  );

  Widget _reviewFooter() => Container(
    color: _darkPanel,
    padding: const EdgeInsets.fromLTRB(10, 8, 10, 12),
    child: Column(
      children: [
        ShowraMotionSwitcher(
          child: KeyedSubtree(
            key: ValueKey(
              recording || audioBytes == null ? 'record' : 'recorded',
            ),
            child: _voiceControl(),
          ),
        ),
        const SizedBox(height: 8),
        SizedBox(
          width: double.infinity,
          child: FilledButton.icon(
            onPressed: savingQualityPhoto
                ? null
                : isFast
                ? _submitFast
                : _saveQualityPhoto,
            icon: savingQualityPhoto
                ? const SizedBox(
                    width: 16,
                    height: 16,
                    child: CircularProgressIndicator(
                      color: Colors.white,
                      strokeWidth: 2,
                    ),
                  )
                : const Icon(Icons.camera_alt_outlined, size: 17),
            label: Text(
              isFast
                  ? '入库并拍下一件'
                  : qualityAngle == qualityAngles.length - 1
                  ? '保存并完成'
                  : '保存并拍${qualityAngles[qualityAngle + 1].$2}',
            ),
          ),
        ),
        if (isFast)
          TextButton(
            onPressed: savingQualityPhoto ? null : _submitFastAndExit,
            child: const Text(
              '入库后返回首页',
              style: TextStyle(color: Color(0xFFCBD5E1), fontSize: 10),
            ),
          ),
      ],
    ),
  );

  Widget _voiceControl() {
    if (audioBytes != null && !recording) {
      return Container(
        height: 54,
        padding: const EdgeInsets.symmetric(horizontal: 8),
        decoration: BoxDecoration(
          color: const Color(0xFF1E293B),
          borderRadius: BorderRadius.circular(12),
        ),
        child: Row(
          children: [
            const CircleAvatar(
              radius: 22,
              backgroundColor: emerald,
              child: Icon(Icons.mic_none, color: Colors.white),
            ),
            const SizedBox(width: 12),
            const Expanded(child: _Waveform(color: Color(0xFF34D399))),
            Text(
              _duration(recordSeconds),
              style: const TextStyle(
                color: Color(0xFFCBD5E1),
                fontSize: 10,
                fontFeatures: [FontFeature.tabularFigures()],
              ),
            ),
            const SizedBox(width: 7),
            _smallAudioButton(
              icon: playing ? Icons.pause : Icons.play_arrow,
              onPressed: _togglePlayback,
            ),
            const SizedBox(width: 6),
            _smallAudioButton(
              icon: Icons.delete_outline,
              color: const Color(0xFF7F1D1D),
              onPressed: _confirmDeleteRecording,
            ),
          ],
        ),
      );
    }
    final stateLabel = !recording
        ? '按住说名称和型号'
        : cancelArmed
        ? '松手取消'
        : '上滑取消';
    final stateColor = !recording
        ? const Color(0xFF1E293B)
        : cancelArmed
        ? const Color(0xFF7F1D1D)
        : const Color(0xFF475569);
    final stateIcon = !recording
        ? Icons.mic_none
        : cancelArmed
        ? Icons.close
        : Icons.keyboard_arrow_up;
    return Semantics(
      button: true,
      label: stateLabel,
      child: Listener(
        onPointerDown: _startRecording,
        onPointerMove: _moveRecording,
        onPointerUp: (_) => _finishRecording(),
        onPointerCancel: (_) => _finishRecording(cancel: true),
        child: AnimatedContainer(
          duration: showraMotionDuration(context, ShowraMotion.fast),
          curve: ShowraMotion.standardCurve,
          height: 54,
          padding: const EdgeInsets.symmetric(horizontal: 8),
          decoration: BoxDecoration(
            color: stateColor,
            borderRadius: BorderRadius.circular(12),
          ),
          child: Row(
            children: [
              AnimatedContainer(
                duration: showraMotionDuration(context, ShowraMotion.fast),
                width: 44,
                height: 44,
                decoration: BoxDecoration(
                  color: !recording
                      ? emerald
                      : cancelArmed
                      ? danger
                      : const Color(0xFF64748B),
                  shape: BoxShape.circle,
                ),
                child: AnimatedSwitcher(
                  duration: showraMotionDuration(context, ShowraMotion.fast),
                  child: Icon(
                    stateIcon,
                    key: ValueKey(stateIcon),
                    color: Colors.white,
                    size: 22,
                  ),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: AnimatedSwitcher(
                  duration: showraMotionDuration(context, ShowraMotion.fast),
                  child: Text(
                    stateLabel,
                    key: ValueKey(stateLabel),
                    style: const TextStyle(
                      color: Colors.white,
                      fontSize: 14,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
              ),
              if (recording) ...[
                Icon(
                  Icons.circle,
                  color: cancelArmed
                      ? const Color(0xFFFCA5A5)
                      : const Color(0xFFE2E8F0),
                  size: 7,
                ),
                const SizedBox(width: 6),
                Text(
                  _duration(recordSeconds),
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 11,
                    fontFeatures: [FontFeature.tabularFigures()],
                  ),
                ),
              ] else
                const CircleAvatar(
                  radius: 20,
                  backgroundColor: Color(0xFF132239),
                  child: Icon(
                    Icons.graphic_eq,
                    color: Color(0xFF34D399),
                    size: 20,
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _smallAudioButton({
    required IconData icon,
    required VoidCallback onPressed,
    Color color = const Color(0xFF334155),
  }) => IconButton(
    onPressed: onPressed,
    icon: Icon(icon, color: Colors.white, size: 20),
    style: IconButton.styleFrom(
      backgroundColor: color,
      minimumSize: const Size(44, 44),
      maximumSize: const Size(44, 44),
    ),
  );

  Widget _darkHeader({
    required String title,
    required Widget left,
    required Widget right,
  }) => SizedBox(
    height: 58,
    child: Padding(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          left,
          Text(
            title,
            style: const TextStyle(
              color: Colors.white,
              fontSize: 18,
              fontWeight: FontWeight.w700,
            ),
          ),
          right,
        ],
      ),
    ),
  );

  static String _duration(int seconds) =>
      '${seconds ~/ 60}:${(seconds % 60).toString().padLeft(2, '0')}';
}

class _Waveform extends StatelessWidget {
  const _Waveform({required this.color});
  final Color color;

  @override
  Widget build(BuildContext context) => Row(
    mainAxisAlignment: MainAxisAlignment.start,
    children: [6.0, 15.0, 23.0, 12.0, 29.0, 18.0, 25.0, 10.0, 20.0]
        .map(
          (height) => Padding(
            padding: const EdgeInsets.only(right: 3),
            child: Container(
              width: 3,
              height: height,
              decoration: BoxDecoration(
                color: color,
                borderRadius: BorderRadius.circular(3),
              ),
            ),
          ),
        )
        .toList(),
  );
}

class _Crosshair extends StatelessWidget {
  const _Crosshair();

  @override
  Widget build(BuildContext context) => Semantics(
    image: true,
    label: '主体准星，请将商品放在中央',
    child: SizedBox(
      width: 96,
      height: 96,
      child: CustomPaint(painter: _CrosshairPainter()),
    ),
  );
}

class _CrosshairPainter extends CustomPainter {
  const _CrosshairPainter();

  @override
  void paint(Canvas canvas, Size size) {
    final c = Offset(size.width / 2, size.height / 2);
    final shadow = Paint()
      ..color = Colors.black54
      ..strokeWidth = 4
      ..style = PaintingStyle.stroke;
    final white = Paint()
      ..color = Colors.white
      ..strokeWidth = 2
      ..strokeCap = StrokeCap.round
      ..style = PaintingStyle.stroke;
    void draw(Paint paint) {
      canvas.drawCircle(c, 30, paint);
      canvas.drawLine(Offset(0, c.dy), Offset(c.dx - 10, c.dy), paint);
      canvas.drawLine(Offset(c.dx + 10, c.dy), Offset(size.width, c.dy), paint);
      canvas.drawLine(Offset(c.dx, 0), Offset(c.dx, c.dy - 10), paint);
      canvas.drawLine(
        Offset(c.dx, c.dy + 10),
        Offset(c.dx, size.height),
        paint,
      );
    }

    draw(shadow);
    draw(white);
    canvas.drawCircle(c, 7, Paint()..color = emerald);
    canvas.drawCircle(
      c,
      7,
      Paint()
        ..color = Colors.white
        ..style = PaintingStyle.stroke
        ..strokeWidth = 2,
    );
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}

class PrototypeIntakeCompleteScreen extends StatefulWidget {
  const PrototypeIntakeCompleteScreen({super.key});

  @override
  State<PrototypeIntakeCompleteScreen> createState() =>
      _PrototypeIntakeCompleteScreenState();
}

class _PrototypeIntakeCompleteScreenState
    extends State<PrototypeIntakeCompleteScreen> {
  bool creatingNext = false;

  @override
  void initState() {
    super.initState();
    showraState.addListener(_onStateChanged);
  }

  @override
  void dispose() {
    showraState.removeListener(_onStateChanged);
    super.dispose();
  }

  void _onStateChanged() {
    if (mounted) setState(() {});
  }

  Future<bool> _waitForSave() async {
    final task = showraState.fastIntakeTask;
    if (task != null) await task;
    if (!mounted) return false;
    if (showraState.fastIntakeError.isNotEmpty) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text(showraState.fastIntakeError)));
      return false;
    }
    return true;
  }

  Future<void> _next() async {
    setState(() => creatingNext = true);
    if (!await _waitForSave()) {
      if (mounted) setState(() => creatingNext = false);
      return;
    }
    try {
      await showraState.createSession('FAST');
      if (mounted) startFromHome(context, AppRoutes.capture);
    } catch (e) {
      if (mounted) {
        setState(() => creatingNext = false);
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(e.toString())));
      }
    }
  }

  Future<void> _home() async {
    if (!await _waitForSave()) return;
    if (mounted) switchPrimaryDestination(context, AppRoutes.home);
  }

  @override
  Widget build(BuildContext context) {
    final saving = showraState.fastIntakeInProgress;
    final failed = showraState.fastIntakeError.isNotEmpty;
    final productName = _factValue(
      showraState.currentProduct?['name'],
      '待补充名称',
    );
    return Scaffold(
      body: SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(20, 10, 20, 22),
          child: Column(
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  const SizedBox(width: 44),
                  const Text(
                    '入库完成',
                    style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700),
                  ),
                  _CircleAction(
                    icon: Icons.home_outlined,
                    tooltip: '返回首页',
                    onPressed: saving ? null : _home,
                  ),
                ],
              ),
              const SizedBox(height: 28),
              AnimatedContainer(
                duration: showraMotionDuration(context, ShowraMotion.standard),
                curve: ShowraMotion.standardCurve,
                width: 92,
                height: 92,
                decoration: BoxDecoration(
                  color: failed ? const Color(0xFFFEE2E2) : _softGreen,
                  shape: BoxShape.circle,
                ),
                child: saving
                    ? const Padding(
                        padding: EdgeInsets.all(28),
                        child: CircularProgressIndicator(
                          strokeWidth: 3,
                          color: emerald,
                        ),
                      )
                    : Icon(
                        failed ? Icons.cloud_off_outlined : Icons.check,
                        color: failed ? danger : emerald,
                        size: 44,
                      ),
              ),
              const SizedBox(height: 18),
              Text(
                saving
                    ? '正在保存产品'
                    : failed
                    ? '保存尚未完成'
                    : '产品已入库',
                style: const TextStyle(
                  fontSize: 26,
                  fontWeight: FontWeight.w700,
                ),
              ),
              const SizedBox(height: 8),
              Text(
                saving
                    ? '已离开确认页，主图和语音正在后台保存。'
                    : failed
                    ? '网络恢复后可以重试，当前照片仍保留在上传队列。'
                    : '主图已保存，AI 会在后台补全信息和图片。',
                textAlign: TextAlign.center,
                style: const TextStyle(color: muted, fontSize: 12, height: 1.5),
              ),
              const SizedBox(height: 22),
              InkWell(
                onTap: saving
                    ? null
                    : () => Navigator.pushNamed(context, AppRoutes.session),
                borderRadius: BorderRadius.circular(12),
                child: Container(
                  constraints: const BoxConstraints(minHeight: 76),
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: Colors.white,
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(color: border),
                  ),
                  child: Row(
                    children: [
                      _CaptureThumbnail(
                        media: List<Map<String, dynamic>>.from(
                          showraState.currentSession?['media'] ?? const [],
                        ),
                        size: 50,
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              productName,
                              style: const TextStyle(
                                fontSize: 13,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                            const SizedBox(height: 4),
                            Text(
                              saving
                                  ? '正在后台保存'
                                  : failed
                                  ? '等待重试'
                                  : '后台补全中',
                              style: TextStyle(
                                color: failed ? danger : emerald,
                                fontSize: 10,
                                fontWeight: FontWeight.w600,
                              ),
                            ),
                          ],
                        ),
                      ),
                      const Icon(Icons.chevron_right, color: muted),
                    ],
                  ),
                ),
              ),
              const Spacer(),
              SizedBox(
                width: double.infinity,
                child: FilledButton.icon(
                  onPressed: saving || creatingNext || failed ? null : _next,
                  icon: const Icon(Icons.camera_alt_outlined, size: 18),
                  label: Text(
                    saving
                        ? '正在保存…'
                        : creatingNext
                        ? '正在创建…'
                        : '继续拍下一个',
                  ),
                ),
              ),
              const SizedBox(height: 8),
              TextButton(
                onPressed: saving ? null : _home,
                child: const Text(
                  '返回首页',
                  style: TextStyle(color: slate, fontSize: 11),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class PrototypeProductDetailScreen extends StatefulWidget {
  const PrototypeProductDetailScreen({super.key});

  @override
  State<PrototypeProductDetailScreen> createState() =>
      _PrototypeProductDetailScreenState();
}

class _PrototypeProductDetailScreenState
    extends State<PrototypeProductDetailScreen> {
  final picker = ImagePicker();
  bool loading = true;
  String error = '';

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  Future<void> _load() async {
    try {
      await showraState.refreshSession();
    } catch (e) {
      error = e.toString();
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  Future<void> _openEdit() async {
    final product = showraState.currentProduct;
    if (product == null) return;
    await Navigator.push(
      context,
      MaterialPageRoute<void>(
        builder: (_) => ProductEditScreen(product: product),
      ),
    );
    if (mounted) setState(() {});
  }

  void _openWms() {
    Navigator.push(
      context,
      MaterialPageRoute<void>(builder: (_) => const WmsScreen()),
    );
  }

  Future<void> _pickProductImage() async {
    final source = await showModalBottomSheet<ImageSource>(
      context: context,
      builder: (context) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            ListTile(
              leading: const Icon(Icons.photo_camera_outlined),
              title: const Text('拍照补录'),
              onTap: () => Navigator.pop(context, ImageSource.camera),
            ),
            ListTile(
              leading: const Icon(Icons.photo_library_outlined),
              title: const Text('从相册选择'),
              onTap: () => Navigator.pop(context, ImageSource.gallery),
            ),
          ],
        ),
      ),
    );
    if (source == null || !mounted) return;
    await _uploadProductImage(source);
  }

  Future<void> _uploadProductImage(ImageSource source) async {
    final productId = showraState.currentProduct?['id']?.toString();
    if (productId == null || productId.isEmpty) return;
    try {
      final file = await picker.pickImage(source: source, imageQuality: 92);
      if (file == null || !mounted) return;
      await showraState.uploadProductImage(productId, file);
      if (mounted) {
        setState(() {});
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('照片已补录')));
      }
    } catch (e) {
      if (mounted) setState(() => error = '补录照片失败：$e');
    }
  }

  @override
  Widget build(BuildContext context) {
    final session = showraState.currentSession ?? const <String, dynamic>{};
    final product = showraState.currentProduct ?? const <String, dynamic>{};
    final media = List<Map<String, dynamic>>.from(session['media'] ?? const []);
    final assets = List<Map<String, dynamic>>.from(
      product['assets'] ?? const [],
    );
    final productImageMedia = _originalImageAssets(assets);
    final imageMedia = productImageMedia.isNotEmpty
        ? productImageMedia
        : _imageMedia(media);
    final imageAssets = _imageAssetsByType(assets);
    final gallery = _galleryImages(imageMedia, session, imageAssets);
    final name = _factValue(product['name'], '待识别商品');
    final status =
        product['status']?.toString() ??
        session['status']?.toString() ??
        'DRAFT';
    final missingFields = _missingCriticalFields(product);
    final needsSupplement = missingFields.isNotEmpty;
    final state = _detailState(status, needsSupplement);
    return Scaffold(
      body: SafeArea(
        child: loading
            ? const Center(child: CircularProgressIndicator())
            : Column(
                children: [
                  Padding(
                    padding: const EdgeInsets.fromLTRB(10, 8, 10, 8),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        _CircleAction(
                          icon: Icons.arrow_back,
                          tooltip: '返回',
                          onPressed: () => backOrHome(context),
                        ),
                        const Text(
                          '产品详情',
                          style: TextStyle(
                            fontSize: 18,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                        _CircleAction(
                          icon: Icons.edit_outlined,
                          tooltip: '编辑商品',
                          onPressed: _openEdit,
                        ),
                      ],
                    ),
                  ),
                  Expanded(
                    child: ListView(
                      padding: const EdgeInsets.fromLTRB(16, 0, 16, 24),
                      children: [
                        Container(
                          padding: const EdgeInsets.all(10),
                          decoration: BoxDecoration(
                            color: Colors.white,
                            borderRadius: BorderRadius.circular(12),
                            border: Border.all(color: border),
                          ),
                          child: Row(
                            children: [
                              _CaptureThumbnail(media: media, size: 56),
                              const SizedBox(width: 12),
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text(
                                      name,
                                      maxLines: 2,
                                      overflow: TextOverflow.ellipsis,
                                      style: const TextStyle(
                                        fontSize: 15,
                                        height: 1.35,
                                        fontWeight: FontWeight.w700,
                                      ),
                                    ),
                                    const SizedBox(height: 4),
                                    Row(
                                      children: [
                                        _Pill(
                                          _statusLabel(status),
                                          color: _statusColor(status),
                                        ),
                                        const SizedBox(width: 6),
                                        Flexible(
                                          child: Text(
                                            _completionLabel(
                                              status,
                                              missingFields,
                                            ),
                                            overflow: TextOverflow.ellipsis,
                                            style: TextStyle(
                                              color: _statusColor(status),
                                              fontSize: 10,
                                            ),
                                          ),
                                        ),
                                      ],
                                    ),
                                  ],
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(height: 14),
                        Text(
                          imageMedia.isEmpty
                              ? '产品图片'
                              : '产品图片 · ${imageMedia.length} 张原图',
                          style: const TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                        const SizedBox(height: 8),
                        SizedBox(
                          height: 126,
                          child: _imageGalleryStrip(
                            imageMedia: imageMedia,
                            session: session,
                            gallery: gallery,
                            whiteAsset: imageAssets['WHITE_BACKGROUND'],
                            sceneAsset: imageAssets['SCENE_IMAGE'],
                          ),
                        ),
                        const SizedBox(height: 8),
                        TextButton.icon(
                          onPressed: _pickProductImage,
                          icon: const Icon(
                            Icons.add_a_photo_outlined,
                            size: 18,
                          ),
                          label: const Text('补录照片'),
                        ),
                        const SizedBox(height: 14),
                        Container(
                          padding: const EdgeInsets.all(12),
                          decoration: BoxDecoration(
                            color: state.background,
                            borderRadius: BorderRadius.circular(12),
                            border: Border.all(color: state.border),
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                children: [
                                  Icon(
                                    state.icon,
                                    color: state.color,
                                    size: 18,
                                  ),
                                  const SizedBox(width: 7),
                                  Text(
                                    state.title,
                                    style: const TextStyle(
                                      fontSize: 12,
                                      fontWeight: FontWeight.w700,
                                    ),
                                  ),
                                ],
                              ),
                              const SizedBox(height: 5),
                              Text(
                                state.description,
                                style: const TextStyle(
                                  color: slate,
                                  fontSize: 10,
                                ),
                              ),
                            ],
                          ),
                        ),
                        if (error.isNotEmpty) ...[
                          const SizedBox(height: 12),
                          Text(
                            error,
                            style: const TextStyle(color: danger, fontSize: 11),
                          ),
                        ],
                        const SizedBox(height: 14),
                        OutlinedButton.icon(
                          onPressed: _openWms,
                          icon: const Icon(Icons.warehouse_outlined, size: 18),
                          label: const Text('库存 / 库位'),
                        ),
                        const SizedBox(height: 10),
                        FilledButton.icon(
                          onPressed: () async {
                            await showraState.createSession('FAST');
                            if (context.mounted) {
                              startFromHome(context, AppRoutes.capture);
                            }
                          },
                          icon: const Icon(Icons.camera_alt_outlined, size: 18),
                          label: const Text('继续拍下一个'),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
      ),
    );
  }

  Widget _imageGalleryStrip({
    required List<Map<String, dynamic>> imageMedia,
    required Map<String, dynamic> session,
    required List<_GalleryImage> gallery,
    required Map<String, dynamic>? whiteAsset,
    required Map<String, dynamic>? sceneAsset,
  }) {
    final originalCount = imageMedia.length;
    final whiteIndex = originalCount;
    final sceneIndex = originalCount + (whiteAsset != null ? 1 : 0);
    return ListView.separated(
      scrollDirection: Axis.horizontal,
      itemCount: originalCount + 2,
      separatorBuilder: (_, __) => const SizedBox(width: 8),
      itemBuilder: (_, index) {
        if (index < originalCount) {
          final item = imageMedia[index];
          return SizedBox(
            width: 112,
            child: _originalImageTile(
              item: item,
              session: session,
              onTap: _galleryTap(gallery, index),
            ),
          );
        }
        if (index == whiteIndex) {
          return SizedBox(
            width: 112,
            child: _productImageSlot(
              asset: whiteAsset,
              label: '白底图',
              icon: Icons.image_outlined,
              onTap: whiteAsset == null
                  ? null
                  : _galleryTap(gallery, whiteIndex),
            ),
          );
        }
        return SizedBox(
          width: 112,
          child: _productImageSlot(
            asset: sceneAsset,
            label: '场景图',
            icon: Icons.auto_awesome_outlined,
            green: true,
            onTap: sceneAsset == null ? null : _galleryTap(gallery, sceneIndex),
          ),
        );
      },
    );
  }

  Widget _originalImageTile({
    required Map<String, dynamic> item,
    required Map<String, dynamic> session,
    VoidCallback? onTap,
  }) {
    final label = _originalImageLabel(item);
    final content = ClipRRect(
      borderRadius: BorderRadius.circular(9),
      child: Stack(
        fit: StackFit.expand,
        children: [
          _AuthenticatedImage(
            url: _imageUrl(item, session),
            fallback: _imageFallback(Icons.broken_image_outlined, '$label暂不可用'),
          ),
          Positioned(left: 6, bottom: 6, child: _ImageBadge(label)),
          if (onTap != null)
            const Positioned(right: 6, top: 6, child: _OpenImageBadge()),
        ],
      ),
    );
    return _tappableImage(content, label, onTap);
  }

  Widget _productImageSlot({
    required Map<String, dynamic>? asset,
    required String label,
    required IconData icon,
    bool green = false,
    VoidCallback? onTap,
  }) {
    if (asset == null) return _generatedPlaceholder(icon, label, green: green);
    final content = ClipRRect(
      borderRadius: BorderRadius.circular(9),
      child: Stack(
        fit: StackFit.expand,
        children: [
          _AuthenticatedImage(
            url: showraState.assetUrl(asset['id'].toString()),
            fallback: _imageFallback(Icons.refresh, '$label暂不可用'),
          ),
          Positioned(left: 6, bottom: 6, child: _ImageBadge(label)),
          if (onTap != null)
            const Positioned(right: 6, top: 6, child: _OpenImageBadge()),
        ],
      ),
    );
    return _tappableImage(content, label, onTap);
  }

  Widget _tappableImage(Widget child, String label, VoidCallback? onTap) {
    if (onTap == null) return child;
    return Semantics(
      button: true,
      label: '查看$label大图',
      child: Material(
        color: Colors.transparent,
        borderRadius: BorderRadius.circular(9),
        clipBehavior: Clip.antiAlias,
        child: Stack(
          fit: StackFit.expand,
          children: [
            child,
            InkWell(
              onTap: onTap,
              splashColor: Colors.white24,
              highlightColor: Colors.white10,
            ),
          ],
        ),
      ),
    );
  }

  VoidCallback? _galleryTap(List<_GalleryImage> gallery, int index) {
    if (index < 0 || index >= gallery.length) return null;
    return () {
      HapticFeedback.lightImpact();
      Navigator.of(context).push(
        MaterialPageRoute<void>(
          builder: (_) =>
              _ProductImageViewer(images: gallery, initialIndex: index),
        ),
      );
    };
  }

  static List<_GalleryImage> _galleryImages(
    List<Map<String, dynamic>> imageMedia,
    Map<String, dynamic> session,
    Map<String, Map<String, dynamic>> assets,
  ) {
    final result = <_GalleryImage>[];
    for (final item in imageMedia) {
      result.add(
        _GalleryImage(
          label: _originalImageLabel(item),
          url: _imageUrl(item, session),
        ),
      );
    }
    final white = assets['WHITE_BACKGROUND'];
    if (white != null) {
      result.add(
        _GalleryImage(
          label: '白底图',
          url: showraState.assetUrl(white['id'].toString()),
        ),
      );
    }
    final scene = assets['SCENE_IMAGE'];
    if (scene != null) {
      result.add(
        _GalleryImage(
          label: '场景图',
          url: showraState.assetUrl(scene['id'].toString()),
        ),
      );
    }
    return result;
  }

  static List<Map<String, dynamic>> _imageMedia(
    List<Map<String, dynamic>> media,
  ) => media
      .where(
        (item) =>
            item['media_type'] == 'IMAGE' && item['upload_completed'] == true,
      )
      .toList();

  static List<Map<String, dynamic>> _originalImageAssets(
    List<Map<String, dynamic>> assets,
  ) {
    final result = <Map<String, dynamic>>[];
    for (final asset in assets) {
      if (asset['type'] == 'ORIGINAL_IMAGE' && asset['qa_status'] != 'FAILED') {
        result.add({
          'id': asset['id'],
          'media_type': 'IMAGE',
          'upload_completed': true,
          'asset_url': true,
          'review_metadata': asset['review_metadata'],
        });
      }
    }
    return result;
  }

  static String _imageUrl(
    Map<String, dynamic> item,
    Map<String, dynamic> session,
  ) {
    final id = item['id'].toString();
    return item['asset_url'] == true
        ? showraState.assetUrl(id)
        : showraState.captureMediaUrl(id, sessionId: session['id']?.toString());
  }

  static String _originalImageLabel(Map<String, dynamic> item) {
    final metadata = Map<String, dynamic>.from(
      item['metadata'] ?? item['review_metadata'] ?? const {},
    );
    final raw = (metadata['capture_angle'] ?? '').toString().trim();
    const labels = {
      'MAIN': '主图',
      'FRONT': '正面',
      'LEFT': '左侧',
      'RIGHT': '右侧',
      'BACK': '背面',
      'NAMEPLATE': '铭牌',
      'DETAIL': '细节',
      'PACKAGING': '包装',
    };
    final normalized = raw.toUpperCase();
    return labels[normalized] ?? (raw.isEmpty ? '原图' : raw);
  }

  Widget _imageFallback(IconData icon, String label) => ColoredBox(
    color: const Color(0xFFF1F5F9),
    child: Column(
      mainAxisAlignment: MainAxisAlignment.center,
      children: [
        Icon(icon, color: muted, size: 22),
        const SizedBox(height: 6),
        Text(
          label,
          textAlign: TextAlign.center,
          style: const TextStyle(color: muted, fontSize: 9),
        ),
      ],
    ),
  );

  Widget _generatedPlaceholder(
    IconData icon,
    String label, {
    bool green = false,
  }) => Container(
    width: 104,
    decoration: BoxDecoration(
      color: green ? const Color(0xFFECFDF5) : Colors.white,
      borderRadius: BorderRadius.circular(9),
      border: Border.all(color: border),
    ),
    child: Column(
      mainAxisAlignment: MainAxisAlignment.center,
      children: [
        Icon(icon, color: green ? emerald : slate),
        const SizedBox(height: 8),
        Text(
          label,
          style: const TextStyle(fontSize: 10, fontWeight: FontWeight.w600),
        ),
      ],
    ),
  );

  static Map<String, Map<String, dynamic>> _imageAssetsByType(
    List<Map<String, dynamic>> assets,
  ) {
    const supported = {'WHITE_BACKGROUND', 'SCENE_IMAGE'};
    final result = <String, Map<String, dynamic>>{};
    for (final asset in assets) {
      final type = asset['type']?.toString() ?? '';
      if (supported.contains(type) && asset['qa_status'] != 'FAILED') {
        final current = result[type];
        final createdAt = asset['created_at']?.toString() ?? '';
        final currentCreatedAt = current?['created_at']?.toString() ?? '';
        if (current == null || createdAt.compareTo(currentCreatedAt) > 0) {
          result[type] = asset;
        }
      }
    }
    return result;
  }

  static List<String> _missingCriticalFields(Map<String, dynamic> product) {
    final completeness = product['completeness'];
    if (completeness is! Map) return const [];
    final raw = completeness['missing_critical_fields'];
    if (raw is! List) return const [];
    final normalized = raw.map((item) {
      final key = item.toString().split('.').last;
      return switch (key) {
        'name' => '产品名称',
        'model_number' => '产品型号',
        'brand' => '品牌',
        _ => '关键信息',
      };
    }).toSet();
    return normalized.toList();
  }

  static String _completionLabel(String status, List<String> missing) {
    if (status == 'PROCESSING') return 'AI 补全中';
    if (missing.isEmpty) return '关键信息已识别';
    return '${missing.length} 项稍后完善';
  }

  static Color _statusColor(String status) => switch (status) {
    'PROCESSING' => const Color(0xFF2563EB),
    'NEEDS_REVIEW' || 'REVIEW_READY' => warning,
    'ACTIVE' || 'COMPLETED' => emerald,
    _ => slate,
  };

  static _ProductDetailState _detailState(String status, bool needsSupplement) {
    if (needsSupplement) {
      return const _ProductDetailState(
        title: '商品已入库',
        description: '缺失信息会在后台持续完善',
        icon: Icons.check_circle_outline,
        color: emerald,
        background: Color(0xFFECFDF5),
        border: Color(0xFFA7F3D0),
      );
    }
    if (status == 'PROCESSING') {
      return const _ProductDetailState(
        title: 'AI 正在后台补全',
        description: '图片与产品信息生成完成后会自动更新',
        icon: Icons.auto_awesome_outlined,
        color: Color(0xFF2563EB),
        background: _softBlue,
        border: Color(0xFFBFDBFE),
      );
    }
    if ({'NEEDS_REVIEW', 'REVIEW_READY'}.contains(status)) {
      return const _ProductDetailState(
        title: '后台完善已完成',
        description: '商品已入库，可以继续采集下一件',
        icon: Icons.check_circle_outline,
        color: emerald,
        background: Color(0xFFECFDF5),
        border: Color(0xFFA7F3D0),
      );
    }
    return const _ProductDetailState(
      title: '资料已经齐全',
      description: '当前没有待补充信息',
      icon: Icons.check_circle_outline,
      color: emerald,
      background: Color(0xFFECFDF5),
      border: Color(0xFFA7F3D0),
    );
  }

  static String _statusLabel(String status) => switch (status) {
    'ACTIVE' || 'COMPLETED' => '已入库',
    'NEEDS_REVIEW' || 'REVIEW_READY' => '已入库',
    'PROCESSING' => '完善中',
    'NEEDS_INPUT' || 'FAILED' => '需处理',
    _ => '草稿',
  };
}

class _ImageBadge extends StatelessWidget {
  const _ImageBadge(this.label);
  final String label;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 4),
    decoration: BoxDecoration(
      color: Colors.black.withValues(alpha: .65),
      borderRadius: BorderRadius.circular(5),
    ),
    child: Text(
      label,
      style: const TextStyle(
        color: Colors.white,
        fontSize: 9,
        fontWeight: FontWeight.w600,
      ),
    ),
  );
}

class _OpenImageBadge extends StatelessWidget {
  const _OpenImageBadge();

  @override
  Widget build(BuildContext context) => Container(
    width: 28,
    height: 28,
    decoration: BoxDecoration(
      color: Colors.black.withValues(alpha: .62),
      borderRadius: BorderRadius.circular(7),
    ),
    child: const Icon(Icons.open_in_full, color: Colors.white, size: 14),
  );
}

class _GalleryImage {
  const _GalleryImage({required this.label, required this.url});

  final String label;
  final String url;
}

class _ProductImageViewer extends StatefulWidget {
  const _ProductImageViewer({required this.images, required this.initialIndex});

  final List<_GalleryImage> images;
  final int initialIndex;

  @override
  State<_ProductImageViewer> createState() => _ProductImageViewerState();
}

class _ProductImageViewerState extends State<_ProductImageViewer> {
  late final PageController controller;
  late int currentIndex;

  @override
  void initState() {
    super.initState();
    currentIndex = widget.initialIndex;
    controller = PageController(initialPage: currentIndex);
  }

  @override
  void dispose() {
    controller.dispose();
    super.dispose();
  }

  void _goTo(int index) {
    controller.animateToPage(
      index,
      duration: showraMotionDuration(context, ShowraMotion.standard),
      curve: ShowraMotion.enterCurve,
    );
  }

  @override
  Widget build(BuildContext context) {
    final current = widget.images[currentIndex];
    return Scaffold(
      backgroundColor: Colors.black,
      body: SafeArea(
        child: Column(
          children: [
            SizedBox(
              height: 56,
              child: Row(
                children: [
                  Semantics(
                    button: true,
                    label: '关闭图片预览',
                    child: IconButton(
                      tooltip: '关闭',
                      onPressed: () => Navigator.of(context).pop(),
                      icon: const Icon(Icons.close),
                      color: Colors.white,
                      style: IconButton.styleFrom(
                        minimumSize: const Size(44, 44),
                        maximumSize: const Size(44, 44),
                      ),
                    ),
                  ),
                  Expanded(
                    child: Text(
                      '${current.label}  ${currentIndex + 1}/${widget.images.length}',
                      textAlign: TextAlign.center,
                      style: const TextStyle(
                        color: Colors.white,
                        fontSize: 15,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ),
                  const SizedBox(width: 44),
                ],
              ),
            ),
            Expanded(
              child: PageView.builder(
                controller: controller,
                itemCount: widget.images.length,
                onPageChanged: (index) => setState(() => currentIndex = index),
                itemBuilder: (context, index) {
                  final image = widget.images[index];
                  return Semantics(
                    image: true,
                    label: image.label,
                    child: InteractiveViewer(
                      key: ValueKey(image.url),
                      minScale: 1,
                      maxScale: 4,
                      clipBehavior: Clip.none,
                      child: SizedBox.expand(
                        child: _AuthenticatedImage(
                          url: image.url,
                          fit: BoxFit.contain,
                          fallback: const ColoredBox(
                            color: Colors.black,
                            child: Center(
                              child: Icon(
                                Icons.broken_image_outlined,
                                color: Colors.white54,
                                size: 40,
                              ),
                            ),
                          ),
                        ),
                      ),
                    ),
                  );
                },
              ),
            ),
            Container(
              padding: const EdgeInsets.fromLTRB(12, 10, 12, 8),
              child: Row(
                children: [
                  for (
                    var index = 0;
                    index < widget.images.length;
                    index++
                  ) ...[
                    if (index > 0) const SizedBox(width: 8),
                    Expanded(
                      child: Semantics(
                        button: true,
                        selected: currentIndex == index,
                        label: '查看${widget.images[index].label}',
                        child: Material(
                          color: Colors.transparent,
                          borderRadius: BorderRadius.circular(9),
                          clipBehavior: Clip.antiAlias,
                          child: InkWell(
                            onTap: () => _goTo(index),
                            child: AnimatedContainer(
                              duration: showraMotionDuration(
                                context,
                                ShowraMotion.standard,
                              ),
                              curve: ShowraMotion.standardCurve,
                              height: 44,
                              alignment: Alignment.center,
                              decoration: BoxDecoration(
                                color: currentIndex == index
                                    ? Colors.white
                                    : Colors.white.withValues(alpha: .12),
                                borderRadius: BorderRadius.circular(9),
                                border: Border.all(
                                  color: currentIndex == index
                                      ? Colors.white
                                      : Colors.white24,
                                ),
                              ),
                              child: Text(
                                widget.images[index].label,
                                style: TextStyle(
                                  color: currentIndex == index
                                      ? Colors.black
                                      : Colors.white70,
                                  fontSize: 12,
                                  fontWeight: FontWeight.w600,
                                ),
                              ),
                            ),
                          ),
                        ),
                      ),
                    ),
                  ],
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _ProductDetailState {
  const _ProductDetailState({
    required this.title,
    required this.description,
    required this.icon,
    required this.color,
    required this.background,
    required this.border,
  });

  final String title;
  final String description;
  final IconData icon;
  final Color color;
  final Color background;
  final Color border;
}
