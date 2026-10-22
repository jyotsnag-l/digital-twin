"""Read traces saved by the OpenTelemetry Collector's file exporter (one JSON object per line)."""
import json
from dataclasses import dataclass

KINDS = {"SPAN_KIND_INTERNAL": 1, "SPAN_KIND_SERVER": 2, "SPAN_KIND_CLIENT": 3}


@dataclass
class Span:
    trace_id: str
    span_id: str
    parent_id: str
    service: str
    name: str
    kind: int          # 1 internal, 2 server (request received), 3 client (outgoing call)
    start_ns: int
    end_ns: int
    attrs: dict
    error: bool

    @property
    def duration_ms(self) -> float:
        return (self.end_ns - self.start_ns) / 1e6


def _value(v: dict):
    for k in ("stringValue", "intValue", "boolValue", "doubleValue"):
        if k in v:
            return v[k]
    return None


def _attrs(items) -> dict:
    return {a["key"]: _value(a.get("value", {})) for a in items or []}


def read_spans(path: str) -> list[Span]:
    spans = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            data = json.loads(line)
            for rs in data.get("resourceSpans", []):
                service = _attrs(rs.get("resource", {}).get("attributes")).get("service.name", "unknown")
                for ss in rs.get("scopeSpans", []):
                    for s in ss.get("spans", []):
                        kind = s.get("kind", 0)
                        if isinstance(kind, str):
                            kind = KINDS.get(kind, 0)
                        code = s.get("status", {}).get("code", 0)
                        spans.append(Span(
                            trace_id=s["traceId"],
                            span_id=s["spanId"],
                            parent_id=s.get("parentSpanId", ""),
                            service=service,
                            name=s.get("name", ""),
                            kind=kind,
                            start_ns=int(s["startTimeUnixNano"]),
                            end_ns=int(s["endTimeUnixNano"]),
                            attrs=_attrs(s.get("attributes")),
                            error=code in (2, "STATUS_CODE_ERROR"),
                        ))
    return spans
