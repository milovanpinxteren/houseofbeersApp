"""
Phone number normalization for the Shopify link's second join key.

This is a small, purpose-built sibling of houseofbeers_whatsapp's
apps/core/phone.py (PhoneNumberService.normalize) — not a port of the whole
service. That repo also handles WhatsApp-export noise (invisible bidi marks,
exotic space/dash lookalikes) this one does not need: a signup phone number
is typed by hand into a form field, not scraped out of a chat export.
"""
import re

import phonenumbers
from phonenumbers import PhoneNumberFormat


def normalize_phone(raw: str, default_region: str = 'NL') -> dict:
    """
    Parse and normalize a phone number typed at registration.

    Returns {'e164': str, 'national': str, 'search_variants': list[str],
    'is_valid': bool}. All values are '' / [] / False when the number can't
    even be parsed as *possible* — never raises.

    default_region is only a fallback for a number with no country code
    (e.g. a local NL mobile typed as '0612345678'). A number typed with an
    explicit country code (+32..., +49..., 0032..., 0049...) parses under
    its own country regardless of this value — that's how this one function
    covers the NL/BE/DE numbers this shop ships to without per-country
    branching here.

    Never raises: RegisterSerializer.create() depends on that — an
    unparseable phone must store the raw value and leave phone_e164 empty,
    never block account creation.
    """
    result = {'e164': '', 'national': '', 'search_variants': [], 'is_valid': False}
    if not raw:
        return result

    cleaned = raw.strip()
    # '0031612345678' / '0032470123456' -> '+31612345678' / '+32470123456'.
    if re.match(r'^00\d{2}', cleaned):
        cleaned = '+' + cleaned[2:]

    try:
        parsed = phonenumbers.parse(cleaned, default_region)
    except phonenumbers.NumberParseException:
        return result

    # is_possible is the parse-succeeded bar (right length/shape); is_valid
    # is the stricter "matches a real numbering plan" check. e164/variants
    # are built off "possible" (mirroring houseofbeers_whatsapp's
    # PhoneNumberService.normalize), since even a number not provably valid
    # is still worth searching Shopify for.
    if not phonenumbers.is_possible_number(parsed):
        return result

    result['is_valid'] = phonenumbers.is_valid_number(parsed)

    e164 = phonenumbers.format_number(parsed, PhoneNumberFormat.E164)
    national = re.sub(
        r'[\s\-()]', '',
        phonenumbers.format_number(parsed, PhoneNumberFormat.NATIONAL),
    )
    result['e164'] = e164
    result['national'] = national

    # Shopify stores phone numbers inconsistently depending on how they were
    # entered, so searching must try every plausible stored shape, not just
    # the canonical E.164 one.
    variants = {e164, e164.replace('+', ''), '00' + e164.replace('+', '')}
    if national:
        variants.add(national)
        if national.startswith('0'):
            variants.add(national[1:])
    variants.discard('')
    result['search_variants'] = sorted(variants, key=len, reverse=True)

    return result
