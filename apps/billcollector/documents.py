"""Strict date-aware, bounded collection of direct document downloads."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime, timedelta
import hashlib
import re
import time
import unicodedata

from playwright.sync_api import Error as PlaywrightError

from . import baseline
from . import collection
from .collection import CollectionError
from .filtered_rows import _DATE_FORMATS
from .interrupt import RunInterrupted

LOCALES = frozenset({
    "en", "bg", "hr", "cs", "da", "de", "et", "el", "es", "fi",
    "fr", "ga", "hu", "it", "lv", "lt", "mt", "nl", "pl", "pt",
    "ro", "sk", "sl", "sv", "no", "ru", "uk", "tr", "ar", "he",
    "hi",
})

MAX_ITEMS = 200
MAX_LIMIT = 100
MAX_LATEST_N = 100
MAX_AGE_DAYS = 36500
DEFAULT_LIMIT = 20
DEFAULT_TIMEOUT_MS = 30_000
DEFAULT_EVENT_WINDOW_MS = 1_000


class DateParseError(CollectionError):
    """A sanitized full-column date parsing failure."""

    def __init__(self, message: str = "date_parse_failed", row_index: int = -1):
        self.row_index = int(row_index)
        super().__init__(message)


class CandidatesBelowMinimum(CollectionError):
    """The visible inventory did not meet its configured minimum."""

    def __init__(self, observed: int, minimum: int):
        self.observed = int(observed)
        self.minimum = int(minimum)
        super().__init__(
            "candidates_below_minimum: observed "
            f"{self.observed}, minimum {self.minimum}"
        )


def _date_error(row_index: int = -1) -> DateParseError:
    return DateParseError(
        "date_parse_failed: download_documents.fields.date "
        f"row {row_index}",
        row_index,
    )


def resolve_locale(tag: str) -> str:
    """Resolve a locale tag to its case-insensitive language subtag."""
    if not isinstance(tag, str) or not tag.strip():
        raise ValueError("unknown document date locale")
    language = re.split(r"[-_]", tag.strip(), maxsplit=1)[0].casefold()
    if language not in LOCALES:
        raise ValueError("unknown document date locale")
    return language


def _normalize_digits(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    output = []
    for character in normalized:
        if unicodedata.category(character) == "Nd":
            try:
                output.append(str(unicodedata.decimal(character)))
                continue
            except (TypeError, ValueError):
                pass
        output.append(character)
    return "".join(output)


_FOLD_TRANSLATION = str.maketrans({
    "ß": "ss", "ẞ": "SS", "æ": "ae", "Æ": "AE", "œ": "oe",
    "Œ": "OE", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L",
    "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "þ": "th",
    "Þ": "TH", "ı": "i",
})


def _fold_with_spans(value: str) -> tuple[str, list[tuple[int, int]]]:
    normalized = _normalize_digits(value)
    folded = []
    spans = []
    for index, character in enumerate(normalized):
        translated = character.translate(_FOLD_TRANSLATION)
        decomposed = unicodedata.normalize("NFD", translated)
        token = "".join(
            item for item in decomposed if not unicodedata.combining(item)
        ).casefold()
        for item in token:
            folded.append(item)
            spans.append((index, index + 1))
    return "".join(folded), spans


def _fold(value: str) -> str:
    return _fold_with_spans(value)[0]


_MONTH_DATA = {
    "en": [
        ("Jan", "January"), ("Feb", "February"), ("Mar", "March"),
        ("Apr", "April"), ("May",), ("Jun", "June"), ("Jul", "July"),
        ("Aug", "August"), ("Sep", "Sept", "September"), ("Oct", "October"),
        ("Nov", "November"), ("Dec", "December"),
    ],
    "bg": [
        ("яну", "януари"), ("фев", "февруари"), ("март",),
        ("апр", "април"), ("май",), ("юни",), ("юли",),
        ("авг", "август"), ("сеп", "септември"), ("окт", "октомври"),
        ("ное", "ноември"), ("дек", "декември"),
    ],
    "hr": [
        ("sij", "siječanj", "siječnja"), ("velj", "veljača", "veljače"),
        ("ožu", "ožujak", "ožujka"), ("tra", "travanj", "travnja"),
        ("svi", "svibanj", "svibnja"), ("lip", "lipanj", "lipnja"),
        ("srp", "srpanj", "srpnja"), ("kol", "kolovoz", "kolovoza"),
        ("ruj", "rujan", "rujna"), ("lis", "listopad", "listopada"),
        ("stu", "studeni", "studenoga"), ("pro", "prosinac", "prosinca"),
    ],
    "cs": [
        ("led", "leden", "ledna"), ("úno", "únor", "února"),
        ("bře", "březen", "března"), ("dub", "duben", "dubna"),
        ("kvě", "květen", "května"), ("červen", "června", "čvn"),
        ("července", "červenec", "čvc"), ("srp", "srpen", "srpna"),
        ("zář", "září"), ("říj", "říjen", "října"),
        ("lis", "listopad", "listopadu"), ("pro", "prosince", "prosinec"),
    ],
    "da": [
        ("jan.", "januar"), ("feb.", "februar"), ("mar.", "marts"),
        ("apr.", "april"), ("maj",), ("jun.", "juni"), ("jul.", "juli"),
        ("aug.", "august"), ("sep.", "september"), ("okt.", "oktober"),
        ("nov.", "november"), ("dec.", "december"),
    ],
    "de": [
        ("Jan", "Jan.", "Januar"), ("Feb", "Feb.", "Februar"),
        ("Mär", "März", "Mrz"), ("Apr", "Apr.", "April"), ("Mai",),
        ("Jun", "Juni"), ("Jul", "Juli"), ("Aug", "Aug.", "August"),
        ("Sep", "Sept.", "September"), ("Okt", "Okt.", "Oktober"),
        ("Nov", "Nov.", "November"), ("Dez", "Dez.", "Dezember"),
    ],
    "et": [
        ("jaan", "jaanuar"), ("veebr", "veebruar"), ("märts",),
        ("apr", "aprill"), ("mai",), ("juuni",), ("juuli",),
        ("aug", "august"), ("sept", "september"), ("okt", "oktoober"),
        ("nov", "november"), ("dets", "detsember"),
    ],
    "el": [
        ("Ιαν", "Ιανουάριος", "Ιανουαρίου"),
        ("Φεβ", "Φεβρουάριος", "Φεβρουαρίου"),
        ("Μάρ", "Μάρτιος", "Μαρ", "Μαρτίου"),
        ("Απρ", "Απρίλιος", "Απριλίου"),
        ("Μάι", "Μάιος", "Μαΐ", "Μαΐου"),
        ("Ιουν", "Ιουνίου", "Ιούν", "Ιούνιος"),
        ("Ιουλ", "Ιουλίου", "Ιούλ", "Ιούλιος"),
        ("Αυγ", "Αυγούστου", "Αύγ", "Αύγουστος"),
        ("Σεπ", "Σεπτέμβριος", "Σεπτεμβρίου"),
        ("Οκτ", "Οκτωβρίου", "Οκτώβριος"),
        ("Νοέ", "Νοέμβριος", "Νοε", "Νοεμβρίου"),
        ("Δεκ", "Δεκέμβριος", "Δεκεμβρίου"),
    ],
    "es": [
        ("ene", "enero"), ("feb", "febrero"), ("mar", "marzo"),
        ("abr", "abril"), ("may", "mayo"), ("jun", "junio"),
        ("jul", "julio"), ("ago", "agosto"), ("sept", "septiembre"),
        ("oct", "octubre"), ("nov", "noviembre"), ("dic", "diciembre"),
    ],
    "fi": [
        ("tammi", "tammik.", "tammikuu", "tammikuuta"),
        ("helmi", "helmik.", "helmikuu", "helmikuuta"),
        ("maalis", "maalisk.", "maaliskuu", "maaliskuuta"),
        ("huhti", "huhtik.", "huhtikuu", "huhtikuuta"),
        ("touko", "toukok.", "toukokuu", "toukokuuta"),
        ("kesä", "kesäk.", "kesäkuu", "kesäkuuta"),
        ("heinä", "heinäk.", "heinäkuu", "heinäkuuta"),
        ("elo", "elok.", "elokuu", "elokuuta"),
        ("syys", "syysk.", "syyskuu", "syyskuuta"),
        ("loka", "lokak.", "lokakuu", "lokakuuta"),
        ("marras", "marrask.", "marraskuu", "marraskuuta"),
        ("joulu", "jouluk.", "joulukuu", "joulukuuta"),
    ],
    "fr": [
        ("janv.", "janvier"), ("févr.", "février"), ("mars",),
        ("avr.", "avril"), ("mai",), ("juin",), ("juil.", "juillet"),
        ("août",), ("sept.", "septembre"), ("oct.", "octobre"),
        ("nov.", "novembre"), ("déc.", "décembre"),
    ],
    "ga": [
        ("Ean", "Eanáir"), ("Feabh", "Feabhra"), ("Márta",),
        ("Aib", "Aibreán"), ("Beal", "Bealtaine"), ("Meith", "Meitheamh"),
        ("Iúil",), ("Lún", "Lúnasa"), ("MFómh", "Meán Fómhair"),
        ("DFómh", "Deireadh Fómhair"), ("Samh", "Samhain"),
        ("Noll", "Nollaig"),
    ],
    "hu": [
        ("jan.", "január"), ("febr.", "február"), ("márc.", "március"),
        ("ápr.", "április"), ("máj.", "május"), ("jún.", "június"),
        ("júl.", "július"), ("aug.", "augusztus"),
        ("szept.", "szeptember"), ("okt.", "október"),
        ("nov.", "november"), ("dec.", "december"),
    ],
    "it": [
        ("gen", "gennaio"), ("feb", "febbraio"), ("mar", "marzo"),
        ("apr", "aprile"), ("mag", "maggio"), ("giu", "giugno"),
        ("lug", "luglio"), ("ago", "agosto"), ("set", "settembre"),
        ("ott", "ottobre"), ("nov", "novembre"), ("dic", "dicembre"),
    ],
    "lv": [
        ("janv.", "janvāris"), ("febr.", "februāris"), ("marts",),
        ("apr.", "aprīlis"), ("maijs",), ("jūn.", "jūnijs"),
        ("jūl.", "jūlijs"), ("aug.", "augusts"),
        ("sept.", "septembris"), ("okt.", "oktobris"),
        ("nov.", "novembris"), ("dec.", "decembris"),
    ],
    "lt": [
        ("saus.", "sausio", "sausis"), ("vas.", "vasario", "vasaris"),
        ("kov.", "kovas", "kovo"), ("bal.", "balandis", "balandžio"),
        ("geg.", "gegužė", "gegužės"), ("birž.", "birželio", "birželis"),
        ("liep.", "liepa", "liepos"), ("rugp.", "rugpjūtis", "rugpjūčio"),
        ("rugs.", "rugsėjis", "rugsėjo"), ("spal.", "spalio", "spalis"),
        ("lapkr.", "lapkritis", "lapkričio"),
        ("gruod.", "gruodis", "gruodžio"),
    ],
    "mt": [
        ("Jan", "Jannar"), ("Fra", "Frar"), ("Mar", "Marzu"),
        ("Apr", "April"), ("Mej", "Mejju"), ("Ġun", "Ġunju"),
        ("Lul", "Lulju"), ("Aww", "Awwissu"), ("Set", "Settembru"),
        ("Ott", "Ottubru"), ("Nov", "Novembru"), ("Diċ", "Diċembru"),
    ],
    "nl": [
        ("jan.", "januari"), ("feb.", "februari"), ("maart", "mrt."),
        ("apr.", "april"), ("mei",), ("jun.", "juni"), ("jul.", "juli"),
        ("aug.", "augustus"), ("sep.", "september"), ("okt.", "oktober"),
        ("nov.", "november"), ("dec.", "december"),
    ],
    "pl": [
        ("sty", "styczeń", "stycznia"), ("lut", "lutego", "luty"),
        ("mar", "marca", "marzec"), ("kwi", "kwiecień", "kwietnia"),
        ("maj", "maja"), ("cze", "czerwca", "czerwiec"),
        ("lip", "lipca", "lipiec"), ("sie", "sierpień", "sierpnia"),
        ("wrz", "wrzesień", "września"),
        ("paź", "październik", "października"),
        ("lis", "listopad", "listopada"), ("gru", "grudnia", "grudzień"),
    ],
    "pt": [
        ("jan.", "janeiro"), ("fev.", "fevereiro"), ("mar.", "março"),
        ("abr.", "abril"), ("mai.", "maio"), ("jun.", "junho"),
        ("jul.", "julho"), ("ago.", "agosto"), ("set.", "setembro"),
        ("out.", "outubro"), ("nov.", "novembro"), ("dez.", "dezembro"),
    ],
    "ro": [
        ("ian.", "ianuarie"), ("feb.", "februarie"), ("mar.", "martie"),
        ("apr.", "aprilie"), ("mai",), ("iun.", "iunie"),
        ("iul.", "iulie"), ("aug.", "august"), ("sept.", "septembrie"),
        ("oct.", "octombrie"), ("noiembrie", "nov."),
        ("dec.", "decembrie"),
    ],
    "sk": [
        ("jan", "január", "januára"), ("feb", "február", "februára"),
        ("mar", "marca", "marec"), ("apr", "apríl", "apríla"),
        ("máj", "mája"), ("jún", "júna"), ("júl", "júla"),
        ("aug", "august", "augusta"), ("sep", "september", "septembra"),
        ("okt", "október", "októbra"), ("nov", "november", "novembra"),
        ("dec", "december", "decembra"),
    ],
    "sl": [
        ("jan.", "januar"), ("feb.", "februar"), ("mar.", "marec"),
        ("apr.", "april"), ("maj",), ("jun.", "junij"), ("jul.", "julij"),
        ("avg.", "avgust"), ("sep.", "september"), ("okt.", "oktober"),
        ("nov.", "november"), ("dec.", "december"),
    ],
    "sv": [
        ("jan.", "januari"), ("feb.", "februari"), ("mars",),
        ("apr.", "april"), ("maj",), ("juni",), ("juli",),
        ("aug.", "augusti"), ("sep.", "september"), ("okt.", "oktober"),
        ("nov.", "november"), ("dec.", "december"),
    ],
    "no": [
        ("jan", "jan.", "januar"), ("feb", "feb.", "februar"),
        ("mar", "mar.", "mars"), ("apr", "apr.", "april"), ("mai",),
        ("jun", "jun.", "juni"), ("jul", "jul.", "juli"),
        ("aug", "aug.", "august"), ("sep", "sep.", "september"),
        ("okt", "okt.", "oktober"), ("nov", "nov.", "november"),
        ("des", "des.", "desember"),
    ],
    "ru": [
        ("янв.", "январь", "января"), ("февр.", "февраль", "февраля"),
        ("мар.", "март", "марта"), ("апр.", "апрель", "апреля"),
        ("май", "мая"), ("июн.", "июнь", "июня"),
        ("июл.", "июль", "июля"), ("авг.", "август", "августа"),
        ("сент.", "сентябрь", "сентября"),
        ("окт.", "октябрь", "октября"),
        ("нояб.", "ноябрь", "ноября"), ("дек.", "декабрь", "декабря"),
    ],
    "uk": [
        ("січ", "січ.", "січень", "січня"),
        ("лют", "лют.", "лютий", "лютого"),
        ("бер", "бер.", "березень", "березня"),
        ("кві", "квіт.", "квітень", "квітня"),
        ("тра", "трав.", "травень", "травня"),
        ("чер", "черв.", "червень", "червня"),
        ("лип", "лип.", "липень", "липня"),
        ("сер", "серп.", "серпень", "серпня"),
        ("вер", "вер.", "вересень", "вересня"),
        ("жов", "жовт.", "жовтень", "жовтня"),
        ("лис", "лист.", "листопад", "листопада"),
        ("гру", "груд.", "грудень", "грудня"),
    ],
    "tr": [
        ("Oca", "Ocak"), ("Şub", "Şubat"), ("Mar", "Mart"),
        ("Nis", "Nisan"), ("May", "Mayıs"), ("Haz", "Haziran"),
        ("Tem", "Temmuz"), ("Ağu", "Ağustos"), ("Eyl", "Eylül"),
        ("Eki", "Ekim"), ("Kas", "Kasım"), ("Ara", "Aralık"),
    ],
    "ar": [
        ("يناير", "كانون الثاني"), ("فبراير", "شباط"),
        ("مارس", "آذار"), ("أبريل", "نيسان"), ("مايو", "أيار"),
        ("يونيو", "حزيران"), ("يوليو", "تموز"), ("أغسطس", "آب"),
        ("سبتمبر", "أيلول"), ("أكتوبر", "تشرين الأول"),
        ("نوفمبر", "تشرين الثاني"), ("ديسمبر", "كانون الأول"),
    ],
    "he": [
        ("ינואר", "ינו׳"), ("פברואר", "פבר׳"), ("מרץ",),
        ("אפריל", "אפר׳"), ("מאי",), ("יוני",), ("יולי",),
        ("אוגוסט", "אוג׳"), ("ספטמבר", "ספט׳"),
        ("אוקטובר", "אוק׳"), ("נובמבר", "נוב׳"),
        ("דצמבר", "דצמ׳"),
    ],
    "hi": [
        ("जनवरी", "जन॰"), ("फ़रवरी", "फ़र॰"), ("मार्च",),
        ("अप्रैल",), ("मई",), ("जून",), ("जुलाई", "जुल॰"),
        ("अगस्त", "अग॰"), ("सितंबर", "सित॰"),
        ("अक्तूबर", "अक्तू॰"), ("नवंबर", "नव॰"),
        ("दिसंबर", "दिस॰"),
    ],
}


def _build_month_tokens():
    tables = {}
    for locale, months in _MONTH_DATA.items():
        tokens = {}
        ambiguous = set()
        for month, names in enumerate(months, 1):
            for name in names:
                token = _fold(name)
                if token in tokens and tokens[token] != month:
                    ambiguous.add(token)
                else:
                    tokens[token] = month
        for token in ambiguous:
            tokens.pop(token, None)
        tables[locale] = tokens
    return tables


_MONTH_TOKENS = _build_month_tokens()


def _directives(fmt: str):
    index = 0
    while index < len(fmt):
        if fmt[index] != "%":
            index += 1
            continue
        if index + 1 >= len(fmt):
            yield index, ""
            index += 1
            continue
        directive = fmt[index + 1]
        if directive == "%":
            index += 2
            continue
        yield index, directive
        index += 2


def _numeric_month_format(fmt: str) -> str:
    output = []
    index = 0
    while index < len(fmt):
        if fmt[index] != "%" or index + 1 >= len(fmt):
            output.append(fmt[index])
            index += 1
            continue
        directive = fmt[index + 1]
        if directive == "%":
            output.append("%%")
        elif directive in "Bb":
            output.append("%m")
        else:
            output.append(fmt[index:index + 2])
        index += 2
    return "".join(output)


def _replace_month_names(text: str, locale: str, count: int) -> str:
    folded, spans = _fold_with_spans(text)
    matches = []
    for token, month in _MONTH_TOKENS[locale].items():
        pattern = rf"(?<![\w]){re.escape(token)}(?![\w])"
        for match in re.finditer(pattern, folded):
            start = spans[match.start()][0]
            end = spans[match.end() - 1][1]
            matches.append((start, end, month, end - start))
    matches.sort(key=lambda item: (item[0], -item[3], item[1]))
    selected = []
    occupied = -1
    for start, end, month, _length in matches:
        if start < occupied:
            continue
        selected.append((start, end, month))
        occupied = end
        if len(selected) == count:
            break
    if len(selected) != count:
        raise ValueError("month name did not match")
    output = text
    for start, end, month in reversed(selected):
        output = output[:start] + f"{month:02d}" + output[end:]
    return output


def _has_cjk_literal(fmt: str) -> bool:
    return any(
        "\u3040" <= character <= "\u9fff"
        or "\uf900" <= character <= "\ufaff"
        for character in fmt
    )


def _without_leading_zeroes(value: str) -> str:
    return re.sub(r"(?<!\d)0+(\d+)", r"\1", value)


def _parse_explicit(text: str, fmt: str, locale: str | None) -> date:
    if not isinstance(text, str) or not isinstance(fmt, str) or not fmt:
        raise ValueError("invalid date input")
    fmt = _DATE_FORMATS.get(fmt, fmt)
    normalized = _normalize_digits(text)
    directives = list(_directives(fmt))
    month_count = sum(directive in "Bb" for _position, directive in directives)
    code = resolve_locale(locale) if locale is not None else None
    if month_count:
        code = code or "en"
        normalized = _replace_month_names(normalized, code, month_count)
        fmt = _numeric_month_format(fmt)
    parsed = datetime.strptime(normalized, fmt)
    round_trip = parsed.strftime(fmt)
    if round_trip != normalized:
        if not _has_cjk_literal(fmt) or _without_leading_zeroes(round_trip) != _without_leading_zeroes(normalized):
            raise ValueError("date round trip failed")
    return parsed.date()


def _parse_inferred(text: str) -> date:
    if not isinstance(text, str):
        raise ValueError("invalid date input")
    normalized = _normalize_digits(text)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", normalized):
        return date.fromisoformat(normalized)
    match = re.fullmatch(
        r"(\d{1,2})([/.-])(\d{1,2})\2(\d{2}|\d{4})", normalized
    )
    if match is None:
        raise ValueError("date is ambiguous or invalid")
    first, _separator, second, year_text = match.groups()
    year = int(year_text)
    if len(year_text) == 2:
        year = 2000 + year if year <= 68 else 1900 + year
    interpretations = []
    for day, month in ((int(first), int(second)), (int(second), int(first))):
        try:
            interpretations.append(date(year, month, day))
        except ValueError:
            pass
    if len(interpretations) != 1:
        raise ValueError("date is ambiguous or invalid")
    return interpretations[0]


def _parse_date(text: str, fmt: str | None, locale: str | None,
                row_index: int) -> date:
    try:
        if locale is not None:
            resolve_locale(locale)
        if fmt is None:
            return _parse_inferred(text)
        return _parse_explicit(text, fmt, locale)
    except DateParseError:
        raise
    except (TypeError, ValueError, OverflowError, re.error):
        raise _date_error(row_index) from None


def parse_date(text: str, fmt: str | None = None,
               locale: str | None = None) -> date:
    """Parse one date strictly, without guessing ambiguous numeric orders."""
    return _parse_date(text, fmt, locale, -1)


def _row_value(row: dict, *names, default=None):
    for name in names:
        if name in row:
            return row[name]
    return default


def _row_date_value(row: dict):
    return _row_value(row, "date", "date_text", "date_cell", "text")


def _row_id_value(row: dict):
    return _row_value(row, "id", "id_text", "identifier")


def _row_link_value(row: dict):
    value = _row_value(row, "link", "link_text", "anchor", "href")
    if isinstance(value, dict):
        return _row_value(value, "text", "link_text", "href", default="")
    return value


def _row_index(row: dict, fallback: int) -> int:
    value = _row_value(row, "row_index", "dom_index", "index", default=fallback)
    return value if isinstance(value, int) and not isinstance(value, bool) else fallback


def _row_label(row: dict, parsed: date) -> str:
    value = _row_value(row, "label")
    if value is None:
        value = _row_id_value(row)
    if value is None or not str(value).strip():
        value = _row_link_value(row)
    if value is None or not str(value).strip():
        value = parsed.isoformat()
    return baseline.normalize_label(value)


def candidate_key(id_text: str | None, parsed: date,
                  link_text: str) -> str:
    """Return the stable ID or date-plus-link digest for one candidate."""
    normalized_id = baseline.normalize_label(id_text)
    if normalized_id:
        return normalized_id
    normalized_link = baseline.normalize_label(link_text)
    payload = parsed.isoformat() + normalized_link
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _known_key(key: str, known_keys: frozenset[str]) -> bool:
    if key in known_keys:
        return True
    prefix = collection.source_key(collection.DEFAULT_BIND_KEY_ATTRIBUTE, "")
    return any(
        isinstance(known, str) and known.startswith(prefix)
        and known[len(prefix):] == key
        for known in known_keys
    )


def _prepare_rows(rows: Sequence[dict], *, fmt: str | None = None,
                  locale: str | None = None, require_date_parse: bool = True,
                  min_candidates: int = 1) -> tuple[int, list[dict]]:
    visible_rows = [
        (index, row) for index, row in enumerate(rows)
        if isinstance(row, dict) and row.get("visible", True) is not False
    ]
    prepared = []
    for fallback_index, row in visible_rows:
        row_index = _row_index(row, fallback_index)
        raw_date = _row_date_value(row)
        row_fmt = _row_value(row, "format", default=fmt)
        row_locale = _row_value(row, "locale", default=locale)
        if isinstance(raw_date, datetime):
            parsed = raw_date.date()
        elif isinstance(raw_date, date):
            parsed = raw_date
        else:
            try:
                parsed = _parse_date(raw_date, row_fmt, row_locale, row_index)
            except DateParseError:
                if require_date_parse:
                    raise
                continue
        link_text = _row_link_value(row)
        if not isinstance(link_text, str) or not link_text.strip():
            raise CollectionError(
                f"download_documents row {row_index} has no direct download anchor"
            )
        id_text = _row_id_value(row)
        if id_text is not None and not isinstance(id_text, str):
            raise CollectionError(
                f"download_documents row {row_index} has an invalid identifier"
            )
        normalized_id = baseline.normalize_label(id_text)
        if len(normalized_id) > collection.MAX_BIND_KEY_LENGTH:
            raise CollectionError(
                f"download_documents row {row_index} identifier exceeds 200 characters"
            )
        item = dict(row)
        item["date"] = parsed
        item["date_text"] = raw_date if isinstance(raw_date, str) else parsed.isoformat()
        item["id_text"] = id_text
        item["link_text"] = link_text
        item["label"] = _row_label(row, parsed)
        item["dom_index"] = row_index
        item["candidate_key"] = candidate_key(id_text, parsed, link_text)
        item["key"] = item["candidate_key"]
        prepared.append(item)
    observed = len(visible_rows)
    if observed < min_candidates:
        raise CandidatesBelowMinimum(observed, min_candidates)
    return observed, prepared


def _validate_selection(strategy: str, latest_n: int | None, limit: int,
                        max_age_days: int | None, min_candidates: int,
                        require_date_parse: bool) -> None:
    if strategy not in {"newest_only", "all_unseen", "latest_n"}:
        raise CollectionError("intent.strategy is invalid")
    if isinstance(limit, bool) or not isinstance(limit, int) \
            or not 1 <= limit <= MAX_LIMIT:
        raise CollectionError(f"intent.limit must be between 1 and {MAX_LIMIT}")
    if strategy == "latest_n":
        if isinstance(latest_n, bool) or not isinstance(latest_n, int) \
                or not 1 <= latest_n <= MAX_LATEST_N:
            raise CollectionError(
                f"intent.latest_n must be between 1 and {MAX_LATEST_N}"
            )
    elif latest_n is not None:
        raise CollectionError("intent.latest_n is only valid for latest_n")
    if max_age_days is not None and (
        isinstance(max_age_days, bool) or not isinstance(max_age_days, int)
        or not 1 <= max_age_days <= MAX_AGE_DAYS
    ):
        raise CollectionError(
            f"intent.max_age_days must be between 1 and {MAX_AGE_DAYS}"
        )
    if isinstance(min_candidates, bool) or not isinstance(min_candidates, int) \
            or min_candidates < 0:
        raise CollectionError("verify.min_candidates must be at least 0")
    if not isinstance(require_date_parse, bool):
        raise CollectionError("verify.require_date_parse must be a boolean")


def _select_prepared(rows: Sequence[dict], *, strategy: str,
                     latest_n: int | None, limit: int,
                     max_age_days: int | None, min_candidates: int,
                     require_date_parse: bool,
                     known_keys: frozenset[str]) -> list[dict]:
    _validate_selection(
        strategy, latest_n, limit, max_age_days, min_candidates,
        require_date_parse,
    )
    ordered = sorted(
        enumerate(rows),
        key=lambda pair: (-pair[1]["date"].toordinal(), pair[0]),
    )
    ordered_rows = [row for _index, row in ordered]
    if strategy == "newest_only":
        chosen = ordered_rows[:1]
    elif strategy == "latest_n":
        chosen = ordered_rows[:latest_n]
    else:
        chosen = ordered_rows
        if max_age_days is not None:
            cutoff = date.today() - timedelta(days=max_age_days)
            chosen = [row for row in chosen if row["date"] >= cutoff]
    selected = []
    seen = set()
    for row in chosen:
        key = row["candidate_key"]
        if key in seen or _known_key(key, known_keys):
            continue
        seen.add(key)
        selected.append(row)
        if len(selected) >= limit:
            break
    return selected


def select_candidates(rows: Sequence[dict], *, strategy: str,
                      latest_n: int | None, limit: int,
                      max_age_days: int | None, min_candidates: int,
                      require_date_parse: bool,
                      known_keys: frozenset[str]) -> list[dict]:
    """Parse, sort, guard, and deduplicate a visible document inventory."""
    _validate_selection(
        strategy, latest_n, limit, max_age_days, min_candidates,
        require_date_parse,
    )
    visible_count = sum(
        1 for row in rows
        if isinstance(row, dict) and row.get("visible", True) is not False
    )
    if visible_count > MAX_ITEMS:
        raise CollectionError(
            f"visible document row inventory exceeds its {MAX_ITEMS} item bound"
        )
    _observed, prepared = _prepare_rows(
        rows,
        require_date_parse=require_date_parse,
        min_candidates=min_candidates,
    )
    return _select_prepared(
        prepared,
        strategy=strategy,
        latest_n=latest_n,
        limit=limit,
        max_age_days=max_age_days,
        min_candidates=min_candidates,
        require_date_parse=require_date_parse,
        known_keys=frozenset(known_keys),
    )


def build_order_pattern(rows: Sequence[dict]) -> dict:
    """Build a JSON-safe observation of DOM date ordering."""
    clean = [row for row in rows if row.get("visible", True) is not False]
    if not clean:
        return {"direction": "mixed", "anomalies": [], "window": None}
    dates = [row["date"] for row in clean]
    differences = [
        (current - previous).days
        for previous, current in zip(dates, dates[1:])
    ]
    positive = sum(difference > 0 for difference in differences)
    negative = sum(difference < 0 for difference in differences)
    if positive > negative:
        direction = "asc"
    elif negative > positive:
        direction = "desc"
    else:
        direction = "mixed"
    anomalies = []
    if direction != "mixed":
        for index, difference in enumerate(differences):
            breaks = (direction == "asc" and difference < 0) or (
                direction == "desc" and difference > 0
            )
            if breaks:
                anomalies.append(baseline.normalize_label(
                    clean[index + 1].get("label", "")
                ))
    return {
        "direction": direction,
        "anomalies": anomalies,
        "window": [min(dates).isoformat(), max(dates).isoformat()],
    }


def _pattern_window(pattern: dict):
    window = pattern.get("window") if isinstance(pattern, dict) else None
    if not isinstance(window, (list, tuple)) or len(window) != 2:
        return None
    try:
        return date.fromisoformat(window[0]), date.fromisoformat(window[1])
    except (TypeError, ValueError):
        return None


def compare_order_pattern(stored: dict, observed: dict) -> list[str]:
    """Return the non-fatal order drift aspects between two observations."""
    if (not baseline.valid_order_pattern(stored)
            or not baseline.valid_order_pattern(observed)):
        return []
    warnings = []
    stored_direction = stored.get("direction")
    observed_direction = observed.get("direction")
    if stored_direction in {"asc", "desc"} \
            and observed_direction in {"asc", "desc"} \
            and stored_direction != observed_direction:
        warnings.append("direction_flip")
    stored_anomalies = Counter(
        baseline.normalize_label(value)
        for value in stored.get("anomalies", [])
    )
    observed_anomalies = Counter(
        baseline.normalize_label(value)
        for value in observed.get("anomalies", [])
    )
    if stored_anomalies != observed_anomalies:
        warnings.append("anomaly_delta")
    stored_window = _pattern_window(stored)
    observed_window = _pattern_window(observed)
    if stored_window and observed_window \
            and observed_window[0] < stored_window[0]:
        warnings.append("out_of_window")
    return warnings


def _object(value, name: str, allowed: set[str]) -> dict:
    if not isinstance(value, dict):
        raise CollectionError(f"{name} must be one object")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise CollectionError(f"unknown {name} options: {', '.join(unknown)}")
    return value


def _nonempty(value, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CollectionError(f"{name} must be a non-empty string")
    return value


def _integer(value, name: str, *, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CollectionError(f"{name} must be an integer")
    if value < minimum or maximum is not None and value > maximum:
        if maximum is None:
            raise CollectionError(f"{name} must be at least {minimum}")
        raise CollectionError(f"{name} must be between {minimum} and {maximum}")
    return value


def _validate_format(fmt) -> None:
    if not isinstance(fmt, str) or not fmt:
        raise CollectionError("documents.fields.date.format must be a non-empty string")
    if fmt in _DATE_FORMATS:
        return
    directives = list(_directives(fmt))
    if not any(directive in "dmyYjbB" for _position, directive in directives):
        raise CollectionError("documents.fields.date.format must contain a date directive")
    try:
        datetime.strptime("2000-01-01", fmt)
    except ValueError as error:
        message = str(error)
        if "bad directive" in message or "stray %" in message:
            raise CollectionError("documents.fields.date.format is invalid") from None
    except (TypeError, re.error):
        raise CollectionError("documents.fields.date.format is invalid") from None


def validate_options(options: dict) -> None:
    """Validate the complete declarative download_documents argument object."""
    options = _object(
        options, "download_documents",
        {"documents", "intent", "max_items", "timeout_ms", "event_window_ms"},
    )
    documents = _object(
        options.get("documents"), "documents", {"container", "fields"}
    )
    _nonempty(documents.get("container"), "documents.container")
    fields = _object(
        documents.get("fields"), "documents.fields", {"date", "id", "link"}
    )
    date_options = _object(
        fields.get("date"), "documents.fields.date", {"selector", "format", "locale"}
    )
    _nonempty(date_options.get("selector"), "documents.fields.date.selector")
    if "format" in date_options:
        _validate_format(date_options["format"])
    if "locale" in date_options:
        _nonempty(date_options["locale"], "documents.fields.date.locale")
        try:
            resolve_locale(date_options["locale"])
        except ValueError:
            raise CollectionError("documents.fields.date.locale is unknown") from None
    if "id" in fields:
        _nonempty(fields["id"], "documents.fields.id")
    _nonempty(fields.get("link"), "documents.fields.link")

    intent = _object(
        options.get("intent"), "intent",
        {"strategy", "sort_by", "latest_n", "limit", "max_age_days", "verify"},
    )
    strategy = intent.get("strategy")
    if strategy not in {"newest_only", "all_unseen", "latest_n"}:
        raise CollectionError("intent.strategy is invalid")
    if intent.get("sort_by", "date") != "date":
        raise CollectionError("intent.sort_by must be date")
    latest_n = intent.get("latest_n")
    limit = intent.get("limit", DEFAULT_LIMIT)
    max_age_days = intent.get("max_age_days")
    verify = _object(
        intent.get("verify", {}), "intent.verify",
        {"min_candidates", "require_date_parse"},
    )
    min_candidates = verify.get("min_candidates", 1)
    require_date_parse = verify.get("require_date_parse", True)
    _validate_selection(
        strategy, latest_n, limit, max_age_days, min_candidates,
        require_date_parse,
    )
    if "max_items" in options:
        _integer(options["max_items"], "max_items", minimum=1, maximum=MAX_ITEMS)
    timeout = options.get("timeout_ms", DEFAULT_TIMEOUT_MS)
    event = options.get("event_window_ms", DEFAULT_EVENT_WINDOW_MS)
    _integer(timeout, "timeout_ms", minimum=1, maximum=collection.MAX_DOWNLOAD_TIMEOUT_MS)
    _integer(event, "event_window_ms", minimum=1, maximum=collection.MAX_EVENT_WINDOW_MS)
    if event >= timeout:
        raise CollectionError("event_window_ms must be less than timeout_ms")


def selectors(options):
    """Expose every document selector to the recipe safety gate."""
    if not isinstance(options, dict):
        return
    documents = options.get("documents")
    if not isinstance(documents, dict):
        return
    container = documents.get("container")
    if isinstance(container, str):
        yield container
    fields = documents.get("fields")
    if not isinstance(fields, dict):
        return
    date_options = fields.get("date")
    if isinstance(date_options, dict) and isinstance(date_options.get("selector"), str):
        yield date_options["selector"]
    for name in ("id", "link"):
        if isinstance(fields.get(name), str):
            yield fields[name]


_READ_ROWS = """options => {
    const rows = document.querySelectorAll(options.container);
    const visible = node => node.getClientRects().length > 0 &&
        getComputedStyle(node).visibility === 'visible';
    const cell = (row, selector) => {
        if (!selector) return null;
        const nodes = row.querySelectorAll(selector);
        return nodes.length === 1 && visible(nodes[0])
            ? nodes[0].textContent.trim().slice(0, 201) : null;
    };
    const anchor = (row, selector) => {
        const nodes = row.querySelectorAll(selector);
        if (nodes.length !== 1 || !visible(nodes[0]) ||
            !(nodes[0] instanceof HTMLAnchorElement) ||
            !nodes[0].hasAttribute('href')) return null;
        return {text: nodes[0].textContent.trim().slice(0, 201),
            href: nodes[0].getAttribute('href')};
    };
    const inventory = Array.from(rows, (row, index) => ({
        visible: visible(row), dom_index: index,
        date: visible(row) ? cell(row, options.fields.date.selector) : null,
        id: visible(row) ? cell(row, options.fields.id) : null,
        link: visible(row) && anchor(row, options.fields.link)
            ? anchor(row, options.fields.link).text : null,
        href: visible(row) && anchor(row, options.fields.link)
            ? anchor(row, options.fields.link).href : null,
    }));
    const visibleRows = inventory.filter(row => row.visible);
    if (visibleRows.length > options.max_items) return null;
    return visibleRows;
}"""

_READ_ANCHOR = """node => {
    const visible = node.getClientRects().length > 0 &&
        getComputedStyle(node).visibility === 'visible';
    if (!visible || !(node instanceof HTMLAnchorElement) ||
        !node.hasAttribute('href')) return null;
    return {text: node.textContent.trim().slice(0, 201),
        href: node.getAttribute('href')};
}"""

_VALIDATE_SELECTORS = """selectors => selectors.forEach(
    selector => document.querySelector(selector))"""


def _read_rows(page, options, max_items: int):
    documents = options["documents"]
    fields = documents["fields"]
    argument = {
        "container": documents["container"],
        "max_items": max_items,
        "fields": {
            "date": {"selector": fields["date"]["selector"]},
            "id": fields.get("id"),
            "link": fields["link"],
        },
    }
    rows = page.evaluate(_READ_ROWS, argument)
    if rows is None:
        raise CollectionError(
            f"document row inventory exceeds its {max_items} item bound"
        )
    if not isinstance(rows, list):
        raise CollectionError("document row inventory is invalid")
    if any(not isinstance(row, dict) for row in rows):
        raise CollectionError("document row inventory returned an invalid row")
    visible_rows = [
        row for row in rows if row.get("visible", True) is not False
    ]
    if len(visible_rows) > max_items:
        raise CollectionError(
            f"visible document row inventory exceeds its {max_items} item bound"
        )
    return visible_rows


def _option_values(options: dict) -> tuple[dict, dict, int, int, int]:
    intent = options["intent"]
    return (
        options["documents"],
        intent,
        options.get("max_items", MAX_ITEMS),
        options.get("timeout_ms", DEFAULT_TIMEOUT_MS),
        options.get("event_window_ms", DEFAULT_EVENT_WINDOW_MS),
    )


def collect_documents(page, context, save_download, options, known_keys,
                      *, evidence_callback=None) -> list[dict]:
    """Preflight the full column, then download selected direct anchors."""
    validate_options(options)
    documents, intent, max_items, timeout_ms, event_ms = _option_values(options)
    verify = intent.get("verify", {})
    fields = documents["fields"]
    date_options = fields["date"]
    deadline = time.monotonic() + timeout_ms / 1000
    primary_error = None
    try:
        page.evaluate(_VALIDATE_SELECTORS, list(selectors(options)))
        raw_rows = _read_rows(page, options, max_items)
        observed, prepared = _prepare_rows(
            raw_rows,
            fmt=date_options.get("format"),
            locale=date_options.get("locale"),
            require_date_parse=verify.get("require_date_parse", True),
            min_candidates=verify.get("min_candidates", 1),
        )
        selected = _select_prepared(
            prepared,
            strategy=intent["strategy"],
            latest_n=intent.get("latest_n"),
            limit=intent.get("limit", DEFAULT_LIMIT),
            max_age_days=intent.get("max_age_days"),
            min_candidates=verify.get("min_candidates", 1),
            require_date_parse=verify.get("require_date_parse", True),
            known_keys=frozenset(known_keys),
        )
        observation = (
            build_order_pattern(prepared)
            if prepared and len(prepared) == observed
            else None
        )
        if evidence_callback is not None:
            evidence_callback({"date_order": observation})
        if selected:
            collection._require_event_budget(
                deadline, len(selected), 0, event_ms
            )
        records = []
        for index, row in enumerate(selected):
            if _read_rows(page, options, max_items) != raw_rows:
                raise CollectionError("document row inventory changed before download")
            available = collection._require_event_budget(
                deadline, len(selected), index, event_ms
            )
            row_locator = page.locator(documents["container"]).nth(row["dom_index"])
            anchor_locator = row_locator.locator(fields["link"])
            if anchor_locator.count() != 1:
                raise CollectionError(
                    f"document row {row['dom_index']} download anchor is ambiguous"
                )
            handle = anchor_locator.element_handle(timeout=available)
            if handle is None:
                raise CollectionError(
                    f"document row {row['dom_index']} download anchor disappeared"
                )
            try:
                anchor = handle.evaluate(_READ_ANCHOR)
                if anchor != {"text": row["link_text"], "href": row.get("href")}:
                    raise CollectionError(
                        f"document row {row['dom_index']} download anchor changed"
                    )

                def save(download, row=row):
                    return save_download(
                        download,
                        source_key=collection.source_key(
                            collection.DEFAULT_BIND_KEY_ATTRIBUTE,
                            row["candidate_key"],
                        ),
                    )

                records.append(collection._download_one(
                    page, context, handle, save, index, len(selected),
                    deadline, event_ms,
                ))
            except BaseException as error:
                primary_error = error
                raise
            finally:
                collection._cleanup_preserving(
                    primary_error, "document anchor disposal", handle.dispose
                )
        return records
    except RunInterrupted:
        raise
    except PlaywrightError:
        raise CollectionError("document browser control or deadline failed") from None
    except BaseException as error:
        primary_error = error
        raise
