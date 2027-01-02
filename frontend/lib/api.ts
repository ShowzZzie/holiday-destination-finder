// API client for Holiday Destination Finder backend

import { getClientId } from './client-id';

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';
const API_KEY = process.env.NEXT_PUBLIC_API_KEY || '';

// Common headers for authenticated requests
function getAuthHeaders(): HeadersInit {
  const headers: HeadersInit = {};
  if (API_KEY) {
    headers['X-API-Key'] = API_KEY;
  }
  // Add client ID header for user identification
  try {
    const clientId = getClientId();
    if (clientId && clientId !== 'server-side') {
      headers['X-Client-ID'] = clientId;
    }
  } catch (e) {
    // Silently fail if client ID can't be retrieved
    console.warn('Failed to get client ID:', e);
  }
  return headers;
}

export interface SearchParams {
  origin: string;
  start: string; // YYYY-MM-DD
  end: string; // YYYY-MM-DD
  trip_length: number;
  providers: string[];
  top_n: number;
}

export interface SearchResult {
  city: string;
  country: string;
  airport: string;
  origin_airport?: string;  // Departure airport that found this flight
  avg_temp_c: number;
  avg_precip_mm_per_day: number;
  flight_price: number;
  currency: string;
  total_stops: number;
  airlines: string;
  best_departure: string;
  best_return: string;
  score: number;
}

export interface JobResponse {
  job_id: string;
}

export interface JobStatus {
  job_id: string;
  status: 'queued' | 'running' | 'done' | 'failed';
  queue_position?: number;
  processed?: number;
  total?: number;
  current?: string;
  // Multi-airport origin progress
  origin_airport?: string;
  origin_airport_idx?: number;
  origin_airport_total?: number;
  payload?: {
    meta?: any;
    results?: SearchResult[];
  };
  error?: string;
  custom_name?: string;  // User-defined custom name
  params?: {
    origin?: string;
    start?: string;
    end?: string;
    trip_length?: number;
    providers?: string[];
    top_n?: number;
  };
}

export async function startSearch(params: SearchParams): Promise<JobResponse> {
  const searchParams = new URLSearchParams({
    origin: params.origin,
    start: params.start,
    end: params.end,
    trip_length: params.trip_length.toString(),
    top_n: params.top_n.toString(),
  });

  // Add providers as multiple query params
  params.providers.forEach(provider => {
    searchParams.append('providers', provider);
  });

  const response = await fetch(`${API_BASE_URL}/search?${searchParams.toString()}`, {
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to start search: ${error}`);
  }

  return response.json();
}

export async function getJobStatus(jobId: string): Promise<JobStatus> {
  const response = await fetch(`${API_BASE_URL}/jobs/${jobId}`, {
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    if (response.status === 404) {
      throw new Error('Job not found');
    }
    const error = await response.text();
    throw new Error(`Failed to get job status: ${error}`);
  }

  return response.json();
}

export async function checkHealth(): Promise<boolean> {
  try {
    const response = await fetch(`${API_BASE_URL}/health`);
    return response.ok;
  } catch {
    return false;
  }
}

export async function cancelJob(jobId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/jobs/${jobId}/cancel`, {
    method: 'POST',
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to cancel job: ${error}`);
  }
}

export interface ResolveDepartureResponse {
  airport: string | null;
  source?: string;
  error?: string;
}

export interface GoogleFlightsUrlResponse {
  url: string | null;
  origin?: string;
  source?: string;
  resolved_airport?: string | null;
  error?: string;
}

/**
 * Resolve the cheapest departure airport when searching from a country/city umbrella.
 * Uses headless browser to load Google Flights and extract the suggested cheaper airport.
 */
export async function resolveDepartureAirport(
  origin: string,
  destination: string,
  departure: string,
  returnDate: string
): Promise<ResolveDepartureResponse> {
  const params = new URLSearchParams({
    origin,
    destination,
    departure,
    return: returnDate,
  });

  const response = await fetch(`${API_BASE_URL}/resolve-departure?${params.toString()}`, {
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to resolve departure airport: ${error}`);
  }

  return response.json();
}

export async function getGoogleFlightsUrl(params: {
  origin: string;
  destination: string;
  departure: string;
  returnDate: string;
  resolve?: boolean;
}): Promise<GoogleFlightsUrlResponse> {
  const searchParams = new URLSearchParams({
    origin: params.origin,
    destination: params.destination,
    departure: params.departure,
    return: params.returnDate,
  });

  if (params.resolve !== undefined) {
    searchParams.set('resolve', params.resolve ? 'true' : 'false');
  }

  const response = await fetch(`${API_BASE_URL}/google-flights-url?${searchParams.toString()}`, {
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to get Google Flights URL: ${error}`);
  }

  return response.json();
}

/**
 * Get searches for the current user from Supabase.
 * 
 * @param type - 'personal' for user's own searches, 'shared' for saved searches
 * @returns List of job statuses
 */
export async function getMySearches(type: 'personal' | 'shared' = 'personal'): Promise<JobStatus[]> {
  const params = new URLSearchParams({
    type,
  });

  const response = await fetch(`${API_BASE_URL}/jobs?${params.toString()}`, {
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to get searches: ${error}`);
  }

  return response.json();
}

/**
 * Save a shared search to user's saved list.
 * 
 * @param jobId - Job ID to save
 */
export async function saveSearch(jobId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/jobs/${jobId}/save`, {
    method: 'POST',
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to save search: ${error}`);
  }
}

/**
 * Remove a search from user's saved list.
 * 
 * @param jobId - Job ID to unsave
 */
export async function unsaveSearch(jobId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/jobs/${jobId}/unsave`, {
    method: 'POST',
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to unsave search: ${error}`);
  }
}

/**
 * Check if a search is saved by the current user.
 * 
 * @param jobId - Job ID to check
 * @returns True if saved, false otherwise
 */
export async function isSearchSaved(jobId: string): Promise<boolean> {
  const response = await fetch(`${API_BASE_URL}/jobs/${jobId}/saved`, {
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    // If endpoint fails, assume not saved
    return false;
  }

  const data = await response.json();
  return data.saved === true;
}

/**
 * Rename a search.
 * 
 * @param jobId - Job ID to rename
 * @param customName - New custom name (null to remove custom name and use default)
 * @param isSaved - If true, update custom_name in saved_searches (for shared queries). If false, update in search_results (only for own searches)
 */
export async function renameSearch(jobId: string, customName: string | null, isSaved: boolean = false): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/jobs/${jobId}/name`, {
    method: 'PUT',
    headers: {
      ...getAuthHeaders(),
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ custom_name: customName, is_saved: isSaved }),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to rename search: ${error}`);
  }
}

/**
 * Hide a search from Personal tab (soft delete).
 * 
 * @param jobId - Job ID to hide
 */
export async function hideSearch(jobId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/jobs/${jobId}/hide`, {
    method: 'POST',
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to hide search: ${error}`);
  }
}

/**
 * Unhide a search from Personal tab.
 * 
 * @param jobId - Job ID to unhide
 */
export async function unhideSearch(jobId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/jobs/${jobId}/unhide`, {
    method: 'POST',
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to unhide search: ${error}`);
  }
}

/**
 * Delete a saved search from Shared tab (soft delete).
 * 
 * @param jobId - Job ID to delete
 */
export async function deleteSavedSearch(jobId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/jobs/${jobId}/delete`, {
    method: 'POST',
    headers: getAuthHeaders(),
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(`Failed to delete saved search: ${error}`);
  }
}

/**
 * Get shareable URL for a job.
 * 
 * @param jobId - Job ID
 * @returns Shareable URL
 */
export function getShareableJobUrl(jobId: string): string {
  if (typeof window === 'undefined') {
    return '';
  }
  return `${window.location.origin}/?jobId=${jobId}`;
}

// ---------------------------------------------------------------- alt-origin

export interface AltOriginLeg {
  kind: 'flight' | 'bus' | 'train';
  origin: string;
  destination: string;
  price: number;
  depart: string | null;
  arrive: string | null;
  airlines: string[];
  stops: number;
  duration_min: number | null;
  route: string;
  booking_url: string | null;
  estimate: boolean;
  self_transfer: boolean;
}

export interface AltOriginOption {
  origin: string;
  origin_city: string;
  is_home: boolean;
  total: number;
  savings_vs_home: number | null;
  extra_hours_vs_home: number | null;
  door_to_door_hours: number;
  legs: AltOriginLeg[];
  warnings: string[];
  faster: AltOriginOption | null;
  ordinary_tickets: boolean;
  self_transfer_deal: AltOriginOption | null;
  google_url: string | null;
}

export interface AltOriginResult {
  home: string;
  destination: string;
  depart: string;
  return_date: string | null;
  currency: string;
  max_hours: number | null;
  home_option: AltOriginOption | null;
  options: AltOriginOption[];
  hubs_searched: string[];
  searches: number;
  bot_check: boolean;
  failed_searches: string[];
  missing_origins: string[];
  missing_reasons: Record<string, string>;
  elapsed_s: number;
}

export async function searchAltOrigins(params: {
  home: string;
  destination: string;
  departure: string;
  returnDate?: string;
  hubs?: string[];
  maxHours?: number;
}, signal?: AbortSignal): Promise<AltOriginResult> {
  const qs = new URLSearchParams({
    home: params.home,
    destination: params.destination,
    departure: params.departure,
  });
  if (params.returnDate) qs.set('return', params.returnDate);
  if (params.hubs && params.hubs.length) qs.set('hubs', params.hubs.join(','));
  if (params.maxHours) qs.set('max_hours', String(params.maxHours));

  const response = await fetch(`${API_BASE_URL}/alt-origin?${qs.toString()}`, {
    headers: getAuthHeaders(),
    signal,
  });
  if (!response.ok) {
    let detail = await response.text();
    try { detail = JSON.parse(detail).detail ?? detail; } catch { /* plain text */ }
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return response.json();
}

// ---------------------------------------------------------------- month search

export interface MonthFare {
  price: number;
  duration_min: number;
  stops: number;
  route: string;
  airlines: string[];
  depart: string | null;
  arrive: string | null;
}

export interface MonthOption {
  origin: string;
  origin_city: string;
  is_home: boolean;
  depart: string;
  return_date: string;
  days: number;
  ticket_price: number;
  transfer_price: number;
  transfer_kind: 'bus' | 'train' | 'flight' | null;
  total: number;
  savings_vs_home: number | null;
  checked: boolean;
  calendar_price: number;
  outbound: MonthFare | null;
  quicker: (MonthFare & { total: number }) | null;
  /** The cheaper but much slower flight, when a near-equal quicker one is the main option. */
  slower: (MonthFare & { total: number }) | null;
  /** Google's Cheapest tab from the home airport on the same dates. */
  home_link: string | null;
  url: string | null;
}

export interface MonthDay {
  depart: string;
  return_date: string;
  total: number;
  days: number;
  origin: string;
}

export interface MonthResult {
  home: string;
  destination: string;
  month: string;
  return_month: string | null;
  min_days: number;
  max_days: number;
  lengths_checked: number[];
  base_length: number;
  deep_origins: string[];
  currency: string;
  home_option: MonthOption | null;
  options: MonthOption[];
  days: MonthDay[];
  missing_reasons: Record<string, string>;
  failed_searches: string[];
  requests_used: number;
  requests_cached: number;
  requests_left: number | null;
  elapsed_s: number;
}

export async function searchMonth(params: {
  home: string;
  destination: string;
  month: string;
  returnMonth?: string;
  minDays: number;
  maxDays: number;
  hubs: string[];
}, signal?: AbortSignal): Promise<MonthResult> {
  const qs = new URLSearchParams({
    home: params.home,
    destination: params.destination,
    month: params.month,
    min_days: String(params.minDays),
    max_days: String(params.maxDays),
    hubs: params.hubs.join(','),
  });
  if (params.returnMonth) qs.set('return_month', params.returnMonth);

  const response = await fetch(`${API_BASE_URL}/alt-origin/month?${qs.toString()}`, {
    headers: getAuthHeaders(),
    signal,
  });
  if (!response.ok) {
    let detail = await response.text();
    try { detail = JSON.parse(detail).detail ?? detail; } catch { /* plain text */ }
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return response.json();
}
