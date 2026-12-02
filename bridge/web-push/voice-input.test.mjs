import assert from 'node:assert/strict';
import { test } from 'node:test';
import { encodeWav } from './voice-input.js';

const buffer = (sampleRate, channels, duration = 1) => ({
  sampleRate, numberOfChannels: channels.length, duration, length: Math.floor(sampleRate * duration),
  getChannelData: i => new Float32Array(Math.floor(sampleRate * duration)).fill(channels[i]),
});

test('48k stereo recording becomes 16k mono PCM WAV accepted by Dify', async () => {
  const blob = encodeWav(buffer(48000, [0.5, 0.5]));
  const bytes = await blob.arrayBuffer(), view = new DataView(bytes);
  assert.equal(blob.type, 'audio/wav'); assert.equal(bytes.byteLength, 32044);
  assert.equal(new TextDecoder().decode(bytes.slice(0, 4)), 'RIFF');
  assert.equal(new TextDecoder().decode(bytes.slice(8, 12)), 'WAVE');
  assert.equal(view.getUint16(20, true), 1); assert.equal(view.getUint16(22, true), 1);
  assert.equal(view.getUint32(24, true), 16000); assert.equal(view.getUint16(34, true), 16);
  assert.equal(view.getUint32(40, true), 32000);
  assert.ok(Math.abs(view.getInt16(44, true) - 16384) <= 1);
});
test('opposite stereo channels mix to silence without corrupting PCM', async () => {
  const view = new DataView(await encodeWav(buffer(44100, [1, -1])).arrayBuffer());
  assert.equal(view.getInt16(44, true), 0); assert.equal(view.getInt16(32042, true), 0);
});
test('short timer overrun is capped at two minutes and excessive duration is rejected', async () => {
  const blob = encodeWav(buffer(16000, [0], 120.25));
  assert.equal(blob.size, 44 + 120 * 16000 * 2);
  assert.throws(() => encodeWav({length: 1, duration: 122}), /2 минут/);
  assert.throws(() => encodeWav({length: 0, duration: 0}), /2 минут/);
});
