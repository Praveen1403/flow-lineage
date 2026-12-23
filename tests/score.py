"""Compare the linker with the hand-made labels. Run: make score"""

import csv
import re
import unittest
from pathlib import Path

from flowlineage.linker import find_links
from flowlineage.reader import read_solution

ROOT = Path(__file__).parent.parent
KEY = ("kind", "source", "target", "column", "file", "where")
NO_SAMPLES = "the four sample zips are not in samples/pnp/: see README.md, Sample files"
HAVE_SAMPLES = all(any((ROOT / "samples" / "pnp" / labels.stem).glob("*.zip"))
                   for labels in (ROOT / "labels").glob("*.tsv"))
needs_samples = unittest.skipUnless(HAVE_SAMPLES, NO_SAMPLES)


def score(sample: str) -> dict:
    with open(ROOT / "labels" / f"{sample}.tsv", newline="") as file:
        labels = {tuple(row[k] for k in KEY): row["confidence"]
                  for row in csv.DictReader(file, delimiter="\t", quoting=csv.QUOTE_NONE)}
    def masked(link):
        """The labels hide the tenant name, so host names are not compared."""
        return tuple(re.sub(r"^https://[^/]+\.sharepoint\.com", "https://tenant.sharepoint.com", link[k]) for k in KEY)

    [zip_path] = (ROOT / "samples" / "pnp" / sample).glob("*.zip")
    found = {masked(link): link["confidence"] for link in find_links(read_solution(zip_path))["links"]}
    result = {}
    for confidence in ("certain", "possible"):
        labelled = {k for k, c in labels.items() if c == confidence}
        given = {k for k, c in found.items() if c == confidence}
        result[confidence] = {"labelled": len(labelled), "right": len(labelled & given),
                              "missed": sorted(labelled - given), "invented": sorted(given - labelled)}
    return result


def main() -> None:
    if not HAVE_SAMPLES:
        raise SystemExit(NO_SAMPLES)
    print(f"{'sample':<28}{'confidence':<12}{'labelled':>9}{'found':>7}{'missed':>8}{'invented':>10}{'share right':>13}")
    details, totals = [], {}
    for path in sorted((ROOT / "labels").glob("*.tsv")):
        for confidence, r in score(path.stem).items():
            row = [r["labelled"], r["right"], len(r["missed"]), len(r["invented"])]
            totals[confidence] = [a + b for a, b in zip(totals.get(confidence, [0] * 4), row)]
            show(path.stem, confidence, row)
            details += [f"{kind} {confidence}, {path.stem}: {' | '.join(key)}"
                        for kind in ("missed", "invented") for key in r[kind]]
    for confidence, row in totals.items():
        show("total", confidence, row)
    print("\n".join(["", *details]))


def show(sample: str, confidence: str, row: list[int]) -> None:
    given = row[1] + row[3]
    share = f"{row[1]}/{given} {row[1] / given:.0%}" if given else "-"
    print(f"{sample:<28}{confidence:<12}{row[0]:>9}{row[1]:>7}{row[2]:>8}{row[3]:>10}{share:>13}")


if __name__ == "__main__":
    main()
