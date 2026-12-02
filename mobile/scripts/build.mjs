import { mkdir, copyFile, writeFile, readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { prepareFrontend } from './prepare-frontend.mjs';

const root = fileURLToPath(new URL('../', import.meta.url));
const url = new URL(process.env.ENTRYX_API_URL || 'https://85.202.192.44:9443');
if (url.protocol !== 'https:' || url.username || url.password || url.pathname !== '/') {
  throw new Error('ENTRYX_API_URL must be an HTTPS origin without credentials or a path.');
}
const html = await readFile(path.join(root, 'vendor/chat.html'), 'utf8');
if (!html.includes('<head>') || html.includes('<<<<<<<')) throw new Error('Invalid frontend snapshot.');
const out = path.join(root, 'www');
await mkdir(out, { recursive: true });
for (const [source, target] of [
  ['src/index.html', 'index.html'], ['src/mobile.js', 'mobile.js'],
  ['src/network.js', 'network.js'], ['src/pull-to-refresh.js', 'pull-to-refresh.js'],
  ['src/pull-gesture.js', 'pull-gesture.js'], ['vendor/app.css', 'app.css']
]) await copyFile(path.join(root, source), path.join(out, target));
await writeFile(path.join(out, 'entryx.html'), prepareFrontend(html));
await writeFile(path.join(out, 'config.json'), JSON.stringify({ apiOrigin: url.origin }) + '\n');
console.log(`Bundled EntryX frontend; API: ${url.origin}`);
