/**
 * Shopify's CDN serves product images at their original size — routinely
 * 1–3 MB for a bottle shot we render 150pt wide. The CDN resizes on the fly
 * from a `width` query parameter, so asking for the size we actually draw is
 * the single biggest perceived-speed win available to us.
 *
 * Non-Shopify URLs (and empty ones) are returned untouched, so this is safe
 * to wrap around any product image.
 */
export function shopifyImage(url: string | null | undefined, width: number): string {
  if (!url) return '';
  if (!url.includes('cdn.shopify.com')) return url;

  const split = url.indexOf('?');
  const path = split === -1 ? url : url.slice(0, split);
  const query = split === -1 ? '' : url.slice(split + 1);

  // Keep whatever Shopify already put there (notably the `v=` cache buster)
  // and replace any width we or someone else asked for before.
  const params = query
    .split('&')
    .filter((part) => part.length > 0 && !part.startsWith('width='));
  params.push(`width=${Math.round(width)}`);

  return `${path}?${params.join('&')}`;
}

/** Rendered widths Bierhoppen asks the CDN for. */
export const IMAGE_WIDTH = {
  /** Full-bleed deck card image (the photo IS the card background). */
  card: 900,
  /** 56pt liked-list thumbnail and the 44pt recap thumbnail. */
  thumb: 144,
} as const;
