// Talks to the FastAPI + yt-dlp server in ../server.

import { SERVER_API_KEY, SERVER_URL } from './server-config';

// Default server: this PC, reached from anywhere through the Cloudflare Tunnel.
// Can be changed in the app's Settings (gear icon).
export const DEFAULT_SERVER_URL = SERVER_URL;
export const DEFAULT_API_KEY = SERVER_API_KEY;

export type Option = {
  id: string;
  label: string;
  kind: 'video' | 'audio' | 'image';
  ext: string;
  height: number | null;
  p: number | null; // quality by the short side (720 for a 720x1280 reel)
  filesize: number | null;
};

export type VideoInfo = {
  url: string;
  title: string;
  uploader: string | null;
  duration: number | null;
  thumbnail: string | null;
  site: string | null;
  options: Option[];
  // Photo posts, carousels and plain web pages: every photo/video found (option id "media").
  media?: MediaItem[];
};

export type MediaItem = {
  i: number;
  kind: 'image' | 'video';
  thumb: string | null;
  width: number | null;
  height: number | null;
};

export type JobFile = { name: string; size: number; mime: string; kind: 'image' | 'video' | 'audio' };

export type Job = {
  id: string;
  status: 'queued' | 'running' | 'done' | 'error';
  stage: string;
  progress: number;
  filename: string | null;
  size: number | null;
  error: string | null;
  item?: number | null; // photo jobs: which item is being fetched, of how many
  items?: number | null;
  files?: JobFile[];
};

export type Settings = { serverUrl: string; apiKey: string };

function base(s: Settings) {
  return s.serverUrl.trim().replace(/\/+$/, '');
}

export function authHeaders(s: Settings): Record<string, string> {
  return s.apiKey ? { 'X-API-Key': s.apiKey } : {};
}

async function call<T>(s: Settings, path: string, init: RequestInit = {}, timeoutMs = 90000): Promise<T> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  let res: Response;
  try {
    res = await fetch(base(s) + path, {
      ...init,
      signal: ctrl.signal,
      headers: { 'Content-Type': 'application/json', ...authHeaders(s), ...(init.headers || {}) },
    });
  } catch (e: any) {
    throw new Error(
      e?.name === 'AbortError'
        ? 'The server took too long to answer.'
        : `Can't reach the server at ${base(s)}. Check Settings and that the phone is on the same Wi-Fi.`,
    );
  } finally {
    clearTimeout(timer);
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body?.detail || `Server error ${res.status}`);
  return body as T;
}

export const api = {
  health: (s: Settings) => call<{ ok: boolean; yt_dlp: string; ffmpeg: boolean }>(s, '/api/health', {}, 8000),
  resolve: (s: Settings, url: string) =>
    call<VideoInfo>(s, '/api/resolve', { method: 'POST', body: JSON.stringify({ url }) }),
  startJob: (s: Settings, url: string, option: string, pick?: number[]) =>
    call<Job>(s, '/api/jobs', { method: 'POST', body: JSON.stringify({ url, option, pick }) }),
  job: (s: Settings, id: string) => call<Job>(s, `/api/jobs/${id}`, {}, 15000),
  fileUrl: (s: Settings, id: string, i = 0) => `${base(s)}/api/jobs/${id}/file?i=${i}`,
  // Photo previews come from the server as "/api/thumb?...": make them full links with the key.
  imageUrl: (s: Settings, u: string | null) =>
    u && u.startsWith('/') ? `${base(s)}${u}${s.apiKey ? '&key=' + encodeURIComponent(s.apiKey) : ''}` : u,
};

export function formatBytes(n: number | null | undefined) {
  if (!n) return '';
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) {
    n /= 1024;
    i++;
  }
  return `${n.toFixed(i >= 2 ? 1 : 0)} ${u[i]}`;
}

export function formatDuration(sec: number | null | undefined) {
  if (!sec) return '';
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const mm = h ? String(m).padStart(2, '0') : String(m);
  return `${h ? h + ':' : ''}${mm}:${String(s).padStart(2, '0')}`;
}
