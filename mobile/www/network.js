export function apiTarget(input, pageOrigin, apiOrigin) {
  const url = new URL(input, pageOrigin);
  if (url.origin === pageOrigin && (url.pathname.startsWith('/api/') || url.pathname === '/health' || url.pathname.startsWith('/files/'))) {
    return new URL(url.pathname + url.search, apiOrigin).href;
  }
  return url.href;
}

export function basicToken(username, password) {
  const bytes = new TextEncoder().encode(`${username}:${password}`);
  return btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''));
}

export function authenticatedFetch(originalFetch, pageOrigin, apiOrigin, token) {
  return (input, init = {}) => {
    const source = input instanceof Request ? input.url : String(input);
    const target = apiTarget(source, pageOrigin, apiOrigin);
    if (new URL(target).origin !== apiOrigin) return originalFetch(input, init);
    const headers = new Headers(input instanceof Request ? input.headers : undefined);
    new Headers(init.headers).forEach((value, name) => headers.set(name, value));
    headers.set('Authorization', `Basic ${token}`);
    const options = { ...init, headers, credentials: 'omit', redirect: 'error' };
    if (input instanceof Request) {
      return originalFetch(new Request(target, new Request(input, options)));
    }
    return originalFetch(target, options);
  };
}
