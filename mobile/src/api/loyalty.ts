import { apiFetch } from './client';

export interface LoyaltySummary {
  balance: number;
  lifetime_earned: number;
  lifetime_spent: number;
  pending_redemptions: number;
  available_rewards_count: number;
}

export interface PointsBreakdownItem {
  rule_id: number;
  rule_name: string;
  rule_type: string;
  points: number;
}

export interface PointsTransaction {
  id: number;
  transaction_type: string;
  transaction_type_display: string;
  points: number;
  balance_after: number;
  description: string;
  breakdown: PointsBreakdownItem[] | null;
  reward_name: string | null;
  shopify_order_name: string;
  created_at: string;
}

export interface PointsRule {
  id: number;
  name: string;
  description: string;
  rule_type: string;
  rule_type_display: string;
  points: number;
  condition_value: string;
  multiplier: string;
  only_after_registration: boolean;
  is_active: boolean;
}

export interface Reward {
  id: number;
  name: string;
  description: string;
  reward_type: string;
  reward_type_display: string;
  points_cost: number;
  discount_amount: string | null;
  discount_percentage: string | null;
  minimum_order_value: string | null;
  is_active: boolean;
  can_redeem: boolean;
  image_url: string;
}

export interface RewardCategoryGroup {
  id: number;
  name: string;
  rewards: Reward[];
}

export interface RewardsResponse {
  categories: RewardCategoryGroup[];
  uncategorized: Reward[];
}

export interface Redemption {
  id: number;
  reward: number;
  reward_name: string;
  points_spent: number;
  status: string;
  status_display: string;
  discount_code: string;
  discount_code_used: boolean;
  created_at: string;
  expires_at: string | null;
}

export interface BirthdayReward {
  id: number;
  year: number;
  discount_code: string;
  /** 'fixed_amount' | 'percentage' — snapshotted at issue time, not live config. */
  discount_type: string;
  /** Decimal string, e.g. "10.00". Formatted for display by the caller. */
  discount_value: string | null;
  /** Storefront link that applies the code; null if none could be built. */
  cart_url: string | null;
  issued_at: string;
  expires_at: string | null;
  expired: boolean;
  /** True once Shopify reports the code was used (daily backend sweep). */
  used: boolean;
  redeemed_at: string | null;
}

/** A claimed Bierhoppen deck gift that carries a discount code (Codes tab). */
export interface GiftAward {
  id: number;
  /** Display name authored on the gift, already localized by staff. */
  gift_name: string;
  discount_code: string;
  /** Storefront link that applies the code; null if none could be built. */
  cart_url: string | null;
  /** 'fixed_amount' | 'percentage' | ... — mirrors the gift's discount config. */
  discount_type: string;
  discount_value: string | null;
  code_expires_at: string | null;
  expired: boolean;
}

export interface CodesResponse {
  redemptions: Redemption[];
  birthday_rewards: BirthdayReward[];
  /** Claimed Bierhoppen gift codes, newest first. Optional: absent on older backends. */
  gift_awards: GiftAward[];
}

export interface RedeemResult {
  success: boolean;
  error?: string;
  redemption_id?: number;
  reward_name?: string;
  points_spent?: number;
  new_balance?: number;
  discount_code?: string;
  expires_at?: string;
}

export interface SyncResult {
  success?: boolean;
  status?: 'started' | 'in_progress' | 'completed';
  sync_type?: 'partial' | 'intermediate' | 'full';
  message?: string;
  error?: string;
  points_awarded?: number;
  orders_processed?: number;
  orders_skipped?: number;
  new_balance?: number;
}

export interface SyncStatus {
  status: 'idle' | 'in_progress' | 'failed';
  last_sync: string | null;
  last_error: string;
}

export async function getLoyaltySummary(): Promise<LoyaltySummary> {
  return apiFetch<LoyaltySummary>('/loyalty/summary/');
}

export async function getTransactions(): Promise<PointsTransaction[]> {
  const response = await apiFetch<{ transactions: PointsTransaction[] }>('/loyalty/transactions/');
  return response.transactions;
}

export async function getPointsRules(): Promise<PointsRule[]> {
  const response = await apiFetch<{ rules: PointsRule[] }>('/loyalty/rules/');
  return response.rules;
}

export async function getRewards(): Promise<RewardsResponse> {
  return apiFetch<RewardsResponse>('/loyalty/rewards/');
}

/**
 * Everything that belongs in the Codes tab. Birthday gifts come from the same
 * endpoint as redemptions — older backends omit the key, hence the fallback.
 */
export async function getCodes(): Promise<CodesResponse> {
  const response = await apiFetch<CodesResponse>('/loyalty/redemptions/');
  return {
    redemptions: response.redemptions ?? [],
    birthday_rewards: response.birthday_rewards ?? [],
    gift_awards: response.gift_awards ?? [],
  };
}

export async function redeemReward(rewardId: number): Promise<RedeemResult> {
  return apiFetch<RedeemResult>('/loyalty/redeem/', {
    method: 'POST',
    body: JSON.stringify({ reward_id: rewardId }),
  });
}

export async function syncPoints(): Promise<SyncResult> {
  return apiFetch<SyncResult>('/loyalty/sync/', {
    method: 'POST',
  });
}

export async function getSyncStatus(): Promise<SyncStatus> {
  return apiFetch<SyncStatus>('/loyalty/sync/status/');
}
