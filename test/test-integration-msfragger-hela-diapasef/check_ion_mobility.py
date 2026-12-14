#!/usr/bin/env python3
"""Check merged HeLa MSFragger IM against the reindexed mzML from the same run."""

import math
import sys
from pathlib import Path
from xml.etree import ElementTree


MZML = "{http://psi.hupo.org/ms/mzml}"


def read_scan_mobility(path):
    """Index inverse reduced ion mobility by native spectrum ID."""
    mobility = {}
    for _, element in ElementTree.iterparse(path):
        if element.tag != f"{MZML}spectrum":
            continue
        param = element.find(f".//{MZML}cvParam[@accession='MS:1002815']")
        if param is not None:
            mobility[element.attrib["id"]] = float(param.attrib["value"])
        element.clear()
    return mobility


def check_identifications(path, mobility):
    """Require at least one identification and matching numeric IM for each one."""
    checked = 0
    for _, element in ElementTree.iterparse(path):
        if element.tag != "PeptideIdentification":
            continue
        reference = element.get("spectrum_reference")
        expected = mobility.get(reference)
        if expected is None or not math.isfinite(expected) or expected <= 0:
            raise ValueError(f"{reference!r} has no valid inverse reduced mobility in mzML")
        im = element.find("UserParam[@name='IM']")
        if im is None or im.get("type") != "float":
            raise ValueError(f"{reference!r} has no numeric IM on its peptide identification")
        actual = float(im.attrib["value"])
        if actual <= 0 or not math.isclose(actual, expected, rel_tol=1e-6):
            raise ValueError(f"{reference!r} has IM {actual} instead of {expected}")
        checked += 1
        element.clear()
    if not checked:
        raise ValueError("Merged idXML contains no peptide identifications")
    return checked


def main():
    """Use NFTest's actual output path to locate the matching search input."""
    merged_idxml = Path(sys.argv[1])
    sample = merged_idxml.stem.removesuffix("_MSFragger")
    mzml = merged_idxml.parent / "reindex_mzml" / f"{sample}_reindex_1.mzML"
    try:
        checked = check_identifications(merged_idxml, read_scan_mobility(mzml))
    except (ValueError, OSError, ElementTree.ParseError) as error:
        sys.exit(f"Ion mobility assertion failed: {error}")
    print(f"Verified IM for {checked} peptide identifications in {merged_idxml.name}")


if __name__ == "__main__":
    main()
