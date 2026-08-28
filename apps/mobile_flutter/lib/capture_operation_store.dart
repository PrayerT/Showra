import 'dart:typed_data';

import 'package:sembast/blob.dart';
import 'package:sembast/sembast.dart';

import 'capture_operation_database.dart';

class CaptureOperationStore {
  CaptureOperationStore({DatabaseFactory? factory, String? databaseName})
    : _factory = factory,
      _databaseName = databaseName;

  final DatabaseFactory? _factory;
  final String? _databaseName;
  final StoreRef<String, Map<String, Object?>> _store = stringMapStoreFactory
      .store('fast_intake_operations');
  final StoreRef<String, Map<String, Object?>> _mediaStore =
      stringMapStoreFactory.store('pending_media_uploads');
  Database? _database;

  Future<Database> get _db async => _database ??= _factory == null
      ? await openCaptureOperationDatabase()
      : await _factory.openDatabase(
          _databaseName ?? 'showra_capture_operations_test.db',
        );

  Future<void> put({
    required String id,
    required String organizationId,
    required String sessionId,
    required Uint8List photoBytes,
    required String photoName,
    required String photoMime,
    Uint8List? audioBytes,
    String audioName = '现场语音.wav',
    String audioMime = 'audio/wav',
    required String photoPresignKey,
    required String photoCompleteKey,
    required String audioPresignKey,
    required String audioCompleteKey,
    required String sessionCreateKey,
    required String finalizeKey,
  }) async {
    await _store.record(id).put(await _db, {
      'organization_id': organizationId,
      'session_id': sessionId,
      'photo_bytes': Blob(photoBytes),
      'photo_name': photoName,
      'photo_mime': photoMime,
      if (audioBytes != null) 'audio_bytes': Blob(audioBytes),
      'audio_name': audioName,
      'audio_mime': audioMime,
      'photo_presign_key': photoPresignKey,
      'photo_complete_key': photoCompleteKey,
      'audio_presign_key': audioPresignKey,
      'audio_complete_key': audioCompleteKey,
      'session_create_key': sessionCreateKey,
      'finalize_key': finalizeKey,
      'photo_uploaded': false,
      'audio_uploaded': audioBytes == null,
      'created_at': DateTime.now().toUtc().toIso8601String(),
    });
  }

  Future<List<Map<String, dynamic>>> listForOrganization(
    String organizationId,
  ) async {
    final snapshots = await _store.find(
      await _db,
      finder: Finder(
        filter: Filter.equals('organization_id', organizationId),
        sortOrders: [SortOrder('created_at')],
      ),
    );
    return [
      for (final snapshot in snapshots)
        <String, dynamic>{'id': snapshot.key, ...snapshot.value},
    ];
  }

  Future<void> update(String id, Map<String, Object?> values) async {
    await _store.record(id).update(await _db, values);
  }

  Future<void> delete(String id) async {
    await _store.record(id).delete(await _db);
  }

  Future<void> putPendingMedia({
    required String id,
    required String organizationId,
    required Uint8List bytes,
    required Map<String, Object?> task,
  }) async {
    await _mediaStore.record(id).put(await _db, {
      ...task,
      'organization_id': organizationId,
      'bytes': Blob(bytes),
      'created_at': DateTime.now().toUtc().toIso8601String(),
    });
  }

  Future<List<Map<String, dynamic>>> listPendingMedia(
    String organizationId,
  ) async {
    final snapshots = await _mediaStore.find(
      await _db,
      finder: Finder(
        filter: Filter.equals('organization_id', organizationId),
        sortOrders: [SortOrder('created_at')],
      ),
    );
    return [
      for (final snapshot in snapshots)
        <String, dynamic>{'id': snapshot.key, ...snapshot.value},
    ];
  }

  Future<void> deletePendingMedia(String id) async {
    await _mediaStore.record(id).delete(await _db);
  }

  static Uint8List bytes(Map<String, dynamic> operation, String key) {
    final value = operation[key];
    if (value is Blob) return Uint8List.fromList(value.bytes);
    if (value is Uint8List) return value;
    throw StateError('采集操作缺少 $key');
  }
}

final captureOperationStore = CaptureOperationStore();
