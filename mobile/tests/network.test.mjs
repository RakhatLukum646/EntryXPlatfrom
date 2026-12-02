import test from 'node:test';
import assert from 'node:assert/strict';
import { apiTarget, authenticatedFetch, basicToken } from '../src/network.js';

test('API paths move to the backend; local assets remain bundled', () => {
  assert.equal(apiTarget('/api/me?agent=manager', 'https://localhost', 'https://example.test:9443'), 'https://example.test:9443/api/me?agent=manager');
  assert.equal(apiTarget('/app.css', 'https://localhost', 'https://example.test:9443'), 'https://localhost/app.css');
});
test('credentials are attached only to the configured backend and redirects cannot forward them', async () => {
  const calls = [];
  const fetch = authenticatedFetch(async (...args) => calls.push(args), 'https://localhost', 'https://example.test:9443', 'secret');
  await fetch('/api/chat', { method: 'POST', body: '{}' });
  assert.equal(calls[0][1].headers.get('Authorization'), 'Basic secret');
  assert.equal(calls[0][1].redirect, 'error');
  await fetch('https://other.test/file');
  assert.deepEqual(calls[1], ['https://other.test/file', {}]);
});
test('login encoding handles Unicode', () => {
  assert.equal(Buffer.from(basicToken('user', 'пароль'), 'base64').toString('utf8'), 'user:пароль');
});
