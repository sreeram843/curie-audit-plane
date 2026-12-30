function errorMessage(body: string): string {
  try {
    const { detail } = JSON.parse(body) as {
      detail?: string | { message?: string; human_action?: string | null };
    };
    if (typeof detail === "string") return detail;
    if (detail?.message) return detail.human_action ? `${detail.message} (${detail.human_action})` : detail.message;
  } catch {
    // Not JSON: fall through to the raw body.
  }
  return body;
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const token = import.meta.env.VITE_CAP_AUTH_TOKEN as string | undefined;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init?.headers as Record<string, string> | undefined),
  };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(path, {
    ...init,
    headers,
  });
  if (!response.ok) {
    throw new Error(errorMessage(await response.text()) || response.statusText);
  }
  return response.json() as Promise<T>;
}

export function downloadJson(filename: string, payload: unknown): void {
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}
