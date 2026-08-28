import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:showra_mobile/capture_audio.dart';

void main() {
  test('pcm16ToWav writes a valid mono 16-bit WAV header', () {
    final pcm = Uint8List.fromList([1, 2, 3, 4]);
    final wav = pcm16ToWav(pcm, sampleRate: 16000);
    final header = ByteData.sublistView(wav);

    expect(utf8.decode(wav.sublist(0, 4)), 'RIFF');
    expect(utf8.decode(wav.sublist(8, 12)), 'WAVE');
    expect(header.getUint32(4, Endian.little), 40);
    expect(header.getUint16(22, Endian.little), 1);
    expect(header.getUint32(24, Endian.little), 16000);
    expect(header.getUint16(34, Endian.little), 16);
    expect(header.getUint32(40, Endian.little), pcm.length);
    expect(wav.sublist(44), pcm);
  });
}
