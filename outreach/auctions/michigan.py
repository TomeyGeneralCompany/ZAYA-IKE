"""Complete registry of all 83 Michigan counties with Manistee as Primary."""
from __future__ import annotations

PRIMARY_COUNTY = "Manistee"

# All 83 official Michigan counties in alphabetical order
ALL_MICHIGAN_COUNTIES: tuple[str, ...] = (
    "Alcona", "Alger", "Allegan", "Alpena", "Antrim", "Arenac", "Baraga", "Barry",
    "Bay", "Benzie", "Berrien", "Branch", "Calhoun", "Cass", "Charlevoix",
    "Cheboygan", "Chippewa", "Clare", "Clinton", "Crawford", "Delta", "Dickinson",
    "Eaton", "Emmet", "Genesee", "Gladwin", "Gogebic", "Grand Traverse", "Gratiot",
    "Hillsdale", "Houghton", "Huron", "Ingham", "Ionia", "Iosco", "Iron",
    "Isabella", "Jackson", "Kalamazoo", "Kalkaska", "Kent", "Keweenaw", "Lake",
    "Lapeer", "Leelanau", "Lenawee", "Livingston", "Luce", "Mackinac", "Macomb",
    "Manistee", "Marquette", "Mason", "Mecosta", "Menominee", "Midland",
    "Missaukee", "Monroe", "Montcalm", "Montmorency", "Muskegon", "Newaygo",
    "Oakland", "Oceana", "Ogemaw", "Ontonagon", "Osceola", "Oscoda", "Otsego",
    "Ottawa", "Presque Isle", "Roscommon", "Saginaw", "St. Clair", "St. Joseph",
    "Sanilac", "Schoolcraft", "Shiawassee", "Tuscola", "Van Buren", "Washtenaw",
    "Wayne", "Wexford",
)

# Manistee pinned first for dropdowns, followed by the remaining 82 alphabetically
MICHIGAN_COUNTIES_MANISTEE_FIRST: tuple[str, ...] = (
    PRIMARY_COUNTY,
    *(c for c in ALL_MICHIGAN_COUNTIES if c != PRIMARY_COUNTY),
)

COUNTY_PRESETS: dict[str, tuple[str, ...]] = {
    "manistee_primary": ("Manistee",),
    "nw_michigan": (
        "Manistee", "Mason", "Benzie", "Lake", "Wexford", "Grand Traverse", "Leelanau", "Oceana",
    ),
    "upper_peninsula": (
        "Alger", "Baraga", "Chippewa", "Delta", "Dickinson", "Gogebic", "Houghton",
        "Iron", "Keweenaw", "Luce", "Mackinac", "Marquette", "Menominee", "Ontonagon", "Schoolcraft",
    ),
    "land_bank_hotspots": (
        "Manistee", "Muskegon", "Genesee", "Saginaw", "Bay", "Jackson", "Calhoun", "Berrien", "Wayne", "Kalamazoo",
    ),
    "northern_lower": (
        "Manistee", "Alcona", "Alpena", "Antrim", "Arenac", "Charlevoix", "Cheboygan",
        "Clare", "Crawford", "Emmet", "Gladwin", "Iosco", "Kalkaska", "Lake",
        "Missaukee", "Montmorency", "Ogemaw", "Osceola", "Oscoda", "Otsego",
        "Presque Isle", "Roscommon", "Wexford",
    ),
    "all_michigan": ALL_MICHIGAN_COUNTIES,
}

_CANONICAL_MAP = {c.lower(): c for c in ALL_MICHIGAN_COUNTIES}


def normalize_county(raw: str) -> str:
    """Match any Michigan county name (case-insensitive, strips 'County')."""
    cleaned = (raw or "").strip().removesuffix(" County").removesuffix(" county").strip()
    if not cleaned:
        return PRIMARY_COUNTY
    low = cleaned.lower()
    if low in ("st clair", "saint clair"):
        return "St. Clair"
    if low in ("st joseph", "saint joseph"):
        return "St. Joseph"
    return _CANONICAL_MAP.get(low, cleaned)


def detect_michigan_county(text: str, fallback: str = "Michigan") -> str:
    """Detect the first official Michigan county mentioned in a listing snippet."""
    low = (text or "").lower()
    # Check Manistee first since it is primary
    if "manistee" in low:
        return PRIMARY_COUNTY
    for county in ALL_MICHIGAN_COUNTIES:
        if county.lower() in low:
            return county
    return fallback
