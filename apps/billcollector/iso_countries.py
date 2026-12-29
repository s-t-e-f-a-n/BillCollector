# -*- coding: utf-8 -*-
"""ISO 3166-1 alpha-2 country codes for recipe catalog entries.

The ``country`` key of a catalog entry records the country the service
operates in (e.g. ``bge`` is ``US``, ``datev`` is ``DE``) - not the
contributor's country. The canonical list is the 249 officially-assigned
ISO 3166-1 alpha-2 codes; the user-assigned Kosovo code ``XK`` is not
ISO-official and is deliberately excluded. The app catalog gate imports this
module as its single source of truth; the recipes repo's CI gate
(``tools/validate_catalog.py``) embeds the same 249 codes and is covered by the
optional canonical-validator comparison test.
"""

# The 249 officially-assigned ISO 3166-1 alpha-2 codes (sorted).
ISO_COUNTRY_CODES = (
    "AD", "AE", "AF", "AG", "AI", "AL", "AM", "AO", "AQ", "AR",
    "AS", "AT", "AU", "AW", "AX", "AZ", "BA", "BB", "BD", "BE",
    "BF", "BG", "BH", "BI", "BJ", "BL", "BM", "BN", "BO", "BQ",
    "BR", "BS", "BT", "BV", "BW", "BY", "BZ", "CA", "CC", "CD",
    "CF", "CG", "CH", "CI", "CK", "CL", "CM", "CN", "CO", "CR",
    "CU", "CV", "CW", "CX", "CY", "CZ", "DE", "DJ", "DK", "DM",
    "DO", "DZ", "EC", "EE", "EG", "EH", "ER", "ES", "ET", "FI",
    "FJ", "FK", "FM", "FO", "FR", "GA", "GB", "GD", "GE", "GF",
    "GG", "GH", "GI", "GL", "GM", "GN", "GP", "GQ", "GR", "GS",
    "GT", "GU", "GW", "GY", "HK", "HM", "HN", "HR", "HT", "HU",
    "ID", "IE", "IL", "IM", "IN", "IO", "IQ", "IR", "IS", "IT",
    "JE", "JM", "JO", "JP", "KE", "KG", "KH", "KI", "KM", "KN",
    "KP", "KR", "KW", "KY", "KZ", "LA", "LB", "LC", "LI", "LK",
    "LR", "LS", "LT", "LU", "LV", "LY", "MA", "MC", "MD", "ME",
    "MF", "MG", "MH", "MK", "ML", "MM", "MN", "MO", "MP", "MQ",
    "MR", "MS", "MT", "MU", "MV", "MW", "MX", "MY", "MZ", "NA",
    "NC", "NE", "NF", "NG", "NI", "NL", "NO", "NP", "NR", "NU",
    "NZ", "OM", "PA", "PE", "PF", "PG", "PH", "PK", "PL", "PM",
    "PN", "PR", "PS", "PT", "PW", "PY", "QA", "RE", "RO", "RS",
    "RU", "RW", "SA", "SB", "SC", "SD", "SE", "SG", "SH", "SI",
    "SJ", "SK", "SL", "SM", "SN", "SO", "SR", "SS", "ST", "SV",
    "SX", "SY", "SZ", "TC", "TD", "TF", "TG", "TH", "TJ", "TK",
    "TL", "TM", "TN", "TO", "TR", "TT", "TV", "TW", "TZ", "UA",
    "UG", "UM", "US", "UY", "UZ", "VA", "VC", "VE", "VG", "VI",
    "VN", "VU", "WF", "WS", "YE", "YT", "ZA", "ZM", "ZW",
)

# Membership set (the tuple is the canonical, ordered form).
_ISO_COUNTRY_SET = frozenset(ISO_COUNTRY_CODES)


def normalize_country(value) -> str | None:
    """The uppercased ISO 3166-1 alpha-2 code for ``value``, or ``None``
    when it is not a valid code.

    Accepts any input: non-strings and empty values are rejected, and a
    string is trimmed and uppercased before being checked against the 249
    official codes. So ``"us"`` and ``"  US "`` both normalize to ``"US"``
    while ``"USA"``, ``"xk"`` and ``None`` all yield ``None``."""
    if not isinstance(value, str):
        return None
    code = value.strip().upper()
    return code if code in _ISO_COUNTRY_SET else None
