"""Benchmark transcription models — accuracy and cost comparison.

Generates test audio via TTS, then transcribes with each model and compares:
  - Keyword accuracy on domain-specific terms
  - Latency (avg, median, p95, std dev)
  - Cost per call (estimated)
  - Consistency across rounds (same phrase, same result?)

NOTE: Some phrases are in German. The product itself supports only EN/RU, but
German is kept here on purpose because this benchmark specifically exercises
Whisper's handling of umlauts (ä/ö/ü), the ß ligature, and long compound nouns
— the hardest phonetic surface in any language the STT models see. Keeping these
phrases lets us spot regressions in the underlying STT engine, independent of
the product's supported UI languages.

Tests gpt-4o-transcribe, gpt-4o-mini-transcribe, and whisper-1 — all three
are supported as transcription sub-models in the Realtime API session config,
so switching is a one-line change with no architectural impact.

Two modes:
  1. TTS mode (default) — generates clean audio via OpenAI TTS.
     Best-case ceiling, no phone-line artifacts.
  2. Real audio mode (--audio-dir) — uses phone-degraded recordings
     collected by collect_real_audio.py.  Tests real mulaw/8kHz codec.

Usage:
    # TTS mode (default)
    cd backend && uv run python -m tests.manual.bench_transcription_models --rounds 5

    # Real audio mode (after running collect_real_audio.py)
    cd backend && uv run python -m tests.manual.bench_transcription_models \
        --audio-dir ./real_audio --rounds 3

    # Specific models only
    cd backend && uv run python -m tests.manual.bench_transcription_models \
        --models gpt-4o-transcribe gpt-4o-mini-transcribe

Requires OPENAI_API_KEY environment variable.
"""

import argparse
import asyncio
import math
import os
import statistics
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from openai import AsyncOpenAI

# ---------------------------------------------------------------------------
# Test phrases — STT phonetic edge cases.
#
# Each phrase has "must_contain" keywords (case-insensitive) that target
# known STT failure modes.  Keyword matching accepts:
#   - ß / ss equivalence (Weißbier ↔ Weissbier)
#   - Umlaut / digraph equivalence (ü ↔ ue, ö ↔ oe, ä ↔ ae)
#
# Numbers are expected as DIGITS (all STT models output "42" not "forty-two").
#
# German phrases below are intentionally retained even though the product
# supports only EN/RU — they're the toughest phonetic stress test for Whisper
# (umlauts, ß, long compound nouns). `language=None` lets Whisper autodetect
# the language instead of forcing a product-supported code.
# ---------------------------------------------------------------------------

TEST_PHRASES = [
    # --- German compound nouns & food terms ---
    {
        "id": "schweinshaxe_en",
        "text": "How much does the Schweinshaxe cost?",
        "must_contain": ["schweinshaxe"],
        "language": "en",
        "tts_voice": "echo",
        "domain": "German menu item in English",
        "category": "compound_noun",
    },
    {
        "id": "tageskarte_de",
        "text": "Können Sie mir die Tageskarte empfehlen?",
        "must_contain": ["tageskarte", "empfehlen"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "German daily specials request",
        "category": "compound_noun",
    },
    {
        "id": "mixed_order",
        "text": "I'll have the Wiener Schnitzel and a Weißbier, please.",
        "must_contain": ["wiener", "schnitzel", "weißbier"],
        "language": "en",
        "tts_voice": "echo",
        "domain": "English order with German food/drink",
        "category": "compound_noun",
    },
    {
        "id": "dietary_de",
        "text": "Haben Sie glutenfreie Optionen auf der Speisekarte?",
        "must_contain": ["glutenfreie", "speisekarte"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "German dietary question",
        "category": "compound_noun",
    },
    {
        "id": "handwerker_de",
        "text": "Die Handwerkerrechnung über dreihundertfünfzig Euro ist noch offen.",
        "must_contain": ["handwerkerrechnung", "350"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "German invoice compound noun + number",
        "category": "compound_noun",
    },
    {
        "id": "versicherung_de",
        "text": "Können Sie mir meine Versicherungsnummer durchgeben?",
        "must_contain": ["versicherungsnummer"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "German insurance compound noun",
        "category": "compound_noun",
    },
    # --- German proper nouns & business names ---
    {
        "id": "restaurant_name_en",
        "text": "Is this Gasthaus Zum Goldenen Hirsch on Rindermarkt?",
        "must_contain": ["gasthaus", "goldenen", "hirsch", "rindermarkt"],
        "language": "en",
        "tts_voice": "echo",
        "domain": "German restaurant name in English",
        "category": "proper_noun",
    },
    {
        "id": "hirschstube_en",
        "text": "I'd like to book the Hirschstube for a private event with 40 guests.",
        "must_contain": ["hirschstube", "private", "40"],
        "language": "en",
        "tts_voice": "echo",
        "domain": "German room name + number",
        "category": "proper_noun",
    },
    {
        "id": "business_name_de",
        "text": "Ich rufe von der Württembergischen Landessparkasse an.",
        "must_contain": ["württembergischen", "landessparkasse"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "German bank name with umlaut",
        "category": "proper_noun",
    },
    {
        "id": "doctor_de",
        "text": "Ich habe einen Termin bei Frau Doktor Müller-Lüdenscheid um 14 Uhr.",
        "must_contain": ["müller-lüdenscheid", "14"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "Hyphenated German surname with umlauts",
        "category": "proper_noun",
    },
    # --- German addresses & postal codes ---
    {
        "id": "address_de",
        "text": "Die Adresse ist Königstraße 42, 70173 Stuttgart.",
        "must_contain": ["königstraße", "42", "70173", "stuttgart"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "German street address with postal code",
        "category": "address",
    },
    {
        "id": "address_swiss",
        "text": "Wir sind in der Bahnhofstrasse 25, 8001 Zürich.",
        "must_contain": ["bahnhofstrasse", "25", "8001", "zürich"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "Swiss address with Zürich",
        "category": "address",
    },
    {
        "id": "address_austrian",
        "text": "Bitte senden Sie es an Kärntner Straße 17, 1010 Wien.",
        "must_contain": ["kärntner", "17", "1010", "wien"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "Austrian address in Vienna",
        "category": "address",
    },
    # --- Numbers, times, phone numbers ---
    {
        "id": "callback_en",
        "text": "Can you call me back tomorrow at 2 PM to confirm the reservation?",
        "must_contain": ["call", "back", "tomorrow", "2"],
        "language": "en",
        "tts_voice": "echo",
        "domain": "English callback with time",
        "category": "number",
    },
    {
        "id": "phone_de",
        "text": "Meine Telefonnummer ist 089 55 12 34 67.",
        "must_contain": ["089", "55", "12", "34", "67"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "Munich phone number",
        "category": "number",
    },
    {
        "id": "large_number_de",
        "text": "Die Gesamtkosten betragen zweitausenddreihundertfünfundvierzig Euro.",
        "must_contain": ["2345", "euro"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "Spoken German number → digits",
        "category": "number",
    },
    {
        "id": "date_de",
        "text": "Der Termin ist am dreiundzwanzigsten März zweitausendsechsundzwanzig.",
        "must_contain": ["23", "2026"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "Spoken German date → digits",
        "category": "number",
    },
    # --- Umlauts & special characters ---
    {
        "id": "umlauts_de",
        "text": "Für die Rücküberweisung benötigen wir Ihre Kontonummer.",
        "must_contain": ["rücküberweisung", "kontonummer"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "Double umlaut compound noun",
        "category": "umlaut",
    },
    {
        "id": "groessen_de",
        "text": "Die verfügbaren Größen sind S, M, L und XL.",
        "must_contain": ["größen"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "ö + ß in one word",
        "category": "umlaut",
    },
    # --- Reservation & conversation flow ---
    {
        "id": "reservation_de",
        "text": "Ich möchte einen Tisch für Samstagabend reservieren.",
        "must_contain": ["tisch", "samstagabend", "reservieren"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "German reservation request",
        "category": "conversation",
    },
    {
        "id": "hours_en",
        "text": "What are the opening hours on Saturday?",
        "must_contain": ["opening", "hours", "saturday"],
        "language": "en",
        "tts_voice": "echo",
        "domain": "English hours question",
        "category": "conversation",
    },
    {
        "id": "parking_de",
        "text": "Gibt es einen Parkplatz in der Nähe, vielleicht am Rindermarkt?",
        "must_contain": ["parkplatz", "rindermarkt"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "German parking question with place name",
        "category": "conversation",
    },
    {
        "id": "complaint_de",
        "text": "Die Klimaanlage in Zimmer dreihundertzwölf funktioniert nicht richtig.",
        "must_contain": ["klimaanlage", "312"],
        "language": None,  # German phrase — let Whisper autodetect
        "tts_voice": "echo",
        "domain": "German complaint with room number",
        "category": "conversation",
    },
    {
        "id": "transfer_en",
        "text": "Could you please transfer me to the Geschäftsführung?",
        "must_contain": ["transfer", "geschäftsführung"],
        "language": "en",
        "tts_voice": "echo",
        "domain": "English request with German department name",
        "category": "conversation",
    },
]

TRANSCRIPTION_MODELS = ["gpt-4o-transcribe", "gpt-4o-mini-transcribe", "whisper-1"]

# Pricing per minute (from OpenAI pricing page — Mar 2026).
PRICING_PER_MIN = {
    "gpt-4o-transcribe": 0.006,
    "gpt-4o-mini-transcribe": 0.003,
    "whisper-1": 0.006,
}

# Estimated user speech time per typical call (minutes).
AVG_USER_SPEECH_MIN = 0.5

# Category labels for the per-category accuracy breakdown.
CATEGORY_LABELS = {
    "compound_noun": "Compound nouns",
    "proper_noun": "Proper nouns & names",
    "address": "Addresses & postal codes",
    "number": "Numbers, times, phones",
    "umlaut": "Umlauts & special chars",
    "conversation": "Conversation flow",
}


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class TranscriptionResult:
    model: str
    phrase_id: str
    round_num: int
    original_text: str
    transcribed_text: str
    must_contain: list[str]
    keywords_found: list[str]
    keywords_missed: list[str]
    keyword_accuracy: float  # 0.0 - 1.0
    latency_ms: float
    audio_duration_s: float


@dataclass
class ModelSummary:
    model: str
    total_phrases: int
    rounds: int
    avg_keyword_accuracy: float
    stddev_keyword_accuracy: float
    perfect_phrases: int
    total_keywords: int
    keywords_found: int
    keywords_missed: int
    avg_latency_ms: float
    median_latency_ms: float
    stddev_latency_ms: float
    p95_latency_ms: float
    cost_per_call_usd: float
    # Unique missed keywords: {(phrase_id, keyword): count across rounds}
    failed_keywords: dict[tuple[str, str], int] = field(default_factory=dict)
    # Per-category accuracy: {category: avg_accuracy}
    category_accuracy: dict[str, float] = field(default_factory=dict)
    # Consistency: fraction of phrases that gave identical results every round
    consistency_rate: float = 0.0


# ---------------------------------------------------------------------------
# Audio generation
# ---------------------------------------------------------------------------


async def generate_audio(client: AsyncOpenAI, text: str, voice: str = "echo") -> tuple[bytes, float]:
    """Generate audio via OpenAI TTS. Returns (audio_bytes, duration_seconds)."""
    response = await client.audio.speech.create(
        model="tts-1",
        voice=voice,
        input=text,
        response_format="mp3",
    )
    audio_bytes = response.content

    # Estimate duration from MP3 file size (rough: ~16KB/s for tts-1 mp3).
    duration_s = len(audio_bytes) / 16000.0
    return audio_bytes, duration_s


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------


async def transcribe_audio(
    client: AsyncOpenAI,
    audio_bytes: bytes,
    model: str,
    language: str | None = None,
) -> tuple[str, float]:
    """Transcribe audio with the given model. Returns (text, latency_ms)."""
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
        f.write(audio_bytes)
        temp_path = f.name

    try:
        start = time.perf_counter()
        transcript = await client.audio.transcriptions.create(
            model=model,
            file=Path(temp_path),
            language=language,
        )
        latency_ms = (time.perf_counter() - start) * 1000
        return transcript.text, latency_ms
    finally:
        Path(temp_path).unlink()


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

# Build umlaut equivalence map.
_UMLAUT_MAP = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}


def _normalize_for_match(text: str) -> str:
    """Lowercase and expand umlauts so 'Größen' matches 'groessen'."""
    t = text.lower()
    for umlaut, digraph in _UMLAUT_MAP.items():
        t = t.replace(umlaut, digraph)
    return t


def _keyword_matches(keyword: str, transcribed_lower: str, transcribed_normalized: str) -> bool:
    """Check if keyword appears in transcription (with umlaut/ß equivalence)."""
    kw_lower = keyword.lower()
    kw_normalized = _normalize_for_match(keyword)

    # Direct match (preserving umlauts).
    if kw_lower in transcribed_lower:
        return True

    # Normalized match (ü→ue, ß→ss, etc.).
    return kw_normalized in transcribed_normalized


def evaluate_transcription(
    model: str,
    phrase: dict,
    transcribed_text: str,
    latency_ms: float,
    audio_duration_s: float,
    round_num: int,
) -> TranscriptionResult:
    """Evaluate a transcription against expected keywords."""
    text_lower = transcribed_text.lower()
    text_normalized = _normalize_for_match(transcribed_text)
    must_contain = phrase["must_contain"]

    found = []
    missed = []
    for kw in must_contain:
        if _keyword_matches(kw, text_lower, text_normalized):
            found.append(kw)
        else:
            missed.append(kw)

    accuracy = len(found) / len(must_contain) if must_contain else 1.0

    return TranscriptionResult(
        model=model,
        phrase_id=phrase["id"],
        round_num=round_num,
        original_text=phrase["text"],
        transcribed_text=transcribed_text,
        must_contain=must_contain,
        keywords_found=found,
        keywords_missed=missed,
        keyword_accuracy=accuracy,
        latency_ms=latency_ms,
        audio_duration_s=audio_duration_s,
    )


def _percentile(data: list[float], pct: float) -> float:
    """Compute percentile (0-100) from sorted data."""
    if not data:
        return 0.0
    sorted_data = sorted(data)
    k = (len(sorted_data) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_data[int(k)]
    return sorted_data[f] * (c - k) + sorted_data[c] * (k - f)


def summarize_model(
    model: str,
    results: list[TranscriptionResult],
    rounds: int,
    phrases: list[dict],
) -> ModelSummary:
    """Aggregate results for a single model across all rounds."""
    total_kw = sum(len(r.must_contain) for r in results)
    found_kw = sum(len(r.keywords_found) for r in results)
    missed_kw = sum(len(r.keywords_missed) for r in results)
    perfect = sum(1 for r in results if r.keyword_accuracy == 1.0)

    # Unique missed keywords with frequency.
    failed: dict[tuple[str, str], int] = Counter()
    for r in results:
        for kw in r.keywords_missed:
            failed[(r.phrase_id, kw)] += 1

    latencies = [r.latency_ms for r in results]
    accuracies = [r.keyword_accuracy for r in results]

    # Per-category accuracy.
    phrase_categories = {p["id"]: p.get("category", "other") for p in phrases}
    cat_accuracies: dict[str, list[float]] = {}
    for r in results:
        cat = phrase_categories.get(r.phrase_id, "other")
        cat_accuracies.setdefault(cat, []).append(r.keyword_accuracy)
    category_accuracy = {cat: statistics.mean(accs) for cat, accs in cat_accuracies.items()}

    # Consistency: for each phrase, check if all rounds produced identical text.
    phrase_texts: dict[str, set[str]] = {}
    for r in results:
        phrase_texts.setdefault(r.phrase_id, set()).add(r.transcribed_text.strip())
    consistent_count = sum(1 for texts in phrase_texts.values() if len(texts) == 1)
    consistency_rate = consistent_count / len(phrase_texts) if phrase_texts else 0.0

    return ModelSummary(
        model=model,
        total_phrases=len(results),
        rounds=rounds,
        avg_keyword_accuracy=statistics.mean(accuracies),
        stddev_keyword_accuracy=statistics.stdev(accuracies) if len(accuracies) > 1 else 0.0,
        perfect_phrases=perfect,
        total_keywords=total_kw,
        keywords_found=found_kw,
        keywords_missed=missed_kw,
        avg_latency_ms=statistics.mean(latencies),
        median_latency_ms=statistics.median(latencies),
        stddev_latency_ms=statistics.stdev(latencies) if len(latencies) > 1 else 0.0,
        p95_latency_ms=_percentile(latencies, 95),
        cost_per_call_usd=PRICING_PER_MIN.get(model, 0) * AVG_USER_SPEECH_MIN,
        failed_keywords=dict(failed),
        category_accuracy=category_accuracy,
        consistency_rate=consistency_rate,
    )


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

W = 100


def _hline(char="="):
    return f"+{char * W}+"


def _row(text):
    return f"|  {text:<{W - 2}}|"


def print_report(
    summaries: dict[str, ModelSummary],
    all_results: dict[str, list[TranscriptionResult]],
    rounds: int,
    phrases: list[dict] | None = None,
    audio_source: str = "tts",
) -> None:
    """Print comparison report."""
    phrases = phrases or TEST_PHRASES
    models = list(summaries.keys())
    n = len(models)
    col_label = 30
    col_val = max(16, (W - col_label - 2 - (n - 1) * 2) // n)

    source_label = "REAL AUDIO" if audio_source == "real" else "TTS"

    # --- Summary table ---
    print(f"\n{_hline()}")
    print(f"|{f'TRANSCRIPTION MODEL COMPARISON ({source_label})':^{W}}|")
    print(f"|{f'{len(phrases)} phrases x {rounds} rounds = {len(phrases) * rounds} samples per model':^{W}}|")
    print(_hline())

    header = f"{'Metric':<{col_label}}"
    for m in models:
        short = m.replace("gpt-4o-", "").replace("-transcribe", "-tr")
        header += f"  {short:>{col_val}}"
    print(_row(header))
    print(_row("-" * (W - 4)))

    def _metric_row(label: str, values: list[str]) -> None:
        row = f"{label:<{col_label}}"
        for v in values:
            row += f"  {v:>{col_val}}"
        print(_row(row))

    # Accuracy section.
    print(_row(f"{'ACCURACY':<{col_label}}"))
    _metric_row(
        "  Keyword accuracy",
        [f"{s.avg_keyword_accuracy:.1%} ±{s.stddev_keyword_accuracy:.1%}" for s in (summaries[m] for m in models)],
    )
    _metric_row(
        "  Perfect phrases",
        [f"{s.perfect_phrases}/{s.total_phrases}" for s in (summaries[m] for m in models)],
    )
    _metric_row(
        "  Keywords found",
        [f"{s.keywords_found}/{s.total_keywords}" for s in (summaries[m] for m in models)],
    )
    _metric_row(
        "  Consistency",
        [f"{s.consistency_rate:.0%}" for s in (summaries[m] for m in models)],
    )
    print(_row(""))

    # Per-category accuracy.
    print(_row(f"{'ACCURACY BY CATEGORY':<{col_label}}"))
    all_cats = sorted({cat for s in summaries.values() for cat in s.category_accuracy})
    for cat in all_cats:
        label = CATEGORY_LABELS.get(cat, cat)
        _metric_row(
            f"  {label}",
            [f"{summaries[m].category_accuracy.get(cat, 0):.0%}" for m in models],
        )
    print(_row(""))

    # Latency section.
    print(_row(f"{'LATENCY':<{col_label}}"))
    _metric_row("  Avg", [f"{s.avg_latency_ms:.0f}ms" for s in (summaries[m] for m in models)])
    _metric_row("  Median", [f"{s.median_latency_ms:.0f}ms" for s in (summaries[m] for m in models)])
    _metric_row("  Std dev", [f"{s.stddev_latency_ms:.0f}ms" for s in (summaries[m] for m in models)])
    _metric_row("  P95", [f"{s.p95_latency_ms:.0f}ms" for s in (summaries[m] for m in models)])
    print(_row(""))

    # Cost section.
    print(_row(f"{f'COST (per call, ~{AVG_USER_SPEECH_MIN:.1f} min speech)':<{col_label}}"))
    _metric_row("  Transcription cost", [f"${s.cost_per_call_usd:.4f}" for s in (summaries[m] for m in models)])

    baseline_model = "gpt-4o-transcribe"
    baseline_cost = summaries.get(baseline_model, summaries[models[0]]).cost_per_call_usd
    savings = []
    for m in models:
        s = summaries[m]
        if s.cost_per_call_usd >= baseline_cost:
            savings.append("baseline")
        else:
            saving = baseline_cost - s.cost_per_call_usd
            pct = saving / baseline_cost * 100
            savings.append(f"-${saving:.4f} ({pct:.0f}%)")
    _metric_row("  Savings vs baseline", savings)

    _metric_row("  Monthly (300 calls)", [f"${s.cost_per_call_usd * 300:.2f}" for s in (summaries[m] for m in models)])

    print(_hline())

    # --- Missed keywords (deduplicated) ---
    print(f"\n{_hline()}")
    print(f"|{'MISSED KEYWORDS (unique, with frequency across {0} rounds)':^{W}}|".format(rounds))
    print(_hline())

    phrase_lookup = {p["id"]: p for p in phrases}
    any_missed = False
    for m in models:
        s = summaries[m]
        if s.failed_keywords:
            any_missed = True
            unique_count = len(s.failed_keywords)
            total_misses = sum(s.failed_keywords.values())
            print(_row(f"{m}: {unique_count} unique keyword(s) missed ({total_misses} total across rounds)"))

            # Sort by frequency (most frequent first), then by phrase_id.
            for (phrase_id, kw), count in sorted(s.failed_keywords.items(), key=lambda x: (-x[1], x[0])):
                freq = f"{count}/{rounds}" if rounds > 1 else ""
                phrase = phrase_lookup.get(phrase_id)
                domain = phrase["domain"] if phrase else ""
                print(_row(f"  [{phrase_id}] '{kw}' {freq}  ({domain})"))

                # Show one example transcription.
                for r in all_results[m]:
                    if r.phrase_id == phrase_id and kw in r.keywords_missed:
                        print(_row(f'    → "{r.transcribed_text}"'))
                        break
            print(_row(""))

    if not any_missed:
        print(_row("All models captured all keywords correctly!"))
    print(_hline())

    # --- Full comparison (first round only to keep output manageable) ---
    print(f"\n{_hline()}")
    print(f"|{'FULL TRANSCRIPTION COMPARISON (round 1)':^{W}}|")
    print(_hline())

    for phrase in phrases:
        pid = phrase["id"]
        cat = CATEGORY_LABELS.get(phrase.get("category", ""), phrase.get("category", ""))
        print(_row(f"[{pid}] {cat}"))
        print(_row(f"  Original: {phrase['text']}"))

        for m in models:
            for r in all_results[m]:
                if r.phrase_id == pid and r.round_num == 1:
                    status = "OK" if r.keyword_accuracy == 1.0 else f"MISS({','.join(r.keywords_missed)})"
                    short_m = m.replace("gpt-4o-", "").replace("-transcribe", "-tr")
                    text = r.transcribed_text
                    max_text = W - 22 - len(status)
                    if len(text) > max_text:
                        text = text[: max_text - 3] + "..."
                    print(_row(f"  {short_m:>12}: {text}  [{status}]"))
                    break
        print(_row(""))

    print(_hline())

    # --- Strategic assessment ---
    print(f"\n{_hline()}")
    print(f"|{'STRATEGIC ASSESSMENT':^{W}}|")
    print(_hline())

    best_accuracy = max(summaries.values(), key=lambda s: s.avg_keyword_accuracy)
    cheapest = min(summaries.values(), key=lambda s: s.cost_per_call_usd)
    most_consistent = max(summaries.values(), key=lambda s: s.consistency_rate)

    print(_row(f"Best accuracy:   {best_accuracy.model} ({best_accuracy.avg_keyword_accuracy:.1%})"))
    print(_row(f"Lowest cost:     {cheapest.model} (${cheapest.cost_per_call_usd:.4f}/call)"))
    print(
        _row(
            f"Most consistent: {most_consistent.model} ({most_consistent.consistency_rate:.0%} identical across rounds)"
        )
    )
    print(_row(""))

    # COGS impact.
    avg_total_cogs = 0.15
    for m in models:
        s = summaries[m]
        pct_of_cogs = s.cost_per_call_usd / avg_total_cogs * 100
        print(_row(f"{m}: transcription = {pct_of_cogs:.1f}% of total COGS (${avg_total_cogs:.2f})"))

    print(_row(""))
    if best_accuracy.model == cheapest.model:
        print(_row(f"RECOMMENDATION: {best_accuracy.model} is both most accurate AND cheapest."))
    else:
        accuracy_diff = best_accuracy.avg_keyword_accuracy - summaries[cheapest.model].avg_keyword_accuracy
        cost_diff = summaries[best_accuracy.model].cost_per_call_usd - cheapest.cost_per_call_usd
        print(_row(f"Trade-off: {accuracy_diff:.1%} accuracy vs ${cost_diff:.4f}/call"))
        if accuracy_diff > 0.05:
            print(
                _row(f"RECOMMENDATION: Keep {best_accuracy.model} — accuracy gap ({accuracy_diff:.1%}) is significant.")
            )
            print(
                _row(
                    f"  Saving ${cost_diff * 300:.2f}/month is not worth {accuracy_diff:.1%} worse keyword recognition."
                )
            )
        else:
            print(_row(f"RECOMMENDATION: Consider {cheapest.model} — accuracy gap ({accuracy_diff:.1%}) is marginal."))
            print(_row(f"  Saves ${cost_diff * 300:.2f}/month at 300 calls."))

    print(_row(""))
    if audio_source == "real":
        print(_row("NOTE: This benchmark uses phone-degraded audio (real Twilio mulaw/8kHz codec)."))
        print(_row("Audio contains both speaker and receiver voices (bidirectional recording)."))
    else:
        print(_row("NOTE: This benchmark uses TTS-generated audio (clean, no noise). Real-world"))
        print(_row("performance with accents, background noise, and phone-line artifacts may differ."))
        print(_row("Collect real audio: python -m tests.manual.collect_real_audio"))

    print(_hline())
    print()


# ---------------------------------------------------------------------------
# Real audio loading
# ---------------------------------------------------------------------------

_PHRASE_LOOKUP = {p["id"]: p for p in TEST_PHRASES}


def _load_real_audio(audio_dir: Path) -> dict[str, tuple[bytes, float, list[dict]]]:
    """Load batch recordings and their manifests from --audio-dir.

    Returns {batch_name: (audio_bytes, duration_estimate, [phrase_dicts])}.
    Each batch recording contains multiple phrases spoken sequentially.
    """
    batches: dict[str, tuple[bytes, float, list[dict]]] = {}

    for mp3_path in sorted(audio_dir.glob("batch_*.mp3")):
        manifest_path = mp3_path.with_suffix(".txt")
        if not manifest_path.exists():
            print(f"  Skipping {mp3_path.name} — no manifest file")
            continue

        phrase_ids = [line.strip() for line in manifest_path.read_text().splitlines() if line.strip()]
        phrases = [_PHRASE_LOOKUP[pid] for pid in phrase_ids if pid in _PHRASE_LOOKUP]

        if not phrases:
            print(f"  Skipping {mp3_path.name} — no matching phrases in manifest")
            continue

        audio_bytes = mp3_path.read_bytes()
        duration_s = len(audio_bytes) / 16000.0  # rough estimate

        batch_name = mp3_path.stem
        batches[batch_name] = (audio_bytes, duration_s, phrases)
        print(f"  [{batch_name}] {len(phrases)} phrases, {duration_s:.1f}s est.")

    return batches


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


async def run_benchmark(models: list[str], rounds: int, audio_dir: Path | None = None) -> None:
    client = AsyncOpenAI()

    if audio_dir:
        await _run_real_audio_benchmark(client, models, rounds, audio_dir)
    else:
        await _run_tts_benchmark(client, models, rounds)


async def _run_tts_benchmark(client: AsyncOpenAI, models: list[str], rounds: int) -> None:
    """Original TTS-based benchmark."""
    n_phrases = len(TEST_PHRASES)
    n_categories = len({p.get("category") for p in TEST_PHRASES})
    total_keywords = sum(len(p["must_contain"]) for p in TEST_PHRASES)

    print("Transcription Model Benchmark (TTS mode)")
    print("=" * 60)
    print(f"  Models:     {', '.join(models)}")
    print(f"  Phrases:    {n_phrases} ({n_categories} categories)")
    print(f"  Keywords:   {total_keywords}")
    print(f"  Rounds:     {rounds}")
    print(f"  Total runs: {n_phrases * rounds * len(models)}")
    print()

    # Step 1: Generate all test audio.
    print("Generating test audio via TTS...")
    audio_cache: dict[str, tuple[bytes, float]] = {}
    for phrase in TEST_PHRASES:
        audio_bytes, duration = await generate_audio(client, phrase["text"], phrase.get("tts_voice", "echo"))
        audio_cache[phrase["id"]] = (audio_bytes, duration)
        print(f"  [{phrase['id']}] {duration:.1f}s — {phrase['text'][:60]}...")
    print()

    total_audio_s = sum(d for _, d in audio_cache.values())
    print(f"  Total audio: {total_audio_s:.1f}s across {n_phrases} phrases")
    print()

    # Step 2: Transcribe with each model (N rounds).
    all_results: dict[str, list[TranscriptionResult]] = {m: [] for m in models}

    for round_num in range(1, rounds + 1):
        round_label = f"[Round {round_num}/{rounds}] " if rounds > 1 else ""

        for model in models:
            print(f"{round_label}Transcribing with {model}...")

            for phrase in TEST_PHRASES:
                audio_bytes, audio_duration = audio_cache[phrase["id"]]

                try:
                    text, latency = await transcribe_audio(
                        client,
                        audio_bytes,
                        model,
                        language=phrase.get("language"),
                    )
                except Exception as e:
                    print(f"  ERROR [{phrase['id']}]: {e}")
                    continue

                result = evaluate_transcription(model, phrase, text, latency, audio_duration, round_num)
                all_results[model].append(result)

                status = "OK" if result.keyword_accuracy == 1.0 else f"MISS({','.join(result.keywords_missed)})"
                print(f"  [{phrase['id']}] {latency:.0f}ms — {status}")

            print()

    # Step 3: Summarize and report.
    summaries = {}
    for model in models:
        if all_results[model]:
            summaries[model] = summarize_model(model, all_results[model], rounds, TEST_PHRASES)

    print_report(summaries, all_results, rounds, audio_source="tts")


async def _run_real_audio_benchmark(
    client: AsyncOpenAI,
    models: list[str],
    rounds: int,
    audio_dir: Path,
) -> None:
    """Benchmark using phone-degraded batch recordings.

    Each batch recording contains multiple phrases.  We transcribe the full
    recording and check all keywords from the batch against the transcript.
    Each phrase gets its own TranscriptionResult based on its keywords found
    in the full-batch transcript.
    """
    print("Transcription Model Benchmark (REAL AUDIO mode)")
    print("=" * 60)
    print(f"  Audio dir:  {audio_dir.resolve()}")
    print(f"  Models:     {', '.join(models)}")
    print(f"  Rounds:     {rounds}")
    print()

    print("Loading batch recordings...")
    batches = _load_real_audio(audio_dir)

    if not batches:
        print("No valid batch recordings found!")
        print(f"Run collect_real_audio.py first to generate recordings in {audio_dir}")
        return

    # Flatten all phrases from all batches.
    all_phrases = []
    for _audio, _dur, phrases in batches.values():
        all_phrases.extend(phrases)

    # Deduplicate (a phrase might appear in only one batch).
    seen_ids = set()
    unique_phrases = []
    for p in all_phrases:
        if p["id"] not in seen_ids:
            seen_ids.add(p["id"])
            unique_phrases.append(p)

    n_phrases = len(unique_phrases)
    total_keywords = sum(len(p["must_contain"]) for p in unique_phrases)
    print(f"\n  Batches:    {len(batches)}")
    print(f"  Phrases:    {n_phrases}")
    print(f"  Keywords:   {total_keywords}")
    print(f"  Total runs: {len(batches) * rounds * len(models)} batch transcriptions")
    print()

    # Transcribe each batch with each model.
    all_results: dict[str, list[TranscriptionResult]] = {m: [] for m in models}

    for round_num in range(1, rounds + 1):
        round_label = f"[Round {round_num}/{rounds}] " if rounds > 1 else ""

        for model in models:
            print(f"{round_label}Transcribing with {model}...")

            for batch_name, (audio_bytes, audio_duration, phrases) in batches.items():
                try:
                    # Transcribe full batch with language autodetect (batches mix languages).
                    transcript, latency = await transcribe_audio(client, audio_bytes, model, language=None)
                except Exception as e:
                    print(f"  ERROR [{batch_name}]: {e}")
                    continue

                print(f"  [{batch_name}] {latency:.0f}ms — transcript: {transcript[:80]}...")

                # Evaluate each phrase's keywords against the full batch transcript.
                per_phrase_latency = latency / len(phrases)
                per_phrase_duration = audio_duration / len(phrases)

                for phrase in phrases:
                    result = evaluate_transcription(
                        model, phrase, transcript, per_phrase_latency, per_phrase_duration, round_num
                    )
                    all_results[model].append(result)

                    if result.keywords_missed:
                        print(f"    [{phrase['id']}] MISS({','.join(result.keywords_missed)})")

            print()

    # Summarize and report.
    summaries = {}
    for model in models:
        if all_results[model]:
            summaries[model] = summarize_model(model, all_results[model], rounds, unique_phrases)

    print_report(summaries, all_results, rounds, phrases=unique_phrases, audio_source="real")


def main():
    parser = argparse.ArgumentParser(
        description="Benchmark transcription models — accuracy, latency, cost",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=TRANSCRIPTION_MODELS,
        help=f"Models to compare (default: {' '.join(TRANSCRIPTION_MODELS)})",
    )
    parser.add_argument("--rounds", type=int, default=1, help="Rounds per model (default: 1, recommended: 5)")
    parser.add_argument(
        "--audio-dir",
        type=Path,
        default=None,
        help="Directory with real audio from collect_real_audio.py (omit for TTS mode)",
    )
    args = parser.parse_args()

    if not os.environ.get("OPENAI_API_KEY"):
        print("OPENAI_API_KEY is not set")
        sys.exit(1)

    asyncio.run(run_benchmark(args.models, args.rounds, args.audio_dir))


if __name__ == "__main__":
    main()
