import {
  MediaAnalysisResult,
  ProjectSummary,
  Note,
  Bookmark,
  TimestampCitation,
  ProcessingJobStatus,
  TranscriptSegment,
  Quiz,
  ExamNote,
  ExamQuestion,
  DoubtResponse,
  Flashcard,
  MindMap,
  ConceptGraph,
  PreparationStatus,
} from './types';
import { KnowledgeGraphNode, KnowledgeGraphLink } from '../components/3d/KnowledgeMap3D';
import { getSummaryLanguage } from '../components/LanguagePicker';

function resolveApiBase(): string {
  let url = import.meta.env.VITE_API_URL;
  if (!url || typeof url !== 'string') return '/api';
  url = url.trim().replace(/\/+$/, '');
  if (!url) return '/api';
  if (!url.startsWith('http://') && !url.startsWith('https://')) {
    if (url.includes('localhost') || url.includes('127.0.0.1')) {
      url = `http://${url}`;
    } else {
      url = `https://${url}`;
    }
  }
  // Strip trailing /api to prevent /api/api duplication
  if (url.endsWith('/api')) {
    return url;
  }
  return `${url}/api`;
}

const API_BASE = resolveApiBase();

/** Base URL of the backend API (e.g. `/api` locally, or the deployed backend host + `/api`). */
export function getApiBase(): string {
  return API_BASE;
}

export function getStoredApiKey(): string {
  return localStorage.getItem('vyora_gemini_api_key') || '';
}

export function setStoredApiKey(key: string): void {
  localStorage.setItem('vyora_gemini_api_key', key.trim());
}

export function clearStoredApiKey(): void {
  localStorage.removeItem('vyora_gemini_api_key');
}

export function getStoredUser(): { email: string; name: string } | null {
  const raw = localStorage.getItem('vyora_user_session');
  if (!raw) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export function setStoredUser(user: { email: string; name: string } | null): void {
  if (user) {
    localStorage.setItem('vyora_user_session', JSON.stringify(user));
  } else {
    localStorage.removeItem('vyora_user_session');
  }
}

export type BackendConnectionState = 'checking' | 'waking_up' | 'connected' | 'offline';

export async function probeBackendWithBackoff(
  onStateUpdate?: (state: BackendConnectionState, attempt: number, message: string) => void,
  maxAttempts: number = 6
): Promise<boolean> {
  const delays = [0, 2000, 4000, 8000, 15000, 20000];

  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    const delay = delays[attempt] || 15000;
    if (delay > 0) {
      if (onStateUpdate) {
        onStateUpdate(
          'waking_up',
          attempt + 1,
          `Connecting to backend (attempt ${attempt + 1}/${maxAttempts})...`
        );
      }
      await new Promise((r) => setTimeout(r, delay));
    } else if (onStateUpdate) {
      onStateUpdate('checking', 1, 'Checking backend connection...');
    }

    try {
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 12000);
      const res = await fetch(`${API_BASE}/ready`, { signal: controller.signal });
      clearTimeout(timeoutId);

      if (res.ok) {
        if (onStateUpdate) {
          onStateUpdate('connected', attempt + 1, 'Connected to backend.');
        }
        return true;
      }
    } catch {
      // transient failure or timeout
    }
  }

  if (onStateUpdate) {
    onStateUpdate('offline', maxAttempts, 'Backend unreachable. Click to retry.');
  }
  return false;
}

export interface SystemConfig {
  provider: string;
  configured_model: string;
  display_model: string;
  status: string;
  has_api_key_configured?: boolean;
  server_api_key_configured?: boolean;
  user_api_key_provided?: boolean;
}

export function formatModelDisplay(modelId?: string): string {
  if (!modelId) return 'Gemini 3.5 Flash Lite';
  if (modelId === 'gemini-3.5-flash-lite') return 'Gemini 3.5 Flash Lite';
  if (modelId === 'gemini-1.5-flash') return 'Gemini 1.5 Flash';
  if (modelId === 'gemini-1.5-pro') return 'Gemini 1.5 Pro';
  if (modelId === 'gemini-2.5-flash') return 'Gemini 2.5 Flash';
  return modelId
    .replace(/^models\//, '')
    .replace(/-/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export async function fetchSystemConfig(): Promise<SystemConfig> {
  try {
    const res = await fetch(`${API_BASE}/config`);
    if (res.ok) {
      const data = await res.json();
      return {
        provider: data.provider || 'Google Gemini',
        configured_model: data.configured_model || 'gemini-3.5-flash-lite',
        display_model: data.display_model || formatModelDisplay(data.configured_model),
        status: data.status || 'configured',
        has_api_key_configured: Boolean(data.has_api_key_configured),
        server_api_key_configured: Boolean(data.server_api_key_configured),
        user_api_key_provided: Boolean(data.user_api_key_provided),
      };
    }
  } catch {
    // fallback to /health
  }

  try {
    const health = await fetch(`${API_BASE}/health`);
    if (health.ok) {
      const hData = await health.json();
      const model = hData.configured_model || hData.model || 'gemini-3.5-flash-lite';
      return {
        provider: hData.provider || 'Google Gemini',
        configured_model: model,
        display_model: hData.display_model || formatModelDisplay(model),
        status: hData.status || 'healthy',
        has_api_key_configured: Boolean(hData.has_api_key_configured),
        server_api_key_configured: Boolean(hData.has_api_key_configured),
        user_api_key_provided: false,
      };
    }
  } catch {
    // offline fallback
  }

  return {
    provider: 'Google Gemini',
    configured_model: 'gemini-3.5-flash-lite',
    display_model: 'Gemini 3.5 Flash Lite',
    status: 'offline',
    has_api_key_configured: false,
    server_api_key_configured: false,
    user_api_key_provided: false,
  };
}

export interface CandidateModelInfo {
  model_id: string;
  display_name: string;
  tier_score: number;
  input_token_limit?: number;
}

export interface ModelStatusResponse {
  provider: string;
  selection_mode?: 'automatic' | 'preferred_override' | 'fallback';
  selected_model?: string;
  configured_model: string;
  display_model: string;
  status: 'connected' | 'configured' | 'pending_key' | 'offline' | 'error' | 'no_compatible_model';
  has_api_key: boolean;
  server_api_key_configured?: boolean;
  user_api_key_provided?: boolean;
  model_verified: boolean;
  last_checked?: string;
  compatible_models_count?: number;
  candidate_models?: CandidateModelInfo[];
  message?: string;
}

export async function fetchModelStatus(): Promise<ModelStatusResponse> {
  const customKey = getStoredApiKey();
  const headers: Record<string, string> = {};
  if (customKey) {
    headers['X-Gemini-Api-Key'] = customKey;
  }

  try {
    const res = await fetch(`${API_BASE}/system/model-status`, { headers });
    if (res.ok) {
      const data = await res.json();
      return {
        ...data,
        has_api_key: Boolean(data.has_api_key),
        server_api_key_configured: Boolean(data.server_api_key_configured),
        user_api_key_provided: Boolean(data.user_api_key_provided || customKey),
      };
    }
  } catch {
    // fallback to /config
  }

  try {
    const res = await fetch(`${API_BASE}/config`, { headers });
    if (res.ok) {
      const data = await res.json();
      return {
        provider: data.provider || 'Google Gemini',
        selection_mode: data.selection_mode || 'automatic',
        selected_model: data.selected_model || data.configured_model || 'gemini-3.5-flash-lite',
        configured_model: data.configured_model || 'gemini-3.5-flash-lite',
        display_model: data.display_model || formatModelDisplay(data.configured_model),
        status: data.status === 'connected' ? 'connected' : data.status === 'configured' ? 'configured' : 'pending_key',
        has_api_key: Boolean(data.has_api_key_configured),
        server_api_key_configured: Boolean(data.server_api_key_configured),
        user_api_key_provided: Boolean(data.user_api_key_provided || customKey),
        model_verified: Boolean(data.has_api_key_configured),
        compatible_models_count: data.compatible_models_count || 1,
      };
    }
  } catch {
    // offline
  }

  return {
    provider: 'Google Gemini',
    selection_mode: 'automatic',
    selected_model: 'gemini-3.5-flash-lite',
    configured_model: 'gemini-3.5-flash-lite',
    display_model: 'Gemini 3.5 Flash Lite',
    status: 'offline',
    has_api_key: Boolean(customKey),
    server_api_key_configured: false,
    user_api_key_provided: Boolean(customKey),
    model_verified: false,
    message: 'Backend service unreachable',
  };
}

export async function refreshModelCache(): Promise<ModelStatusResponse> {
  const customKey = getStoredApiKey();
  const headers: Record<string, string> = {};
  if (customKey) {
    headers['X-Gemini-Api-Key'] = customKey;
  }

  const res = await fetch(`${API_BASE}/system/model-cache/refresh`, {
    method: 'POST',
    headers,
  });
  if (!res.ok) {
    throw new Error('Failed to refresh model discovery cache');
  }
  return res.json();
}

export async function checkBackendHealth(): Promise<{
  status: string;
  has_api_key_configured: boolean;
  model?: string;
  display_model?: string;
}> {
  try {
    const res = await fetch(`${API_BASE}/health`);
    if (!res.ok) throw new Error('Health check failed');
    return await res.json();
  } catch {
    return { status: 'offline', has_api_key_configured: false, model: 'gemini-3.5-flash-lite', display_model: 'Gemini 3.5 Flash Lite' };
  }
}

export async function verifyApiKey(apiKey: string): Promise<{ valid: boolean; message: string }> {
  try {
    const res = await fetch(`${API_BASE}/verify-key`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ api_key: apiKey }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => null);
      return {
        valid: false,
        message: err?.detail || `Verification request failed (${res.status}: ${res.statusText})`,
      };
    }
    return await res.json();
  } catch (err: any) {
    return {
      valid: false,
      message: err.message || 'Network error connecting to backend service.',
    };
  }
}

export async function fetchProjects(): Promise<ProjectSummary[]> {
  const res = await fetch(`${API_BASE}/projects`);
  if (!res.ok) return [];
  return await res.json();
}

export async function fetchProjectDetails(id: string): Promise<MediaAnalysisResult> {
  const res = await fetch(`${API_BASE}/projects/${id}`);
  if (!res.ok) {
    throw new Error('Failed to load project details');
  }
  return await res.json();
}

export async function getCachedAnalysis(fileId: string): Promise<MediaAnalysisResult | null> {
  try {
    return await fetchProjectDetails(fileId);
  } catch {
    return null;
  }
}

export async function extractKnowledge(fileId: string): Promise<MediaAnalysisResult> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = {};
  if (key) {
    headers['X-Gemini-Api-Key'] = key;
  }

  const res = await fetch(`${API_BASE}/extract/${fileId}`, {
    method: 'POST',
    headers,
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Extraction failed' }));
    throw new Error(err.detail || 'Knowledge extraction failed');
  }

  return await res.json();
}

export async function deleteProject(id: string): Promise<void> {
  const res = await fetch(`${API_BASE}/projects/${id}`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to delete project');
}

export interface UploadProgress {
  uploadedBytes: number;
  totalBytes: number;
  percent: number;
}

/** Files larger than one chunk use the resumable chunked upload. */
export const UPLOAD_CHUNK_SIZE_BYTES = 4 * 1024 * 1024;
const UPLOAD_PARALLEL_CHUNKS = 3;
const UPLOAD_CHUNK_ATTEMPTS = 3;

async function uploadMediaSingleShot(
  file: File
): Promise<{ file_id: string; filename: string }> {
  const formData = new FormData();
  formData.append('file', file);

  const res = await fetch(`${API_BASE}/upload`, {
    method: 'POST',
    body: formData,
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Upload failed' }));
    throw new Error(err.detail || 'Upload failed');
  }

  return await res.json();
}

/**
 * Chunked / resumable upload for large media (any size, no 500MB cap):
 * the file is split into <=4MB chunks uploaded with limited parallelism,
 * each retried on failure. Re-selecting the same file after an
 * interruption resumes from the chunks the server already holds.
 */
async function uploadMediaChunked(
  file: File,
  onProgress?: (progress: UploadProgress) => void
): Promise<{ file_id: string; filename: string }> {
  const fingerprint = `${file.name}:${file.size}:${file.lastModified}`;
  const initRes = await fetch(`${API_BASE}/upload/chunked/init`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      filename: file.name,
      total_size: file.size,
      fingerprint,
    }),
  });
  if (!initRes.ok) {
    const err = await initRes.json().catch(() => ({ detail: 'Upload failed' }));
    throw new Error(err.detail || 'Upload failed');
  }
  const session = await initRes.json();
  const uploadId: string = session.upload_id;
  const chunkSize: number = session.chunk_size || UPLOAD_CHUNK_SIZE_BYTES;
  const totalChunks: number = session.total_chunks;
  const received = new Set<number>(session.received_chunks || []);

  let uploadedBytes = 0;
  for (const index of received) {
    uploadedBytes += Math.min(chunkSize, file.size - index * chunkSize);
  }
  const report = () =>
    onProgress?.({
      uploadedBytes,
      totalBytes: file.size,
      percent: file.size ? Math.round((uploadedBytes / file.size) * 100) : 100,
    });
  report();

  const pending: number[] = [];
  for (let i = 0; i < totalChunks; i++) {
    if (!received.has(i)) pending.push(i);
  }

  const uploadChunk = async (index: number): Promise<void> => {
    const start = index * chunkSize;
    const blob = file.slice(start, Math.min(start + chunkSize, file.size));
    let lastError: Error | null = null;
    for (let attempt = 1; attempt <= UPLOAD_CHUNK_ATTEMPTS; attempt++) {
      try {
        const res = await fetch(
          `${API_BASE}/upload/chunked/${uploadId}/chunks/${index}`,
          { method: 'PUT', body: blob }
        );
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: 'Chunk upload failed' }));
          throw new Error(err.detail || 'Chunk upload failed');
        }
        uploadedBytes += blob.size;
        report();
        return;
      } catch (err: any) {
        lastError = err;
        if (attempt < UPLOAD_CHUNK_ATTEMPTS) {
          await new Promise((r) => setTimeout(r, 1000 * attempt));
        }
      }
    }
    throw lastError || new Error('Chunk upload failed');
  };

  // Limited-parallel workers pulling from the pending queue.
  let cursor = 0;
  const workers = Array.from(
    { length: Math.min(UPLOAD_PARALLEL_CHUNKS, pending.length) },
    async () => {
      while (cursor < pending.length) {
        const index = pending[cursor++];
        await uploadChunk(index);
      }
    }
  );
  await Promise.all(workers);

  const completeRes = await fetch(`${API_BASE}/upload/chunked/${uploadId}/complete`, {
    method: 'POST',
  });
  if (!completeRes.ok) {
    const err = await completeRes.json().catch(() => ({ detail: 'Upload failed' }));
    throw new Error(err.detail || 'Upload failed');
  }
  report();
  return await completeRes.json();
}

export async function uploadMedia(
  file: File,
  onProgress?: (progress: UploadProgress) => void
): Promise<{ file_id: string; filename: string }> {
  if (file.size > UPLOAD_CHUNK_SIZE_BYTES) {
    return uploadMediaChunked(file, onProgress);
  }
  return uploadMediaSingleShot(file);
}

export async function startProcessingJob(
  fileId?: string,
  url?: string,
  title?: string
): Promise<{ job_id: string; project_id: string; stage: string }> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/process/start`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      file_id: fileId,
      url,
      title,
      api_key: key || undefined,
      // Global summary-language setting, read at request time so a choice
      // made on the ImportPage is never stale.
      summary_language: getSummaryLanguage(),
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Failed to start processing job' }));
    throw new Error(err.detail || 'Failed to start processing job');
  }

  return await res.json();
}

export interface LocalizeResponse {
  summary_localized?: string;
  key_takeaways_localized?: string[];
  summary_language?: string;
}

/** Translate an already-imported project's summary + takeaways into `language`. */
export async function localizeProject(projectId: string, language: string): Promise<LocalizeResponse> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/projects/${projectId}/localize`, {
    method: 'POST',
    headers,
    body: JSON.stringify({ language, api_key: key || undefined }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Localization failed' }));
    throw new Error(err.detail || 'Localization failed');
  }

  return await res.json();
}

/* ---------------- Auto-preparation (no Generate click) ---------------- */

/** Readiness of the auto-prepared features (quiz/flashcards/exam note/...). */
export async function fetchPreparation(projectId: string): Promise<PreparationStatus | null> {
  const res = await fetch(`${API_BASE}/projects/${projectId}/preparation`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error('Failed to load preparation status');
  return await res.json();
}

/**
 * Pre-generate every still-missing feature in the background and store the
 * results. Called automatically when a project opens; each call continues
 * whatever is left, so polling this until all_ready is the whole flow.
 */
export async function prepareProject(
  projectId: string,
  retryFailed: boolean = false
): Promise<PreparationStatus> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/projects/${projectId}/prepare`, {
    method: 'POST',
    headers,
    body: JSON.stringify({ retry_failed: retryFailed }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Preparation failed' }));
    throw new Error(err.detail || 'Preparation failed');
  }

  return await res.json();
}

export async function generateExamNote(
  projectId: string,
  language?: string
): Promise<{ exam_note: ExamNote; exam_note_language?: string }> {  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/projects/${projectId}/exam-note`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      // Global summary-language setting; defaults to it when not passed.
      language: language || getSummaryLanguage(),
      api_key: key || undefined,
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Exam note generation failed' }));
    throw new Error(err.detail || 'Exam note generation failed');
  }

  return await res.json();
}

export async function generateExamQuestions(
  projectId: string,
  language?: string
): Promise<{ exam_questions: ExamQuestion[]; exam_questions_language?: string }> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/projects/${projectId}/exam-questions`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      // Global summary-language setting; defaults to it when not passed.
      summary_language: language || getSummaryLanguage(),
      api_key: key || undefined,
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Exam questions generation failed' }));
    throw new Error(err.detail || 'Exam questions generation failed');
  }

  return await res.json();
}

export async function generateMindMap(
  projectId: string,
  language?: string
): Promise<{ mindmap: MindMap; mindmap_language?: string }> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/projects/${projectId}/mindmap`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      // Global summary-language setting; defaults to it when not passed.
      summary_language: language || getSummaryLanguage(),
      api_key: key || undefined,
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Mind-map generation failed' }));
    throw new Error(err.detail || 'Mind-map generation failed');
  }

  return await res.json();
}

/**
 * Get-or-generate the interactive concept graph. Normally auto-prepared
 * in the background, so this returns the stored graph; pass force=true
 * (Regenerate button) to generate a fresh one in the same language.
 */
export async function generateConceptGraph(
  projectId: string,
  language?: string,
  force: boolean = false
): Promise<{ concept_graph: ConceptGraph; concept_graph_language?: string; generation_ms?: number }> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/projects/${projectId}/concept-graph`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      // Global summary-language setting; defaults to it when not passed.
      summary_language: language || getSummaryLanguage(),
      force,
      api_key: key || undefined,
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Concept graph generation failed' }));
    throw new Error(err.detail || 'Concept graph generation failed');
  }

  return await res.json();
}

/** Re-explain one part (chapter, takeaway, or transcript line) in simple words. */
export async function askDoubt(
  projectId: string,
  text: string,
  timestampSeconds?: number,
  language?: string
): Promise<DoubtResponse> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/projects/${projectId}/doubt`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      text,
      timestamp_seconds: timestampSeconds,
      // Global summary-language setting; defaults to it when not passed.
      summary_language: language || getSummaryLanguage(),
      api_key: key || undefined,
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => null);
    const detail = err?.detail;
    // Friendly fallback so the UI never shows a raw status or stack trace.
    throw new Error(
      typeof detail === 'string' && detail
        ? detail
        : 'Samajh nahi aaya wala explanation abhi nahi mil paya. Please try again in a moment.'
    );
  }

  return await res.json();
}

export async function fetchJobStatus(jobId: string): Promise<ProcessingJobStatus> {
  // The stored key (if any) rides along so poll-driven stepped processing
  // of chunked media can advance with the user's own key; it is never
  // stored server-side.
  const key = getStoredApiKey();
  const headers: Record<string, string> = {};
  if (key) headers['X-Gemini-Api-Key'] = key;
  const res = await fetch(`${API_BASE}/jobs/${jobId}`, { headers });
  if (!res.ok) throw new Error('Job status check failed');
  return await res.json();
}

export async function fetchKnowledgeGraph(
  projectId?: string
): Promise<{ nodes: KnowledgeGraphNode[]; links: KnowledgeGraphLink[] }> {
  const url = projectId
    ? `${API_BASE}/knowledge-graph?project_id=${encodeURIComponent(projectId)}`
    : `${API_BASE}/knowledge-graph`;
  const res = await fetch(url);
  if (!res.ok) return { nodes: [], links: [] };
  return await res.json();
}

export async function fetchNotes(projectId: string): Promise<Note[]> {
  const res = await fetch(`${API_BASE}/projects/${projectId}/notes`);
  if (!res.ok) return [];
  return await res.json();
}

export async function createNote(
  projectId: string,
  title: string,
  content: string,
  timestampSeconds?: number,
  timestampFormatted?: string
): Promise<Note> {
  const res = await fetch(`${API_BASE}/projects/${projectId}/notes`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      title,
      content,
      timestamp_seconds: timestampSeconds,
      timestamp_formatted: timestampFormatted,
    }),
  });
  if (!res.ok) throw new Error('Failed to create note');
  return await res.json();
}

export async function deleteNote(noteId: string): Promise<void> {
  await fetch(`${API_BASE}/notes/${noteId}`, { method: 'DELETE' });
}

export async function fetchBookmarks(projectId: string): Promise<Bookmark[]> {
  const res = await fetch(`${API_BASE}/projects/${projectId}/bookmarks`);
  if (!res.ok) return [];
  return await res.json();
}

export async function createBookmark(
  projectId: string,
  label: string,
  timestampSeconds: number,
  timestampFormatted: string
): Promise<Bookmark> {
  const res = await fetch(`${API_BASE}/projects/${projectId}/bookmarks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      label,
      timestamp_seconds: timestampSeconds,
      timestamp_formatted: timestampFormatted,
    }),
  });
  if (!res.ok) throw new Error('Failed to create bookmark');
  return await res.json();
}

export async function deleteBookmark(bmId: string): Promise<void> {
  await fetch(`${API_BASE}/bookmarks/${bmId}`, { method: 'DELETE' });
}

export async function searchTranscript(
  projectId: string,
  query: string
): Promise<{ query: string; count: number; matches: TranscriptSegment[] }> {
  const res = await fetch(
    `${API_BASE}/projects/${projectId}/search?q=${encodeURIComponent(query)}`
  );
  if (!res.ok) return { query, count: 0, matches: [] };
  return await res.json();
}

/* ---------------- Cross-video search (Batch 3 feature 2) ---------------- */

export interface CrossVideoSearchMatch {
  snippet: string;
  source: 'title' | 'summary' | 'takeaway' | 'chapter' | 'transcript';
  chapter_title: string | null;
  timestamp_seconds: number | null;
}

export interface CrossVideoSearchResult {
  project_id: string;
  title: string;
  matches: CrossVideoSearchMatch[];
  match_count?: number;
}

/** Search across ALL videos (titles, summaries, takeaways, chapters,
 * transcripts). Returns matches grouped by project, most matches first. */
export async function searchAllProjects(
  query: string,
  language?: string
): Promise<CrossVideoSearchResult[]> {
  const params = new URLSearchParams({ q: query });
  params.set('language', language || getSummaryLanguage());
  const res = await fetch(`${API_BASE}/projects/search?${params.toString()}`);
  if (!res.ok) {
    throw new Error('Search failed');
  }
  return await res.json();
}

export async function askMediaQuestion(
  fileId: string,
  message: string,
  history: { role: string; content: string }[]
): Promise<{ answer: string; citations: TimestampCitation[] }> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/chat`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      file_id: fileId,
      message,
      history,
      api_key: key || undefined,
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Chat query failed' }));
    throw new Error(err.detail || 'Chat query failed');
  }

  return await res.json();
}

export function getMediaStreamUrl(fileId: string): string {
  return `${API_BASE}/media/${fileId}`;
}

export async function fetchQuiz(projectId: string): Promise<Quiz | null> {
  const res = await fetch(`${API_BASE}/projects/${projectId}/quiz`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error('Failed to load quiz');
  return await res.json();
}

export async function generateQuiz(projectId: string, numQuestions: number = 8): Promise<Quiz> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/projects/${projectId}/quiz`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      num_questions: numQuestions,
      api_key: key || undefined,
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Quiz generation failed' }));
    throw new Error(err.detail || 'Quiz generation failed');
  }

  return await res.json();
}

/* ---------------- Flashcards (Batch 2 feature 3: KEYS -> FLASHCARD) ---------------- */

export async function fetchFlashcards(projectId: string): Promise<Flashcard[]> {
  const res = await fetch(`${API_BASE}/projects/${projectId}/flashcards`);
  if (res.status === 404) return [];
  if (!res.ok) throw new Error('Failed to load flashcards');
  return await res.json();
}

export async function createFlashcard(
  projectId: string,
  takeawayText: string,
  timestampSeconds?: number,
  language?: string
): Promise<Flashcard> {
  const key = getStoredApiKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (key) headers['X-Gemini-Api-Key'] = key;

  const res = await fetch(`${API_BASE}/projects/${projectId}/flashcards`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      takeaway_text: takeawayText,
      timestamp_seconds: timestampSeconds,
      // Global summary-language setting; defaults to it when not passed.
      language: language || getSummaryLanguage(),
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Flashcard creation failed' }));
    throw new Error(err.detail || 'Flashcard creation failed');
  }

  return await res.json();
}

export async function deleteFlashcard(projectId: string, cardId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/projects/${projectId}/flashcards/${cardId}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error('Failed to delete flashcard');
}
