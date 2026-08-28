import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:sembast/sembast_memory.dart';
import 'package:showra_mobile/capture_operation_store.dart';

void main() {
  test(
    'persists binary intake payload and progress across store instances',
    () async {
      final factory = newDatabaseFactoryMemory();
      const databaseName = 'capture-operation-test';
      final first = CaptureOperationStore(
        factory: factory,
        databaseName: databaseName,
      );
      await first.put(
        id: 'operation-1',
        organizationId: 'organization-1',
        sessionId: 'session-1',
        photoBytes: Uint8List.fromList([1, 2, 3]),
        photoName: 'photo.jpg',
        photoMime: 'image/jpeg',
        audioBytes: Uint8List.fromList([4, 5]),
        photoPresignKey: 'photo-presign',
        photoCompleteKey: 'photo-complete',
        audioPresignKey: 'audio-presign',
        audioCompleteKey: 'audio-complete',
        sessionCreateKey: 'session-create',
        finalizeKey: 'finalize',
      );
      await first.update('operation-1', {'photo_uploaded': true});

      final reopened = CaptureOperationStore(
        factory: factory,
        databaseName: databaseName,
      );
      final operations = await reopened.listForOrganization('organization-1');

      expect(operations, hasLength(1));
      expect(operations.single['session_id'], 'session-1');
      expect(operations.single['photo_uploaded'], isTrue);
      expect(CaptureOperationStore.bytes(operations.single, 'photo_bytes'), [
        1,
        2,
        3,
      ]);

      await reopened.delete('operation-1');
      expect(await first.listForOrganization('organization-1'), isEmpty);

      await first.putPendingMedia(
        id: 'media-1',
        organizationId: 'organization-1',
        bytes: Uint8List.fromList([9, 8, 7]),
        task: {
          'session_id': 'session-1',
          'presign_idempotency_key': 'presign-1',
        },
      );
      final media = await reopened.listPendingMedia('organization-1');
      expect(media, hasLength(1));
      expect(CaptureOperationStore.bytes(media.single, 'bytes'), [9, 8, 7]);
      await reopened.deletePendingMedia('media-1');
      expect(await first.listPendingMedia('organization-1'), isEmpty);
    },
  );
}
