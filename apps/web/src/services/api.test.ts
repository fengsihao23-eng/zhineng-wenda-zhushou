import { describe, expect, it, vi } from 'vitest';
import { apiError, REQUEST_TIMEOUT_MESSAGE, safeFetch } from './http';

describe('API contract helpers', () => {
  it('uses the versioned same-origin API by default', async () => {
    const module = await import('./api');
    expect(module.API_BASE_URL).toBe('/api/v1');
  });

  it('distinguishes gateway timeouts from authentication errors', async () => {
    const timeout = await apiError(new Response('<html>504</html>', { status: 504 }), '登录失败');
    expect(timeout).toMatchObject({ status: 504, code: 'REQUEST_TIMEOUT', message: REQUEST_TIMEOUT_MESSAGE });
    const rejected = await apiError(new Response(JSON.stringify({ detail: '用户名或密码错误' }), { status: 401 }), '登录失败');
    expect(rejected).toMatchObject({ status: 401, message: '用户名或密码错误' });
  });

  it('ends a stalled fetch and preserves user cancellation', async () => {
    vi.stubGlobal('fetch', vi.fn((_url: string, { signal }: RequestInit) => new Promise<Response>((_, reject) => {
      signal?.addEventListener('abort', () => reject(signal.reason), { once: true });
    })));
    try {
      await expect(safeFetch('/api/v1/auth/login', {}, 5)).rejects.toMatchObject({ code: 'REQUEST_TIMEOUT' });
      const controller = new AbortController();
      const pending = safeFetch('/api/v1/auth/me', { signal: controller.signal }, 1000);
      controller.abort();
      await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
