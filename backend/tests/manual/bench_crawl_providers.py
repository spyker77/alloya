"""Benchmark: Firecrawl extraction strategies and crawl modes.

Compares two approaches across the same URLs:
  1. Firecrawl scrape    — single-page markdown extraction
  2. Firecrawl crawl     — server-side full-site crawl (optional)

Dimensions measured:
  - Latency (multiple rounds → avg / p50 / p95)
  - Content quality (word count, markdown length)
  - Content overlap (Jaccard similarity between strategies)
  - Link discovery (internal links found)

Run:
    cd backend && uv run python -m tests.manual.bench_crawl_providers \\
        --url "https://www.enneo.ai/" \\
        [--firecrawl-key "fc-..."]       # or set FIRECRAWL_API_KEY env var
        [--rounds 3]                     # default: 3
        [--extended]                     # use built-in diverse URL set
        [--crawl-site]                   # also benchmark server-side crawl
        [--json-output results.json]     # save raw results
"""

import argparse
import asyncio
import json
import logging
import os
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Test URL sets
# ---------------------------------------------------------------------------

DEFAULT_URLS = [
    "https://www.enneo.ai/",  # Framer SPA — animation-heavy
]

EXTENDED_URLS = [
    "https://www.enneo.ai/",  # Framer SPA, German, marketing
    "https://synthflow.ai/",  # AI voice agent competitor, JS-heavy
    "https://www.parloa.com/",  # AI customer service, Next.js
    "https://example.com/",  # Minimal static HTML (baseline)
    "https://docs.python.org/3/library/asyncio.html",  # Large docs page
    "https://www.bundesregierung.de/breg-de",  # German gov site, cookie wall
]

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class RunResult:
    """Result from a single crawl run."""

    provider: str
    url: str
    round_num: int
    title: str | None
    markdown: str
    markdown_length: int
    word_count: int
    link_count: int
    links: list[str]
    elapsed_seconds: float
    error: str | None = None


@dataclass
class AggregatedResult:
    """Aggregated stats across multiple rounds for one provider + URL."""

    provider: str
    url: str
    rounds: int
    title: str | None
    avg_latency: float
    p50_latency: float
    p95_latency: float
    min_latency: float
    max_latency: float
    avg_markdown_length: float
    avg_word_count: float
    avg_link_count: float
    errors: list[str]
    sample_markdown: str = ""
    sample_links: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Shared utilities
# ---------------------------------------------------------------------------


def _percentile(data: list[float], pct: float) -> float:
    if not data:
        return 0.0
    s = sorted(data)
    idx = (len(s) - 1) * pct / 100
    lo = int(idx)
    hi = min(lo + 1, len(s) - 1)
    frac = idx - lo
    return s[lo] * (1 - frac) + s[hi] * frac


def _filter_internal_links(links: list, root_domain: str) -> list[str]:
    """Filter a list of URLs/objects to only same-domain links."""
    internal: list[str] = []
    for link in links:
        href = link if isinstance(link, str) else str(link)
        try:
            if urlparse(href).netloc.lower() == root_domain:
                internal.append(href)
        except Exception:
            continue
    return internal


def _make_error_result(provider: str, url: str, round_num: int, elapsed: float, error: str) -> RunResult:
    return RunResult(
        provider=provider,
        url=url,
        round_num=round_num,
        title=None,
        markdown="",
        markdown_length=0,
        word_count=0,
        link_count=0,
        links=[],
        elapsed_seconds=round(elapsed, 3),
        error=error,
    )


def aggregate_runs(runs: list[RunResult]) -> AggregatedResult:
    latencies = [r.elapsed_seconds for r in runs]
    successful = [r for r in runs if r.error is None]
    last_ok = successful[-1] if successful else runs[-1]
    return AggregatedResult(
        provider=runs[0].provider,
        url=runs[0].url,
        rounds=len(runs),
        title=last_ok.title,
        avg_latency=round(statistics.mean(latencies), 3),
        p50_latency=round(_percentile(latencies, 50), 3),
        p95_latency=round(_percentile(latencies, 95), 3),
        min_latency=round(min(latencies), 3),
        max_latency=round(max(latencies), 3),
        avg_markdown_length=round(statistics.mean(r.markdown_length for r in runs), 1),
        avg_word_count=round(statistics.mean(r.word_count for r in runs), 1),
        avg_link_count=round(statistics.mean(r.link_count for r in runs), 1),
        errors=[r.error for r in runs if r.error],
        sample_markdown=last_ok.markdown,
        sample_links=last_ok.links,
    )


# ---------------------------------------------------------------------------
# Provider runners
# ---------------------------------------------------------------------------


async def run_firecrawl_scrape(url: str, round_num: int, client) -> RunResult:
    """Firecrawl single-page scrape with markdown extraction."""
    root_domain = urlparse(url).netloc.lower()
    start = time.perf_counter()
    try:
        result = await client.scrape(url, formats=["markdown", "links"])
        elapsed = time.perf_counter() - start

        markdown = str(result.markdown) if result.markdown else ""
        title = getattr(result.metadata, "title", None) if result.metadata else None
        internal = _filter_internal_links(result.links or [], root_domain)

        return RunResult(
            provider="Firecrawl (scrape)",
            url=url,
            round_num=round_num,
            title=title,
            markdown=markdown,
            markdown_length=len(markdown),
            word_count=len(markdown.split()),
            link_count=len(internal),
            links=internal,
            elapsed_seconds=round(elapsed, 3),
        )
    except Exception as e:
        return _make_error_result("Firecrawl (scrape)", url, round_num, time.perf_counter() - start, str(e))


async def run_firecrawl_crawl_site(url: str, round_num: int, client) -> RunResult:
    """Firecrawl server-side crawl — benchmarks full-site crawl."""
    root_domain = urlparse(url).netloc.lower()
    start = time.perf_counter()
    try:
        job = await client.crawl(
            url=url,
            limit=10,
            max_discovery_depth=2,
            scrape_options={"formats": ["markdown"]},
            ignore_query_parameters=True,
            poll_interval=2,
            timeout=300,
        )
        elapsed = time.perf_counter() - start

        total_words = 0
        all_markdown_parts: list[str] = []
        all_links: list[str] = []

        for doc in job.data or []:
            md = str(doc.markdown) if doc.markdown else ""
            total_words += len(md.split())
            all_markdown_parts.append(md)
            all_links.extend(_filter_internal_links(doc.links or [], root_domain))

        combined = "\n---\n".join(all_markdown_parts)
        return RunResult(
            provider="Firecrawl (crawl)",
            url=url,
            round_num=round_num,
            title=f"{len(job.data or [])} pages",
            markdown=combined,
            markdown_length=len(combined),
            word_count=total_words,
            link_count=len(set(all_links)),
            links=sorted(set(all_links)),
            elapsed_seconds=round(elapsed, 3),
        )
    except Exception as e:
        return _make_error_result("Firecrawl (crawl)", url, round_num, time.perf_counter() - start, str(e))


# ---------------------------------------------------------------------------
# Report printing
# ---------------------------------------------------------------------------

SEP = "-" * 100
DOUBLE_SEP = "=" * 100


def print_comparison(aggregated: list[AggregatedResult], url: str) -> None:
    print(f"\n{DOUBLE_SEP}")
    print(f"  BENCHMARK RESULTS — {url}")
    print(DOUBLE_SEP)

    by_provider = {r.provider: r for r in aggregated if r.url == url}
    if not by_provider:
        print("  No results.")
        return

    providers = sorted(by_provider.keys())
    col = 24

    header = f"{'Metric':<28}" + "".join(f"{p:>{col}}" for p in providers)
    print(f"\n{header}")
    print(SEP)

    metrics = [
        ("Rounds", lambda r: str(r.rounds)),
        ("Avg Latency (s)", lambda r: f"{r.avg_latency:.3f}"),
        ("P50 Latency (s)", lambda r: f"{r.p50_latency:.3f}"),
        ("P95 Latency (s)", lambda r: f"{r.p95_latency:.3f}"),
        ("Min / Max (s)", lambda r: f"{r.min_latency:.3f} / {r.max_latency:.3f}"),
        ("Title", lambda r: (r.title or "—")[: col - 2]),
        ("Avg Markdown (chars)", lambda r: f"{r.avg_markdown_length:,.0f}"),
        ("Avg Word Count", lambda r: f"{r.avg_word_count:,.0f}"),
        ("Avg Internal Links", lambda r: f"{r.avg_link_count:,.0f}"),
        ("Errors", lambda r: str(len(r.errors)) if r.errors else "0"),
    ]
    for label, fn in metrics:
        row = f"{label:<28}" + "".join(f"{fn(by_provider[p]):>{col}}" for p in providers)
        print(row)

    # Content previews.
    print(f"\n{SEP}")
    for p in providers:
        r = by_provider[p]
        preview = r.sample_markdown[:300].replace("\n", "\\n") if r.sample_markdown else "(empty)"
        print(f"\n  [{p}] First 300 chars:")
        print(f"    {preview}")

    # Pairwise overlap.
    plist = list(by_provider.values())
    if len(plist) >= 2:
        print(f"\n{SEP}")
        print("  CONTENT OVERLAP (word-level Jaccard):")
        print(SEP)
        for i in range(len(plist)):
            for j in range(i + 1, len(plist)):
                a, b = plist[i], plist[j]
                words_a = set(a.sample_markdown.lower().split())
                words_b = set(b.sample_markdown.lower().split())
                if words_a and words_b:
                    shared = words_a & words_b
                    jaccard = len(shared) / len(words_a | words_b)
                    print(
                        f"\n  {a.provider} vs {b.provider}:"
                        f"\n    Jaccard: {jaccard:.1%}  |  Shared: {len(shared)}"
                        f"  |  Only {a.provider}: {len(words_a - words_b)}"
                        f"  |  Only {b.provider}: {len(words_b - words_a)}"
                    )


def save_json(aggregated: list[AggregatedResult], path: Path) -> None:
    data = []
    for r in aggregated:
        d = asdict(r)
        d["sample_markdown"] = (
            d["sample_markdown"][:500] + "..." if len(d["sample_markdown"]) > 500 else d["sample_markdown"]
        )
        data.append(d)
    path.write_text(json.dumps(data, indent=2))
    logger.info("Results saved to %s", path)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


async def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Firecrawl extraction strategies.")
    parser.add_argument("--url", type=str, nargs="+", default=None, help="URL(s) to benchmark")
    parser.add_argument("--extended", action="store_true", help="Use extended URL set (6 diverse sites)")
    parser.add_argument("--rounds", type=int, default=3, help="Rounds per URL per provider (default: 3)")
    parser.add_argument("--firecrawl-key", type=str, default=None, help="Firecrawl API key (or FIRECRAWL_API_KEY)")
    parser.add_argument("--json-output", type=str, default=None, help="Save JSON results")
    parser.add_argument("--crawl-site", action="store_true", help="Also benchmark crawl() (full-site crawl)")
    args = parser.parse_args()

    urls = args.url or (EXTENDED_URLS if args.extended else DEFAULT_URLS)
    firecrawl_key = args.firecrawl_key or os.getenv("FIRECRAWL_API_KEY", "")

    if not firecrawl_key:
        logger.error("Firecrawl API key required (--firecrawl-key or FIRECRAWL_API_KEY)")
        return

    from firecrawl import AsyncFirecrawl

    fc_client = AsyncFirecrawl(api_key=firecrawl_key)
    all_runs: list[RunResult] = []

    for url in urls:
        print(f"\n{'#' * 100}")
        print(f"  URL: {url}  |  Rounds: {args.rounds}")
        print(f"{'#' * 100}")

        for rnd in range(1, args.rounds + 1):
            logger.info("--- Round %d/%d ---", rnd, args.rounds)

            # Firecrawl scrape.
            r = await run_firecrawl_scrape(url, rnd, fc_client)
            all_runs.append(r)
            logger.info(
                "  Firecrawl (scrape): %4d words, %.2fs%s",
                r.word_count,
                r.elapsed_seconds,
                f" ERR: {r.error[:50]}" if r.error else "",
            )

            # Firecrawl crawl (optional).
            if args.crawl_site:
                r = await run_firecrawl_crawl_site(url, rnd, fc_client)
                all_runs.append(r)
                logger.info(
                    "  Firecrawl (crawl):  %4d words, %.2fs%s",
                    r.word_count,
                    r.elapsed_seconds,
                    f" ERR: {r.error[:50]}" if r.error else "",
                )

    # Aggregate.
    groups: dict[tuple[str, str], list[RunResult]] = {}
    for run in all_runs:
        groups.setdefault((run.provider, run.url), []).append(run)

    aggregated = [aggregate_runs(runs) for runs in groups.values()]

    for url in urls:
        print_comparison(aggregated, url)

    # Cross-URL summary.
    if len(urls) > 1:
        print(f"\n{DOUBLE_SEP}")
        print("  CROSS-URL SUMMARY")
        print(DOUBLE_SEP)
        for pname in sorted({r.provider for r in aggregated}):
            pr = [r for r in aggregated if r.provider == pname]
            lat = [r.avg_latency for r in pr]
            wc = [r.avg_word_count for r in pr]
            errs = sum(len(r.errors) for r in pr)
            print(f"\n  [{pname}]")
            print(f"    Avg latency:    {statistics.mean(lat):.3f}s")
            print(f"    Avg words:      {statistics.mean(wc):.0f}")
            print(f"    Total errors:   {errs}")

    if args.json_output:
        save_json(aggregated, Path(args.json_output))

    print(f"\n{DOUBLE_SEP}")
    print("  Benchmark complete.")
    print(DOUBLE_SEP)


if __name__ == "__main__":
    asyncio.run(main())
