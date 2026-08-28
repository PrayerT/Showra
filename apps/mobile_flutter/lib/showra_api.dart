import 'dart:convert';
import 'package:connectivity_plus/connectivity_plus.dart';
import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:image_picker/image_picker.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'capture_operation_store.dart';

const apiBase = String.fromEnvironment(
  'SHOWRA_API_BASE_URL',
  defaultValue: 'http://10.0.2.2:8000/api/v1',
);

const _requestTimeout = Duration(seconds: 25);

String? validateApiConfiguration({
  String baseUrl = apiBase,
  bool web = kIsWeb,
  bool release = kReleaseMode,
}) {
  final uri = Uri.tryParse(baseUrl);
  if (uri == null ||
      !{'http', 'https'}.contains(uri.scheme) ||
      uri.host.isEmpty) {
    return 'SHOWRA_API_BASE_URL 不是有效的 API 地址。';
  }
  if (web && release && uri.scheme != 'https') {
    return '生产网页版必须通过 HTTPS 连接 Showra API。';
  }
  return null;
}

class ApiException implements Exception {
  ApiException(this.message, {this.statusCode});
  final String message;
  final int? statusCode;
  bool get isAuthenticationFailure => statusCode == 401 || statusCode == 403;
  @override
  String toString() => message;
}

class ShowraState extends ChangeNotifier {
  String? accessToken,
      refreshToken,
      organizationId,
      currentSessionId,
      currentJobId;
  String userEmail = '';
  List<Map<String, dynamic>> organizations = [],
      sessions = [],
      jobs = [],
      products = [],
      categories = [];
  Map<String, dynamic>? currentSession,
      currentJob,
      currentProduct,
      nextQuestion;
  bool ready = false, busy = false;
  bool batchCaptureEnabled = false;
  bool fastIntakeInProgress = false;
  int fastIntakePendingCount = 0;
  String fastIntakeError = '';
  Future<void>? fastIntakeTask;
  final Set<String> _processingOperationIds = {};
  String error = '';

  Future<void> initialize() async {
    final prefs = await SharedPreferences.getInstance();
    accessToken = prefs.getString('access');
    refreshToken = prefs.getString('refresh');
    organizationId = prefs.getString('organization');
    currentSessionId = prefs.getString('capture_session');
    if (accessToken != null) {
      try {
        await loadMe();
        if (organizationId != null) await loadWorkspace();
      } on ApiException catch (exception) {
        if (exception.isAuthenticationFailure) {
          await logout();
        } else {
          error = '网络暂时不可用，已保留登录状态；联网后可继续。';
        }
      } catch (_) {
        error = '网络暂时不可用，已保留登录状态；联网后可继续。';
      }
    }
    ready = true;
    notifyListeners();
  }

  Future<dynamic> request(
    String path, {
    String method = 'GET',
    Object? body,
    Map<String, String>? headers,
    bool anonymous = false,
  }) async {
    final requestHeaders = <String, String>{
      'Accept': 'application/json',
      ...?headers,
    };
    if (body != null) requestHeaders['Content-Type'] = 'application/json';
    if (!anonymous && accessToken != null) {
      requestHeaders['Authorization'] = 'Bearer $accessToken';
    }
    if (!anonymous && organizationId != null) {
      requestHeaders['X-Organization-ID'] = organizationId!;
    }
    Future<http.Response> send() async {
      final outgoing = http.Request(method, Uri.parse('$apiBase$path'));
      outgoing.headers.addAll(requestHeaders);
      outgoing.body = body == null ? '' : jsonEncode(body);
      outgoing.followRedirects = true;
      return http.Response.fromStream(
        await outgoing.send().timeout(_requestTimeout),
      );
    }

    var raw = await send();
    if (raw.statusCode == 401 && !anonymous) {
      if (await _refreshAccessToken()) {
        requestHeaders['Authorization'] = 'Bearer $accessToken';
        raw = await send();
      }
    }
    if (raw.statusCode >= 300) {
      dynamic payload;
      try {
        payload = jsonDecode(raw.body);
      } catch (_) {
        payload = {'message': 'HTTP ${raw.statusCode}'};
      }
      throw ApiException(_message(payload), statusCode: raw.statusCode);
    }
    if (raw.statusCode == 204 || raw.body.isEmpty) return null;
    return jsonDecode(raw.body);
  }

  Future<bool> _refreshAccessToken() async {
    if (refreshToken == null) return false;
    final refreshed = await http
        .post(
          Uri.parse('$apiBase/auth/refresh'),
          headers: {'Content-Type': 'application/json'},
          body: jsonEncode({'refresh': refreshToken}),
        )
        .timeout(_requestTimeout);
    if (refreshed.statusCode == 401 || refreshed.statusCode == 403) {
      return false;
    }
    if (refreshed.statusCode >= 300) {
      throw ApiException(
        '刷新登录状态失败（HTTP ${refreshed.statusCode}）',
        statusCode: refreshed.statusCode,
      );
    }
    accessToken = jsonDecode(refreshed.body)['access']?.toString();
    if (accessToken == null || accessToken!.isEmpty) return false;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('access', accessToken!);
    notifyListeners();
    return true;
  }

  String _message(dynamic value) {
    if (value is String) return value;
    if (value is List) return value.map(_message).join('；');
    if (value is Map) {
      for (final key in [
        'message',
        'detail',
        'non_field_errors',
        'status',
        'media',
        'body',
      ]) {
        if (value[key] != null) return _message(value[key]);
      }
      return value.values.map(_message).join('；');
    }
    return value.toString();
  }

  String idempotency(String prefix) =>
      '$prefix-${DateTime.now().microsecondsSinceEpoch}';

  Future<String> createRealtimeAsrTicket(String sessionId) async {
    final data = await request(
      '/capture-sessions/$sessionId/asr-ticket',
      method: 'POST',
    );
    final ticket = data['ticket']?.toString() ?? '';
    if (ticket.isEmpty) throw ApiException('实时语音凭证为空。');
    return ticket;
  }

  Future<void> login(String email, String password) async {
    busy = true;
    error = '';
    notifyListeners();
    try {
      final data = await request(
        '/auth/login',
        method: 'POST',
        body: {'email': email, 'password': password},
        anonymous: true,
      );
      accessToken = data['access'];
      refreshToken = data['refresh'];
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString('access', accessToken!);
      await prefs.setString('refresh', refreshToken!);
      await loadMe();
    } catch (e) {
      error = e.toString();
      rethrow;
    } finally {
      busy = false;
      notifyListeners();
    }
  }

  Future<void> loadMe() async {
    final data = await request('/me');
    userEmail = (data['email'] ?? '').toString();
    organizations = List<Map<String, dynamic>>.from(
      data['organizations'] ?? [],
    );
    if (organizationId != null &&
        !organizations.any((item) => item['id'] == organizationId)) {
      organizationId = null;
    }
    notifyListeners();
  }

  Future<void> selectOrganization(String id) async {
    organizationId = id;
    products = [];
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('organization', id);
    await loadWorkspace();
  }

  Future<void> loadWorkspace() async {
    if (organizationId == null) return;
    final values = await Future.wait([
      request('/capture-sessions'),
      request('/jobs'),
    ]);
    sessions = List<Map<String, dynamic>>.from(values[0]);
    jobs = List<Map<String, dynamic>>.from(values[1]);
    if (currentSessionId != null) {
      for (final item in sessions) {
        if (item['id'] == currentSessionId) {
          currentSession = item;
          _syncSessionContext(item);
          break;
        }
      }
    }
    notifyListeners();
    if (currentSession?['product_id'] != null) {
      await loadProduct(currentSession!['product_id'].toString());
    }
    await retryPendingUploads();
  }

  Future<void> logout() async {
    accessToken = refreshToken = organizationId = currentSessionId =
        currentJobId = null;
    organizations = [];
    sessions = [];
    jobs = [];
    products = [];
    currentSession = currentJob = currentProduct = nextQuestion = null;
    final prefs = await SharedPreferences.getInstance();
    for (final key in [
      'access',
      'refresh',
      'organization',
      'capture_session',
    ]) {
      await prefs.remove(key);
    }
    notifyListeners();
  }

  Future<Map<String, dynamic>> createSession(String profile) async {
    busy = true;
    error = '';
    notifyListeners();
    try {
      final data = Map<String, dynamic>.from(
        await request(
          '/capture-sessions',
          method: 'POST',
          headers: {'Idempotency-Key': idempotency('capture')},
          body: {'profile': profile},
        ),
      );
      currentSession = data;
      currentSessionId = data['id'];
      currentJob = null;
      currentJobId = null;
      currentProduct = null;
      nextQuestion = null;
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString('capture_session', currentSessionId!);
      sessions.insert(0, data);
      notifyListeners();
      return data;
    } catch (e) {
      error = e.toString();
      rethrow;
    } finally {
      busy = false;
      notifyListeners();
    }
  }

  void setBatchCapture(bool enabled) {
    batchCaptureEnabled = enabled;
    notifyListeners();
  }

  Future<String> createDetachedSession(String profile) async {
    final data = Map<String, dynamic>.from(
      await request(
        '/capture-sessions',
        method: 'POST',
        headers: {'Idempotency-Key': idempotency('capture')},
        body: {'profile': profile},
      ),
    );
    sessions.removeWhere((item) => item['id'] == data['id']);
    sessions.insert(0, data);
    notifyListeners();
    return data['id'].toString();
  }

  Future<void> refreshSession() async {
    if (currentSessionId == null) return;
    currentSession = Map<String, dynamic>.from(
      await request('/capture-sessions/$currentSessionId'),
    );
    _syncSessionContext(currentSession!);
    notifyListeners();
    if (currentSession?['product_id'] != null) {
      await loadProduct(currentSession!['product_id'].toString());
    }
  }

  Future<void> openSession(Map<String, dynamic> session) async {
    currentSession = session;
    currentSessionId = session['id'].toString();
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('capture_session', currentSessionId!);
    _syncSessionContext(session);
    notifyListeners();
    await refreshSession();
  }

  void _syncSessionContext(Map<String, dynamic> session) {
    final job = session['latest_job'];
    if (job is Map) {
      currentJob = Map<String, dynamic>.from(job);
      currentJobId = currentJob?['id']?.toString();
    }
  }

  Future<Map<String, dynamic>?> loadProduct(String? productId) async {
    if (productId == null || productId.isEmpty) return null;
    currentProduct = Map<String, dynamic>.from(
      await request('/products/$productId'),
    );
    notifyListeners();
    return currentProduct;
  }

  Future<List<Map<String, dynamic>>> loadProducts({
    String? query,
    String? status,
  }) async {
    final params = <String, String>{
      if (query != null && query.trim().isNotEmpty) 'q': query.trim(),
      if (status != null && status.trim().isNotEmpty) 'status': status.trim(),
    };
    final queryString = params.isEmpty
        ? ''
        : '?${params.entries.map((entry) => '${Uri.encodeQueryComponent(entry.key)}=${Uri.encodeQueryComponent(entry.value)}').join('&')}';
    products = List<Map<String, dynamic>>.from(
      await request('/products$queryString'),
    );
    notifyListeners();
    return products;
  }

  Future<void> openProduct(Map<String, dynamic> product) async {
    final productId = product['id']?.toString();
    if (productId == null || productId.isEmpty) return;
    final sessionId = product['capture_session_id']?.toString();
    currentSessionId = (sessionId == null || sessionId.isEmpty)
        ? null
        : sessionId;
    currentSession = null;
    currentJob = null;
    currentJobId = null;
    if (currentSessionId != null) {
      try {
        currentSession = Map<String, dynamic>.from(
          await request('/capture-sessions/$currentSessionId'),
        );
        _syncSessionContext(currentSession!);
      } catch (_) {
        currentSessionId = null;
      }
    }
    final prefs = await SharedPreferences.getInstance();
    if (currentSessionId != null) {
      await prefs.setString('capture_session', currentSessionId!);
    } else {
      await prefs.remove('capture_session');
    }
    await loadProduct(productId);
  }

  Future<List<Map<String, dynamic>>> loadCategories() async {
    final data = await request('/categories');
    categories = List<Map<String, dynamic>>.from(data ?? []);
    notifyListeners();
    return categories;
  }

  Future<Map<String, dynamic>> updateProduct(
    String productId,
    Map<String, dynamic> data,
  ) async {
    final updated = Map<String, dynamic>.from(
      await request('/products/$productId', method: 'PATCH', body: data),
    );
    currentProduct = updated;
    final index = products.indexWhere((item) => item['id'] == productId);
    if (index >= 0) products[index] = updated;
    notifyListeners();
    return updated;
  }

  Future<Map<String, dynamic>> transitionProduct(
    String productId,
    String action,
  ) async {
    final updated = Map<String, dynamic>.from(
      await request('/products/$productId/$action', method: 'POST', body: {}),
    );
    currentProduct = updated;
    final index = products.indexWhere((item) => item['id'] == productId);
    if (index >= 0) products[index] = updated;
    notifyListeners();
    return updated;
  }

  Future<void> deleteProduct(String productId) async {
    await request('/products/$productId', method: 'DELETE');
    products.removeWhere((item) => item['id'] == productId);
    if (currentProduct?['id'] == productId) currentProduct = null;
    notifyListeners();
  }

  Future<Map<String, dynamic>> uploadProductImage(
    String productId,
    XFile file,
  ) async {
    final bytes = await file.readAsBytes();
    final filename = file.name.trim().isEmpty ? 'product-image.jpg' : file.name;
    Future<http.Response> send() async {
      final outgoing = http.MultipartRequest(
        'POST',
        Uri.parse('$apiBase/products/$productId/assets/upload'),
      );
      outgoing.headers.addAll(mediaHeaders);
      outgoing.files.add(
        http.MultipartFile.fromBytes('image', bytes, filename: filename),
      );
      return http.Response.fromStream(
        await outgoing.send().timeout(const Duration(seconds: 60)),
      );
    }

    var response = await send();
    if (response.statusCode == 401 && await _refreshAccessToken()) {
      response = await send();
    }
    if (response.statusCode >= 300) {
      dynamic payload;
      try {
        payload = jsonDecode(response.body);
      } catch (_) {
        payload = {'message': 'HTTP ${response.statusCode}'};
      }
      throw ApiException(_message(payload), statusCode: response.statusCode);
    }
    final asset = Map<String, dynamic>.from(jsonDecode(response.body));
    await loadProduct(productId);
    notifyListeners();
    return asset;
  }

  Future<Map<String, dynamic>> managedInventoryStatus() async =>
      Map<String, dynamic>.from(await request('/managed-inventory/status'));

  Future<Map<String, dynamic>> enableManagedInventory() async =>
      Map<String, dynamic>.from(
        await request('/managed-inventory/enable', method: 'POST'),
      );

  Future<Map<String, dynamic>> syncManagedInventory() async =>
      Map<String, dynamic>.from(
        await request('/managed-inventory/sync', method: 'POST'),
      );

  Future<List<Map<String, dynamic>>> wmsWarehouses(String connectionId) async {
    final data = await request('/integrations/$connectionId/warehouses');
    final raw = data is Map ? data['warehouses'] : null;
    return List<Map<String, dynamic>>.from(raw ?? []);
  }

  Future<List<Map<String, dynamic>>> wmsInventorySnapshots(
    String connectionId, {
    String? variantId,
  }) async {
    final query = variantId == null || variantId.isEmpty
        ? ''
        : '?variant_id=${Uri.encodeQueryComponent(variantId)}';
    final data = await request(
      '/integrations/$connectionId/inventory-snapshots$query',
    );
    return List<Map<String, dynamic>>.from(data ?? []);
  }

  Map<String, String> get mediaHeaders => {
    if (accessToken != null) 'Authorization': 'Bearer $accessToken',
    if (organizationId != null) 'X-Organization-ID': organizationId!,
  };

  String captureMediaUrl(String mediaId, {String? sessionId}) =>
      '$apiBase/capture-sessions/${sessionId ?? currentSessionId}/media/$mediaId/content';

  String assetUrl(String assetId) => '$apiBase/assets/$assetId/content';

  Future<Uint8List> fetchAuthenticatedImage(String url) async {
    Future<http.Response> send() =>
        http.get(Uri.parse(url), headers: mediaHeaders);

    var response = await send();
    if (response.statusCode == 401 && await _refreshAccessToken()) {
      response = await send();
    }
    if (response.statusCode >= 300) {
      throw ApiException('图片加载失败（${response.statusCode}）');
    }
    return response.bodyBytes;
  }

  Future<Map<String, dynamic>> uploadMedia(
    XFile file, {
    String mediaType = 'IMAGE',
    String captureAngle = '',
    double? subjectX,
    double? subjectY,
    double? subjectLeft,
    double? subjectTop,
    double? subjectRight,
    double? subjectBottom,
  }) async {
    if (currentSessionId == null) throw ApiException('请先创建采集会话');
    return _uploadFileForSession(
      currentSessionId!,
      file,
      mediaType: mediaType,
      captureAngle: captureAngle,
      subjectX: subjectX,
      subjectY: subjectY,
      subjectLeft: subjectLeft,
      subjectTop: subjectTop,
      subjectRight: subjectRight,
      subjectBottom: subjectBottom,
    );
  }

  Future<Map<String, dynamic>> uploadFileForSession(
    String sessionId,
    XFile file, {
    String mediaType = 'IMAGE',
    String captureAngle = '',
    double? subjectLeft,
    double? subjectTop,
    double? subjectRight,
    double? subjectBottom,
  }) => _uploadFileForSession(
    sessionId,
    file,
    mediaType: mediaType,
    captureAngle: captureAngle,
    subjectLeft: subjectLeft,
    subjectTop: subjectTop,
    subjectRight: subjectRight,
    subjectBottom: subjectBottom,
  );

  Future<Map<String, dynamic>> _uploadFileForSession(
    String sessionId,
    XFile file, {
    String mediaType = 'IMAGE',
    String captureAngle = '',
    double? subjectX,
    double? subjectY,
    double? subjectLeft,
    double? subjectTop,
    double? subjectRight,
    double? subjectBottom,
  }) async {
    final bytes = await file.readAsBytes();
    final mime =
        file.mimeType ??
        (mediaType == 'IMAGE'
            ? 'image/jpeg'
            : mediaType == 'VIDEO'
            ? 'video/mp4'
            : 'audio/wav');
    final uploadId = idempotency('pending-media');
    final task = <String, Object?>{
      'session_id': sessionId,
      'name': file.name,
      'mime': mime,
      'type': mediaType,
      'angle': captureAngle,
      'subject_x': subjectX,
      'subject_y': subjectY,
      'subject_left': subjectLeft,
      'subject_top': subjectTop,
      'subject_right': subjectRight,
      'subject_bottom': subjectBottom,
      'presign_idempotency_key': '$uploadId-presign',
      'complete_idempotency_key': '$uploadId-complete',
    };
    try {
      return await _upload(bytes, task);
    } catch (e) {
      final organization = organizationId;
      if (organization != null) {
        await captureOperationStore.putPendingMedia(
          id: uploadId,
          organizationId: organization,
          bytes: bytes,
          task: task,
        );
      }
      rethrow;
    } finally {
      if (currentSessionId == sessionId) await refreshSession();
    }
  }

  Future<Map<String, dynamic>> _upload(List<int> bytes, Map task) async {
    final sessionId =
        task['session_id']?.toString() ?? currentSessionId?.toString();
    if (sessionId == null || sessionId.isEmpty) {
      throw ApiException('上传任务缺少采集会话');
    }
    final presign = await request(
      '/capture-sessions/$sessionId/media/presign',
      method: 'POST',
      headers: {
        'Idempotency-Key':
            task['presign_idempotency_key']?.toString() ?? idempotency('media'),
      },
      body: {
        'media_type': task['type'],
        if ((task['angle'] ?? '').toString().isNotEmpty)
          'capture_angle': task['angle'],
        if (task['subject_x'] != null) 'subject_x': task['subject_x'],
        if (task['subject_y'] != null) 'subject_y': task['subject_y'],
        if (task['subject_left'] != null) 'subject_left': task['subject_left'],
        if (task['subject_top'] != null) 'subject_top': task['subject_top'],
        if (task['subject_right'] != null)
          'subject_right': task['subject_right'],
        if (task['subject_bottom'] != null)
          'subject_bottom': task['subject_bottom'],
        'filename': task['name'],
        'mime_type': task['mime'],
        'checksum': sha256.convert(bytes).toString(),
      },
    );
    final upload = presign['upload'];
    final response = await http.put(
      Uri.parse(upload['upload_url']),
      headers: {'Content-Type': task['mime']},
      body: bytes,
    );
    if (response.statusCode >= 300) {
      throw ApiException('素材上传失败（${response.statusCode}）');
    }
    return Map<String, dynamic>.from(
      await request(
        '/capture-sessions/$sessionId/media/complete',
        method: 'POST',
        headers: {
          'Idempotency-Key':
              task['complete_idempotency_key']?.toString() ??
              idempotency('complete'),
        },
        body: {'media_id': presign['media_id'], 'size_bytes': bytes.length},
      ),
    );
  }

  Future<void> retryPendingUploads() async {
    final connectivity = await Connectivity().checkConnectivity();
    if (connectivity.contains(ConnectivityResult.none)) return;
    final prefs = await SharedPreferences.getInstance();
    final queue = List<Map<String, dynamic>>.from(
      jsonDecode(prefs.getString('upload_queue') ?? '[]'),
    );
    if (queue.isEmpty) {
      await _retryPendingMediaUploads();
      await _retryFastIntakeOperations();
      return;
    }
    final remaining = <Map<String, dynamic>>[];
    for (final task in queue) {
      try {
        final file = XFile(
          task['path'],
          name: task['name'],
          mimeType: task['mime'],
        );
        await _upload(await file.readAsBytes(), task);
      } catch (_) {
        remaining.add(task);
      }
    }
    await prefs.setString('upload_queue', jsonEncode(remaining));
    await _retryPendingMediaUploads();
    await _retryFastIntakeOperations();
    if (currentSessionId != null) await refreshSession();
  }

  Future<void> _retryPendingMediaUploads() async {
    final organization = organizationId;
    if (organization == null) return;
    final pending = await captureOperationStore.listPendingMedia(organization);
    for (final item in pending) {
      try {
        await _upload(CaptureOperationStore.bytes(item, 'bytes'), item);
        await captureOperationStore.deletePendingMedia(item['id'].toString());
      } catch (_) {
        // Preserve bytes and stable idempotency keys for the next retry.
      }
    }
  }

  Future<void> _retryFastIntakeOperations() async {
    final organization = organizationId;
    if (organization == null) return;
    final operations = await captureOperationStore.listForOrganization(
      organization,
    );
    for (final operation in operations) {
      final operationId = operation['id'].toString();
      if (_processingOperationIds.contains(operationId)) continue;
      fastIntakePendingCount++;
      fastIntakeInProgress = true;
      notifyListeners();
      try {
        await _processFastIntakeOperation(operation);
      } catch (exception) {
        fastIntakeError = exception.toString();
      } finally {
        fastIntakePendingCount = (fastIntakePendingCount - 1).clamp(0, 1 << 30);
        fastIntakeInProgress = fastIntakePendingCount > 0;
        notifyListeners();
      }
    }
  }

  Future<Map<String, dynamic>?> getNextQuestion() async {
    if (currentSessionId == null) return null;
    final data = Map<String, dynamic>.from(
      await request('/capture-sessions/$currentSessionId/next-question'),
    );
    nextQuestion = data['question'] == null && data['question_key'] == null
        ? null
        : data;
    notifyListeners();
    return nextQuestion;
  }

  Future<void> answerQuestion(String answer, {bool unknown = false}) async {
    if (nextQuestion == null) return;
    await request(
      '/capture-sessions/$currentSessionId/answers',
      method: 'POST',
      headers: {'Idempotency-Key': idempotency('answer')},
      body: {
        'question_key': nextQuestion!['question_key'],
        'question_text': nextQuestion!['question_text'],
        'answer_text': answer,
        'marked_unknown': unknown,
      },
    );
    await getNextQuestion();
    await refreshSession();
  }

  Future<void> updateAnswer(
    Map<String, dynamic> item,
    String answer, {
    bool unknown = false,
  }) async {
    await request(
      '/capture-sessions/$currentSessionId/answers',
      method: 'POST',
      headers: {'Idempotency-Key': idempotency('answer-edit')},
      body: {
        'question_key': item['question_key'],
        'question_text': item['question_text'],
        'answer_text': answer,
        'marked_unknown': unknown,
      },
    );
    await refreshSession();
  }

  Future<Map<String, dynamic>> finalize() async {
    final data = Map<String, dynamic>.from(
      await request(
        '/capture-sessions/$currentSessionId/finalize',
        method: 'POST',
        headers: {'Idempotency-Key': idempotency('finalize')},
        body: {},
      ),
    );
    currentJob = data;
    currentJobId = data['id'];
    notifyListeners();
    return data;
  }

  Future<Map<String, dynamic>> localizeBatchPhoto(
    XFile photo, {
    required bool autoMerge,
  }) async {
    final bytes = await photo.readAsBytes();
    final extension = photo.name.toLowerCase();
    final mime =
        photo.mimeType ??
        (extension.endsWith('.png')
            ? 'image/png'
            : extension.endsWith('.webp')
            ? 'image/webp'
            : 'image/jpeg');
    final checksum = sha256.convert(bytes).toString();
    final requestKey = idempotency('batch-localize');
    final filename = photo.name.trim().isEmpty
        ? 'showra-upload.jpg'
        : photo.name;

    Future<http.Response> send() async {
      final outgoing = http.MultipartRequest(
        'POST',
        Uri.parse('$apiBase/capture/batch-localize'),
      );
      outgoing.headers.addAll({
        'Accept': 'application/json',
        if (accessToken != null) 'Authorization': 'Bearer $accessToken',
        if (organizationId != null) 'X-Organization-ID': organizationId!,
        'Idempotency-Key': requestKey,
      });
      outgoing.fields.addAll({
        'mime_type': mime,
        'checksum': checksum,
        'auto_merge': autoMerge.toString(),
      });
      outgoing.files.add(
        http.MultipartFile.fromBytes('image', bytes, filename: filename),
      );
      return http.Response.fromStream(await outgoing.send());
    }

    var response = await send();
    if (response.statusCode == 401 && await _refreshAccessToken()) {
      response = await send();
    }
    if (response.statusCode >= 300) {
      dynamic payload;
      try {
        payload = jsonDecode(response.body);
      } catch (_) {
        payload = {'message': '识别失败（${response.statusCode}）'};
      }
      final details = payload is Map ? payload['details'] : null;
      throw ApiException(_message(details ?? payload));
    }
    return Map<String, dynamic>.from(jsonDecode(response.body));
  }

  Future<Map<String, dynamic>> groupExactBatchPhoto(
    XFile photo, {
    required String localizationJobId,
  }) async {
    final bytes = await photo.readAsBytes();
    final extension = photo.name.toLowerCase();
    final mime =
        photo.mimeType ??
        (extension.endsWith('.png')
            ? 'image/png'
            : extension.endsWith('.webp')
            ? 'image/webp'
            : 'image/jpeg');
    final checksum = sha256.convert(bytes).toString();
    final requestKey = idempotency('batch-group-exact');
    final filename = photo.name.trim().isEmpty
        ? 'showra-upload.jpg'
        : photo.name;

    Future<http.Response> send() async {
      final outgoing = http.MultipartRequest(
        'POST',
        Uri.parse('$apiBase/capture/batch-group-exact'),
      );
      outgoing.headers.addAll({
        'Accept': 'application/json',
        if (accessToken != null) 'Authorization': 'Bearer $accessToken',
        if (organizationId != null) 'X-Organization-ID': organizationId!,
        'Idempotency-Key': requestKey,
      });
      outgoing.fields.addAll({
        'mime_type': mime,
        'checksum': checksum,
        'localization_job_id': localizationJobId,
      });
      outgoing.files.add(
        http.MultipartFile.fromBytes('image', bytes, filename: filename),
      );
      return http.Response.fromStream(await outgoing.send());
    }

    var response = await send();
    if (response.statusCode == 401 && await _refreshAccessToken()) {
      response = await send();
    }
    if (response.statusCode >= 300) {
      dynamic payload;
      try {
        payload = jsonDecode(response.body);
      } catch (_) {
        payload = {'message': '同款核对失败（${response.statusCode}）'};
      }
      throw ApiException(_message(payload));
    }
    return Map<String, dynamic>.from(jsonDecode(response.body));
  }

  Future<Map<String, dynamic>> submitBatchGroup({
    required String sessionId,
    required XFile photo,
    XFile? audio,
    required double left,
    required double top,
    required double right,
    required double bottom,
  }) async {
    final session = Map<String, dynamic>.from(
      await request('/capture-sessions/$sessionId'),
    );
    final status = session['status']?.toString();
    if (status == 'PROCESSING' ||
        status == 'REVIEW_READY' ||
        status == 'COMPLETED' ||
        status == 'NEEDS_INPUT') {
      final latestJob = session['latest_job'];
      return latestJob is Map
          ? Map<String, dynamic>.from(latestJob)
          : <String, dynamic>{'session_id': sessionId, 'status': status};
    }
    await uploadFileForSession(
      sessionId,
      photo,
      captureAngle: 'MAIN',
      subjectLeft: left,
      subjectTop: top,
      subjectRight: right,
      subjectBottom: bottom,
    );
    if (audio != null) {
      await uploadFileForSession(sessionId, audio, mediaType: 'AUDIO');
    }
    return Map<String, dynamic>.from(
      await request(
        '/capture-sessions/$sessionId/finalize',
        method: 'POST',
        headers: {'Idempotency-Key': idempotency('batch-finalize')},
        body: {},
      ),
    );
  }

  Future<void> beginFastIntake(
    Future<String> sessionId,
    XFile photo, {
    XFile? audio,
  }) async {
    fastIntakePendingCount++;
    fastIntakeInProgress = true;
    fastIntakeError = '';
    notifyListeners();
    try {
      final operation = await _persistFastIntake(photo, audio);
      fastIntakeTask = _completeFastIntakeWhenReady(sessionId, operation);
    } catch (exception) {
      fastIntakeError = exception.toString();
      fastIntakePendingCount = (fastIntakePendingCount - 1).clamp(0, 1 << 30);
      fastIntakeInProgress = fastIntakePendingCount > 0;
      notifyListeners();
      rethrow;
    }
  }

  Future<void> _completeFastIntakeWhenReady(
    Future<String> sessionId,
    Map<String, dynamic> operation,
  ) async {
    try {
      try {
        final resolvedSessionId = await sessionId;
        operation['session_id'] = resolvedSessionId;
        await captureOperationStore.update(operation['id'].toString(), {
          'session_id': resolvedSessionId,
        });
      } catch (_) {
        // The operation is already durable. Processing below can recreate a
        // session with its stable key when the original request failed.
      }
      await _processFastIntakeOperation(operation);
    } catch (e) {
      fastIntakeError = e.toString();
    } finally {
      fastIntakePendingCount = (fastIntakePendingCount - 1).clamp(0, 1 << 30);
      fastIntakeInProgress = fastIntakePendingCount > 0;
      notifyListeners();
    }
  }

  Future<Map<String, dynamic>> _persistFastIntake(
    XFile photo,
    XFile? audio,
  ) async {
    final operationId = idempotency('fast-intake');
    final photoBytes = await photo.readAsBytes();
    final audioBytes = await audio?.readAsBytes();
    final photoName = photo.name.trim().isEmpty ? '现场照片.jpg' : photo.name;
    final photoMime =
        photo.mimeType ??
        (photoName.toLowerCase().endsWith('.png')
            ? 'image/png'
            : photoName.toLowerCase().endsWith('.webp')
            ? 'image/webp'
            : 'image/jpeg');
    final organization = organizationId;
    if (organization == null) throw ApiException('当前工厂未选择。');
    await captureOperationStore.put(
      id: operationId,
      organizationId: organization,
      sessionId: '',
      photoBytes: photoBytes,
      photoName: photoName,
      photoMime: photoMime,
      audioBytes: audioBytes,
      audioName: audio?.name ?? '现场语音.wav',
      audioMime: audio?.mimeType ?? 'audio/wav',
      photoPresignKey: '$operationId-photo-presign',
      photoCompleteKey: '$operationId-photo-complete',
      audioPresignKey: '$operationId-audio-presign',
      audioCompleteKey: '$operationId-audio-complete',
      sessionCreateKey: '$operationId-session-create',
      finalizeKey: '$operationId-finalize',
    );
    return (await captureOperationStore.listForOrganization(
      organization,
    )).firstWhere((item) => item['id'] == operationId);
  }

  Future<void> _processFastIntakeOperation(
    Map<String, dynamic> operation,
  ) async {
    final operationId = operation['id'].toString();
    if (!_processingOperationIds.add(operationId)) return;
    try {
      var sessionId = operation['session_id'].toString();
      if (sessionId.isEmpty) {
        final session = Map<String, dynamic>.from(
          await request(
            '/capture-sessions',
            method: 'POST',
            headers: {
              'Idempotency-Key': operation['session_create_key'].toString(),
            },
            body: {'profile': 'FAST'},
          ),
        );
        sessionId = session['id'].toString();
        operation['session_id'] = sessionId;
        await captureOperationStore.update(operationId, {
          'session_id': sessionId,
        });
        sessions.removeWhere((item) => item['id'] == sessionId);
        sessions.insert(0, session);
        notifyListeners();
      }
      if (operation['photo_uploaded'] != true) {
        await _upload(CaptureOperationStore.bytes(operation, 'photo_bytes'), {
          'session_id': sessionId,
          'name': operation['photo_name'],
          'mime': operation['photo_mime'],
          'type': 'IMAGE',
          'angle': 'MAIN',
          'subject_x': .5,
          'subject_y': .5,
          'presign_idempotency_key': operation['photo_presign_key'],
          'complete_idempotency_key': operation['photo_complete_key'],
        });
        operation['photo_uploaded'] = true;
        await captureOperationStore.update(operationId, {
          'photo_uploaded': true,
        });
      }
      if (operation['audio_uploaded'] != true) {
        await _upload(CaptureOperationStore.bytes(operation, 'audio_bytes'), {
          'session_id': sessionId,
          'name': operation['audio_name'],
          'mime': operation['audio_mime'],
          'type': 'AUDIO',
          'angle': '',
          'presign_idempotency_key': operation['audio_presign_key'],
          'complete_idempotency_key': operation['audio_complete_key'],
        });
        operation['audio_uploaded'] = true;
        await captureOperationStore.update(operationId, {
          'audio_uploaded': true,
        });
      }
      final data = Map<String, dynamic>.from(
        await request(
          '/capture-sessions/$sessionId/finalize',
          method: 'POST',
          headers: {'Idempotency-Key': operation['finalize_key'].toString()},
          body: {},
        ),
      );
      await captureOperationStore.delete(operationId);
      if (currentSessionId == sessionId) {
        currentJob = data;
        currentJobId = data['id']?.toString();
        await refreshSession();
      }
    } finally {
      _processingOperationIds.remove(operationId);
    }
  }

  Future<Map<String, dynamic>?> pollJob() async {
    if (currentJobId == null) return null;
    currentJob = Map<String, dynamic>.from(
      await request('/jobs/$currentJobId'),
    );
    final productId = currentJob?['output_payload']?['product_id']?.toString();
    if (productId != null && productId.isNotEmpty) {
      await loadProduct(productId);
      await refreshSession();
    }
    notifyListeners();
    return currentJob;
  }
}

final showraState = ShowraState();
