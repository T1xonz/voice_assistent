export const REQUEST_TIMEOUT_MS = 15000;

// The deadline covers both network headers and reading the response body.
export async function fetchJson(
  url: string,
  options: RequestInit,
  fallback: string,
  timeoutMs = REQUEST_TIMEOUT_MS,
): Promise<Record<string, unknown>> {
  const controller = new AbortController();
  const parent = options.signal;
  const cancel = () => controller.abort(parent?.reason);
  if (parent?.aborted) cancel();
  else parent?.addEventListener("abort", cancel, { once: true });
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
  try {
    const response = await fetch(url, { ...options, signal: controller.signal });
    if (response.status === 401) throw new UnauthorizedError("Откройте приложение из Telegram заново");
    const body: unknown = await response.json();
    if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error(fallback);
    const result = body as Record<string, unknown>;
    if (!response.ok) {
      const error = result.error;
      const message = error && typeof error === "object" && "message" in error ? error.message : null;
      throw new Error(typeof message === "string" ? message : fallback);
    }
    return result;
  } catch (error: unknown) {
    if (timedOut) throw new Error("Сервер не ответил вовремя. Повторите попытку.", { cause: error });
    if (parent?.aborted || error instanceof UnauthorizedError) throw error;
    if (error instanceof SyntaxError) throw new Error(fallback, { cause: error });
    throw error instanceof Error ? error : new Error(fallback, { cause: error });
  } finally {
    clearTimeout(timer);
    parent?.removeEventListener("abort", cancel);
  }
}

export class UnauthorizedError extends Error {}
