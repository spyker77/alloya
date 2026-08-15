import re
import subprocess
import sys
from collections import Counter

COMPENSATION_RE = re.compile(r"COMPENSATION ([a-z_]+)")
TURN_RE = re.compile(r"latency — Call .* Turn \d+:")
CEILING = 0.15
MIN_TOTAL = 2


def read_log(since: str) -> str:
    result = subprocess.run(
        ["docker", "compose", "logs", "--since", since, "backend"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout + result.stderr


def main() -> None:
    since = sys.argv[1] if len(sys.argv) > 1 else "30m"
    log = read_log(since)
    kinds = Counter(COMPENSATION_RE.findall(log))
    lines = [ln.strip() for ln in log.splitlines() if "COMPENSATION" in ln]
    turns = len(TURN_RE.findall(log))
    total = sum(kinds.values())

    print(f"window={since}  turns={turns}  compensations={total}")
    for kind, count in kinds.most_common():
        share = count / turns if turns else 0.0
        print(f"  {kind:<24} {count:>4}  {share:6.1%}")

    if not turns:
        print("\nNO TURNS IN WINDOW — this report proves nothing; widen --since or run a harness first")
        sys.exit(2)

    for line in lines[:20]:
        print(f"  · {line[-150:]}")

    rate = total / turns
    print(f"\nrate={rate:.1%}  ceiling={CEILING:.0%}  (verdict needs >={MIN_TOTAL} compensations)")
    if total >= MIN_TOTAL and rate > CEILING:
        print("FAIL: a provider workaround is carrying the conversation, not compensating an edge case")
        print("      (some compensations are legitimate — read the turns before assuming a regression)")
        sys.exit(1)
    print("OK")


if __name__ == "__main__":
    main()
