const base = (
  import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");
export type Profile = {
  city: string;
  address?: string | null;
  diet: string;
  budget_paise: number;
  allergens: string[];
  warning?: string;
};
export type Line = {
  id: string;
  name: string;
  quantity: number;
  price_paise: number;
  eta_minutes: number;
};
export type Cart = { items: Line[]; total_paise: number; version?: number };
export type Quote = Cart & {
  effective_budget_paise?: number;
  confirmation_id: string;
  eta_minutes: number;
  expires_at: string;
  requires_extra_confirmation: boolean;
};
export type Restrictions = { diet: string | null; allergens: string[] };
export type Decision = {
  temporary_restrictions?: Restrictions;
  state: string;
  confirmation_id: string;
  expires_at: string;
  total_paise: number;
  order_id?: string;
  status?: string;
  fake?: boolean;
};
export type Order = {
  order_id: string;
  status: string;
  can_cancel: boolean;
  eta_minutes: number;
  placed_at: string;
  minutes_to_next_stage: number | null;
};
export type Preference = { id: string; preference: string };
export type Option = {
  id: string;
  name: string;
  eligible: boolean;
  reason?: string;
  price_paise?: number;
  eta_minutes?: number;
  min_eta_minutes?: number;
  cuisine?: string;
  allergens?: string[];
};
export type Failure = {
  code: string;
  message: string;
  suggested_next?: string;
};
export type Result = {
  name: string;
  data: {
    restaurants?: Option[];
    dishes?: Option[];
    items?: Line[];
    error?: Failure;
  };
};
export const money = (paise: number) =>
  "₹" +
  (paise / 100).toLocaleString("en-IN", {
    minimumFractionDigits: paise % 100 ? 2 : 0,
    maximumFractionDigits: 2,
  });
export const fail = (e: Failure) =>
  [e.code, e.message, e.suggested_next].filter(Boolean).join(" · ");
export function errorText(e: unknown) {
  return e instanceof Error ? e.message : "Request failed. Please try again.";
}

export function api(token: string, expired: () => void) {
  async function request(path: string, method = "GET", body?: unknown, signal?: AbortSignal, cursor?: string) {
    const headers = new Headers();
    if (cursor) headers.set("Last-Event-ID", cursor);
    if (token) headers.set("Authorization", "Bearer " + token);
    if (body !== undefined) headers.set("Content-Type", "application/json");
    if (path === "/mcp")
      headers.set("Accept", "application/json, text/event-stream");
    const res = await fetch(base + path, {
      method,
      signal,
      headers,
      body: JSON.stringify(body),
      redirect: "error",
      credentials: "omit",
      cache: "no-store",
    });
    if (!res.ok) {
      if (res.status === 401 && token) expired();
      const err = await res.json().catch(() => null);
      throw new Error(
        err?.message ? fail(err) : "Request failed (" + res.status + ")",
      );
    }
    return res;
  }
  async function json<T>(
    path: string,
    method = "GET",
    body?: unknown,
  ): Promise<T> {
    const response = await request(path, method, body);
    return response.status === 204 ? (undefined as T) : response.json();
  }
  // The backend runs stateless Streamable HTTP with JSON responses.
  let seq = 0;
  async function rpc(method: string, params: object) {
    const reply = await json<{
      result: { structuredContent: unknown; isError?: boolean };
      error?: object;
    }>("/mcp", "POST", { jsonrpc: "2.0", id: ++seq, method, params });
    if (reply.error || !reply.result)
      throw new Error("Unable to read the order service.");
    return reply.result;
  }
  async function read<T>(
    name: "view_cart" | "track_order",
    args: object = {},
  ): Promise<T> {
    const result = await rpc("tools/call", { name, arguments: args });
    if (result.isError)
      throw new Error(fail(result.structuredContent as Failure));
    return result.structuredContent as T;
  }
  async function chat(
    message: string,
    emit: (kind: string, data: unknown) => void,
    review_id: string | null,
  ) {
    const response = await request("/api/genie/chat", "POST", { message, review_id });
    await stream(response, emit, true);
  }
  async function track(id: string, signal: AbortSignal, cursor: string, onOrder: (order: Order, cursor: string) => void) {
    const response = await request("/api/genie/orders/" + encodeURIComponent(id) + "/events", "GET", undefined, signal, cursor);
    await stream(response, (kind, data, eventId) => {
      if (kind === "order_update") onOrder(data as Order, eventId || "");
    }, false);
  }
  async function stream(response: Response, emit: (kind: string, data: unknown, eventId?: string) => void, requireDone: boolean) {
    const reader = response.body
      ?.pipeThrough(new TextDecoderStream())
      .getReader();
    if (!reader) throw new Error("This browser cannot stream chat.");
    let buffer = "",
      done = false;
    for (;;) {
      const part = await reader.read();
      if (part.done) break;
      buffer += part.value;
      const blocks = buffer.split(/\r?\n\r?\n/);
      buffer = blocks.pop() || "";
      for (const block of blocks) {
        if (block.startsWith(":")) {
          emit("heartbeat", null);
          continue;
        }
        const lines = block.split(/\r?\n/);
        const kind = lines
          .find((l) => l.startsWith("event:"))
          ?.slice(6)
          .trim();
        if (!kind) continue;
        const value = lines
          .filter((l) => l.startsWith("data:"))
          .map((l) => l.slice(5).trimStart())
          .join("\n");
        if (kind === "done") done = true;
        emit(kind, value ? JSON.parse(value) : null, lines.find(l => l.startsWith("id:"))?.slice(3).trim());
      }
    }
    if (requireDone && !done)
      throw new Error("Chat was interrupted. Check your cart before retrying.");
  }
  return { json, read, chat, track };
}
