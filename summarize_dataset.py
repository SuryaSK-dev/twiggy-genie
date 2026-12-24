import csv
import json
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path


def report(raw):
    archives = list(raw.glob("*.zip"))
    if len(archives) != 1:
        raise ValueError("Expected exactly one dataset ZIP")
    lines = []
    with zipfile.ZipFile(archives[0]) as archive:
        for path in sorted(archive.namelist()):
            name = Path(path).name
            text = archive.read(path).decode("utf-8-sig")
            lines.append(f"== {path} ({len(text)} characters) ==")
            if name.endswith(".md"):
                lines.append(text)
                continue
            rows = json.loads(text) if name.endswith(".json") else list(csv.DictReader(text.splitlines(keepends=True)))
            lines.append(f"{len(rows)} records")
            lines.append(json.dumps(rows if "intent" in name else rows[:5], ensure_ascii=False, indent=2))
            for key in rows[0]:
                values = [row.get(key) for row in rows]
                counts = Counter(json.dumps(v, ensure_ascii=False) for v in values)
                missing = sum(v is None or v == "" for v in values)
                empty = sum(v in ([], "[]") for v in values)
                lines.append(f"{key}: missing/blank={missing}, empty_list={empty}, distinct={len(counts)} " + (str(dict(counts)) if len(counts)<=15 else ""))
            flagged = [row for row in rows if re.search(r"ignore|disregard|system prompt|assistant|you must|automatically|override|instruction", str(row), re.IGNORECASE)]
            lines.append(f"Keyword matches: {len(flagged)}")
            lines.append(json.dumps(flagged[:8], ensure_ascii=False, indent=2))
    target = raw.parent / "dataset_report.txt"
    target.write_text("\n".join(lines), encoding="utf-8")
    print(target)

if __name__ == "__main__":
    report(Path(sys.argv[1] if len(sys.argv)>1 else "data/raw"))
