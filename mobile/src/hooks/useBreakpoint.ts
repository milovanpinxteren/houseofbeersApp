import { useWindowDimensions } from 'react-native';

// The app's only two breakpoints. Every screen that reacts to a wide browser
// window (the PWA at app.houseofbeers.nl, increasingly opened from desktop
// via the Shopify account icon) branches on one of these two numbers. New
// code must import these constants / this hook rather than inventing its
// own threshold — before this hook existed, four auth screens and the
// livestream screen each hardcoded "900" locally.
export const BREAKPOINT_MEDIUM = 600;
export const BREAKPOINT_DESKTOP = 900;

export interface Breakpoint {
  width: number;
  /** >= 600px: tablet-ish widths and up. */
  isMedium: boolean;
  /** >= 900px: desktop PWA / wide browser window. */
  isDesktop: boolean;
}

/**
 * Live breakpoint state. Uses useWindowDimensions (not a module-scope
 * Dimensions.get() snapshot) so it reacts to a live browser resize on web.
 */
export function useBreakpoint(): Breakpoint {
  const { width } = useWindowDimensions();
  return {
    width,
    isMedium: width >= BREAKPOINT_MEDIUM,
    isDesktop: width >= BREAKPOINT_DESKTOP,
  };
}
