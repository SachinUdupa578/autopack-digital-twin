import { auth } from "../firebase";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || "/api/v1";

export type WsConnectionStatus =
  | "DISCONNECTED"
  | "CONNECTING"
  | "CONNECTED"
  | "RECONNECTING"
  | "STALE"
  | "ERROR";

export async function apiFetch<T = any>(
  endpoint: string,
  options: RequestInit = {},
  isRetry: boolean = false
): Promise<T> {
  const url = endpoint.startsWith("http")
    ? endpoint
    : `${API_BASE_URL}${endpoint.startsWith("/") ? "" : "/"}${endpoint}`;

  const headers = new Headers(options.headers || {});
  if (!headers.has("Content-Type") && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }

  if (auth.currentUser) {
    try {
      const token = await auth.currentUser.getIdToken();
      if (token) {
        headers.set("Authorization", `Bearer ${token}`);
      }
    } catch (err) {
      console.warn("Failed to retrieve Firebase ID token:", err);
    }
  }

  const response = await fetch(url, {
    ...options,
    headers,
  });

  if (response.status === 401) {
    if (auth.currentUser && !isRetry) {
      try {
        await auth.currentUser.getIdToken(true);
        return await apiFetch<T>(endpoint, options, true);
      } catch {
        // Fall through
      }
    }
    const errData = await response.json().catch(() => ({ detail: "Unauthorized: Please sign in." }));
    throw new Error(errData.detail || "Authentication required. Please sign in.");
  }

  if (response.status === 403) {
    const errData = await response.json().catch(() => ({ detail: "Forbidden: Insufficient permissions." }));
    throw new Error(errData.detail || "Forbidden: You do not have permission to perform this operation.");
  }

  if (!response.ok) {
    const errData = await response.json().catch(() => ({ detail: `Request failed with status ${response.status}` }));
    throw new Error(errData.detail || `Request failed with status ${response.status}`);
  }

  return response.json();
}

export async function getWsTicket(): Promise<string> {
  const data = await apiFetch<{ ticket: string }>("/ws/ticket", { method: "POST" });
  return data.ticket;
}

export function getCadAssetUrl(path: string): string {
  const cleanPath = path.startsWith("/") ? path : `/${path}`;
  const apiBase = import.meta.env.VITE_API_BASE_URL;
  if (!apiBase) {
    return cleanPath;
  }
  try {
    const parsed = new URL(apiBase, window.location.href);
    return `${parsed.origin}${cleanPath}`;
  } catch {
    return cleanPath;
  }
}

export interface TwinWsOptions {
  onStateUpdate: (state: any) => void;
  onStatusChange?: (status: WsConnectionStatus) => void;
  onGapDetected?: (info: { lastTsSec: number; currentTsSec: number; missedSeqs: number }) => void;
}

/**
 * Connect to authenticated WebSocket /ws/state with:
 * - Single-use ticket rotation on every connect/reconnect
 * - Exponential backoff reconnect
 * - Sequence & schema version checks + gap detection
 * - Heartbeat staleness monitoring (> 5s without frame -> STALE)
 */
export function connectTwinWebSocket(options: TwinWsOptions): () => void {
  const { onStateUpdate, onStatusChange, onGapDetected } = options;
  let ws: WebSocket | null = null;
  let isClosed = false;
  let retryAttempt = 0;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let staleTimer: ReturnType<typeof setInterval> | null = null;
  let lastFrameAtMs = 0;
  let lastSeq: number | null = null;
  let lastTsSec = 0;

  const scheduleReconnect = () => {
    if (isClosed) return;
    const backoffMs = Math.min(15000, 500 * Math.pow(2, retryAttempt));
    retryAttempt += 1;
    onStatusChange?.("RECONNECTING");
    reconnectTimer = setTimeout(() => {
      if (!isClosed) void openConnection();
    }, backoffMs);
  };

  const openConnection = async () => {
    if (isClosed) return;
    try {
      onStatusChange?.(retryAttempt === 0 ? "CONNECTING" : "RECONNECTING");
      const ticket = await getWsTicket();
      if (isClosed) return;

      const parsedApi = new URL(API_BASE_URL, window.location.href);
      const wsProto = parsedApi.protocol === "https:" ? "wss:" : "ws:";
      const wsUrl = `${wsProto}//${parsedApi.host}/ws/state?ticket=${encodeURIComponent(ticket)}`;

      ws = new WebSocket(wsUrl);

      ws.onopen = () => {
        if (isClosed) return;
        retryAttempt = 0;
        lastFrameAtMs = Date.now();
        onStatusChange?.("CONNECTED");
      };

      ws.onmessage = (event) => {
        if (isClosed) return;
        try {
          const data = JSON.parse(event.data);
          if (data.schema_version && data.schema_version !== "1.0.0") {
            console.warn("Telemetry schema version mismatch:", data.schema_version);
          }
          const nowMs = Date.now();
          lastFrameAtMs = nowMs;

          const incomingSeq = typeof data.seq === "number" ? data.seq : null;
          const incomingTsSec = typeof data.timestamp === "number" ? data.timestamp : nowMs / 1000;
          if (lastSeq !== null && incomingSeq !== null && incomingSeq > lastSeq + 1) {
            onGapDetected?.({
              lastTsSec,
              currentTsSec: incomingTsSec,
              missedSeqs: incomingSeq - lastSeq - 1,
            });
          }
          if (incomingSeq !== null) lastSeq = incomingSeq;
          lastTsSec = incomingTsSec;

          onStatusChange?.("CONNECTED");
          onStateUpdate(data);
        } catch {
          // Ignore malformed frames
        }
      };

      ws.onerror = () => {
        if (!isClosed) onStatusChange?.("ERROR");
      };

      ws.onclose = () => {
        if (!isClosed) {
          scheduleReconnect();
        }
      };
    } catch (err) {
      console.error("Failed to establish twin WebSocket:", err);
      if (!isClosed) scheduleReconnect();
    }
  };

  staleTimer = setInterval(() => {
    if (isClosed || !ws || ws.readyState !== WebSocket.OPEN) return;
    if (lastFrameAtMs > 0 && Date.now() - lastFrameAtMs > 5000) {
      onStatusChange?.("STALE");
    }
  }, 1000);

  void openConnection();

  return () => {
    isClosed = true;
    onStatusChange?.("DISCONNECTED");
    if (reconnectTimer) clearTimeout(reconnectTimer);
    if (staleTimer) clearInterval(staleTimer);
    if (ws) {
      ws.close();
    }
  };
}
