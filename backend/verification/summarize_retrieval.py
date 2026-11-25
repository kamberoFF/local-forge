import argparse
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median

parser = argparse.ArgumentParser()
parser.add_argument("samples", type=Path)
args = parser.parse_args()
records = [
    json.loads(line) for line in args.samples.read_text(encoding="utf-8").splitlines()
]

answer_metrics = (
    "first_paragraph_ms",
    "answer_ms",
    "preview_ms",
    "source_text_ms",
    "highlighted_preview_ms",
    "highlighted_source_ms",
)
for tag, metrics in (
    ("warm", answer_metrics),
    ("search", ("embedding_ms", "retrieval_ms")),
):
    selected = [record for record in records if record["trial"] == tag]
    print(tag, len(selected), Counter(item["question"] for item in selected))
    for metric in metrics:
        values = sorted(
            row[metric] for row in selected if metric in row and "error" not in row
        )
        if values:
            p95 = values[math.ceil(0.95 * len(values)) - 1]
            print(
                " ",
                metric,
                len(values),
                "median",
                round(median(values), 3),
                "p95",
                p95,
                "range",
                (min(values), max(values)),
            )

for row in (record for record in records if record["trial"] == "cold"):
    print(
        "cold",
        row["question"],
        {key: row[key] for key in answer_metrics if key in row},
    )
    if "residency" in row:
        print(
            " ",
            [
                (state["elapsed_ms"], [entry["name"] for entry in state["models"]])
                for state in row["residency"]
            ],
        )

for category in ("functional", "warm", "cold"):
    states = Counter(
        tuple(
            tuple(
                (
                    model["name"],
                    model["size"],
                    model["size_vram"],
                    model["context_length"],
                )
                for model in state["models"]
            )
            for state in row.get("residency", ())
        )
        for row in records
        if row["trial"] == category
    )
    print(category, "residency", dict(states))

errors = Counter((row["trial"], row["question"]) for row in records if "error" in row)
print("errors", sum(errors.values()), dict(errors))
