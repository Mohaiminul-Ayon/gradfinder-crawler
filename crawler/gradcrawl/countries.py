"""What differs from country to country: when studies start, the language they may be taught in, and who pays which fee.

Everything else is the same for every country. A country needs a row here before its list (countries/*.json) is loaded.
The US has no row: its rules are the ones the rest of the code describes.
"""

import re
from calendar import month_name
from dataclasses import dataclass


@dataclass(frozen=True)
class Country:
    code: str  # ISO 3166: the start of our ids, CSRankings' countryabbrv and (upper case) OpenAlex' country_code
    fall: int  # month the intake we call "Fall" starts
    spring: int
    languages: tuple[str, ...]  # of instruction, besides English
    people: str  # "non-Dutch applicants", "Dutch students"
    foreign_fee: str = ""  # the country's own word for the fee that students from abroad pay
    one_fee: bool = False  # students from abroad pay what everyone pays, so the page needn't say whose fee it is


COUNTRIES = {
    "Germany": Country("de", 10, 4, ("german",), "german", one_fee=True),
    "Netherlands": Country("nl", 9, 2, ("dutch",), "dutch", foreign_fee="institutional"),
    "Australia": Country("au", 7, 2, (), "australian"),
    "Japan": Country("jp", 10, 4, ("japanese",), "japanese", one_fee=True),
    "Sweden": Country("se", 9, 1, ("swedish",), "swedish"),
    "Finland": Country("fi", 9, 1, ("finnish", "swedish"), "finnish"),
    "Austria": Country("at", 10, 3, ("german",), "austrian"),
    "Switzerland": Country("ch", 9, 2, ("german", "french", "italian"), "swiss"),
    "France": Country("fr", 9, 1, ("french",), "french"),
    "Italy": Country("it", 9, 2, ("italian",), "italian"),
    "Denmark": Country("dk", 9, 2, ("danish",), "danish"),
    "Norway": Country("no", 8, 1, ("norwegian",), "norwegian"),
    "Ireland": Country("ie", 9, 1, ("irish",), "irish"),
    "Belgium": Country("be", 9, 2, ("dutch", "french"), "belgian"),
}
LANGUAGES = {"english", *(x for c in COUNTRIES.values() for x in c.languages)}
_PEOPLE = "|".join(sorted({c.people for c in COUNTRIES.values()}))

# Words that name applicants from outside the country's own fee and admission area, and the ones inside it.
FROM_ABROAD = re.compile(
    rf"\binternational\b|\bnon[- ]?(?:eu|eea|efta|european|nordic|{_PEOPLE})\b|third[- ]countr|\boverseas\b"
    r"|(?:not|outside)[^.;]{0,40}\b(?:eu|eea|efta|european (?:union|economic area))\b|\bvisa\b|uni-?assist", re.I)
LOCAL = re.compile(rf"\b(?:eu|eea|efta)\b|european (?:union|economic area)|\bdomestic\b|\bstatutory\b|commonwealth[- ]supported"
                   rf"|\b(?:{_PEOPLE}) (?:students?|citizens?|nationals?|applicants?|nationality)", re.I)

# "students with a Dutch Bachelor's degree": what follows is not asked of someone with a degree from elsewhere
LOCAL_DEGREE = re.compile(rf"(?<!non-)(?<!non )\b(?:{_PEOPLE}) (?:bachelor|master|degree|diploma)", re.I)


def is_abroad(country: str | None) -> bool:
    return country not in (None, "US")


def starts(country: str) -> tuple[str, str]:
    """The months the fall and the spring intake start ("September", "February")."""
    c = COUNTRIES[country]
    return month_name[c.fall], month_name[c.spring]
