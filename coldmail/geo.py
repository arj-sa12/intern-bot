"""Country and continent lookups used to filter professors by location.

OpenAlex reports institution countries as ISO 3166-1 alpha-2 codes. Users write full lowercase
names in .env (e.g. "united kingdom"), so this module maps between the two.
Continent convention: Turkey, Israel and the Gulf are in Asia; Russia and Cyprus are in Europe;
Central America and the Caribbean are in North America.
"""

from __future__ import annotations

import difflib
import re
import unicodedata

_TABLE = """
AD|andorra|europe
AE|united arab emirates|asia
AF|afghanistan|asia
AG|antigua and barbuda|north america
AI|anguilla|north america
AL|albania|europe
AM|armenia|asia
AO|angola|africa
AQ|antarctica|antarctica
AR|argentina|south america
AS|american samoa|oceania
AT|austria|europe
AU|australia|oceania
AW|aruba|north america
AX|aland islands|europe
AZ|azerbaijan|asia
BA|bosnia and herzegovina|europe
BB|barbados|north america
BD|bangladesh|asia
BE|belgium|europe
BF|burkina faso|africa
BG|bulgaria|europe
BH|bahrain|asia
BI|burundi|africa
BJ|benin|africa
BL|saint barthelemy|north america
BM|bermuda|north america
BN|brunei|asia
BO|bolivia|south america
BQ|caribbean netherlands|north america
BR|brazil|south america
BS|bahamas|north america
BT|bhutan|asia
BV|bouvet island|antarctica
BW|botswana|africa
BY|belarus|europe
BZ|belize|north america
CA|canada|north america
CC|cocos islands|asia
CD|democratic republic of the congo|africa
CF|central african republic|africa
CG|republic of the congo|africa
CH|switzerland|europe
CI|cote d'ivoire|africa
CK|cook islands|oceania
CL|chile|south america
CM|cameroon|africa
CN|china|asia
CO|colombia|south america
CR|costa rica|north america
CU|cuba|north america
CV|cape verde|africa
CW|curacao|north america
CX|christmas island|asia
CY|cyprus|europe
CZ|czechia|europe
DE|germany|europe
DJ|djibouti|africa
DK|denmark|europe
DM|dominica|north america
DO|dominican republic|north america
DZ|algeria|africa
EC|ecuador|south america
EE|estonia|europe
EG|egypt|africa
EH|western sahara|africa
ER|eritrea|africa
ES|spain|europe
ET|ethiopia|africa
FI|finland|europe
FJ|fiji|oceania
FK|falkland islands|south america
FM|micronesia|oceania
FO|faroe islands|europe
FR|france|europe
GA|gabon|africa
GB|united kingdom|europe
GD|grenada|north america
GE|georgia|asia
GF|french guiana|south america
GG|guernsey|europe
GH|ghana|africa
GI|gibraltar|europe
GL|greenland|north america
GM|gambia|africa
GN|guinea|africa
GP|guadeloupe|north america
GQ|equatorial guinea|africa
GR|greece|europe
GS|south georgia and the south sandwich islands|antarctica
GT|guatemala|north america
GU|guam|oceania
GW|guinea-bissau|africa
GY|guyana|south america
HK|hong kong|asia
HM|heard island and mcdonald islands|antarctica
HN|honduras|north america
HR|croatia|europe
HT|haiti|north america
HU|hungary|europe
ID|indonesia|asia
IE|ireland|europe
IL|israel|asia
IM|isle of man|europe
IN|india|asia
IO|british indian ocean territory|asia
IQ|iraq|asia
IR|iran|asia
IS|iceland|europe
IT|italy|europe
JE|jersey|europe
JM|jamaica|north america
JO|jordan|asia
JP|japan|asia
KE|kenya|africa
KG|kyrgyzstan|asia
KH|cambodia|asia
KI|kiribati|oceania
KM|comoros|africa
KN|saint kitts and nevis|north america
KP|north korea|asia
KR|south korea|asia
KW|kuwait|asia
KY|cayman islands|north america
KZ|kazakhstan|asia
LA|laos|asia
LB|lebanon|asia
LC|saint lucia|north america
LI|liechtenstein|europe
LK|sri lanka|asia
LR|liberia|africa
LS|lesotho|africa
LT|lithuania|europe
LU|luxembourg|europe
LV|latvia|europe
LY|libya|africa
MA|morocco|africa
MC|monaco|europe
MD|moldova|europe
ME|montenegro|europe
MF|saint martin|north america
MG|madagascar|africa
MH|marshall islands|oceania
MK|north macedonia|europe
ML|mali|africa
MM|myanmar|asia
MN|mongolia|asia
MO|macao|asia
MP|northern mariana islands|oceania
MQ|martinique|north america
MR|mauritania|africa
MS|montserrat|north america
MT|malta|europe
MU|mauritius|africa
MV|maldives|asia
MW|malawi|africa
MX|mexico|north america
MY|malaysia|asia
MZ|mozambique|africa
NA|namibia|africa
NC|new caledonia|oceania
NE|niger|africa
NF|norfolk island|oceania
NG|nigeria|africa
NI|nicaragua|north america
NL|netherlands|europe
NO|norway|europe
NP|nepal|asia
NR|nauru|oceania
NU|niue|oceania
NZ|new zealand|oceania
OM|oman|asia
PA|panama|north america
PE|peru|south america
PF|french polynesia|oceania
PG|papua new guinea|oceania
PH|philippines|asia
PK|pakistan|asia
PL|poland|europe
PM|saint pierre and miquelon|north america
PN|pitcairn islands|oceania
PR|puerto rico|north america
PS|palestine|asia
PT|portugal|europe
PW|palau|oceania
PY|paraguay|south america
QA|qatar|asia
RE|reunion|africa
RO|romania|europe
RS|serbia|europe
RU|russia|europe
RW|rwanda|africa
SA|saudi arabia|asia
SB|solomon islands|oceania
SC|seychelles|africa
SD|sudan|africa
SE|sweden|europe
SG|singapore|asia
SH|saint helena|africa
SI|slovenia|europe
SJ|svalbard and jan mayen|europe
SK|slovakia|europe
SL|sierra leone|africa
SM|san marino|europe
SN|senegal|africa
SO|somalia|africa
SR|suriname|south america
SS|south sudan|africa
ST|sao tome and principe|africa
SV|el salvador|north america
SX|sint maarten|north america
SY|syria|asia
SZ|eswatini|africa
TC|turks and caicos islands|north america
TD|chad|africa
TF|french southern territories|antarctica
TG|togo|africa
TH|thailand|asia
TJ|tajikistan|asia
TK|tokelau|oceania
TL|timor-leste|asia
TM|turkmenistan|asia
TN|tunisia|africa
TO|tonga|oceania
TR|turkey|asia
TT|trinidad and tobago|north america
TV|tuvalu|oceania
TW|taiwan|asia
TZ|tanzania|africa
UA|ukraine|europe
UG|uganda|africa
UM|united states minor outlying islands|oceania
US|united states|north america
UY|uruguay|south america
UZ|uzbekistan|asia
VA|vatican city|europe
VC|saint vincent and the grenadines|north america
VE|venezuela|south america
VG|british virgin islands|north america
VI|us virgin islands|north america
VN|vietnam|asia
VU|vanuatu|oceania
WF|wallis and futuna|oceania
WS|samoa|oceania
XK|kosovo|europe
YE|yemen|asia
YT|mayotte|africa
ZA|south africa|africa
ZM|zambia|africa
ZW|zimbabwe|africa
"""

COUNTRIES: dict[str, tuple[str, str]] = {}
NAME_TO_CODE: dict[str, str] = {}
for _line in _TABLE.strip().splitlines():
    _code, _name, _continent = _line.split("|")
    COUNTRIES[_code] = (_name, _continent)
    NAME_TO_CODE[_name] = _code

CONTINENTS = ("africa", "antarctica", "asia", "europe", "north america", "oceania", "south america")

ALIASES = {
    "usa": "united states", "us": "united states", "united states of america": "united states",
    "america": "united states",
    "uk": "united kingdom", "gb": "united kingdom", "great britain": "united kingdom",
    "britain": "united kingdom", "england": "united kingdom", "scotland": "united kingdom",
    "wales": "united kingdom", "northern ireland": "united kingdom",
    "korea": "south korea", "republic of korea": "south korea",
    "dprk": "north korea", "democratic people's republic of korea": "north korea",
    "czech republic": "czechia", "turkiye": "turkey", "russian federation": "russia",
    "viet nam": "vietnam", "uae": "united arab emirates", "emirates": "united arab emirates",
    "the netherlands": "netherlands", "holland": "netherlands",
    "ivory coast": "cote d'ivoire", "cote divoire": "cote d'ivoire",
    "macau": "macao", "hongkong": "hong kong", "hong kong sar": "hong kong",
    "prc": "china", "mainland china": "china", "people's republic of china": "china",
    "peoples republic of china": "china",
    "the gambia": "gambia", "bosnia": "bosnia and herzegovina", "lao pdr": "laos",
    "syrian arab republic": "syria", "islamic republic of iran": "iran",
    "united republic of tanzania": "tanzania", "republic of moldova": "moldova",
    "state of palestine": "palestine", "palestinian territories": "palestine",
    "holy see": "vatican city", "vatican": "vatican city", "swaziland": "eswatini",
    "burma": "myanmar", "macedonia": "north macedonia", "cabo verde": "cape verde",
    "east timor": "timor-leste", "timor leste": "timor-leste", "brunei darussalam": "brunei",
    "federated states of micronesia": "micronesia", "congo": "republic of the congo",
    "drc": "democratic republic of the congo", "dr congo": "democratic republic of the congo",
    "ksa": "saudi arabia", "kingdom of saudi arabia": "saudi arabia",
    "deutschland": "germany", "schweiz": "switzerland", "suisse": "switzerland",
    "espana": "spain", "italia": "italy", "osterreich": "austria",
}

CONTINENT_ALIASES = {
    "americas": ("north america", "south america"),
    "the americas": ("north america", "south america"),
    "latin america": ("south america",),
    "australia and oceania": ("oceania",),
    "australasia": ("oceania",),
}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " and ").replace("’", "'")
    text = re.sub(r"(?<=\b[a-z])\.", "", text)  # u.s.a. -> usa
    text = re.sub(r"[^a-z' -]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def country_name(code: str | None) -> str | None:
    entry = COUNTRIES.get((code or "").upper())
    return entry[0] if entry else None


def continent_of(code: str | None) -> str | None:
    entry = COUNTRIES.get((code or "").upper())
    return entry[1] if entry else None


def resolve_country(name: str) -> str:
    key = _norm(name)
    key = ALIASES.get(key, key)
    if key in NAME_TO_CODE:
        return NAME_TO_CODE[key]
    if len(key) == 2 and key.upper() in COUNTRIES:
        return key.upper()
    options = list(NAME_TO_CODE) + list(ALIASES)
    close = difflib.get_close_matches(key, options, n=3, cutoff=0.75)
    hint = f" Did you mean: {', '.join(close)}?" if close else ""
    raise ValueError(f"unknown country '{name}'.{hint} Run `python3 run.py --list-countries`.")


def resolve_continents(name: str) -> tuple[str, ...]:
    key = _norm(name)
    if key in CONTINENTS:
        return (key,)
    if key in CONTINENT_ALIASES:
        return CONTINENT_ALIASES[key]
    close = difflib.get_close_matches(key, list(CONTINENTS), n=2, cutoff=0.6)
    hint = f" Did you mean: {', '.join(close)}?" if close else ""
    raise ValueError(f"unknown continent '{name}'.{hint} Use one of: {', '.join(CONTINENTS)}.")


_SUFFIX_NAMES = sorted(set(NAME_TO_CODE) | set(ALIASES), key=len, reverse=True)


def guess_country_code(text: str) -> str | None:
    """Best-effort country from a free-text affiliation like 'Dept. X, Univ. of Bern, Switzerland.'"""
    if not text:
        return None
    text = re.sub(r"\S+@\S+", " ", text)
    for segment in reversed([s for s in re.split(r"[,;]", text) if s.strip()][-3:]):
        seg = _norm(re.sub(r"\d+", " ", segment))
        if not seg:
            continue
        target = ALIASES.get(seg, seg)
        if target in NAME_TO_CODE:
            return NAME_TO_CODE[target]
        for name in _SUFFIX_NAMES:
            if len(name) >= 4 and (seg.endswith(" " + name)):
                return NAME_TO_CODE[ALIASES.get(name, name)]
    return None


class GeoWeights:
    """Priority per location ("switzerland:1.3,europe:1.0,australia:0.5"). A country's own weight wins over
    its continent's; anything unlisted is 1.0. Weights only change the order, never who is allowed."""

    def __init__(self, countries: dict[str, float] | None = None, continents: dict[str, float] | None = None):
        self.countries = countries or {}
        self.continents = continents or {}

    @classmethod
    def parse(cls, text: str) -> "GeoWeights":
        countries: dict[str, float] = {}
        continents: dict[str, float] = {}
        for pair in (text or "").split(","):
            if not pair.strip():
                continue
            name, sep, value = pair.rpartition(":")
            if not sep or not name.strip():
                raise ValueError(f"LOCATION_WEIGHTS entry '{pair.strip()}' should look like name:weight")
            try:
                weight = float(value)
            except ValueError:
                raise ValueError(f"LOCATION_WEIGHTS weight '{value.strip()}' for '{name.strip()}' is not a number") from None
            if weight < 0:
                raise ValueError(f"LOCATION_WEIGHTS weight for '{name.strip()}' must not be negative")
            try:
                countries[resolve_country(name)] = weight
            except ValueError:
                try:
                    for continent in resolve_continents(name):
                        continents[continent] = weight
                except ValueError:
                    raise ValueError(f"LOCATION_WEIGHTS: '{name.strip()}' is neither a country nor a continent "
                                     "(see python3 run.py --list-countries)") from None
        return cls(countries, continents)

    def weight(self, code: str | None) -> float:
        code = (code or "").upper()
        if code in self.countries:
            return self.countries[code]
        return self.continents.get(continent_of(code) or "", 1.0)

    def describe(self) -> str:
        items = [(country_name(c) or c, w) for c, w in self.countries.items()] + list(self.continents.items())
        items.sort(key=lambda kv: -kv[1])
        return ", ".join(f"{name} {w:g}" for name, w in items) or "all locations equal"


class GeoFilter:
    """Inclusion lists are OR-ed together (a country passes if it is listed or its continent is listed).
    Exclusions always win. With no inclusion lists every country passes unless excluded."""

    def __init__(self, include_countries=(), exclude_countries=(), include_continents=(), exclude_continents=()):
        self.include_countries = set(include_countries)
        self.exclude_countries = set(exclude_countries)
        self.include_continents = set(include_continents)
        self.exclude_continents = set(exclude_continents)

    @classmethod
    def from_names(cls, include_countries, exclude_countries, include_continents, exclude_continents):
        inc_cont: list[str] = []
        exc_cont: list[str] = []
        for n in include_continents:
            inc_cont.extend(resolve_continents(n))
        for n in exclude_continents:
            exc_cont.extend(resolve_continents(n))
        return cls(
            [resolve_country(n) for n in include_countries],
            [resolve_country(n) for n in exclude_countries],
            inc_cont,
            exc_cont,
        )

    @property
    def active(self) -> bool:
        return bool(self.include_countries or self.exclude_countries or self.include_continents or self.exclude_continents)

    def allows(self, code: str | None) -> bool:
        if not code:
            return not self.active
        code = code.upper()
        continent = continent_of(code)
        if code in self.exclude_countries or (continent and continent in self.exclude_continents):
            return False
        if self.include_countries or self.include_continents:
            return code in self.include_countries or (continent in self.include_continents)
        return True

    def describe(self) -> str:
        parts = []
        if self.include_continents:
            parts.append("continents in: " + ", ".join(sorted(self.include_continents)))
        if self.include_countries:
            parts.append("countries in: " + ", ".join(sorted(country_name(c) or c for c in self.include_countries)))
        if self.exclude_continents:
            parts.append("continents out: " + ", ".join(sorted(self.exclude_continents)))
        if self.exclude_countries:
            parts.append("countries out: " + ", ".join(sorted(country_name(c) or c for c in self.exclude_countries)))
        return "; ".join(parts) if parts else "no location filter"
