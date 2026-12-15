import { afterEach, expect, mock, test } from "bun:test";
import { NextRequest } from "next/server";

mock.module("next/headers", () => ({
  cookies: async () => ({ get: () => undefined }),
}));

const originalEnv = { ...process.env };
const originalFetch = globalThis.fetch;
afterEach(() => {
  process.env = { ...originalEnv };
  globalThis.fetch = originalFetch;
});

function post(path, body) {
  return new NextRequest(`https://org.test/api/auth/${path}`, {
    method: "POST",
    headers: { host: "org.test", origin: "https://org.test", "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

test("auth proxy and token exchange prefer the internal API, then public URL, then localhost", async () => {
  process.env.NEXT_PUBLIC_LEARNHOUSE_PLATFORM_URL = "https://platform.test";
  for (const [internal, external, expected] of [
    ["http://api.test:9000/", "https://public.test/", "http://api.test:9000"],
    ["", "https://public.test/", "https://public.test"],
    ["", "", "http://localhost:1338"],
  ]) {
    process.env.LEARNHOUSE_INTERNAL_API_URL = internal;
    process.env.NEXT_PUBLIC_LEARNHOUSE_BACKEND_URL = external;
    // Both handlers select the backend once at module load.
    const proxy = await import(`../app/api/auth/[...path]/route.ts?case=${encodeURIComponent(expected)}`);
    const exchange = await import(`../app/api/auth/token-exchange/route.ts?case=${encodeURIComponent(expected)}`);
    const calls = [];
    globalThis.fetch = async (url) => {
      calls.push(String(url));
      switch (new URL(url).pathname) {
        case "/api/v1/auth/login":
          return Response.json({ user: { id: 1 }, tokens: { access_token: "access", refresh_token: "refresh" } });
        case "/api/auth/exchange-code":
          return Response.json({ refresh_token: "presented" });
        case "/api/v1/auth/refresh":
          return Response.json({ access_token: "new-access", refresh_token: "rotated" });
        case "/api/v1/users/session":
          return Response.json({ id: 1 });
        default:
          throw new Error("Unexpected request");
      }
    };
    expect((await proxy.POST(post("login", { email: "user@org.test", password: "test" }))).status).toBe(200);
    expect((await exchange.POST(post("token-exchange", { code: "example" }))).status).toBe(200);
    expect(calls).toEqual([
      `${expected}/api/v1/auth/login`,
      "https://platform.test/api/auth/exchange-code?code=example",
      `${expected}/api/v1/auth/refresh`,
      `${expected}/api/v1/users/session`,
    ]);
  }
});
