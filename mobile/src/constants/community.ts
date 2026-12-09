/**
 * The WhatsApp community invite. Sales are announced there first, so this
 * link is the handoff at the end of the signup funnel (popup -> register ->
 * group) as well as a permanent card on Home. One literal, one place: an
 * expired or rotated invite must only ever be changed here.
 */
export const WHATSAPP_COMMUNITY_URL = 'https://chat.whatsapp.com/Fxm21pECUyD0dbvJpidnXe';

/**
 * Base for a WhatsApp group invite built from a bare invite CODE (no
 * protocol, no trailing slash in the code itself). Used by `/go/group`,
 * which receives only a code in its query string -- never a full URL -- and
 * reconstructs `${WHATSAPP_INVITE_BASE_URL}${code}` itself. Keeping the host
 * as a constant means that page can never be handed an arbitrary external
 * link to open.
 */
export const WHATSAPP_INVITE_BASE_URL = 'https://chat.whatsapp.com/';
