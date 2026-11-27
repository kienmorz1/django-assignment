"""Natural-language helpers (version 1: spaCy + dateparser, no regex).

Both public functions are referenced from settings (TASK_PARSER / TASK_BREAKDOWN),
so they can be swapped for an LLM-backed version without touching the views:

    parse_task_text(text: str, today: datetime.date) -> dict
        {"title": str, "description": str, "due_date": date | None,
         "recurrence": str | None, "priority": "high" (optional)}

    break_down_task(task: Task) -> list[dict]
        [{"title": str, "description": str, "due_date": date | None, "priority": str}, ...]

The views never trust the output: every dict is validated with TaskSerializer before saving.
An LLM-backed version should raise ParserUnavailableError when it cannot run (-> HTTP 503).

Setup: pip install spacy dateparser && python -m spacy download en_core_web_sm
"""
import calendar
from datetime import date, datetime, time
from functools import lru_cache

import dateparser

TITLE_MAX = 200
MODEL = "en_core_web_sm"

UNITS = {"day": "daily", "week": "weekly", "month": "monthly", "year": "yearly"}
FREQUENCY_WORDS = {"daily": "daily", "weekly": "weekly", "monthly": "monthly", "yearly": "yearly", "annually": "yearly"}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
HIGH_PRIORITY_WORDS = {"urgent", "asap", "critical"}
LEADING_PHRASES = ("remind me to ", "remember to ", "don't forget to ", "i need to ", "i have to ", "please ")


class ParserUnavailableError(Exception):
    """The parser cannot run right now (e.g. the spaCy model is missing)."""


@lru_cache(maxsize=1)
def _nlp():
    import spacy

    try:
        return spacy.load(MODEL)
    except OSError as exc:
        raise ParserUnavailableError(f"spaCy model missing: run `python -m spacy download {MODEL}`") from exc


def _ordinal_day(text):
    """'1st' -> 1, '22nd' -> 22, anything else -> None."""
    if len(text) > 2 and text[-2:].lower() in ("st", "nd", "rd", "th") and text[:-2].isdigit():
        return int(text[:-2])
    return None


def _next_day_of_month(day, today):
    """Next date with this day of the month; the 31st in a 30-day month becomes its last day."""
    year, month = today.year, today.month
    candidate = date(year, month, min(day, calendar.monthrange(year, month)[1]))
    if candidate < today:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        candidate = date(year, month, min(day, calendar.monthrange(year, month)[1]))
    return candidate


def _parse_phrase(phrase, today):
    """'tomorrow', 'next friday', 'March 5', 'in 3 days' -> date (None if not understood)."""
    settings = {"RELATIVE_BASE": datetime.combine(today, time()), "PREFER_DATES_FROM": "future"}
    parsed = dateparser.parse(phrase, settings=settings)
    return parsed.date() if parsed else None


def parse_task_text(text, today):
    """Turn a plain-English sentence into a task dictionary. See the module docstring."""
    original = " ".join(str(text).split())
    doc = _nlp()(original)

    drop = set()  # token indexes that are NOT part of the title
    recurrence = None
    due_date = None
    priority = None

    # 1. recurrence: "every month", "each week", "every monday", "every 2 weeks", "daily"
    for i, token in enumerate(doc):
        word = token.lower_
        nxt = doc[i + 1].lower_ if i + 1 < len(doc) else ""
        if word in ("every", "each") and nxt in UNITS:
            recurrence, drop = UNITS[nxt], drop | {i, i + 1}
        elif word in ("every", "each") and nxt in WEEKDAYS:
            recurrence, drop = f"weekly on {nxt}", drop | {i, i + 1}
            due_date = due_date or _parse_phrase(nxt, today)
        elif word == "every" and nxt.isdigit() and i + 2 < len(doc) and doc[i + 2].lemma_ in UNITS:
            unit = doc[i + 2].lemma_
            recurrence, drop = f"every {nxt} {unit}s", drop | {i, i + 1, i + 2}
        elif word in FREQUENCY_WORDS:
            recurrence, drop = FREQUENCY_WORDS[word], drop | {i}
        elif word in HIGH_PRIORITY_WORDS:
            priority, drop = "high", drop | {i}

    # 2. due date: spaCy finds the date phrase, then we turn it into a real date
    for ent in doc.ents:
        if ent.label_ not in ("DATE", "ORDINAL"):
            continue
        drop.update(range(ent.start, ent.end))
        if due_date is None:
            days = [d for d in (_ordinal_day(t.text) for t in ent) if d]
            if days:  # "the 1st (of every month)": dateparser cannot do this one
                due_date = _next_day_of_month(days[0], today) if 1 <= days[0] <= 31 else None
            elif not any(t.lower_ in ("every", "each") for t in ent):
                due_date = _parse_phrase(ent.text, today)

    # 3. title: everything left, minus the preposition/article in front of a removed phrase ("on the", "by")
    for i in sorted(drop):
        j = i - 1
        while j >= 0 and j not in drop and doc[j].pos_ in ("ADP", "DET") and doc[j].lower_ not in ("a", "an"):
            drop.add(j)
            j -= 1
    title = "".join(t.text_with_ws for i, t in enumerate(doc) if i not in drop)
    title = " ".join(title.split()).strip(" ,;:.-")
    for phrase in LEADING_PHRASES:
        if title.lower().startswith(phrase):
            title = title[len(phrase):]
    title = title.strip(" ,;:.-") or original
    title = (title[0].upper() + title[1:])[:TITLE_MAX]

    result = {"title": title, "description": original, "due_date": due_date, "recurrence": recurrence}
    if priority:
        result["priority"] = priority
    return result


def break_down_task(task):
    """Split a task into subtask dictionaries.

    "Plan trip, book flights and pack bags" -> one subtask per part.
    A title with a single part gets a Plan / Do / Review template instead.
    """
    text = task.title
    for separator in (";", "&", " and ", " then "):
        text = text.replace(separator, ",")
    parts = [part.strip(" .") for part in text.split(",") if part.strip(" .")]

    if len(parts) >= 2:
        steps = [(p[0].upper() + p[1:], f"{p} (part of: {task.title})") for p in parts]
    else:
        steps = [
            (f"Plan: {task.title}", f"Decide what is needed for: {task.title}"),
            (f"Do: {task.title}", f"Carry out: {task.title}"),
            (f"Review: {task.title}", f"Check the result of: {task.title}"),
        ]
    return [
        {"title": title[:TITLE_MAX], "description": description, "due_date": task.due_date, "priority": task.priority}
        for title, description in steps
    ]
