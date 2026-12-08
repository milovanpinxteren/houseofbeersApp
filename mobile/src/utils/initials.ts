/**
 * Initials for the avatar circles (profile identity card, header button).
 *
 * Shape-typed instead of importing the AuthContext `User`: the interface is
 * private to that module and the only thing an avatar needs is a name.
 */
type NamedUser = {
  first_name?: string | null;
  last_name?: string | null;
  email?: string | null;
};

/**
 * One or two uppercase letters, or null when there is nothing to show at all.
 *
 * Email is the fallback because a Shopify-linked member can exist without a
 * name. Callers decide what "nothing" looks like: the profile card prints a
 * '?', the header button swaps in a person icon.
 */
export function getUserInitials(user: NamedUser | null | undefined): string | null {
  const first = user?.first_name?.trim()?.[0] || '';
  const last = user?.last_name?.trim()?.[0] || '';
  if (first || last) return `${first}${last}`.toUpperCase();
  const emailInitial = user?.email?.[0];
  return emailInitial ? emailInitial.toUpperCase() : null;
}
