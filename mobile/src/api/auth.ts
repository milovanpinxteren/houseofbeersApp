import { apiFetch, setTokens, clearTokens } from './client';

interface RegisterData {
  email: string;
  password: string;
  password_confirm: string;
  first_name?: string;
  last_name?: string;
  /** Flyer code (?ref=CODE or typed by hand). Never blocks registration. */
  signup_code?: string;
  /** Optional second join key to the member's Shopify account (besides
   * email). Never blocks registration — an unparseable value is kept raw
   * server-side. */
  phone?: string;
}

export interface SignupCodeInfo {
  valid: boolean;
  label: string;
  points: number;
}

/**
 * What `POST /auth/register/` answers (users/views.py RegisterView.create).
 * `signup_bonus_points` is the welcome bonus that was actually awarded, and 0
 * when there was no code or the code won nothing. It is only reported here,
 * so the post-registration step has to be told now; after this response the
 * bonus is just another earned transaction in the ledger.
 */
export interface RegisterResponse {
  message: string;
  shopify_linked: boolean;
  signup_bonus_points: number;
}

interface LoginData {
  email: string;
  password: string;
}

interface LoginResponse {
  access: string;
  refresh: string;
}

/**
 * Shopify-match outcome for the current member (`users/me/` field added
 * alongside the home-screen "we can't find your orders" card). Only
 * `needs_phone` and `needs_help` ever show UI — see LinkStatusCard for why
 * `searching` and `api_error` deliberately render nothing.
 */
export type LinkStatus = 'linked' | 'needs_phone' | 'searching' | 'api_error' | 'needs_help';

interface User {
  id: number;
  email: string;
  first_name: string;
  last_name: string;
  shopify_customer_id: string | null;
  shopify_linked_at: string | null;
  date_joined: string;
  birthdate?: string | null;
  birthdate_locked?: boolean;
  is_staff?: boolean;
  link_status?: LinkStatus;
}

/** Response from `PATCH /users/me/phone/`. */
export interface PhoneLinkResponse {
  linked: boolean;
  link_status: LinkStatus;
}

export async function register(data: RegisterData): Promise<RegisterResponse> {
  return apiFetch<RegisterResponse>('/auth/register/', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

/**
 * What a flyer code is worth. Unauthenticated - it runs before the account
 * exists. The backend answers 200 with valid:false for anything it will not
 * honour, so there is no error case to special-case here.
 */
export async function lookupSignupCode(code: string): Promise<SignupCodeInfo> {
  return apiFetch<SignupCodeInfo>(
    `/auth/signup-code/${encodeURIComponent(code)}/`
  );
}

export async function login(data: LoginData): Promise<void> {
  const response = await apiFetch<LoginResponse>('/auth/login/', {
    method: 'POST',
    body: JSON.stringify(data),
  });
  await setTokens(response);
}

export async function logout(): Promise<void> {
  await clearTokens();
}

export async function getMe(): Promise<User> {
  return apiFetch<User>('/users/me/');
}

export async function requestPasswordReset(email: string): Promise<void> {
  await apiFetch('/auth/password-reset/', {
    method: 'POST',
    body: JSON.stringify({ email }),
  });
}

export async function confirmPasswordReset(
  uid: string,
  token: string,
  password: string
): Promise<{ message: string; email?: string }> {
  // email lets the reset screen hand the login form a prefilled address.
  return apiFetch<{ message: string; email?: string }>('/auth/password-reset/confirm/', {
    method: 'POST',
    body: JSON.stringify({ uid, token, password, password_confirm: password }),
  });
}

export async function syncShopify(): Promise<User> {
  return apiFetch<User>('/users/me/sync-shopify/', {
    method: 'POST',
  });
}

export async function updateProfile(data: { first_name?: string; last_name?: string }): Promise<User> {
  return apiFetch<User>('/users/me/', {
    method: 'PATCH',
    body: JSON.stringify(data),
  });
}

/**
 * Sets the date of birth (YYYY-MM-DD). The backend validates it (real date,
 * 18+) and locks it once the first birthday gift has been issued, so callers
 * should show the returned error message rather than a generic one.
 */
export async function updateBirthdate(birthdate: string): Promise<User> {
  return apiFetch<User>('/users/me/birthdate/', {
    method: 'PATCH',
    body: JSON.stringify({ birthdate }),
  });
}

/**
 * Sets the phone number used to (re)try the Shopify match by phone, for
 * members `GET /users/me/` reports as `link_status: 'needs_phone'`. The
 * backend only ever matches against a customer whose own email agrees, so
 * this cannot be used to attach a stranger's order history — phone is the
 * only identity key accepted here, by design; there is deliberately no
 * email-matching equivalent. A 400 means the number could not be parsed;
 * callers should show that message inline, not clear what was typed.
 */
export async function updatePhone(phone: string): Promise<PhoneLinkResponse> {
  return apiFetch<PhoneLinkResponse>('/users/me/phone/', {
    method: 'PATCH',
    body: JSON.stringify({ phone }),
  });
}
