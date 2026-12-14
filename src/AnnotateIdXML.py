"""Add FAIMS compensation voltage and precursor ion mobility to MSFragger idXML."""
# pylint: disable=no-name-in-module

import argparse
import math
import shutil

import pyopenms
from pyopenms import DriftTimeUnit, IdXMLFile, MSExperiment, MSSpectrum, MzMLFile, PeakFileOptions


class PSMSpectrumAnnotator:
    """Match peptide identifications to source spectra and annotate missing fields."""

    def __init__(self, idxml_path, mzml_path):
        self.idxml_path = idxml_path
        self.mzml_path = mzml_path
        self.protein_ids = []
        self.peptide_ids = (pyopenms.PeptideIdentificationList()
                            if hasattr(pyopenms, "PeptideIdentificationList") else [])
        self.experiment = MSExperiment()
        self.spectra_by_id: dict[str, MSSpectrum] = {}
        self.duplicate_ids = set()
        self.faims_cv_by_id = {}
        self.has_faims = False
        self.has_im = False
        self.loaded = False

    def load(self):
        """Read identification and spectrum metadata, then build the native ID index."""
        self.protein_ids = []
        self.peptide_ids = (pyopenms.PeptideIdentificationList()
                            if hasattr(pyopenms, "PeptideIdentificationList") else [])
        IdXMLFile().load(self.idxml_path, self.protein_ids, self.peptide_ids)

        options = PeakFileOptions()
        options.setFillData(False)
        mzml = MzMLFile()
        mzml.setOptions(options)
        self.experiment = MSExperiment()
        mzml.load(self.mzml_path, self.experiment)

        self.spectra_by_id = {}
        self.duplicate_ids = set()
        self.faims_cv_by_id = {}
        self.has_faims = False
        self.has_im = False
        self.index_spectra()
        self.loaded = True

    @staticmethod
    def as_text(value):
        """Normalize pyOpenMS string values across binding versions."""
        return value.decode("utf-8") if isinstance(value, bytes) else str(value)

    def index_spectra(self):
        """Index spectra by native ID and detect the mobility fields present."""
        last_voltage = None
        for spectrum in self.experiment:
            native_id = self.as_text(spectrum.getNativeID())
            if not native_id:
                raise ValueError(f"mzML spectrum in {self.mzml_path} has no native ID")
            if native_id in self.spectra_by_id:
                self.duplicate_ids.add(native_id)
            self.spectra_by_id[native_id] = spectrum

            unit = spectrum.getDriftTimeUnit()
            ms_level = spectrum.getMSLevel()
            if unit == DriftTimeUnit.VSSC and ms_level > 1:
                self.has_im = True
            if unit == DriftTimeUnit.FAIMS_COMPENSATION_VOLTAGE:
                self.has_faims = True
                voltage = float(spectrum.getDriftTime())
                if not math.isfinite(voltage):
                    raise ValueError(f"Invalid FAIMS voltage on spectrum {native_id!r}")
                last_voltage = voltage
            elif ms_level > 1:
                voltage = last_voltage
            else:
                voltage = None
            self.faims_cv_by_id[native_id] = voltage

    def resolve_spectrum(self, peptide):
        """Find the unique spectrum identified by a peptide's native reference."""
        reference = (self.as_text(peptide.getMetaValue("spectrum_reference"))
                     if peptide.metaValueExists("spectrum_reference") else "")
        if not reference:
            raise ValueError(
                f"Peptide identification in {self.idxml_path} has no spectrum_reference"
            )
        if reference in self.duplicate_ids:
            raise ValueError(f"Ambiguous spectrum_reference {reference!r} in {self.mzml_path}")
        spectrum = self.spectra_by_id.get(reference)
        if spectrum is None:
            raise ValueError(f"Unresolved spectrum_reference {reference!r} in {self.mzml_path}")
        if spectrum.getMSLevel() < 2:
            raise ValueError(
                f"Identification references non-MS/MS spectrum {reference!r} in {self.mzml_path}"
            )
        return reference, spectrum

    def annotate_faims_cv(self, peptide, reference):
        """Write or verify the FAIMS_CV UserParam for one matched spectrum."""
        voltage = self.faims_cv_by_id[reference]
        if voltage is None:
            raise ValueError(
                f"No FAIMS voltage for spectrum_reference {reference!r} in {self.mzml_path}"
            )
        if peptide.metaValueExists("FAIMS_CV"):
            existing = float(peptide.getMetaValue("FAIMS_CV"))
            if not math.isfinite(existing) or not math.isclose(existing, voltage, abs_tol=1e-6):
                raise ValueError(
                    f"FAIMS_CV mismatch for {reference!r}: idXML={existing}, mzML={voltage}"
                )
            return False
        peptide.setMetaValue("FAIMS_CV", voltage)
        return True

    @staticmethod
    def valid_im(value):
        """Check whether a metadata value represents finite, positive mobility."""
        try:
            mobility = float(value)
        except (TypeError, ValueError, OverflowError):
            return False
        return math.isfinite(mobility) and mobility > 0

    def annotate_im(self, peptide, spectrum):
        """Fill missing IM from this spectrum's inverse reduced mobility (MS:1002815)."""
        if spectrum.getDriftTimeUnit() != DriftTimeUnit.VSSC:
            return False
        mobility = float(spectrum.getDriftTime())
        if not self.valid_im(mobility):
            return False
        peptide.setMetaValue("IM", mobility)
        return True

    def annotate(self, output_path):
        """Annotate matched peptide identifications and report fraction IM coverage."""
        if not self.loaded:
            raise RuntimeError("Call load() before annotate()")

        added_faims = 0
        added_im = 0
        existing_im = 0
        for index, peptide in enumerate(self.peptide_ids):
            has_valid_im = (peptide.metaValueExists("IM")
                            and self.valid_im(peptide.getMetaValue("IM")))
            existing_im += has_valid_im
            if not (self.has_faims or self.has_im):
                continue
            reference, spectrum = self.resolve_spectrum(peptide)
            faims_added = self.has_faims and self.annotate_faims_cv(peptide, reference)
            im_added = self.has_im and not has_valid_im and self.annotate_im(peptide, spectrum)
            if faims_added or im_added:
                self.peptide_ids[index] = peptide
                added_faims += faims_added
                added_im += im_added

        if added_faims or added_im:
            IdXMLFile().store(output_path, self.protein_ids, self.peptide_ids)
        else:
            shutil.copyfile(self.idxml_path, output_path)

        total = len(self.peptide_ids)
        covered = existing_im + added_im
        print(f"{self.idxml_path}: IM coverage {covered}/{total} peptide identifications "
              f"({existing_im} preserved, {added_im} recovered, {total - covered} missing)")
        print(f"Added FAIMS_CV to {added_faims} peptide identifications")


def main():
    """Run the annotation for one MSFragger fraction."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-mzml", required=True)
    parser.add_argument("--input-idxml", required=True)
    parser.add_argument("--output-idxml", required=True)
    args = parser.parse_args()
    annotator = PSMSpectrumAnnotator(args.input_idxml, args.input_mzml)
    annotator.load()
    annotator.annotate(args.output_idxml)


if __name__ == "__main__":
    main()
