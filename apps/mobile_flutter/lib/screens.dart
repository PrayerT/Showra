import 'dart:async';
import 'dart:convert';
import 'package:camera/camera.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:record/record.dart';
import 'package:web_socket_channel/web_socket_channel.dart';
import 'navigation.dart';
import 'login_defaults.dart';
import 'theme.dart';
import 'widgets.dart';
import 'showra_api.dart';

class LoginScreen extends StatefulWidget {
  const LoginScreen({super.key});
  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  bool selecting = false;
  bool obscure = true;
  final email = TextEditingController(text: loginDefaults().email);
  final password = TextEditingController(text: loginDefaults().password);
  @override
  void dispose() {
    email.dispose();
    password.dispose();
    super.dispose();
  }

  Future<void> _login() async {
    try {
      await showraState.login(email.text.trim(), password.text);
      if (mounted) setState(() => selecting = true);
    } catch (_) {
      if (mounted) setState(() {});
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: surfaceDark,
    body: SafeArea(
      child: Column(
        children: [
          Expanded(
            flex: 4,
            child: Padding(
              padding: const EdgeInsets.all(26),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Brand(light: true),
                  const Spacer(),
                  const Text(
                    '让产品事实，\n从现场开始可信。',
                    style: TextStyle(
                      color: Colors.white,
                      fontSize: 31,
                      height: 1.12,
                      fontWeight: FontWeight.w800,
                      letterSpacing: -1,
                    ),
                  ),
                  const SizedBox(height: 14),
                  const Text(
                    '采集照片、视频和语音，Showra 会整理为可审核、可分享的产品资产。',
                    style: TextStyle(
                      color: Color(0xFFB8C3D3),
                      fontSize: 13,
                      height: 1.65,
                    ),
                  ),
                  const Spacer(),
                ],
              ),
            ),
          ),
          Expanded(
            flex: 6,
            child: Container(
              width: double.infinity,
              padding: const EdgeInsets.fromLTRB(24, 26, 24, 20),
              decoration: const BoxDecoration(
                color: canvas,
                borderRadius: BorderRadius.vertical(top: Radius.circular(26)),
              ),
              child: selecting ? _organizations() : _loginForm(),
            ),
          ),
        ],
      ),
    ),
  );
  Widget _loginForm() => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      const Text(
        '欢迎回来',
        style: TextStyle(
          color: emeraldDark,
          fontSize: 10,
          fontWeight: FontWeight.w800,
          letterSpacing: 1.1,
        ),
      ),
      const SizedBox(height: 7),
      Text('登录 Showra', style: Theme.of(context).textTheme.headlineMedium),
      const SizedBox(height: 22),
      TextField(
        controller: email,
        decoration: InputDecoration(
          labelText: '工作邮箱',
          prefixIcon: Icon(Icons.mail_outline),
        ),
      ),
      const SizedBox(height: 12),
      TextField(
        controller: password,
        obscureText: obscure,
        decoration: InputDecoration(
          labelText: '密码',
          prefixIcon: const Icon(Icons.lock_outline),
          suffixIcon: IconButton(
            onPressed: () => setState(() => obscure = !obscure),
            icon: Icon(
              obscure
                  ? Icons.visibility_outlined
                  : Icons.visibility_off_outlined,
            ),
          ),
        ),
      ),
      const SizedBox(height: 18),
      SizedBox(
        width: double.infinity,
        child: FilledButton(
          onPressed: showraState.busy ? null : _login,
          child: Text(showraState.busy ? '正在登录…' : '登录'),
        ),
      ),
      if (showraState.error.isNotEmpty) ...[
        const SizedBox(height: 10),
        Text(
          showraState.error,
          style: const TextStyle(color: Colors.red, fontSize: 11),
        ),
      ],
      const SizedBox(height: 14),
      const Center(
        child: Text(
          '遇到问题？联系企业管理员',
          style: TextStyle(color: muted, fontSize: 10),
        ),
      ),
    ],
  );
  Widget _organizations() => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      TextButton.icon(
        onPressed: () => setState(() => selecting = false),
        icon: const Icon(Icons.arrow_back, size: 16),
        label: const Text('返回'),
      ),
      const SizedBox(height: 5),
      Text('选择工作空间', style: Theme.of(context).textTheme.headlineMedium),
      const SizedBox(height: 5),
      const Text('选择要进行产品采集的企业', style: TextStyle(color: muted, fontSize: 12)),
      const SizedBox(height: 18),
      ...showraState.organizations.map(
        (organization) => Padding(
          padding: const EdgeInsets.only(bottom: 10),
          child: SurfaceCard(
            onTap: () async {
              await showraState.selectOrganization(
                organization['id'].toString(),
              );
              if (mounted) {
                switchPrimaryDestination(context, AppRoutes.home);
              }
            },
            borderColor: emerald,
            child: Row(
              children: [
                CircleAvatar(
                  backgroundColor: Color(0xFFD1FAE5),
                  child: Text(
                    organization['name'].toString().substring(
                      0,
                      organization['name'].toString().length.clamp(1, 2),
                    ),
                    style: const TextStyle(
                      color: emeraldDark,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        organization['name'].toString(),
                        style: const TextStyle(fontWeight: FontWeight.w700),
                      ),
                      Text(
                        '${organization['role']} · ${showraState.userEmail}',
                        style: const TextStyle(color: muted, fontSize: 10),
                      ),
                    ],
                  ),
                ),
                const Icon(Icons.arrow_forward_ios, size: 15, color: muted),
              ],
            ),
          ),
        ),
      ),
      SurfaceCard(
        child: const Row(
          children: [
            Icon(Icons.add_business_outlined, color: muted),
            SizedBox(width: 12),
            Text('加入其他企业', style: TextStyle(fontWeight: FontWeight.w600)),
          ],
        ),
      ),
    ],
  );
}

class CaptureHomeScreen extends StatelessWidget {
  const CaptureHomeScreen({super.key});
  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Brand(),
      actions: [
        IconButton(
          onPressed: () {},
          icon: const Icon(Icons.notifications_none),
        ),
        const Padding(
          padding: EdgeInsets.only(right: 16),
          child: CircleAvatar(
            radius: 17,
            backgroundColor: Color(0xFFD1FAE5),
            child: Text(
              '王',
              style: TextStyle(color: emeraldDark, fontWeight: FontWeight.w800),
            ),
          ),
        ),
      ],
    ),
    bottomNavigationBar: const MobileBottomNav(current: 0),
    body: SafeArea(
      top: false,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(18, 12, 18, 24),
        children: [
          PageIntro(
            eyebrow: '采集工作台',
            title: '你好，${showraState.userEmail.split('@').first}',
            description:
                '当前有 ${showraState.sessions.where((item) => !['COMPLETED', 'CANCELED'].contains(item['status'])).length} 个采集会话等待处理。',
          ),
          const SizedBox(height: 20),
          Container(
            padding: const EdgeInsets.all(20),
            decoration: BoxDecoration(
              color: surfaceDark,
              borderRadius: BorderRadius.circular(14),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Text(
                      '开始录入新产品',
                      style: TextStyle(
                        color: Colors.white,
                        fontSize: 18,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    Icon(
                      Icons.add_a_photo_outlined,
                      color: Color(0xFF6EE7B7),
                      size: 28,
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                const Text(
                  '极速模式只需拍一张主图，产品立即入库，其余信息和素材由 AI 在后台补全。',
                  style: TextStyle(
                    color: Color(0xFFB8C3D3),
                    fontSize: 11,
                    height: 1.6,
                  ),
                ),
                const SizedBox(height: 17),
                SizedBox(
                  width: double.infinity,
                  child: FilledButton.icon(
                    onPressed: () =>
                        Navigator.pushNamed(context, AppRoutes.mode),
                    icon: const Icon(Icons.add),
                    label: const Text('录入产品'),
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 22),
          SectionTitle(
            '继续采集',
            action: TextButton(
              onPressed: () => Navigator.pushNamed(context, AppRoutes.tasks),
              child: const Text('查看全部'),
            ),
          ),
          const SizedBox(height: 9),
          ...showraState.sessions
              .take(3)
              .map(
                (session) => Padding(
                  padding: const EdgeInsets.only(bottom: 9),
                  child: _sessionCard(context, session),
                ),
              ),
          const SizedBox(height: 22),
          const SectionTitle('最近处理结果'),
          const SizedBox(height: 9),
          SurfaceCard(
            onTap: showraState.sessions.isEmpty
                ? null
                : () async {
                    await showraState.openSession(showraState.sessions.first);
                    if (context.mounted) {
                      Navigator.pushNamed(context, AppRoutes.session);
                    }
                  },
            child: Row(
              children: [
                const ProductSketch(compact: true),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '最近采集会话',
                        style: const TextStyle(fontWeight: FontWeight.w700),
                      ),
                      SizedBox(height: 4),
                      Text(
                        showraState.sessions.isEmpty
                            ? '暂无会话'
                            : '${showraState.sessions.first['profile']} · ${showraState.sessions.first['status']}',
                        style: const TextStyle(color: muted, fontSize: 10),
                      ),
                      const SizedBox(height: 8),
                      StatusChip(
                        showraState.sessions.isEmpty
                            ? '等待采集'
                            : (showraState.sessions.first['status'] ?? '')
                                  .toString(),
                      ),
                    ],
                  ),
                ),
                const Icon(Icons.chevron_right, color: muted),
              ],
            ),
          ),
        ],
      ),
    ),
  );
  Widget _sessionCard(BuildContext context, Map<String, dynamic> session) {
    final media = List.from(session['media'] ?? []);
    final requiredMedia = session['profile'] == 'FAST' ? 1 : 7;
    final value = ((media.length / requiredMedia) * 100).round().clamp(5, 100);
    final status = (session['status'] ?? 'DRAFT').toString();
    return SurfaceCard(
      onTap: () async {
        await showraState.openSession(session);
        if (!context.mounted) return;
        Navigator.pushNamed(context, AppRoutes.session);
      },
      child: Row(
        children: [
          Stack(
            alignment: Alignment.center,
            children: [
              SizedBox(
                width: 48,
                height: 48,
                child: CircularProgressIndicator(
                  value: value / 100,
                  strokeWidth: 4,
                  backgroundColor: border,
                  color: status == 'NEEDS_INPUT' ? warning : emerald,
                ),
              ),
              Text(
                '$value%',
                style: const TextStyle(
                  fontSize: 10,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ],
          ),
          const SizedBox(width: 13),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  '采集会话 ${session['id'].toString().substring(0, 8)}',
                  style: const TextStyle(
                    fontWeight: FontWeight.w700,
                    fontSize: 13,
                  ),
                ),
                const SizedBox(height: 3),
                Text(
                  '$status · ${media.length} 个素材',
                  style: const TextStyle(color: muted, fontSize: 10),
                ),
                const SizedBox(height: 3),
                Text(
                  (session['updated_at'] ?? '').toString(),
                  style: const TextStyle(color: Color(0xFF94A3B8), fontSize: 9),
                ),
              ],
            ),
          ),
          const Icon(Icons.chevron_right, color: muted),
        ],
      ),
    );
  }
}

class ModeSelectionScreen extends StatefulWidget {
  const ModeSelectionScreen({super.key});
  @override
  State<ModeSelectionScreen> createState() => _ModeSelectionScreenState();
}

class _ModeSelectionScreenState extends State<ModeSelectionScreen> {
  String mode = 'fast';
  bool busy = false;
  String error = '';
  Future<void> start() async {
    setState(() => busy = true);
    try {
      await showraState.createSession(mode == 'quality' ? 'QUALITY' : 'FAST');
      if (mounted) Navigator.pushNamed(context, AppRoutes.capture);
    } catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      leading: IconButton(
        onPressed: () => Navigator.pop(context),
        icon: const Icon(Icons.arrow_back),
      ),
      title: const Text('新建产品'),
    ),
    body: SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(18, 8, 18, 20),
        child: ListView(
          children: [
            const CaptureProgress(current: 0),
            const SizedBox(height: 26),
            const PageIntro(
              eyebrow: '建档模式',
              title: '这次需要采集到什么程度？',
              description: '建档方式会影响素材要求和处理时间，之后仍可补充。',
            ),
            const SizedBox(height: 20),
            _modeCard(
              'fast',
              Icons.bolt_outlined,
              '极速入库',
              '约 10 秒',
              '拍一张主图，立即生成产品记录',
              '无需质检 · 无需回答问题 · 信息稍后补充',
            ),
            const SizedBox(height: 11),
            _modeCard(
              'quality',
              Icons.auto_awesome_outlined,
              '精细建档',
              '约 8–12 分钟',
              '适合重点产品与客户页面',
              '7 个角度 · 视频 · 完整商业信息',
            ),
            const SizedBox(height: 24),
            const SurfaceCard(
              color: Color(0xFFECFDF5),
              borderColor: Color(0xFFA7F3D0),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Icon(Icons.info_outline, color: emeraldDark, size: 18),
                  SizedBox(width: 9),
                  Expanded(
                    child: Text(
                      '极速入库后，AI 会在后台自动识别信息，并生成白底图与场景图，无需停留等待。',
                      style: TextStyle(
                        color: emeraldDark,
                        fontSize: 10,
                        height: 1.5,
                      ),
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 13),
            SizedBox(
              width: double.infinity,
              child: FilledButton(
                onPressed: busy ? null : start,
                child: Text(
                  busy ? '正在创建会话…' : '开始${mode == 'quality' ? '精细建档' : '极速入库'}',
                ),
              ),
            ),
            if (error.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text(
                  error,
                  style: const TextStyle(color: Colors.red, fontSize: 10),
                ),
              ),
          ],
        ),
      ),
    ),
  );
  Widget _modeCard(
    String value,
    IconData icon,
    String title,
    String time,
    String desc,
    String detail,
  ) {
    final active = mode == value;
    return SurfaceCard(
      onTap: () => setState(() => mode = value),
      color: active ? const Color(0xFFF0FDF8) : Colors.white,
      borderColor: active ? emerald : border,
      padding: const EdgeInsets.all(17),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            width: 43,
            height: 43,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: active ? emerald : const Color(0xFFF1F5F9),
              borderRadius: BorderRadius.circular(10),
            ),
            child: Icon(icon, color: active ? Colors.white : slate),
          ),
          const SizedBox(width: 13),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Text(
                      title,
                      style: const TextStyle(
                        fontSize: 15,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    const Spacer(),
                    StatusChip(time, tone: active ? emerald : slate),
                  ],
                ),
                const SizedBox(height: 7),
                Text(desc, style: const TextStyle(color: slate, fontSize: 11)),
                const SizedBox(height: 7),
                Text(
                  detail,
                  style: const TextStyle(color: muted, fontSize: 10),
                ),
              ],
            ),
          ),
          const SizedBox(width: 5),
          Icon(
            active ? Icons.radio_button_checked : Icons.radio_button_off,
            color: active ? emerald : muted,
          ),
        ],
      ),
    );
  }
}

class CaptureWorkspaceScreen extends StatefulWidget {
  const CaptureWorkspaceScreen({super.key});
  @override
  State<CaptureWorkspaceScreen> createState() => _CaptureWorkspaceScreenState();
}

class _CaptureAngle {
  const _CaptureAngle(this.code, this.label);
  final String code;
  final String label;
}

class _SubjectCrosshair extends StatelessWidget {
  const _SubjectCrosshair();

  @override
  Widget build(BuildContext context) => Semantics(
    image: true,
    label: '主体准星，请将目标产品放在画面中心',
    child: const SizedBox(
      width: 112,
      height: 112,
      child: CustomPaint(painter: _SubjectCrosshairPainter()),
    ),
  );
}

class _SubjectCrosshairPainter extends CustomPainter {
  const _SubjectCrosshairPainter();

  @override
  void paint(Canvas canvas, Size size) {
    final center = Offset(size.width / 2, size.height / 2);
    final shadow = Paint()
      ..color = Colors.black.withValues(alpha: .72)
      ..strokeWidth = 4
      ..style = PaintingStyle.stroke;
    final line = Paint()
      ..color = Colors.white.withValues(alpha: .96)
      ..strokeWidth = 2
      ..strokeCap = StrokeCap.round
      ..style = PaintingStyle.stroke;

    void drawGuide(Paint paint) {
      canvas.drawCircle(center, 38, paint);
      canvas.drawLine(
        Offset(center.dx - 52, center.dy),
        Offset(center.dx - 11, center.dy),
        paint,
      );
      canvas.drawLine(
        Offset(center.dx + 11, center.dy),
        Offset(center.dx + 52, center.dy),
        paint,
      );
      canvas.drawLine(
        Offset(center.dx, center.dy - 52),
        Offset(center.dx, center.dy - 11),
        paint,
      );
      canvas.drawLine(
        Offset(center.dx, center.dy + 11),
        Offset(center.dx, center.dy + 52),
        paint,
      );
    }

    drawGuide(shadow);
    drawGuide(line);
    canvas.drawCircle(center, 6, Paint()..color = Colors.white);
    canvas.drawCircle(center, 3.5, Paint()..color = emerald);
  }

  @override
  bool shouldRepaint(covariant _SubjectCrosshairPainter oldDelegate) => false;
}

const _qualityCaptureAngles = [
  _CaptureAngle('FRONT', '正面'),
  _CaptureAngle('LEFT', '左侧'),
  _CaptureAngle('RIGHT', '右侧'),
  _CaptureAngle('BACK', '背面'),
  _CaptureAngle('NAMEPLATE', '铭牌'),
  _CaptureAngle('DETAIL', '细节'),
  _CaptureAngle('PACKAGING', '包装'),
];

const _fastCaptureAngles = [_CaptureAngle('MAIN', '主图')];

class _CaptureWorkspaceScreenState extends State<CaptureWorkspaceScreen>
    with WidgetsBindingObserver {
  int angle = 0;
  bool recording = false;
  int seconds = 0;
  Timer? timer;
  final picker = ImagePicker();
  final recorder = AudioRecorder();
  WebSocketChannel? asr;
  StreamSubscription? audioSubscription;
  String transcript = '';
  bool uploading = false;
  bool initializingCamera = true;
  bool flashEnabled = false;
  String error = '';
  String message = '';
  String cameraError = '';
  CameraController? cameraController;
  XFile? pendingPhoto;
  Uint8List? pendingPreviewBytes;
  List<CameraDescription> cameras = [];
  int cameraIndex = 0;

  Map<String, dynamic> get session => showraState.currentSession ?? {};
  bool get isFast => session['profile'] == 'FAST';
  List<_CaptureAngle> get angles =>
      isFast ? _fastCaptureAngles : _qualityCaptureAngles;
  _CaptureAngle get currentAngle => angles[angle.clamp(0, angles.length - 1)];
  List<Map<String, dynamic>> get media =>
      List<Map<String, dynamic>>.from(session['media'] ?? const []);
  String get profileLabel => isFast ? '极速入库' : '精细建档';
  bool get _webCameraRequiresHttps {
    if (!kIsWeb || Uri.base.scheme == 'https') return false;
    return !{'localhost', '127.0.0.1', '::1'}.contains(Uri.base.host);
  }

  String get _webCameraMessage =>
      '当前是局域网 HTTP 页面，浏览器禁止实时相机。请使用 HTTPS，或安装 Android 客户端继续实时拍摄。';

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    WidgetsBinding.instance.addPostFrameCallback((_) => _bootstrap());
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    timer?.cancel();
    audioSubscription?.cancel();
    asr?.sink.close();
    recorder.dispose();
    cameraController?.dispose();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    final controller = cameraController;
    if (controller == null || !controller.value.isInitialized) return;
    if (state == AppLifecycleState.inactive) {
      cameraController = null;
      unawaited(controller.dispose());
    } else if (state == AppLifecycleState.resumed) {
      unawaited(_initializeCamera(preferred: controller.description));
    }
  }

  Future<void> _bootstrap() async {
    try {
      await showraState.refreshSession();
      _selectNextRequiredAngle();
    } catch (e) {
      if (mounted) setState(() => error = '无法读取采集会话：$e');
    }
    await _initializeCamera();
  }

  Future<void> _initializeCamera({CameraDescription? preferred}) async {
    if (!mounted) return;
    setState(() {
      initializingCamera = true;
      cameraError = '';
    });
    if (_webCameraRequiresHttps) {
      await cameraController?.dispose();
      cameraController = null;
      if (mounted) {
        setState(() {
          initializingCamera = false;
          cameraError = _webCameraMessage;
        });
      }
      return;
    }
    try {
      cameras = await availableCameras();
      if (cameras.isEmpty) {
        throw CameraException('noCamera', '未检测到可用摄像头');
      }
      final selected =
          preferred ??
          cameras.firstWhere(
            (item) => item.lensDirection == CameraLensDirection.back,
            orElse: () => cameras.first,
          );
      cameraIndex = cameras.indexOf(selected);
      final previous = cameraController;
      final controller = CameraController(
        selected,
        ResolutionPreset.high,
        enableAudio: false,
      );
      cameraController = controller;
      await previous?.dispose();
      await controller.initialize();
      if (!mounted) {
        await controller.dispose();
        return;
      }
      setState(() {
        initializingCamera = false;
        flashEnabled = false;
      });
    } on CameraException catch (e) {
      if (!mounted) return;
      setState(() {
        initializingCamera = false;
        cameraError = _cameraMessage(e);
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        initializingCamera = false;
        cameraError = kIsWeb ? _webCameraMessage : '无法启动实时相机：$e';
      });
    }
  }

  String _cameraMessage(CameraException error) {
    if (kIsWeb) return _webCameraMessage;
    if (error.code.contains('Denied')) {
      return '相机权限未开启，请在系统设置中允许 Showra 使用相机。';
    }
    if (error.code == 'noCamera') return '未检测到可用摄像头。';
    return '无法启动实时相机：${error.description ?? error.code}';
  }

  Map<String, dynamic> _metadata(Map<String, dynamic> item) =>
      Map<String, dynamic>.from(item['metadata'] ?? const {});

  Map<String, dynamic> _feedback(Map<String, dynamic> item) =>
      Map<String, dynamic>.from(
        _metadata(item)['quality_feedback'] ?? const {},
      );

  Map<String, dynamic>? _latestMediaFor(String code) {
    for (final item in media.reversed) {
      if (item['upload_completed'] == true &&
          _metadata(item)['capture_angle'] == code) {
        return item;
      }
    }
    return null;
  }

  bool _captured(String code) => _latestMediaFor(code) != null;

  bool _passed(String code) {
    final item = _latestMediaFor(code);
    if (item == null) return false;
    final feedback = _feedback(item);
    return feedback['valid_image'] != false && feedback['retake'] != true;
  }

  void _selectNextRequiredAngle({String? preferredCode}) {
    final preferredIndex = preferredCode == null
        ? -1
        : angles.indexWhere((item) => item.code == preferredCode);
    final nextIndex = angles.indexWhere((item) => !_passed(item.code));
    if (!mounted) return;
    setState(() {
      angle = preferredIndex >= 0
          ? preferredIndex
          : nextIndex >= 0
          ? nextIndex
          : angles.length - 1;
    });
  }

  int get completedAngles => angles.where((item) => _passed(item.code)).length;
  bool get canCapture =>
      cameraController != null &&
      cameraController!.value.isInitialized &&
      !cameraController!.value.isTakingPicture &&
      pendingPhoto == null &&
      !uploading;

  Future<void> _switchCamera() async {
    if (cameras.length < 2 || initializingCamera) return;
    final next = (cameraIndex + 1) % cameras.length;
    await _initializeCamera(preferred: cameras[next]);
  }

  Future<void> _toggleFlash() async {
    final controller = cameraController;
    if (controller == null || !controller.value.isInitialized) return;
    try {
      final enabled = !flashEnabled;
      await controller.setFlashMode(enabled ? FlashMode.torch : FlashMode.off);
      if (mounted) setState(() => flashEnabled = enabled);
    } on CameraException {
      if (mounted) setState(() => message = '当前摄像头不支持补光灯');
    }
  }

  Future<void> toggleRecord() async {
    if (recording) {
      await recorder.stop();
      await audioSubscription?.cancel();
      asr?.sink.add(jsonEncode({'type': 'stop'}));
      timer?.cancel();
      if (mounted) setState(() => recording = false);
      return;
    }
    if (!await recorder.hasPermission()) {
      setState(() => error = '请允许麦克风权限后重试');
      return;
    }
    try {
      final sessionId = showraState.currentSessionId;
      if (sessionId == null) throw ApiException('当前采集会话不存在。');
      final ticket = await showraState.createRealtimeAsrTicket(sessionId);
      final wsBase = apiBase
          .replaceFirst(RegExp(r'^http'), 'ws')
          .replaceFirst('/api/v1', '');
      final uri = Uri.parse(
        '$wsBase/ws/v1/capture-sessions/$sessionId/asr?ticket=${Uri.encodeQueryComponent(ticket)}',
      );
      asr = WebSocketChannel.connect(uri);
      await asr!.ready;
      asr!.stream.listen(
        (event) {
          final data = jsonDecode(event.toString());
          if (data['text'] != null && mounted) {
            setState(() {
              transcript = data['text'].toString();
              error = '';
            });
          } else if (data['message'] != null && mounted) {
            setState(() => error = data['message'].toString());
          }
        },
        onError: (Object e) {
          if (mounted) setState(() => error = '实时语音连接中断：$e');
        },
      );
      final stream = await recorder.startStream(
        const RecordConfig(
          encoder: AudioEncoder.pcm16bits,
          sampleRate: 16000,
          numChannels: 1,
        ),
      );
      audioSubscription = stream.listen((chunk) => asr?.sink.add(chunk));
      setState(() {
        recording = true;
        seconds = 0;
        error = '';
      });
      timer = Timer.periodic(
        const Duration(seconds: 1),
        (_) => setState(() => seconds++),
      );
    } catch (e) {
      setState(() => error = '无法启动实时语音：$e');
    }
  }

  Future<void> _pickFromGallery() async {
    final file = await picker.pickImage(
      source: ImageSource.gallery,
      imageQuality: 92,
    );
    if (file == null) return;
    await _stagePhoto(file);
  }

  Future<void> _takePicture() async {
    final controller = cameraController;
    if (controller == null ||
        !controller.value.isInitialized ||
        controller.value.isTakingPicture ||
        uploading) {
      return;
    }
    try {
      final file = await controller.takePicture();
      await _stagePhoto(file);
    } on CameraException catch (e) {
      if (mounted) {
        setState(() => error = '拍摄失败：${e.description ?? e.code}');
      }
    }
  }

  Future<void> _stagePhoto(XFile file) async {
    try {
      final bytes = await file.readAsBytes();
      if (!mounted) return;
      setState(() {
        pendingPhoto = file;
        pendingPreviewBytes = bytes;
        error = '';
        message = '照片已冻结，请确认主体和构图';
      });
    } catch (e) {
      if (mounted) setState(() => error = '无法预览照片：$e');
    }
  }

  void _discardPendingPhoto() {
    if (uploading) return;
    setState(() {
      pendingPhoto = null;
      pendingPreviewBytes = null;
      error = '';
      message = '';
    });
  }

  Future<void> _confirmPendingPhoto() async {
    final file = pendingPhoto;
    if (file == null || uploading) return;
    await _upload(file);
  }

  Future<void> _upload(XFile file) async {
    setState(() => uploading = true);
    late Map<String, dynamic> result;
    final capturedAngle = currentAngle;
    try {
      result = await showraState.uploadMedia(
        file,
        captureAngle: capturedAngle.code,
        subjectX: .5,
        subjectY: .5,
      );
    } catch (e) {
      if (mounted) {
        setState(() {
          error = '$e（已加入离线上传队列）';
          message = '';
          uploading = false;
        });
      }
      return;
    }

    if (isFast) {
      if (mounted) {
        setState(() {
          error = '';
          message = '主图已上传，正在创建产品记录…';
        });
      }
      try {
        await showraState.finalize();
        if (mounted) {
          finishCaptureFlow(context);
        }
      } catch (e) {
        if (mounted) {
          setState(() {
            error = '主图已保存，但自动入库未完成：$e';
            message = '';
            uploading = false;
          });
        }
      }
      return;
    }

    try {
      final feedback = Map<String, dynamic>.from(
        result['quality_feedback'] ?? {},
      );
      final issues = List.from(feedback['issues'] ?? []);
      if (mounted) {
        setState(() {
          error = '';
          pendingPhoto = null;
          pendingPreviewBytes = null;
          message = issues.isEmpty
              ? '${capturedAngle.label}照片质量检查通过'
              : issues.join('；');
        });
        _selectNextRequiredAngle(
          preferredCode: issues.isEmpty
              ? result['next_angle']?.toString()
              : capturedAngle.code,
        );
      }
    } finally {
      if (mounted) setState(() => uploading = false);
    }
  }

  String _sessionStatusLabel() => switch (session['status']) {
    'DRAFT' => '准备采集',
    'CAPTURING' => '采集中',
    'UPLOADING' => '素材已同步',
    'NEEDS_INPUT' => '等待补充',
    'PROCESSING' => '处理中',
    _ => (session['status'] ?? '读取中').toString(),
  };

  Widget _cameraView() => Stack(
    fit: StackFit.expand,
    children: [
      ColoredBox(
        color: const Color(0xFF0B1220),
        child: pendingPreviewBytes != null
            ? Semantics(
                image: true,
                label: '刚刚拍摄的产品照片预览',
                child: Image.memory(
                  pendingPreviewBytes!,
                  fit: BoxFit.cover,
                  gaplessPlayback: true,
                  cacheWidth: 1440,
                  filterQuality: FilterQuality.medium,
                ),
              )
            : initializingCamera
            ? const Center(
                child: CircularProgressIndicator(color: Colors.white),
              )
            : cameraController != null && cameraController!.value.isInitialized
            ? _livePreview(cameraController!)
            : _cameraUnavailable(),
      ),
      Positioned(
        left: 22,
        right: 22,
        top: 22,
        bottom: 22,
        child: IgnorePointer(
          child: Container(
            decoration: BoxDecoration(
              border: Border.all(color: Colors.white.withValues(alpha: .55)),
              borderRadius: BorderRadius.circular(18),
            ),
          ),
        ),
      ),
      const Positioned.fill(
        child: IgnorePointer(child: Center(child: _SubjectCrosshair())),
      ),
      Positioned(
        top: 34,
        left: 70,
        right: 70,
        child: Center(
          child: DecoratedBox(
            decoration: BoxDecoration(
              color: Colors.black.withValues(alpha: .62),
              borderRadius: BorderRadius.circular(20),
            ),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 8),
              child: Text(
                pendingPhoto != null
                    ? '确认准星中心是目标产品，且主体清晰完整'
                    : isFast
                    ? '把目标产品放在十字准星中心'
                    : '把产品${currentAngle.label}放在十字准星中心',
                textAlign: TextAlign.center,
                style: const TextStyle(color: Colors.white, fontSize: 12),
              ),
            ),
          ),
        ),
      ),
      if (pendingPhoto == null &&
          cameraController != null &&
          cameraController!.value.isInitialized)
        Positioned(
          top: 24,
          right: 26,
          child: Column(
            children: [
              _cameraAction(
                icon: Icons.cameraswitch_outlined,
                label: '切换摄像头',
                onTap: cameras.length > 1 ? _switchCamera : null,
              ),
              if (!kIsWeb) ...[
                const SizedBox(height: 8),
                _cameraAction(
                  icon: flashEnabled ? Icons.flash_on : Icons.flash_off,
                  label: flashEnabled ? '关闭补光灯' : '开启补光灯',
                  onTap: _toggleFlash,
                ),
              ],
            ],
          ),
        ),
      Positioned(
        left: 18,
        right: 18,
        bottom: 18,
        child: _qualityStatus(currentAngle.code),
      ),
    ],
  );

  Widget _livePreview(CameraController controller) => LayoutBuilder(
    builder: (context, constraints) {
      final previewSize = controller.value.previewSize;
      if (previewSize == null) return CameraPreview(controller);
      final portrait = constraints.maxHeight >= constraints.maxWidth;
      return ClipRect(
        child: SizedBox.expand(
          child: FittedBox(
            fit: BoxFit.cover,
            child: SizedBox(
              width: portrait ? previewSize.height : previewSize.width,
              height: portrait ? previewSize.width : previewSize.height,
              child: CameraPreview(controller),
            ),
          ),
        ),
      );
    },
  );

  Widget _cameraUnavailable() => Center(
    child: Padding(
      padding: const EdgeInsets.all(30),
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
            cameraError.isEmpty ? '正在准备实时相机' : cameraError,
            textAlign: TextAlign.center,
            style: const TextStyle(
              color: Colors.white,
              height: 1.5,
              fontSize: 12,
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

  Widget _cameraAction({
    required IconData icon,
    required String label,
    required Future<void> Function()? onTap,
  }) => Semantics(
    button: true,
    label: label,
    child: IconButton.filledTonal(
      onPressed: onTap,
      icon: Icon(icon),
      style: IconButton.styleFrom(
        foregroundColor: Colors.white,
        backgroundColor: Colors.black.withValues(alpha: .55),
        minimumSize: const Size(46, 46),
      ),
    ),
  );

  Widget _qualityStatus(String code) {
    final item = _latestMediaFor(code);
    if (pendingPhoto != null) {
      return const Align(
        alignment: Alignment.centerLeft,
        child: StatusChip('预览已冻结 · 请确认或重拍', tone: emerald),
      );
    }
    if (isFast) {
      return Align(
        alignment: Alignment.centerLeft,
        child: StatusChip(
          item == null ? '无需质检 · 拍后自动入库' : '主图已保存',
          tone: item == null ? Colors.white70 : emerald,
        ),
      );
    }
    if (item == null) {
      return Align(
        alignment: Alignment.centerLeft,
        child: StatusChip('等待${currentAngle.label}照片', tone: Colors.white70),
      );
    }
    final feedback = _feedback(item);
    final issues = List.from(feedback['issues'] ?? const []);
    final passed = _passed(code);
    final dimensions = feedback['width'] != null && feedback['height'] != null
        ? '${feedback['width']} × ${feedback['height']}'
        : '';
    return Row(
      children: [
        StatusChip(
          passed ? '质量检查通过' : '建议重拍',
          tone: passed ? emerald : warning,
        ),
        if (dimensions.isNotEmpty) ...[
          const SizedBox(width: 8),
          StatusChip(dimensions, tone: Colors.white70),
        ],
        if (issues.isNotEmpty) ...[
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              issues.join('；'),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              textAlign: TextAlign.right,
              style: const TextStyle(color: Colors.white, fontSize: 10),
            ),
          ),
        ],
      ],
    );
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: surfaceDark,
    appBar: AppBar(
      backgroundColor: surfaceDark,
      foregroundColor: Colors.white,
      leading: IconButton(
        tooltip: '保存并退出',
        onPressed: () => exitCaptureToSession(context),
        icon: const Icon(Icons.close),
      ),
      title: const Text('采集工作台', style: TextStyle(color: Colors.white)),
      actions: [
        TextButton(
          onPressed: () => exitCaptureToSession(context),
          child: const Text('保存退出', style: TextStyle(color: Color(0xFF6EE7B7))),
        ),
      ],
    ),
    body: SafeArea(
      top: false,
      child: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(18, 8, 18, 10),
            child: Column(
              children: [
                const CaptureProgress(current: 1),
                const SizedBox(height: 13),
                Row(
                  children: [
                    Text(
                      isFast
                          ? '拍摄并确认 1 张主图'
                          : '已通过 $completedAngles / ${angles.length} 个角度',
                      style: const TextStyle(
                        color: Colors.white,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    const Spacer(),
                    StatusChip('$profileLabel · ${_sessionStatusLabel()}'),
                  ],
                ),
              ],
            ),
          ),
          Expanded(child: _cameraView()),
          Container(
            padding: const EdgeInsets.fromLTRB(16, 13, 16, 17),
            decoration: const BoxDecoration(
              color: Color(0xFF111827),
              borderRadius: BorderRadius.vertical(top: Radius.circular(18)),
            ),
            child: Column(
              children: [
                if (!isFast) ...[
                  SizedBox(
                    height: 46,
                    child: ListView.separated(
                      scrollDirection: Axis.horizontal,
                      itemCount: angles.length,
                      separatorBuilder: (_, __) => const SizedBox(width: 7),
                      itemBuilder: (_, i) => InkWell(
                        onTap: () => setState(() => angle = i),
                        child: Container(
                          width: 53,
                          alignment: Alignment.center,
                          decoration: BoxDecoration(
                            color: i == angle
                                ? const Color(0xFFECFDF5)
                                : const Color(0xFF26354B),
                            borderRadius: BorderRadius.circular(8),
                            border: Border.all(
                              color: _captured(angles[i].code)
                                  ? emerald
                                  : Colors.transparent,
                            ),
                          ),
                          child: Column(
                            mainAxisAlignment: MainAxisAlignment.center,
                            children: [
                              if (_passed(angles[i].code))
                                const Icon(
                                  Icons.check,
                                  color: emerald,
                                  size: 13,
                                )
                              else if (_captured(angles[i].code))
                                const Icon(
                                  Icons.warning_amber,
                                  color: warning,
                                  size: 13,
                                ),
                              Text(
                                angles[i].label,
                                style: TextStyle(
                                  color: i == angle
                                      ? emeraldDark
                                      : Colors.white,
                                  fontSize: 10,
                                  fontWeight: FontWeight.w700,
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(height: 14),
                ],
                if (pendingPhoto != null)
                  Row(
                    children: [
                      Expanded(
                        child: OutlinedButton.icon(
                          onPressed: uploading ? null : _discardPendingPhoto,
                          icon: const Icon(Icons.refresh),
                          label: const Text('重拍'),
                          style: OutlinedButton.styleFrom(
                            foregroundColor: Colors.white,
                            side: const BorderSide(color: Colors.white54),
                            minimumSize: const Size.fromHeight(50),
                          ),
                        ),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        flex: 2,
                        child: FilledButton.icon(
                          onPressed: uploading ? null : _confirmPendingPhoto,
                          icon: uploading
                              ? const SizedBox(
                                  width: 18,
                                  height: 18,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color: Colors.white,
                                  ),
                                )
                              : const Icon(Icons.check),
                          label: Text(
                            uploading
                                ? '正在入库…'
                                : isFast
                                ? '确认并入库'
                                : '确认使用',
                          ),
                          style: FilledButton.styleFrom(
                            minimumSize: const Size.fromHeight(50),
                          ),
                        ),
                      ),
                    ],
                  )
                else
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceAround,
                    children: [
                      _roundAction(
                        Icons.photo_library_outlined,
                        '导入照片',
                        _pickFromGallery,
                      ),
                      Semantics(
                        button: true,
                        label: '拍摄${currentAngle.label}照片',
                        enabled: canCapture,
                        child: GestureDetector(
                          onTap: canCapture ? _takePicture : null,
                          child: Container(
                            width: 70,
                            height: 70,
                            padding: const EdgeInsets.all(5),
                            decoration: BoxDecoration(
                              shape: BoxShape.circle,
                              border: Border.all(color: Colors.white, width: 3),
                            ),
                            child: Container(
                              decoration: BoxDecoration(
                                color: canCapture
                                    ? Colors.white
                                    : Colors.white38,
                                shape: BoxShape.circle,
                              ),
                            ),
                          ),
                        ),
                      ),
                      if (isFast)
                        const SizedBox(width: 48)
                      else
                        _roundAction(
                          recording ? Icons.stop : Icons.mic_none,
                          '${seconds ~/ 60}:${(seconds % 60).toString().padLeft(2, '0')}',
                          toggleRecord,
                        ),
                    ],
                  ),
                const SizedBox(height: 13),
                if (uploading) const LinearProgressIndicator(),
                if (transcript.isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: Text(
                      transcript,
                      style: const TextStyle(color: Colors.white, fontSize: 10),
                    ),
                  ),
                if (error.isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: Text(
                      error,
                      style: const TextStyle(
                        color: Color(0xFFFCA5A5),
                        fontSize: 11,
                      ),
                    ),
                  ),
                if (message.isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: Text(
                      message,
                      style: const TextStyle(
                        color: Color(0xFF6EE7B7),
                        fontSize: 10,
                      ),
                    ),
                  ),
                if (isFast)
                  Text(
                    pendingPhoto == null
                        ? '拍摄后会冻结预览，确认照片即可入库'
                        : '确认后只保存主图和产品记录，AI 在后台继续处理',
                    style: TextStyle(color: Color(0xFFCBD5E1), fontSize: 10),
                  )
                else
                  SizedBox(
                    width: double.infinity,
                    child: FilledButton(
                      onPressed: uploading
                          ? null
                          : () async {
                              await showraState.getNextQuestion();
                              if (context.mounted) {
                                Navigator.pushNamed(context, AppRoutes.confirm);
                              }
                            },
                      child: Text(
                        completedAngles == angles.length
                            ? '全部角度已通过，确认信息'
                            : '继续确认（$completedAngles / ${angles.length}）',
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ],
      ),
    ),
  );
  Widget _roundAction(IconData icon, String label, VoidCallback tap) => InkWell(
    onTap: tap,
    borderRadius: BorderRadius.circular(30),
    child: Column(
      children: [
        Container(
          width: 48,
          height: 48,
          alignment: Alignment.center,
          decoration: const BoxDecoration(
            color: Color(0xFF26354B),
            shape: BoxShape.circle,
          ),
          child: Icon(icon, color: Colors.white),
        ),
        const SizedBox(height: 4),
        Text(
          label,
          style: const TextStyle(color: Color(0xFFCBD5E1), fontSize: 10),
        ),
      ],
    ),
  );
}

class ConfirmationScreen extends StatefulWidget {
  const ConfirmationScreen({super.key});
  @override
  State<ConfirmationScreen> createState() => _ConfirmationScreenState();
}

class _ConfirmationScreenState extends State<ConfirmationScreen> {
  final answer = TextEditingController();
  bool busy = false, loading = true;
  String error = '';

  List<Map<String, dynamic>> get answers => List<Map<String, dynamic>>.from(
    showraState.currentSession?['answers'] ?? const [],
  );

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  Future<void> _load() async {
    try {
      await showraState.refreshSession();
      final status = showraState.currentSession?['status']?.toString();
      if (!{
        'PROCESSING',
        'REVIEW_READY',
        'COMPLETED',
        'FAILED',
      }.contains(status)) {
        await showraState.getNextQuestion();
      }
    } catch (e) {
      error = e.toString();
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  @override
  void dispose() {
    answer.dispose();
    super.dispose();
  }

  Future<void> proceed({bool unknown = false}) async {
    setState(() => busy = true);
    try {
      final resumingFromNeedsInput =
          showraState.currentSession?['status']?.toString() == 'NEEDS_INPUT';
      if (showraState.nextQuestion != null) {
        if (!unknown && answer.text.trim().isEmpty) {
          throw ApiException('请填写答案，或选择“暂时未知”');
        }
        await showraState.answerQuestion(answer.text, unknown: unknown);
        answer.clear();
        if (resumingFromNeedsInput &&
            showraState.currentSession?['status']?.toString() == 'PROCESSING') {
          if (mounted) finishCaptureFlow(context);
          return;
        }
        if (showraState.nextQuestion != null) {
          if (mounted) setState(() {});
          return;
        }
      }
      await showraState.finalize();
      if (mounted) finishCaptureFlow(context);
    } catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      leading: IconButton(
        onPressed: () => Navigator.pop(context),
        icon: const Icon(Icons.arrow_back),
      ),
      title: const Text('确认产品信息'),
    ),
    body: ShowraMotionSwitcher(
      child: loading
          ? const Center(
              key: ValueKey('confirmation-loading'),
              child: CircularProgressIndicator(),
            )
          : SafeArea(
              key: const ValueKey('confirmation-content'),
              child: Column(
                children: [
                  Expanded(
                    child: ListView(
                      padding: const EdgeInsets.fromLTRB(18, 6, 18, 18),
                      children: [
                        const CaptureProgress(current: 2),
                        const SizedBox(height: 22),
                        const PageIntro(
                          eyebrow: '信息确认',
                          title: '确认现场补充的信息',
                          description:
                              '这里展示已经保存到采集会话的回答。提交后，AI 会结合照片和这些信息生成产品草稿。',
                        ),
                        const SizedBox(height: 16),
                        SurfaceCard(
                          color: const Color(0xFFFFF7ED),
                          borderColor: const Color(0xFFFED7AA),
                          child: Row(
                            children: [
                              const Icon(
                                Icons.warning_amber_rounded,
                                color: warning,
                              ),
                              const SizedBox(width: 10),
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text(
                                      showraState.nextQuestion == null
                                          ? '信息已准备完成'
                                          : '还有 1 项需要确认',
                                      style: const TextStyle(
                                        fontWeight: FontWeight.w700,
                                        fontSize: 12,
                                      ),
                                    ),
                                    const Text(
                                      '所有修改都会立即保存到采集会话',
                                      style: TextStyle(
                                        color: warning,
                                        fontSize: 9,
                                      ),
                                    ),
                                  ],
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(height: 18),
                        SectionTitle('已保存回答（${answers.length}）'),
                        const SizedBox(height: 8),
                        if (answers.isEmpty)
                          const SurfaceCard(
                            color: Color(0xFFF8FAFC),
                            child: Text(
                              '尚未保存回答。请完成下方问题后再提交处理。',
                              style: TextStyle(color: muted, fontSize: 11),
                            ),
                          )
                        else
                          ...answers.map(
                            (item) => TweenAnimationBuilder<double>(
                              key: ValueKey(
                                item['id'] ??
                                    item['question_key'] ??
                                    item['question_text'],
                              ),
                              duration: showraMotionDuration(
                                context,
                                ShowraMotion.standard,
                              ),
                              curve: ShowraMotion.enterCurve,
                              tween: Tween(begin: 0, end: 1),
                              builder: (context, value, child) => Opacity(
                                opacity: value,
                                child: Transform.translate(
                                  offset: Offset(0, 8 * (1 - value)),
                                  child: child,
                                ),
                              ),
                              child: Padding(
                                padding: const EdgeInsets.only(bottom: 8),
                                child: _answerCard(item),
                              ),
                            ),
                          ),
                        const SizedBox(height: 14),
                        const SectionTitle('系统追问'),
                        const SizedBox(height: 8),
                        SurfaceCard(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                children: [
                                  const Icon(
                                    Icons.auto_awesome,
                                    color: emerald,
                                    size: 18,
                                  ),
                                  const SizedBox(width: 8),
                                  Expanded(
                                    child: Text(
                                      (showraState.nextQuestion?['question_text'] ??
                                              '产品关键信息已采集完成')
                                          .toString(),
                                      style: const TextStyle(
                                        fontWeight: FontWeight.w700,
                                        fontSize: 12,
                                      ),
                                    ),
                                  ),
                                  StatusChip(
                                    showraState.nextQuestion == null
                                        ? '已完成'
                                        : '待回答',
                                    tone: showraState.nextQuestion == null
                                        ? emerald
                                        : warning,
                                  ),
                                ],
                              ),
                              if (showraState.nextQuestion != null) ...[
                                const SizedBox(height: 11),
                                TextField(
                                  controller: answer,
                                  maxLines: 3,
                                  textInputAction: TextInputAction.done,
                                  decoration: const InputDecoration(
                                    hintText: '输入现场确认的信息…',
                                  ),
                                ),
                                const SizedBox(height: 8),
                                TextButton(
                                  onPressed: busy
                                      ? null
                                      : () => proceed(unknown: true),
                                  child: const Text('暂时未知'),
                                ),
                              ],
                            ],
                          ),
                        ),
                      ],
                    ),
                  ),
                  Container(
                    padding: const EdgeInsets.fromLTRB(18, 10, 18, 16),
                    decoration: const BoxDecoration(
                      color: Colors.white,
                      border: Border(top: BorderSide(color: border)),
                    ),
                    child: Row(
                      children: [
                        Expanded(
                          child: OutlinedButton(
                            onPressed: () => Navigator.pop(context),
                            child: const Text('返回补拍'),
                          ),
                        ),
                        const SizedBox(width: 9),
                        Expanded(
                          flex: 2,
                          child: FilledButton(
                            onPressed: busy
                                ? null
                                : () {
                                    proceed();
                                  },
                            child: Text(
                              busy
                                  ? '提交中…'
                                  : showraState.nextQuestion != null
                                  ? '保存回答并继续'
                                  : '确认并提交处理',
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                  AnimatedSize(
                    duration: showraMotionDuration(
                      context,
                      ShowraMotion.standard,
                    ),
                    curve: ShowraMotion.enterCurve,
                    child: error.isEmpty
                        ? const SizedBox.shrink()
                        : Padding(
                            key: const ValueKey('confirmation-error'),
                            padding: const EdgeInsets.all(8),
                            child: Text(
                              error,
                              style: const TextStyle(
                                color: Colors.red,
                                fontSize: 10,
                              ),
                            ),
                          ),
                  ),
                ],
              ),
            ),
    ),
  );

  Widget _answerCard(Map<String, dynamic> item) {
    final unknown = item['marked_unknown'] == true;
    return SurfaceCard(
      borderColor: unknown ? const Color(0xFFFED7AA) : border,
      padding: const EdgeInsets.all(13),
      child: Row(
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  (item['question_text'] ?? item['question_key']).toString(),
                  style: const TextStyle(color: muted, fontSize: 9),
                ),
                const SizedBox(height: 4),
                Text(
                  unknown ? '暂时未知' : (item['answer_text'] ?? '').toString(),
                  style: const TextStyle(
                    fontWeight: FontWeight.w700,
                    fontSize: 12,
                  ),
                ),
              ],
            ),
          ),
          IconButton(
            onPressed: () => _showSource(item),
            icon: const Icon(Icons.link, size: 17, color: muted),
            tooltip: '查看来源',
          ),
          StatusChip(unknown ? '未知' : '已保存', tone: unknown ? warning : emerald),
          IconButton(
            onPressed: busy ? null : () => _editAnswer(item),
            icon: const Icon(Icons.edit_outlined, size: 17, color: slate),
            tooltip: '编辑',
          ),
        ],
      ),
    );
  }

  void _showSource(Map<String, dynamic> item) => showModalBottomSheet(
    context: context,
    showDragHandle: true,
    builder: (context) => Padding(
      padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('现场回答来源', style: Theme.of(context).textTheme.titleLarge),
          const SizedBox(height: 12),
          SurfaceCard(
            color: surfaceDark,
            borderColor: surfaceDark,
            child: Row(
              children: [
                const Icon(Icons.person_outline, color: Color(0xFF6EE7B7)),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    item['marked_unknown'] == true
                        ? '采集人员将此项标记为暂时未知'
                        : '“${item['answer_text'] ?? ''}”',
                    style: const TextStyle(color: Colors.white, fontSize: 11),
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 12),
          Text(
            '来源：现场人工回答 · 保存于 ${item['updated_at'] ?? item['created_at'] ?? '当前会话'}',
            style: const TextStyle(color: muted, fontSize: 10),
          ),
        ],
      ),
    ),
  );

  void _editAnswer(Map<String, dynamic> item) {
    final controller = TextEditingController(
      text: item['marked_unknown'] == true
          ? ''
          : (item['answer_text'] ?? '').toString(),
    );
    showDialog(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('修改现场回答'),
        content: TextField(
          controller: controller,
          autofocus: true,
          maxLines: 3,
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () async {
              if (controller.text.trim().isEmpty) return;
              Navigator.pop(context);
              setState(() => busy = true);
              try {
                await showraState.updateAnswer(item, controller.text.trim());
              } catch (e) {
                error = e.toString();
              } finally {
                if (mounted) setState(() => busy = false);
              }
            },
            child: const Text('保存'),
          ),
        ],
      ),
    );
  }
}

class ProcessingScreen extends StatefulWidget {
  const ProcessingScreen({super.key});
  @override
  State<ProcessingScreen> createState() => _ProcessingScreenState();
}

class _ProcessingScreenState extends State<ProcessingScreen> {
  Timer? poller;
  String status = 'QUEUED', error = '';
  bool creatingNext = false;

  bool get isFast => showraState.currentSession?['profile'] == 'FAST';
  bool get terminal =>
      {'SUCCEEDED', 'FAILED_FINAL', 'CANCELED'}.contains(status);
  bool get failed => status.startsWith('FAILED');

  void _goHome() {
    switchPrimaryDestination(context, AppRoutes.home);
  }

  Future<void> _startNextFastIntake() async {
    setState(() {
      creatingNext = true;
      error = '';
    });
    try {
      await showraState.createSession('FAST');
      if (!mounted) return;
      startFromHome(context, AppRoutes.capture);
    } catch (e) {
      if (mounted) {
        setState(() {
          creatingNext = false;
          error = e.toString();
        });
      }
    }
  }

  double get progress => switch (status) {
    'QUEUED' => .35,
    'RUNNING' => .7,
    'SUCCEEDED' => 1,
    'FAILED_RETRYABLE' => .7,
    'FAILED_FINAL' || 'CANCELED' => 1,
    _ => .15,
  };
  String get statusLabel => isFast
      ? switch (status) {
          'QUEUED' => '后台补全已排队',
          'RUNNING' => '后台补全中',
          'SUCCEEDED' => '后台识别已完成',
          'FAILED_RETRYABLE' => '后台自动重试',
          'FAILED_FINAL' => '可稍后补充信息',
          'CANCELED' => '后台任务已取消',
          _ => status,
        }
      : switch (status) {
          'QUEUED' => '任务已提交',
          'RUNNING' => 'AI 正在分析素材',
          'SUCCEEDED' => '产品草稿已生成',
          'FAILED_RETRYABLE' => '等待自动重试',
          'FAILED_FINAL' => '处理失败，需要人工检查',
          'CANCELED' => '任务已取消',
          _ => status,
        };

  @override
  void initState() {
    super.initState();
    status = (showraState.currentJob?['status'] ?? 'QUEUED').toString();
    if (showraState.currentJobId == null) {
      WidgetsBinding.instance.addPostFrameCallback((_) async {
        await showraState.refreshSession();
        if (!mounted) return;
        setState(() {
          status = (showraState.currentJob?['status'] ?? 'QUEUED').toString();
        });
        await _poll();
      });
    } else {
      _poll();
    }
    poller = Timer.periodic(const Duration(seconds: 2), (_) => _poll());
  }

  Future<void> _poll() async {
    try {
      final job = await showraState.pollJob();
      if (!mounted || job == null) return;
      setState(() {
        status = job['status'].toString();
        error = (job['last_error_code'] ?? '').toString();
      });
      if (terminal) {
        poller?.cancel();
      }
    } catch (e) {
      if (mounted) setState(() => error = e.toString());
    }
  }

  @override
  void dispose() {
    poller?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final productName =
        showraState.currentProduct?['name']?['value']?.toString() ?? '产品采集处理';
    final stages = [
      ['原始素材已上传', Icons.cloud_done_outlined],
      ['处理任务已创建', Icons.task_alt_outlined],
      ['AI 按准星中心识别主体', Icons.center_focus_strong_outlined],
      ['产品草稿待审核', Icons.fact_check_outlined],
    ];
    final activeStage = status == 'SUCCEEDED'
        ? 4
        : status == 'RUNNING' || status.startsWith('FAILED')
        ? 3
        : 2;
    return Scaffold(
      appBar: AppBar(
        leading: IconButton(
          tooltip: '返回',
          onPressed: () => backOrHome(context),
          icon: const Icon(Icons.arrow_back),
        ),
        title: const Brand(),
        actions: [
          TextButton(
            onPressed: isFast || terminal ? _goHome : null,
            child: Text(
              isFast
                  ? '返回首页'
                  : status == 'SUCCEEDED'
                  ? '完成'
                  : '处理中',
            ),
          ),
        ],
      ),
      body: SafeArea(
        top: false,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(18, 10, 18, 24),
          children: [
            const CaptureProgress(current: 3),
            const SizedBox(height: 25),
            Center(
              child: isFast
                  ? Container(
                      width: 112,
                      height: 112,
                      decoration: const BoxDecoration(
                        color: Color(0xFFECFDF5),
                        shape: BoxShape.circle,
                      ),
                      child: const Icon(
                        Icons.inventory_2_outlined,
                        color: emerald,
                        size: 48,
                      ),
                    )
                  : Stack(
                      alignment: Alignment.center,
                      children: [
                        SizedBox(
                          width: 112,
                          height: 112,
                          child: CircularProgressIndicator(
                            value: progress,
                            strokeWidth: 8,
                            backgroundColor: border,
                            color: failed ? Colors.red : emerald,
                          ),
                        ),
                        Column(
                          children: [
                            Text(
                              '${(progress * 100).round()}%',
                              style: const TextStyle(
                                fontSize: 24,
                                fontWeight: FontWeight.w800,
                              ),
                            ),
                            Text(
                              statusLabel,
                              style: const TextStyle(
                                color: muted,
                                fontSize: 10,
                              ),
                            ),
                          ],
                        ),
                      ],
                    ),
            ),
            const SizedBox(height: 19),
            Text(
              isFast
                  ? '产品已入库'
                  : status == 'SUCCEEDED'
                  ? '产品草稿已经生成'
                  : '正在整理产品事实',
              textAlign: TextAlign.center,
              style: Theme.of(context).textTheme.headlineMedium,
            ),
            const SizedBox(height: 7),
            Text(
              isFast
                  ? '主图和产品记录已经保存。AI 将在后台补全信息和图片，你现在就可以继续录入下一个产品。'
                  : status == 'SUCCEEDED'
                  ? '照片与现场回答已经转换为可审核的产品数据。'
                  : '你可以返回首页，稍后从当前会话继续查看真实任务状态。',
              textAlign: TextAlign.center,
              style: TextStyle(color: muted, fontSize: 11),
            ),
            const SizedBox(height: 24),
            SurfaceCard(
              child: Row(
                children: [
                  const _ProcessingThumbnail(),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          isFast && productName == '产品采集处理'
                              ? '待补充名称的产品'
                              : productName,
                          style: TextStyle(fontWeight: FontWeight.w700),
                        ),
                        Text(
                          '${showraState.currentSession?['profile'] ?? 'FAST'} · ${showraState.currentJobId?.substring(0, 8) ?? '任务待创建'}',
                          style: const TextStyle(color: muted, fontSize: 9),
                        ),
                      ],
                    ),
                  ),
                  StatusChip(statusLabel, tone: failed ? Colors.red : emerald),
                ],
              ),
            ),
            const SizedBox(height: 16),
            if (error.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(bottom: 10),
                child: Text(
                  error,
                  style: const TextStyle(color: Colors.red, fontSize: 10),
                ),
              ),
            if (isFast)
              SurfaceCard(
                color: const Color(0xFFECFDF5),
                borderColor: const Color(0xFFA7F3D0),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Row(
                      children: [
                        Icon(Icons.auto_awesome_outlined, color: emeraldDark),
                        SizedBox(width: 9),
                        Expanded(
                          child: Text(
                            'AI 后台自动补全',
                            style: TextStyle(fontWeight: FontWeight.w700),
                          ),
                        ),
                        StatusChip('无需等待', tone: emerald),
                      ],
                    ),
                    const SizedBox(height: 12),
                    const Text(
                      '识别产品信息 · 生成白底图 · 生成场景图',
                      style: TextStyle(color: emeraldDark, fontSize: 11),
                    ),
                    const SizedBox(height: 8),
                    const Row(
                      children: [
                        Icon(
                          Icons.center_focus_strong_outlined,
                          color: emeraldDark,
                          size: 17,
                        ),
                        SizedBox(width: 7),
                        Expanded(
                          child: Text(
                            '主体指示：以拍摄时的十字准星中心为准',
                            style: TextStyle(color: emeraldDark, fontSize: 10),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 8),
                    Text(
                      statusLabel,
                      style: const TextStyle(color: slate, fontSize: 10),
                    ),
                  ],
                ),
              )
            else
              SurfaceCard(
                padding: EdgeInsets.zero,
                child: Column(
                  children: stages
                      .asMap()
                      .entries
                      .map(
                        (e) => Container(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 14,
                            vertical: 13,
                          ),
                          decoration: BoxDecoration(
                            border: Border(
                              bottom: BorderSide(
                                color: e.key == stages.length - 1
                                    ? Colors.transparent
                                    : border,
                              ),
                            ),
                          ),
                          child: Row(
                            children: [
                              Container(
                                width: 36,
                                height: 36,
                                alignment: Alignment.center,
                                decoration: BoxDecoration(
                                  color: e.key < activeStage
                                      ? const Color(0xFFECFDF5)
                                      : const Color(0xFFF1F5F9),
                                  borderRadius: BorderRadius.circular(9),
                                ),
                                child: Icon(
                                  e.value[1] as IconData,
                                  color: e.key < activeStage ? emerald : muted,
                                  size: 18,
                                ),
                              ),
                              const SizedBox(width: 11),
                              Expanded(
                                child: Text(
                                  e.value[0] as String,
                                  style: const TextStyle(
                                    fontWeight: FontWeight.w600,
                                    fontSize: 11,
                                  ),
                                ),
                              ),
                              e.key < activeStage
                                  ? const Icon(
                                      Icons.check_circle,
                                      color: emerald,
                                      size: 18,
                                    )
                                  : e.key == activeStage && !terminal
                                  ? const SizedBox(
                                      width: 18,
                                      height: 18,
                                      child: CircularProgressIndicator(
                                        strokeWidth: 2,
                                      ),
                                    )
                                  : Text(
                                      failed && e.key == activeStage - 1
                                          ? '失败'
                                          : '等待中',
                                      style: TextStyle(
                                        color: failed ? Colors.red : muted,
                                        fontSize: 9,
                                      ),
                                    ),
                            ],
                          ),
                        ),
                      )
                      .toList(),
                ),
              ),
            const SizedBox(height: 16),
            SurfaceCard(
              color: const Color(0xFFF1F5F9),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Icon(Icons.info_outline, color: slate, size: 19),
                  const SizedBox(width: 9),
                  Expanded(
                    child: Text(
                      isFast
                          ? '入库不会因后台任务失败而撤销；缺失信息和素材都可以稍后补充。'
                          : '原始素材已安全保存。即使任务失败，也可以随时重试或交给后台人工处理。',
                      style: const TextStyle(
                        color: slate,
                        fontSize: 10,
                        height: 1.5,
                      ),
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 16),
            if (isFast) ...[
              FilledButton.icon(
                onPressed: creatingNext ? null : _startNextFastIntake,
                icon: const Icon(Icons.add_a_photo_outlined),
                label: Text(creatingNext ? '正在创建…' : '继续录入下一个产品'),
              ),
              const SizedBox(height: 10),
            ],
            OutlinedButton(
              onPressed: () => Navigator.pushNamed(context, AppRoutes.session),
              child: const Text('查看会话详情'),
            ),
          ],
        ),
      ),
    );
  }
}

class _ProcessingThumbnail extends StatelessWidget {
  const _ProcessingThumbnail();

  @override
  Widget build(BuildContext context) {
    final media = List<Map<String, dynamic>>.from(
      showraState.currentSession?['media'] ?? const [],
    );
    if (media.isEmpty) return const ProductSketch(compact: true);
    final item = media.firstWhere(
      (value) => value['media_type'] == 'IMAGE',
      orElse: () => media.first,
    );
    if (item['media_type'] != 'IMAGE') {
      return const ProductSketch(compact: true);
    }
    return ClipRRect(
      borderRadius: BorderRadius.circular(9),
      child: Image.network(
        showraState.captureMediaUrl(item['id'].toString()),
        headers: showraState.mediaHeaders,
        width: 70,
        height: 70,
        fit: BoxFit.cover,
        errorBuilder: (_, __, ___) => const ProductSketch(compact: true),
      ),
    );
  }
}

class SessionDetailScreen extends StatefulWidget {
  const SessionDetailScreen({super.key});
  @override
  State<SessionDetailScreen> createState() => _SessionDetailScreenState();
}

class _SessionDetailScreenState extends State<SessionDetailScreen> {
  bool loading = true;
  String error = '';

  Map<String, dynamic> get session => showraState.currentSession ?? const {};
  List<Map<String, dynamic>> get media =>
      List<Map<String, dynamic>>.from(session['media'] ?? const []);
  List<Map<String, dynamic>> get answers =>
      List<Map<String, dynamic>>.from(session['answers'] ?? const []);
  Map<String, dynamic>? get job => showraState.currentJob;
  Map<String, dynamic>? get product => showraState.currentProduct;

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

  String get productName => product?['name']?['value']?.toString() ?? '产品采集会话';
  String get sessionStatus => (session['status'] ?? 'DRAFT').toString();
  int get uploaded =>
      media.where((item) => item['upload_completed'] == true).length;
  int get unknownAnswers =>
      answers.where((item) => item['marked_unknown'] == true).length;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      leading: IconButton(
        tooltip: '返回',
        onPressed: () => backOrHome(context),
        icon: const Icon(Icons.arrow_back),
      ),
      title: const Text('采集会话详情'),
      actions: [IconButton(onPressed: _load, icon: const Icon(Icons.refresh))],
    ),
    body: loading
        ? const Center(child: CircularProgressIndicator())
        : SafeArea(
            top: false,
            child: ListView(
              padding: const EdgeInsets.fromLTRB(18, 8, 18, 24),
              children: [
                SurfaceCard(
                  child: Row(
                    children: [
                      const _ProcessingThumbnail(),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              productName,
                              style: TextStyle(
                                fontSize: 15,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                            Text(
                              '${session['profile'] ?? 'FAST'} · 会话 ${showraState.currentSessionId?.substring(0, 8) ?? '未选择'}',
                              style: const TextStyle(color: muted, fontSize: 9),
                            ),
                            const SizedBox(height: 7),
                            StatusChip(sessionStatus),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 18),
                const SectionTitle('会话状态'),
                const SizedBox(height: 8),
                SurfaceCard(
                  child: Column(
                    children: [
                      _status(
                        '素材上传',
                        '$uploaded / ${media.length} 个文件',
                        Icons.cloud_done_outlined,
                        uploaded == media.length && media.isNotEmpty
                            ? emerald
                            : warning,
                      ),
                      const Divider(height: 20),
                      _status(
                        '信息确认',
                        '${answers.length} 项已保存 · $unknownAnswers 项未知',
                        Icons.fact_check_outlined,
                        answers.isNotEmpty ? emerald : muted,
                      ),
                      const Divider(height: 20),
                      _status(
                        'AI 处理',
                        job == null
                            ? '尚未提交处理'
                            : '${job!['status']} · 尝试 ${job!['attempt']}/${job!['max_attempts']}',
                        Icons.auto_awesome_outlined,
                        job?['status'] == 'SUCCEEDED' ? emerald : warning,
                      ),
                      const Divider(height: 20),
                      _status(
                        '产品草稿',
                        product == null
                            ? '尚未生成'
                            : '${product!['status']} · ${(product!['attributes'] as List?)?.length ?? 0} 项属性',
                        Icons.admin_panel_settings_outlined,
                        product != null ? emerald : muted,
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 18),
                const SectionTitle('原始素材'),
                const SizedBox(height: 8),
                if (media.isEmpty)
                  const SurfaceCard(
                    color: Color(0xFFF8FAFC),
                    child: Text('当前会话还没有素材。', style: TextStyle(color: muted)),
                  )
                else
                  GridView.builder(
                    shrinkWrap: true,
                    physics: const NeverScrollableScrollPhysics(),
                    gridDelegate:
                        const SliverGridDelegateWithFixedCrossAxisCount(
                          crossAxisCount: 3,
                          crossAxisSpacing: 8,
                          mainAxisSpacing: 8,
                        ),
                    itemCount: media.length,
                    itemBuilder: (_, index) => _mediaTile(media[index]),
                  ),
                const SizedBox(height: 18),
                SectionTitle(sessionStatus == 'FAILED' ? '处理异常' : '下一步'),
                const SizedBox(height: 8),
                SurfaceCard(
                  color: sessionStatus == 'FAILED'
                      ? const Color(0xFFFFF7ED)
                      : const Color(0xFFF0FDF4),
                  borderColor: sessionStatus == 'FAILED'
                      ? const Color(0xFFFED7AA)
                      : const Color(0xFFA7F3D0),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Icon(
                            sessionStatus == 'FAILED'
                                ? Icons.warning_amber_rounded
                                : Icons.check_circle_outline,
                            color: sessionStatus == 'FAILED'
                                ? warning
                                : emerald,
                            size: 19,
                          ),
                          const SizedBox(width: 8),
                          Expanded(
                            child: Text(
                              sessionStatus == 'FAILED'
                                  ? 'AI 处理未完成'
                                  : product != null
                                  ? '产品草稿已生成，可以进入后台审核'
                                  : job != null
                                  ? '处理任务状态：${job!['status']}'
                                  : '素材和现场信息会随会话保存',
                              style: const TextStyle(
                                fontSize: 11,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                          ),
                          StatusChip(
                            sessionStatus,
                            tone: sessionStatus == 'FAILED' ? warning : emerald,
                          ),
                        ],
                      ),
                      const SizedBox(height: 8),
                      Text(
                        sessionStatus == 'FAILED'
                            ? '错误代码：${job?['last_error_code'] ?? '未知错误'}'
                            : '当前共有 ${media.length} 个素材、${answers.length} 项现场回答。',
                        style: TextStyle(color: muted, fontSize: 10),
                      ),
                      const SizedBox(height: 12),
                      SizedBox(
                        width: double.infinity,
                        child: FilledButton.icon(
                          onPressed:
                              continuationRouteForSessionStatus(
                                    sessionStatus,
                                  ) ==
                                  null
                              ? null
                              : () => Navigator.pushNamed(
                                  context,
                                  continuationRouteForSessionStatus(
                                    sessionStatus,
                                  )!,
                                ),
                          icon: Icon(switch (sessionStatus) {
                            'PROCESSING' => Icons.auto_awesome_outlined,
                            'NEEDS_INPUT' => Icons.edit_note_outlined,
                            _ => Icons.add_a_photo_outlined,
                          }),
                          label: Text(switch (sessionStatus) {
                            'PROCESSING' => '查看处理进度',
                            'NEEDS_INPUT' => '补充缺失信息',
                            _ => '继续采集',
                          }),
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 12),
                OutlinedButton.icon(
                  onPressed:
                      {
                        'DRAFT',
                        'CAPTURING',
                        'UPLOADING',
                      }.contains(sessionStatus)
                      ? () => Navigator.pushNamed(context, AppRoutes.confirm)
                      : null,
                  icon: const Icon(Icons.edit_note_outlined),
                  label: Text(product == null ? '补充现场信息' : '产品事实请在管理后台审核'),
                ),
                if (error.isNotEmpty) ...[
                  const SizedBox(height: 12),
                  Text(
                    error,
                    style: const TextStyle(color: Colors.red, fontSize: 10),
                  ),
                ],
              ],
            ),
          ),
  );

  Widget _mediaTile(Map<String, dynamic> item) {
    final metadata = Map<String, dynamic>.from(item['metadata'] ?? const {});
    final feedback = Map<String, dynamic>.from(
      metadata['quality_feedback'] ?? const {},
    );
    final angle = (metadata['capture_angle'] ?? item['media_type']).toString();
    final passed =
        feedback['retake'] != true && item['upload_completed'] == true;
    return ClipRRect(
      borderRadius: BorderRadius.circular(9),
      child: Stack(
        fit: StackFit.expand,
        children: [
          if (item['media_type'] == 'IMAGE')
            Image.network(
              showraState.captureMediaUrl(item['id'].toString()),
              headers: showraState.mediaHeaders,
              fit: BoxFit.cover,
              errorBuilder: (_, __, ___) => const ColoredBox(
                color: Color(0xFFDCE9E5),
                child: Icon(Icons.broken_image_outlined, color: muted),
              ),
            )
          else
            const ColoredBox(
              color: surfaceDark,
              child: Icon(Icons.graphic_eq, color: Color(0xFF6EE7B7)),
            ),
          Positioned(
            left: 5,
            right: 5,
            bottom: 5,
            child: DecoratedBox(
              decoration: BoxDecoration(
                color: Colors.black.withValues(alpha: .65),
                borderRadius: BorderRadius.circular(5),
              ),
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 4),
                child: Text(
                  '$angle · ${passed ? '已通过' : '需检查'}',
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(color: Colors.white, fontSize: 8),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  static Widget _status(
    String title,
    String detail,
    IconData icon,
    Color color,
  ) => Row(
    children: [
      Container(
        width: 38,
        height: 38,
        alignment: Alignment.center,
        decoration: BoxDecoration(
          color: color.withValues(alpha: .1),
          borderRadius: BorderRadius.circular(9),
        ),
        child: Icon(icon, color: color, size: 19),
      ),
      const SizedBox(width: 10),
      Expanded(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              title,
              style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 11),
            ),
            Text(detail, style: const TextStyle(color: muted, fontSize: 9)),
          ],
        ),
      ),
      Icon(
        color == emerald ? Icons.check_circle : Icons.chevron_right,
        color: color,
        size: 18,
      ),
    ],
  );
}
