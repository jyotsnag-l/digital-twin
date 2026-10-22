import sys
from .ingest.otlp_file import read_spans
from .model.graph import build_model


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m twin.cli <traces.jsonl>")
        return 1
    spans = read_spans(sys.argv[1])
    m = build_model(spans)
    print(f"Read {len(spans)} spans\n")

    print("Dependency graph (who calls whom):")
    for (src, dst), e in sorted(m["edges"].items()):
        cpr = f"{e['calls_per_request']:.1f}" if e["calls_per_request"] is not None else "?"
        print(f"  {src} -> {dst}   {cpr} calls/request, mean {e['mean_ms']:.1f} ms, p95 {e['p95_ms']:.1f} ms")

    print("\nPer-service behaviour:")
    print(f"  {'service':<10} {'requests':>8} {'req/s':>7} {'p50 ms':>8} {'p95 ms':>8} {'own ms':>8} {'errors':>6}")
    for svc, n in sorted(m["nodes"].items()):
        rate = f"{n['rate_per_s']:.1f}" if n["rate_per_s"] is not None else "-"
        print(f"  {svc:<10} {n['requests']:>8} {rate:>7} {n['p50_ms']:>8.1f} {n['p95_ms']:>8.1f} {n['own_mean_ms']:>8.1f} {n['errors']:>6}")

    print("\nMermaid diagram (paste into README):")
    print("graph LR")
    for (src, dst) in sorted(m["edges"]):
        print(f"  {src} --> {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
