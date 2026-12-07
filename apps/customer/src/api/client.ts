import { auth } from "../firebase";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || "/api/v1";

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

  // Attach Firebase ID token if user is authenticated (unless guest headers explicitly override)
  if (auth.currentUser && !headers.has("X-Guest-ID")) {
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
    if (auth.currentUser && !isRetry && !headers.has("X-Guest-ID")) {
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
    const errData = await response.json().catch(() => ({ detail: "Forbidden: Access denied." }));
    throw new Error(errData.detail || "Forbidden: You do not have permission for this resource.");
  }

  if (!response.ok) {
    const errData = await response.json().catch(() => ({ detail: `Request failed with status ${response.status}` }));
    throw new Error(errData.detail || `Request failed with status ${response.status}`);
  }

  return response.json();
}

export function buildGuestHeaders(guestId: string, trackingToken: string): Record<string, string> {
  return {
    "X-Guest-ID": guestId,
    "X-Guest-Token": trackingToken,
  };
}
