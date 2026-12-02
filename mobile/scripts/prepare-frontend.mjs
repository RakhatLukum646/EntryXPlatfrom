export function prepareFrontend(html) {
  // Keep the source snapshot untouched. Manual refresh needs observable failures;
  // background polling retains its existing offline/cache behaviour.
  for (const [name, next] of [['loadMe', 'async function loadInbox'], ['loadInbox', 'const convKey']]) {
    const start = html.indexOf(`async function ${name}() {`);
    const end = html.indexOf(`\n${next}`, start);
    if (start < 0 || end < 0) throw new Error(`Cannot locate ${name} in the frontend snapshot.`);
    let section = html.slice(start, end);
    if (!section.includes('if (!r.ok) return;') || !/catch \(e\) \{[^}]*\}/.test(section)) {
      throw new Error(`Unexpected ${name} implementation; update the refresh adapter.`);
    }
    section = section.replace(`${name}()`, `${name}(strict = false)`)
      .replace('  try {', '  const controller = strict ? new AbortController() : null;\n  const timer = controller ? setTimeout(() => controller.abort(), 15000) : null;\n  try {')
      .replace('encodeURIComponent(S.agent));', 'encodeURIComponent(S.agent), strict ? { signal: controller.signal } : undefined);')
      .replace('if (!r.ok) return;', 'if (!r.ok) { if (strict) throw new Error("Refresh HTTP " + r.status); return; }')
      .replace(/catch \(e\) \{[^}]*\}/, 'catch (e) { if (strict) throw e; } finally { if (timer) clearTimeout(timer); }');
    html = html.slice(0, start) + section + html.slice(end);
  }
  const hook = `<script>
window.entryxMobileCanRefresh = () => !S.busy && (S.scr === 'today' || S.scr === 'notif');
window.entryxMobileRefresh = async () => {
  if (!window.entryxMobileCanRefresh()) throw new Error('Refresh unavailable');
  await Promise.all([loadMe(true), loadInbox(true)]);
};
</script>`;
  return html.replace('</body>', hook + '\n</body>');
}
