import { build } from 'esbuild';
import { readFile, writeFile, access } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const root = fileURLToPath(new URL('./', import.meta.url));
let source = process.env.FIREBASE_WEB_CONFIG || path.resolve(root, '../../.secrets/firebase-web.json');
if (!process.env.FIREBASE_WEB_CONFIG) {
  try { await access(source); } catch { source = path.resolve(root, '../static/firebase-web-config.json'); }
}
const config = JSON.parse(await readFile(source, 'utf8'));
if (!config.projectId || !config.appId || !config.apiKey) throw Error('Missing Firebase web configuration');
for (const [entry, filename] of [['client.js', 'push-client.js'], ['worker.js', 'firebase-messaging-sw.js']]) {
  await build({ entryPoints: [path.join(root, entry)], outfile: path.resolve(root, '../static', filename),
    bundle: true, minify: true, platform: 'browser', format: 'iife', target: ['es2020'],
    define: { __FIREBASE_CONFIG__: JSON.stringify(config) }, legalComments: 'none' });
}
await writeFile(path.resolve(root, '../static/firebase-web-config.json'), JSON.stringify(config) + '\n');
console.log('Web push bundles built for project', config.projectId);
