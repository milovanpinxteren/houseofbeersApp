import { SwipeCard, SwipeVerdict } from '../api/swipe';

/**
 * Refresh-resilience for the public Bierhoppen guest funnel (`/bierhoppen`,
 * no account yet — see `src/components/guest/`). The whole session is kept
 * in `localStorage` (deliberately not `AsyncStorage`/SecureStore: this
 * route is PWA-only and the session is throwaway, not a credential) so a
 * reload mid-deck resumes instead of minting a brand new token and losing
 * the member's swipes so far.
 *
 * Cleared once the session is claimed on login/register (`AuthContext`) or
 * once the member acts on a built pack (opens the order link) — both read
 * `clearGuestSession` from here.
 */
const STORAGE_KEY = 'bierhoppen_guest';

export interface GuestSessionState {
  token: string;
  /** The full original deck, in deck order — grows when `more/` deals extra
   * cards onto an exhausted deck. */
  cards: SwipeCard[];
  /** product_id → verdict, for every card already swiped this session. */
  verdicts: Record<string, SwipeVerdict>;
  /** True once the 15-swipe checkpoint interstitial has been shown this
   * session, so a reload never re-shows it. */
  checkpointSeen?: boolean;
  /** Set while the visitor is on (or has reached) the pack form, so a reload
   * lands back there instead of resuming mid-deck or re-showing the
   * deck-exhausted choice. */
  stageHint?: 'form';
}

function hasLocalStorage(): boolean {
  return typeof window !== 'undefined' && !!window.localStorage;
}

/** The stored session, or null when there isn't one (or storage is unreachable). */
export function loadGuestSession(): GuestSessionState | null {
  if (!hasLocalStorage()) return null;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed.token !== 'string' || !Array.isArray(parsed.cards)) {
      return null;
    }
    return {
      token: parsed.token,
      cards: parsed.cards,
      verdicts: parsed.verdicts && typeof parsed.verdicts === 'object' ? parsed.verdicts : {},
      checkpointSeen: parsed.checkpointSeen === true,
      stageHint: parsed.stageHint === 'form' ? 'form' : undefined,
    };
  } catch {
    // Corrupt JSON from an older shape — treat as "no session" rather than
    // throw into the screen.
    return null;
  }
}

export function saveGuestSession(state: GuestSessionState): void {
  if (!hasLocalStorage()) return;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    // Full/blocked storage: the session just won't survive a reload.
  }
}

export function clearGuestSession(): void {
  if (!hasLocalStorage()) return;
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Nothing to clean up if we can't reach storage in the first place.
  }
}

/** The stored session's token only — what `AuthContext` needs to claim it. */
export function getStoredGuestToken(): string | null {
  return loadGuestSession()?.token ?? null;
}

/** Cards not yet swiped this session, in original deck order. */
export function remainingGuestCards(state: GuestSessionState): SwipeCard[] {
  return state.cards.filter((card) => !(card.product_id in state.verdicts));
}
