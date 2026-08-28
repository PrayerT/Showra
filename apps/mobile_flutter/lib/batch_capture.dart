import 'dart:async';
import 'dart:math' as math;
import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:audioplayers/audioplayers.dart';
import 'package:camera/camera.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:image/image.dart' as image_lib;
import 'package:image_picker/image_picker.dart';
import 'package:record/record.dart';

import 'capture_audio.dart';
import 'navigation.dart';
import 'showra_api.dart';
import 'theme.dart';

const _panel = Color(0xFF111C32);
const _groupColors = <Color>[
  Color(0xFF10B981),
  Color(0xFF3B82F6),
  Color(0xFFF59E0B),
  Color(0xFF8B5CF6),
  Color(0xFFEC4899),
  Color(0xFF06B6D4),
  Color(0xFFEF4444),
  Color(0xFF84CC16),
];

Uint8List _encodeCameraFrame(Map<String, Object?> payload) {
  final width = payload['width']! as int;
  final height = payload['height']! as int;
  final format = payload['format']! as String;
  final planes = (payload['planes']! as List).cast<Map<String, Object?>>();
  image_lib.Image image;
  if (format == 'bgra8888') {
    final bytes = planes.first['bytes']! as Uint8List;
    image = image_lib.Image.fromBytes(
      width: width,
      height: height,
      bytes: bytes.buffer,
      bytesOffset: bytes.offsetInBytes,
      rowStride: planes.first['bytesPerRow']! as int,
      order: image_lib.ChannelOrder.bgra,
    );
  } else {
    if (planes.length < 3) {
      throw StateError('Unsupported camera frame format: $format');
    }
    final yPlane = planes[0];
    final uPlane = planes[1];
    final vPlane = planes[2];
    final yBytes = yPlane['bytes']! as Uint8List;
    final uBytes = uPlane['bytes']! as Uint8List;
    final vBytes = vPlane['bytes']! as Uint8List;
    final yRowStride = yPlane['bytesPerRow']! as int;
    final uvRowStride = uPlane['bytesPerRow']! as int;
    final uvPixelStride = uPlane['bytesPerPixel']! as int;
    image = image_lib.Image(width: width, height: height);
    for (var y = 0; y < height; y++) {
      final yRow = y * yRowStride;
      final uvRow = (y >> 1) * uvRowStride;
      for (var x = 0; x < width; x++) {
        final uvIndex = uvRow + (x >> 1) * uvPixelStride;
        final luminance = yBytes[yRow + x].toDouble();
        final u = uBytes[uvIndex].toDouble() - 128;
        final v = vBytes[uvIndex].toDouble() - 128;
        final red = (luminance + 1.402 * v).round().clamp(0, 255);
        final green = (luminance - 0.344136 * u - 0.714136 * v).round().clamp(
          0,
          255,
        );
        final blue = (luminance + 1.772 * u).round().clamp(0, 255);
        image.setPixelRgb(x, y, red, green, blue);
      }
    }
  }
  if (math.max(image.width, image.height) > 1280) {
    image = image_lib.copyResize(
      image,
      width: image.width >= image.height ? 1280 : null,
      height: image.height > image.width ? 1280 : null,
      interpolation: image_lib.Interpolation.linear,
    );
  }
  return image_lib.encodeJpg(image, quality: 78);
}

class BatchBox {
  BatchBox({
    required this.objectId,
    required this.hintLabel,
    required this.groupId,
    required this.left,
    required this.top,
    required this.right,
    required this.bottom,
    required this.confidence,
    this.exactMatchStatus = 'NOT_REQUESTED',
  });

  factory BatchBox.fromJson(Map<String, dynamic> json) {
    final box = Map<String, dynamic>.from(json['box'] as Map);
    return BatchBox(
      objectId: json['object_id'].toString(),
      hintLabel: json['hint_label']?.toString() ?? '待确认产品',
      groupId: json['group_id'].toString(),
      left: (box['left'] as num).toDouble(),
      top: (box['top'] as num).toDouble(),
      right: (box['right'] as num).toDouble(),
      bottom: (box['bottom'] as num).toDouble(),
      confidence: (json['group_confidence'] as num? ?? 0).toDouble(),
      exactMatchStatus:
          json['exact_match_status']?.toString() ?? 'NOT_REQUESTED',
    );
  }

  final String objectId;
  final String hintLabel;
  String groupId;
  final double left;
  final double top;
  final double right;
  final double bottom;
  double confidence;
  String exactMatchStatus;
}

class BatchGroupBounds {
  const BatchGroupBounds(this.left, this.top, this.right, this.bottom);
  final double left;
  final double top;
  final double right;
  final double bottom;
}

BatchGroupBounds groupBounds(Iterable<BatchBox> members) {
  final items = members.toList();
  return BatchGroupBounds(
    items.map((item) => item.left).reduce(math.min),
    items.map((item) => item.top).reduce(math.min),
    items.map((item) => item.right).reduce(math.max),
    items.map((item) => item.bottom).reduce(math.max),
  );
}

class BatchCaptureScreen extends StatefulWidget {
  const BatchCaptureScreen({super.key});

  @override
  State<BatchCaptureScreen> createState() => _BatchCaptureScreenState();
}

class _BatchCaptureScreenState extends State<BatchCaptureScreen>
    with WidgetsBindingObserver {
  final picker = ImagePicker();
  final recorder = AudioRecorder();
  final player = AudioPlayer();
  CameraController? camera;
  List<CameraDescription> cameras = [];
  int cameraIndex = 0;
  XFile? photo;
  Uint8List? photoBytes;
  Size imageSize = const Size(1, 1);
  final List<BatchBox> boxes = [];
  final Map<String, Uint8List> audioBytes = {};
  final Map<String, int> audioSeconds = {};
  final Map<String, String> groupSessions = {};
  final Set<String> completedGroups = {};
  bool autoMerge = true;
  bool cameraLoading = true;
  bool liveScanning = false;
  bool flashEnabled = false;
  bool recognizing = false;
  bool grouping = false;
  bool submitting = false;
  bool mergeMode = false;
  bool recording = false;
  bool playing = false;
  int currentRecordSeconds = 0;
  int groupingRevision = 0;
  String? selectedGroup;
  String? selectedObject;
  String? recordingGroup;
  String error = '';
  String groupingNotice = '';
  String cameraError = '';
  Timer? recordTimer;
  Timer? webLiveFrameTimer;
  StreamSubscription<void>? playerComplete;
  StreamSubscription<Uint8List>? audioSubscription;
  final BytesBuilder recordedAudio = BytesBuilder(copy: false);
  int liveRevision = 0;
  int consecutiveEmptyLiveResults = 0;
  DateTime? lastLiveFrameAt;
  late final String? initialSessionId;

  List<String> get groupIds =>
      boxes.map((item) => item.groupId).toSet().toList()..sort();

  List<BatchBox> membersOf(String groupId) =>
      boxes.where((item) => item.groupId == groupId).toList();

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    initialSessionId = showraState.currentSessionId;
    playerComplete = player.onPlayerComplete.listen((_) {
      if (mounted) setState(() => playing = false);
    });
    WidgetsBinding.instance.addPostFrameCallback((_) => _initializeCamera());
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    recordTimer?.cancel();
    webLiveFrameTimer?.cancel();
    playerComplete?.cancel();
    audioSubscription?.cancel();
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
      webLiveFrameTimer?.cancel();
      webLiveFrameTimer = null;
      liveRevision++;
      liveScanning = false;
      camera = null;
      unawaited(current.dispose());
    } else if (state == AppLifecycleState.resumed && photo == null) {
      unawaited(_initializeCamera(preferred: current.description));
    }
  }

  Future<void> _initializeCamera({CameraDescription? preferred}) async {
    if (!mounted || photo != null) return;
    liveRevision++;
    setState(() {
      cameraLoading = true;
      cameraError = '';
      liveScanning = false;
    });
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
        imageFormatGroup: defaultTargetPlatform == TargetPlatform.iOS
            ? ImageFormatGroup.bgra8888
            : ImageFormatGroup.yuv420,
      );
      camera = controller;
      await previous?.dispose();
      await controller.initialize();
      if (!mounted || photo != null) {
        await controller.dispose();
        return;
      }
      setState(() {
        cameraLoading = false;
        flashEnabled = false;
      });
      await _startLiveScanning();
    } on CameraException catch (exception) {
      if (!mounted) return;
      setState(() {
        cameraLoading = false;
        cameraError = exception.code.contains('Denied')
            ? '请在系统设置中允许 Showra 使用相机'
            : '无法启动实时相机：${exception.description ?? exception.code}';
      });
    } catch (exception) {
      if (!mounted) return;
      setState(() {
        cameraLoading = false;
        cameraError = '无法启动实时相机：$exception';
      });
    }
  }

  Future<void> _startLiveScanning() async {
    final controller = camera;
    if (controller == null || !controller.value.isInitialized) {
      return;
    }
    lastLiveFrameAt = null;
    consecutiveEmptyLiveResults = 0;
    if (kIsWeb) {
      webLiveFrameTimer?.cancel();
      webLiveFrameTimer = Timer.periodic(const Duration(milliseconds: 1100), (
        _,
      ) {
        if (!liveScanning && photo == null) {
          unawaited(_scanWebLiveFrame());
        }
      });
      unawaited(_scanWebLiveFrame());
      return;
    }
    if (controller.value.isStreamingImages) return;
    await controller.startImageStream((frame) {
      final now = DateTime.now();
      if (photo != null ||
          liveScanning ||
          (lastLiveFrameAt != null &&
              now.difference(lastLiveFrameAt!) <
                  const Duration(milliseconds: 900))) {
        return;
      }
      lastLiveFrameAt = now;
      unawaited(_scanLiveFrame(frame));
    });
  }

  Future<void> _scanWebLiveFrame() async {
    final controller = camera;
    if (!kIsWeb ||
        photo != null ||
        liveScanning ||
        controller == null ||
        !controller.value.isInitialized ||
        controller.value.isTakingPicture) {
      return;
    }
    final revision = liveRevision;
    liveScanning = true;
    try {
      // camera_web currently has no startImageStream implementation, but its
      // supported takePicture path snapshots the active browser MediaStream.
      // Sampling that preview keeps the Web flow live without sending a full
      // video stream or introducing a second camera lifecycle.
      final frame = await controller.takePicture();
      final bytes = await frame.readAsBytes();
      final size = await _decodeImageSize(bytes);
      final result = await showraState.localizeBatchPhoto(
        XFile.fromData(
          bytes,
          name: 'showra-web-live-${DateTime.now().microsecondsSinceEpoch}.jpg',
          mimeType: 'image/jpeg',
        ),
        autoMerge: false,
      );
      if (!mounted || photo != null || revision != liveRevision) return;
      _applyLiveLocalizationResult(result, size: size);
    } catch (exception) {
      if (!mounted || photo != null || revision != liveRevision) return;
      debugPrint('Silent Web live localization skipped: $exception');
    } finally {
      liveScanning = false;
      lastLiveFrameAt = DateTime.now();
    }
  }

  Future<void> _scanLiveFrame(CameraImage cameraFrame) async {
    final controller = camera;
    if (photo != null ||
        liveScanning ||
        controller == null ||
        !controller.value.isInitialized) {
      return;
    }
    final revision = liveRevision;
    // This is a background transport flag, not a user-visible capture state.
    // Updating the widget tree for every frame made the camera controls pulse
    // between enabled and disabled while recognition was running.
    liveScanning = true;
    try {
      final bytes = await compute(_encodeCameraFrame, {
        'width': cameraFrame.width,
        'height': cameraFrame.height,
        'format': cameraFrame.format.group.name,
        'planes': [
          for (final plane in cameraFrame.planes)
            <String, Object?>{
              'bytes': Uint8List.fromList(plane.bytes),
              'bytesPerRow': plane.bytesPerRow,
              'bytesPerPixel': plane.bytesPerPixel ?? 1,
            },
        ],
      });
      final frameName =
          'showra-live-${DateTime.now().microsecondsSinceEpoch}.jpg';
      final frame = XFile.fromData(
        bytes,
        mimeType: 'image/jpeg',
        // On dart:io, XFile.fromData ignores `name`; its name is derived from
        // `path`. A non-empty path is required so multipart sends a file part.
        path: frameName,
      );
      final size = Size(
        cameraFrame.width.toDouble(),
        cameraFrame.height.toDouble(),
      );
      final result = await showraState.localizeBatchPhoto(
        frame,
        autoMerge: false,
      );
      if (!mounted || photo != null || revision != liveRevision) return;
      _applyLiveLocalizationResult(result, size: size);
    } catch (exception) {
      if (!mounted || photo != null || revision != liveRevision) return;
      // Live-frame failures are silent by design. A later frame retries, while
      // the preview and all controls remain stable and usable.
      debugPrint('Silent live localization skipped: $exception');
    } finally {
      liveScanning = false;
      lastLiveFrameAt = DateTime.now();
    }
  }

  void _applyLiveLocalizationResult(
    Map<String, dynamic> result, {
    required Size size,
  }) {
    final detected = List<Map<String, dynamic>>.from(
      result['objects'] ?? const [],
    );
    final nextBoxes = detected.map(BatchBox.fromJson).toList();
    if (nextBoxes.isEmpty) {
      consecutiveEmptyLiveResults++;
      // One blurred or transitional frame must not make every overlay
      // disappear. Clear only after two consecutive empty model results.
      if (boxes.isNotEmpty && consecutiveEmptyLiveResults < 2) return;
    } else {
      consecutiveEmptyLiveResults = 0;
    }
    final selectedId = selectedObject;
    setState(() {
      imageSize = size;
      boxes
        ..clear()
        ..addAll(nextBoxes);
      final selected = boxes.where((item) => item.objectId == selectedId);
      final active = selected.isNotEmpty
          ? selected.first
          : boxes.isEmpty
          ? null
          : boxes.first;
      selectedObject = active?.objectId;
      selectedGroup = active?.groupId;
      error = '';
    });
  }

  Future<Size> _decodeImageSize(Uint8List bytes) async {
    final codec = await ui.instantiateImageCodec(bytes);
    final frame = await codec.getNextFrame();
    final size = Size(
      frame.image.width.toDouble(),
      frame.image.height.toDouble(),
    );
    frame.image.dispose();
    codec.dispose();
    return size;
  }

  Future<void> _pickPhoto() async {
    await _stopLiveScanning();
    final file = await picker.pickImage(
      source: ImageSource.gallery,
      imageQuality: 92,
    );
    if (file == null) {
      if (camera?.value.isInitialized == true) {
        await _startLiveScanning();
      }
      return;
    }
    await _freezePhoto(file, keepLiveBoxes: false);
  }

  Future<void> _takePicture() async {
    final controller = camera;
    if (controller == null ||
        !controller.value.isInitialized ||
        controller.value.isTakingPicture) {
      return;
    }
    try {
      await _stopLiveScanning();
      final file = await controller.takePicture();
      await _freezePhoto(file, keepLiveBoxes: !kIsWeb);
    } on CameraException catch (exception) {
      if (!mounted) return;
      setState(() {
        error = '拍摄失败：${exception.description ?? exception.code}';
      });
      await _startLiveScanning();
    }
  }

  Future<void> _stopLiveScanning() async {
    webLiveFrameTimer?.cancel();
    webLiveFrameTimer = null;
    liveRevision++;
    liveScanning = false;
    final controller = camera;
    if (controller?.value.isStreamingImages == true) {
      await controller!.stopImageStream();
    }
  }

  Future<void> _freezePhoto(XFile file, {required bool keepLiveBoxes}) async {
    liveRevision++;
    final bytes = await file.readAsBytes();
    final decodedSize = await _decodeImageSize(bytes);
    if (!mounted) return;
    final revision = ++groupingRevision;
    setState(() {
      photo = file;
      photoBytes = bytes;
      imageSize = decodedSize;
      recognizing = true;
      grouping = false;
      liveScanning = false;
      error = '';
      groupingNotice = keepLiveBoxes ? '画面已冻结，正在按最终照片校准识别框' : '正在识别相册中的产品';
      if (!keepLiveBoxes) {
        boxes.clear();
        selectedGroup = null;
        selectedObject = null;
      }
    });
    unawaited(_refineFrozenPhoto(file, revision: revision));
  }

  Future<void> _refineFrozenPhoto(XFile file, {required int revision}) async {
    try {
      final result = await showraState.localizeBatchPhoto(
        file,
        autoMerge: autoMerge,
      );
      final detected = List<Map<String, dynamic>>.from(
        result['objects'] ?? const [],
      );
      final warnings = List<String>.from(result['warnings'] ?? const []);
      if (!mounted || revision != groupingRevision) return;
      final shouldGroup =
          result['strict_grouping_available'] == true && detected.length > 1;
      setState(() {
        boxes
          ..clear()
          ..addAll(detected.map(BatchBox.fromJson));
        if (boxes.isNotEmpty) {
          selectedGroup = boxes.first.groupId;
          selectedObject = boxes.first.objectId;
        }
        if (warnings.isNotEmpty) error = warnings.join('；');
        recognizing = false;
        grouping = shouldGroup;
        groupingNotice = shouldGroup ? '识别框已校准，正在严格核对同款' : '识别框已按最终照片校准';
      });
      if (shouldGroup) {
        unawaited(
          _applyExactGrouping(
            file,
            localizationJobId: result['job_id'].toString(),
            revision: revision,
          ),
        );
      }
    } catch (exception) {
      if (mounted && revision == groupingRevision) {
        setState(() {
          error = exception.toString();
          recognizing = false;
        });
      }
    }
  }

  Future<void> _applyExactGrouping(
    XFile file, {
    required String localizationJobId,
    required int revision,
  }) async {
    try {
      final result = await showraState.groupExactBatchPhoto(
        file,
        localizationJobId: localizationJobId,
      );
      if (!mounted || revision != groupingRevision) return;
      final updates = <String, Map<String, dynamic>>{
        for (final item in List<Map<String, dynamic>>.from(
          result['objects'] ?? const [],
        ))
          item['object_id'].toString(): item,
      };
      final selectedId = selectedObject;
      final warnings = List<String>.from(result['warnings'] ?? const []);
      setState(() {
        for (final box in boxes) {
          final update = updates[box.objectId];
          if (update == null) continue;
          box.groupId = update['group_id'].toString();
          box.confidence = (update['group_confidence'] as num? ?? 0).toDouble();
          box.exactMatchStatus =
              update['exact_match_status']?.toString() ?? 'SEPARATE';
        }
        if (selectedId != null) {
          final selected = boxes.where((item) => item.objectId == selectedId);
          if (selected.isNotEmpty) selectedGroup = selected.first.groupId;
        }
        grouping = false;
        groupingNotice = result['auto_merge_applied'] == true
            ? '同款核对完成：仅完全一致的产品已合并同色'
            : '同款核对完成：未发现可安全自动合并的产品';
        if (warnings.isNotEmpty) error = warnings.join('；');
      });
    } catch (_) {
      if (!mounted || revision != groupingRevision) return;
      setState(() {
        grouping = false;
        groupingNotice = '同款核对未完成，已安全保持每件产品独立';
      });
    }
  }

  void _invalidateAutomaticGrouping() {
    if (!recognizing && !grouping) return;
    groupingRevision++;
    recognizing = false;
    grouping = false;
    groupingNotice = '已采用你的手工操作，后台核对结果不会覆盖';
  }

  Future<void> _retake() async {
    if (recording) await _stopRecording(cancel: true);
    await player.stop();
    groupingRevision++;
    setState(() {
      photo = null;
      photoBytes = null;
      boxes.clear();
      audioBytes.clear();
      audioSeconds.clear();
      groupSessions.clear();
      completedGroups.clear();
      selectedGroup = null;
      selectedObject = null;
      mergeMode = false;
      grouping = false;
      liveScanning = false;
      playing = false;
      error = '';
      groupingNotice = '';
    });
    if (camera?.value.isInitialized == true) {
      unawaited(_startLiveScanning());
    } else {
      unawaited(_initializeCamera());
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
      if (!mounted) return;
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('当前摄像头不支持补光灯')));
    }
  }

  Future<void> _switchCamera() async {
    if (cameras.length < 2 || cameraLoading) return;
    await _stopLiveScanning();
    await _initializeCamera(
      preferred: cameras[(cameraIndex + 1) % cameras.length],
    );
  }

  void _selectBox(BatchBox box) {
    if (recording) return;
    if (completedGroups.contains(box.groupId)) return;
    if (mergeMode && selectedGroup != null && selectedGroup != box.groupId) {
      _mergeIntoSelected(box.groupId);
      return;
    }
    HapticFeedback.selectionClick();
    unawaited(player.stop());
    setState(() {
      playing = false;
      selectedGroup = box.groupId;
      selectedObject = box.objectId;
    });
  }

  void _mergeIntoSelected(String sourceGroup) {
    final target = selectedGroup!;
    if (audioBytes[target] != null && audioBytes[sourceGroup] != null) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('两组都有语音，请先删除其中一条再合并。')));
      return;
    }
    _invalidateAutomaticGrouping();
    if (audioBytes[target] == null && audioBytes[sourceGroup] != null) {
      audioBytes[target] = audioBytes[sourceGroup]!;
      audioSeconds[target] = audioSeconds[sourceGroup] ?? 0;
    }
    audioBytes.remove(sourceGroup);
    audioSeconds.remove(sourceGroup);
    for (final box in boxes.where((item) => item.groupId == sourceGroup)) {
      box.groupId = target;
    }
    HapticFeedback.mediumImpact();
    setState(() {
      mergeMode = false;
      selectedObject = membersOf(target).first.objectId;
    });
  }

  String _nextGroupId() {
    var index = 0;
    while (true) {
      final id = String.fromCharCode('A'.codeUnitAt(0) + index);
      if (!groupIds.contains(id)) return id;
      index++;
    }
  }

  void _splitSelectedGroup() {
    final group = selectedGroup;
    if (group == null) return;
    final members = membersOf(group);
    if (members.length < 2) return;
    _invalidateAutomaticGrouping();
    for (final box in members.skip(1)) {
      box.groupId = _nextGroupId();
    }
    setState(() => selectedObject = members.first.objectId);
  }

  void _deleteSelectedBox() {
    final objectId = selectedObject;
    if (objectId == null) return;
    _invalidateAutomaticGrouping();
    final removed = boxes.firstWhere((item) => item.objectId == objectId);
    final oldGroup = removed.groupId;
    final removedAudio = audioBytes[oldGroup];
    final removedAudioSeconds = audioSeconds[oldGroup];
    setState(() {
      boxes.remove(removed);
      if (membersOf(oldGroup).isEmpty) {
        audioBytes.remove(oldGroup);
        audioSeconds.remove(oldGroup);
      }
      if (boxes.isEmpty) {
        selectedGroup = null;
        selectedObject = null;
      } else {
        final replacement = boxes.first;
        selectedGroup = replacement.groupId;
        selectedObject = replacement.objectId;
      }
    });
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: const Text('已删除这个识别框'),
        action: SnackBarAction(
          label: '撤销',
          onPressed: () => setState(() {
            boxes.add(removed);
            if (removedAudio != null) audioBytes[oldGroup] = removedAudio;
            if (removedAudioSeconds != null) {
              audioSeconds[oldGroup] = removedAudioSeconds;
            }
            selectedGroup = removed.groupId;
            selectedObject = removed.objectId;
          }),
        ),
      ),
    );
  }

  Future<void> _toggleRecording() async {
    if (recording) {
      await _stopRecording();
      return;
    }
    final group = selectedGroup;
    if (group == null || completedGroups.contains(group)) return;
    if (!await recorder.hasPermission()) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('请允许麦克风权限后重试')));
      }
      return;
    }
    _invalidateAutomaticGrouping();
    recordedAudio.clear();
    final stream = await recorder.startStream(
      const RecordConfig(
        encoder: AudioEncoder.pcm16bits,
        sampleRate: 16000,
        numChannels: 1,
      ),
    );
    audioSubscription = stream.listen(recordedAudio.add);
    setState(() {
      recording = true;
      recordingGroup = group;
      currentRecordSeconds = 0;
    });
    recordTimer = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted) setState(() => currentRecordSeconds++);
    });
  }

  Future<void> _stopRecording({bool cancel = false}) async {
    recordTimer?.cancel();
    await recorder.stop();
    await audioSubscription?.cancel();
    audioSubscription = null;
    final group = recordingGroup;
    if (!cancel && recordedAudio.length > 0 && group != null) {
      audioBytes[group] = pcm16ToWav(
        recordedAudio.takeBytes(),
        sampleRate: 16000,
      );
      audioSeconds[group] = currentRecordSeconds;
    } else {
      recordedAudio.clear();
    }
    if (mounted) {
      setState(() {
        recording = false;
        recordingGroup = null;
        currentRecordSeconds = 0;
      });
    }
  }

  Future<void> _togglePlayback() async {
    final bytes = audioBytes[selectedGroup];
    if (bytes == null) return;
    if (playing) {
      await player.pause();
    } else {
      await player.play(BytesSource(bytes));
    }
    setState(() => playing = !playing);
  }

  Future<void> _submit() async {
    final currentPhoto = photo;
    if (currentPhoto == null || boxes.isEmpty || submitting) return;
    setState(() {
      submitting = true;
      error = '';
    });
    final failed = <String>[];
    for (var index = 0; index < groupIds.length; index++) {
      final group = groupIds[index];
      if (completedGroups.contains(group)) continue;
      try {
        var sessionId = groupSessions[group];
        sessionId ??= index == 0 && initialSessionId != null
            ? initialSessionId!
            : await showraState.createDetachedSession('FAST');
        groupSessions[group] = sessionId;
        final bounds = groupBounds(membersOf(group));
        final audio = audioBytes[group];
        await showraState.submitBatchGroup(
          sessionId: sessionId,
          photo: currentPhoto,
          audio: audio == null
              ? null
              : XFile.fromData(
                  audio,
                  name: '产品$group-现场语音.wav',
                  mimeType: 'audio/wav',
                ),
          left: bounds.left,
          top: bounds.top,
          right: bounds.right,
          bottom: bounds.bottom,
        );
        completedGroups.add(group);
        if (mounted) setState(() {});
      } catch (_) {
        failed.add(group);
      }
    }
    if (!mounted) return;
    setState(() {
      submitting = false;
      if (failed.isNotEmpty) error = '${failed.join('、')} 组入库失败，已成功的组不会重复提交。';
    });
    if (failed.isEmpty) {
      showraState.setBatchCapture(false);
      switchPrimaryDestination(context, AppRoutes.home);
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('已提交 ${completedGroups.length} 组产品，资料将在后台完善')),
      );
    }
  }

  @override
  Widget build(BuildContext context) => AnnotatedRegion<SystemUiOverlayStyle>(
    value: SystemUiOverlayStyle.light,
    child: Scaffold(
      backgroundColor: _panel,
      body: SafeArea(child: photo == null ? _capturePage() : _reviewPage()),
    ),
  );

  Widget _capturePage() => Column(
    children: [
      _header(
        '实时批量识别',
        onBack: () {
          showraState.setBatchCapture(false);
          Navigator.pop(context);
        },
      ),
      Expanded(child: _liveCameraStage()),
      _liveCameraControls(),
    ],
  );

  Widget _liveCameraStage() => LayoutBuilder(
    builder: (context, constraints) => Stack(
      fit: StackFit.expand,
      children: [
        RepaintBoundary(
          child: ColoredBox(
            color: const Color(0xFF07101F),
            child: cameraLoading
                ? const Center(
                    child: CircularProgressIndicator(color: Colors.white),
                  )
                : camera?.value.isInitialized == true
                ? _coverCameraPreview(camera!)
                : _cameraUnavailable(),
          ),
        ),
        if (camera?.value.isInitialized == true && boxes.isNotEmpty)
          ..._positionedBoxes(
            constraints.biggest,
            sourceSize: imageSize,
            fit: BoxFit.cover,
          ),
        Positioned(
          top: 14,
          left: 14,
          right: 14,
          child: Center(child: _liveStatusPill()),
        ),
        if (boxes.isEmpty && !cameraLoading)
          const IgnorePointer(
            child: Center(
              child: Icon(
                Icons.center_focus_strong,
                color: Colors.white54,
                size: 52,
              ),
            ),
          ),
      ],
    ),
  );

  Widget _coverCameraPreview(CameraController controller) => LayoutBuilder(
    builder: (context, constraints) {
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

  Widget _liveStatusPill() {
    final text = boxes.isEmpty ? '把产品完整放入画面' : '已框出 ${boxes.length} 件 · 对准后按快门';
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
      decoration: BoxDecoration(
        color: const Color(0xFF07101F).withValues(alpha: .86),
        borderRadius: BorderRadius.circular(22),
        border: Border.all(color: Colors.white24),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          const Icon(
            Icons.center_focus_strong,
            color: Color(0xFF6EE7B7),
            size: 17,
          ),
          const SizedBox(width: 8),
          Flexible(
            child: Text(
              text,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(
                color: Colors.white,
                fontSize: 12,
                fontWeight: FontWeight.w700,
              ),
            ),
          ),
        ],
      ),
    );
  }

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
            cameraError.isEmpty ? '正在准备实时相机' : cameraError,
            textAlign: TextAlign.center,
            style: const TextStyle(color: Colors.white, height: 1.5),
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

  Widget _liveCameraControls() => Container(
    padding: const EdgeInsets.fromLTRB(18, 8, 18, 14),
    decoration: const BoxDecoration(
      color: _panel,
      border: Border(top: BorderSide(color: Colors.white12)),
    ),
    child: Column(
      children: [
        SizedBox(
          height: 44,
          child: Material(
            color: Colors.transparent,
            child: SwitchListTile.adaptive(
              value: autoMerge,
              onChanged: (value) => setState(() => autoMerge = value),
              contentPadding: EdgeInsets.zero,
              activeThumbColor: emerald,
              title: const Text(
                '拍摄后严格合并完全同款',
                style: TextStyle(
                  color: Colors.white,
                  fontSize: 13,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
          ),
        ),
        const SizedBox(height: 8),
        Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            _roundCameraAction(
              icon: Icons.photo_library_outlined,
              tooltip: '从相册导入',
              onPressed: _pickPhoto,
            ),
            Semantics(
              button: true,
              label: '冻结当前画面',
              child: GestureDetector(
                onTap: cameraLoading ? null : _takePicture,
                child: AnimatedOpacity(
                  duration: const Duration(milliseconds: 180),
                  opacity: cameraLoading ? .38 : 1,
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
            ),
            cameras.length > 1
                ? _roundCameraAction(
                    icon: Icons.cameraswitch_outlined,
                    tooltip: '切换摄像头',
                    onPressed: _switchCamera,
                  )
                : _roundCameraAction(
                    icon: flashEnabled ? Icons.flash_on : Icons.flash_off,
                    tooltip: flashEnabled ? '关闭补光灯' : '开启补光灯',
                    onPressed: kIsWeb ? null : _toggleFlash,
                  ),
          ],
        ),
        const SizedBox(height: 7),
        Text(
          kIsWeb ? '网页版约每秒采样识别一次；按下快门后冻结并精确分组' : '识别框会直接显示并持续更新；按下快门后冻结当前画面',
          style: const TextStyle(color: Color(0xFF94A3B8), fontSize: 11),
        ),
        if (error.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 5),
            child: Text(
              error,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(color: Color(0xFFFCA5A5), fontSize: 10),
            ),
          ),
      ],
    ),
  );

  Widget _roundCameraAction({
    required IconData icon,
    required String tooltip,
    required VoidCallback? onPressed,
  }) => IconButton.filledTonal(
    tooltip: tooltip,
    onPressed: onPressed,
    icon: Icon(icon),
    style: IconButton.styleFrom(
      foregroundColor: Colors.white,
      backgroundColor: const Color(0xFF1E293B),
      minimumSize: const Size(48, 48),
    ),
  );

  Widget _reviewPage() => Column(
    children: [
      _header(
        recognizing
            ? '正在识别产品'
            : grouping
            ? '确认分组 · 核对中'
            : '确认分组',
        onBack: recognizing ? null : _retake,
        backIcon: Icons.replay,
      ),
      Expanded(child: _boxedImage()),
      _reviewPanel(),
    ],
  );

  Widget _boxedImage() => LayoutBuilder(
    builder: (context, constraints) {
      final scale = math.min(
        constraints.maxWidth / imageSize.width,
        constraints.maxHeight / imageSize.height,
      );
      final renderedWidth = imageSize.width * scale;
      final renderedHeight = imageSize.height * scale;
      final dx = (constraints.maxWidth - renderedWidth) / 2;
      final dy = (constraints.maxHeight - renderedHeight) / 2;
      return Stack(
        fit: StackFit.expand,
        children: [
          Image.memory(photoBytes!, fit: BoxFit.contain, gaplessPlayback: true),
          for (final box in boxes)
            Positioned(
              left: dx + box.left * renderedWidth,
              top: dy + box.top * renderedHeight,
              width: (box.right - box.left) * renderedWidth,
              height: (box.bottom - box.top) * renderedHeight,
              child: _boxOverlay(box),
            ),
          if (recognizing)
            Positioned(
              top: 14,
              left: 14,
              right: 14,
              child: Center(
                child: Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 13,
                    vertical: 8,
                  ),
                  decoration: BoxDecoration(
                    color: const Color(0xFF07101F).withValues(alpha: .88),
                    borderRadius: BorderRadius.circular(20),
                  ),
                  child: const Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(
                          strokeWidth: 2,
                          color: Color(0xFF6EE7B7),
                        ),
                      ),
                      SizedBox(width: 8),
                      Text(
                        '正在按最终照片校准识别框',
                        style: TextStyle(color: Colors.white, fontSize: 11),
                      ),
                    ],
                  ),
                ),
              ),
            ),
        ],
      );
    },
  );

  List<Widget> _positionedBoxes(
    Size viewport, {
    required Size sourceSize,
    required BoxFit fit,
  }) {
    final scale = fit == BoxFit.cover
        ? math.max(
            viewport.width / sourceSize.width,
            viewport.height / sourceSize.height,
          )
        : math.min(
            viewport.width / sourceSize.width,
            viewport.height / sourceSize.height,
          );
    final renderedWidth = sourceSize.width * scale;
    final renderedHeight = sourceSize.height * scale;
    final dx = (viewport.width - renderedWidth) / 2;
    final dy = (viewport.height - renderedHeight) / 2;
    return [
      for (final box in boxes)
        Positioned(
          left: dx + box.left * renderedWidth,
          top: dy + box.top * renderedHeight,
          width: (box.right - box.left) * renderedWidth,
          height: (box.bottom - box.top) * renderedHeight,
          child: _boxOverlay(box),
        ),
    ];
  }

  Widget _boxOverlay(BatchBox box) {
    final groups = groupIds;
    final color =
        _groupColors[groups.indexOf(box.groupId) % _groupColors.length];
    final selected = box.objectId == selectedObject;
    final complete = completedGroups.contains(box.groupId);
    final hasAudio = audioBytes.containsKey(box.groupId);
    return Semantics(
      button: true,
      label: '${box.groupId}组，${box.hintLabel}',
      child: Material(
        color: Colors.transparent,
        borderRadius: BorderRadius.circular(7),
        child: InkWell(
          onTap: () => _selectBox(box),
          borderRadius: BorderRadius.circular(7),
          child: Ink(
            decoration: BoxDecoration(
              color: color.withValues(alpha: selected ? .18 : .08),
              border: Border.all(color: color, width: selected ? 4 : 2.5),
              borderRadius: BorderRadius.circular(7),
            ),
            child: Align(
              alignment: Alignment.topLeft,
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 3),
                decoration: BoxDecoration(
                  color: color,
                  borderRadius: const BorderRadius.only(
                    bottomRight: Radius.circular(6),
                  ),
                ),
                child: Text(
                  '${complete
                      ? '已提交 · '
                      : hasAudio
                      ? '有语音 · '
                      : ''}${box.groupId} · ${box.hintLabel}',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 10,
                    fontWeight: FontWeight.w800,
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _reviewPanel() {
    final group = selectedGroup;
    final members = group == null ? <BatchBox>[] : membersOf(group);
    final complete = group != null && completedGroups.contains(group);
    return Container(
      constraints: const BoxConstraints(maxHeight: 292),
      padding: const EdgeInsets.fromLTRB(14, 10, 14, 12),
      decoration: const BoxDecoration(
        color: _panel,
        border: Border(top: BorderSide(color: Colors.white12)),
      ),
      child: SingleChildScrollView(
        child: Column(
          children: [
            if (groupingNotice.isNotEmpty) ...[
              Row(
                children: [
                  if (grouping) ...[
                    const SizedBox(
                      width: 14,
                      height: 14,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        color: Color(0xFF6EE7B7),
                      ),
                    ),
                    const SizedBox(width: 8),
                  ] else
                    const Icon(
                      Icons.verified_outlined,
                      size: 16,
                      color: Color(0xFF6EE7B7),
                    ),
                  Expanded(
                    child: Text(
                      groupingNotice,
                      style: const TextStyle(
                        color: Color(0xFFCBD5E1),
                        fontSize: 11,
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 8),
            ],
            if (boxes.isEmpty && !recognizing)
              const Padding(
                padding: EdgeInsets.symmetric(vertical: 10),
                child: Text(
                  '没有可入库的识别框，请重拍或换一张照片。',
                  style: TextStyle(color: Colors.white70),
                ),
              )
            else if (group != null) ...[
              Row(
                children: [
                  CircleAvatar(
                    radius: 17,
                    backgroundColor:
                        _groupColors[groupIds.indexOf(group) %
                            _groupColors.length],
                    child: Text(
                      group,
                      style: const TextStyle(
                        color: Colors.white,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                  ),
                  const SizedBox(width: 9),
                  Expanded(
                    child: Text(
                      complete
                          ? '$group 组已提交'
                          : '$group 组 · ${members.length} 件同款候选',
                      style: const TextStyle(
                        color: Colors.white,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                  IconButton(
                    tooltip: '删除当前框',
                    onPressed: complete ? null : _deleteSelectedBox,
                    icon: const Icon(
                      Icons.delete_outline,
                      color: Color(0xFFFCA5A5),
                    ),
                  ),
                ],
              ),
              Row(
                children: [
                  Expanded(
                    child: OutlinedButton.icon(
                      onPressed: complete
                          ? null
                          : () => setState(() => mergeMode = !mergeMode),
                      icon: const Icon(Icons.call_merge, size: 17),
                      label: Text(mergeMode ? '点击另一组' : '合并分组'),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: Colors.white,
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: OutlinedButton.icon(
                      onPressed: complete || members.length < 2
                          ? null
                          : _splitSelectedGroup,
                      icon: const Icon(Icons.call_split, size: 17),
                      label: const Text('拆分同款'),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: Colors.white,
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 8),
              _audioControl(group, complete: complete),
            ],
            if (error.isNotEmpty) ...[
              const SizedBox(height: 8),
              Text(
                error,
                style: const TextStyle(color: Color(0xFFFCA5A5), fontSize: 11),
              ),
            ],
            const SizedBox(height: 9),
            SizedBox(
              width: double.infinity,
              child: FilledButton.icon(
                onPressed:
                    recognizing || grouping || boxes.isEmpty || submitting
                    ? null
                    : _submit,
                icon: submitting
                    ? const SizedBox(
                        width: 16,
                        height: 16,
                        child: CircularProgressIndicator(
                          strokeWidth: 2,
                          color: Colors.white,
                        ),
                      )
                    : const Icon(Icons.inventory_2_outlined, size: 18),
                label: Text(
                  submitting
                      ? '正在提交 ${completedGroups.length}/${groupIds.length} 组'
                      : grouping
                      ? '正在严格核对同款…'
                      : completedGroups.isEmpty
                      ? '确认并入库 ${groupIds.length} 组'
                      : '重试未完成分组',
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _audioControl(String group, {required bool complete}) {
    final bytes = audioBytes[group];
    if (bytes != null && !recording) {
      return Container(
        height: 50,
        padding: const EdgeInsets.symmetric(horizontal: 8),
        decoration: BoxDecoration(
          color: const Color(0xFF1E293B),
          borderRadius: BorderRadius.circular(10),
        ),
        child: Row(
          children: [
            const Icon(Icons.mic, color: Color(0xFF34D399)),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                '$group 组语音 · ${audioSeconds[group] ?? 0} 秒',
                style: const TextStyle(color: Colors.white70),
              ),
            ),
            IconButton(
              onPressed: _togglePlayback,
              icon: Icon(
                playing ? Icons.pause : Icons.play_arrow,
                color: Colors.white,
              ),
            ),
            IconButton(
              onPressed: complete
                  ? null
                  : () => setState(() {
                      audioBytes.remove(group);
                      audioSeconds.remove(group);
                    }),
              icon: const Icon(Icons.delete_outline, color: Color(0xFFFCA5A5)),
            ),
          ],
        ),
      );
    }
    return SizedBox(
      width: double.infinity,
      child: FilledButton.icon(
        onPressed: complete ? null : _toggleRecording,
        style: FilledButton.styleFrom(
          backgroundColor: recording ? danger : const Color(0xFF334155),
        ),
        icon: Icon(recording ? Icons.stop : Icons.mic_none),
        label: Text(
          recording ? '停止录音 · $currentRecordSeconds 秒' : '为 $group 组录入名称和型号',
        ),
      ),
    );
  }

  Widget _header(
    String title, {
    required VoidCallback? onBack,
    IconData backIcon = Icons.close,
  }) => SizedBox(
    height: 58,
    child: Padding(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
      child: Row(
        children: [
          IconButton(
            tooltip: backIcon == Icons.replay ? '重拍' : '退出',
            onPressed: onBack,
            icon: Icon(backIcon, color: Colors.white),
            style: IconButton.styleFrom(backgroundColor: Colors.white10),
          ),
          const Spacer(),
          Text(
            title,
            style: const TextStyle(
              color: Colors.white,
              fontSize: 18,
              fontWeight: FontWeight.w700,
            ),
          ),
          const Spacer(),
          const SizedBox(width: 48),
        ],
      ),
    ),
  );
}
