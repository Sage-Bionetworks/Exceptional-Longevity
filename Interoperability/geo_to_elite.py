"""
geo_to_elite.py

General-purpose script for indexing a GEO study into Synapse and generating
ELITE metadata templates. Supports all ELITE assay types.

Outputs:
    - individual_nonhuman.csv         (individual non-human template)
    - biospecimen_nonhuman.csv        (biospecimen non-human template)
    - assay_<ASSAY_TYPE>.csv          (assay-specific metadata template)
    - file_annotations.csv            (assay-specific annotation template)
    - sra_links_log.csv               (log of Synapse entities created)

WORKFLOW:
    1. Fill in the CONFIG section
    2. Fill in the MANUAL ANNOTATIONS section
    3. Fill in the TERM MAPPINGS section
    4. Run the script
    5. Review all output CSVs before uploading to Synapse
    6. Pay special attention to organ/tissue mappings — these require
       manual review against ELITE valid values

PREREQUISITES:
    pip install synapseclient GEOparse requests pandas

NOTE ON ASSAY TYPES:
    This script generates the assay template for ONE assay type per run.
    If a study contains multiple assay types, run the script once per assay
    type with the appropriate ASSAY_TYPE and ASSAY_FIELDS set each time.

    Supported assay types and their GEO library_strategy values:
        "rnaSeq"        → RNA-Seq
        "scrnaSeq"      → RNA-Seq (single cell — check study description)
        "bisulfiteSeq"  → BISULFITE-SEQ
        "wholeGenomeSeq"→ WGS
        "metabolomics"  → OTHER (check study description)
        "metagenomics"  → METAGENOMIC
        "microbiome"    → AMPLICON
        "proteomics"    → OTHER (check study description)

Author: Melissa Klein
"""

import warnings
import requests
import time
import pandas as pd
import synapseclient
from synapseclient import File
import GEOparse

# =============================================================================
# CONFIG — fill in for each new study
# =============================================================================

# GEO accessions
# If the study is a SuperSeries, list all SubSeries in SUB_SERIES.
# If there is no SuperSeries, leave SUPER_SERIES as "" and put the single
# accession in SUB_SERIES.
SUPER_SERIES = ""           # e.g. "GSE227360" or "" if no SuperSeries
SUB_SERIES   = []           # e.g. ["GSE227358", "GSE227359"]

# Assay type — determines which assay template is generated.
# Must be one of: "rnaSeq", "scrnaSeq", "bisulfiteSeq", "wholeGenomeSeq",
#                 "metabolomics", "metagenomics", "microbiome", "proteomics"
ASSAY_TYPE = ""             # e.g. "rnaSeq"

# Synapse folder synIDs
# Create these folders manually in Synapse before running the script.
# Recommended folder structure:
#   Parent study folder
#   ├── Processed Data              ← FOLDER_PROCESSED (for count matrices etc.)
#   └── Raw Data
#       ├── <SubSeries1> Raw        ← one folder per SubSeries for SRA links
#       └── <SubSeries2> Raw
FOLDER_PROCESSED = ""       # synID, e.g. "syn12345678"
FOLDER_RAW = {}             # dict mapping SubSeries accession to synID
                            # e.g. {"GSE227358": "syn75048232",
                            #       "GSE227359": "syn75048248"}

# Processed supplementary files to index (series-level files from GEO FTP).
# Check the GEO FTP directory for each SubSeries before populating this list.
# URL pattern:
#   https://ftp.ncbi.nlm.nih.gov/geo/series/<prefix>/<acc>/suppl/<filename>
# where <prefix> replaces the last 3 digits of the accession with "nnn"
# e.g. GSE227358 -> GSE227nnn
PROCESSED_FILES = [
    # (filename, url, series_accession)
    # e.g.:
    # ("GSE227358_RNAseq_raw_counts.csv.gz",
    #  "https://ftp.ncbi.nlm.nih.gov/geo/series/GSE227nnn/GSE227358/suppl/GSE227358_RNAseq_raw_counts.csv.gz",
    #  "GSE227358"),
]

# NCBI API key — optional but strongly recommended to avoid rate limiting.
# Free to register at: https://www.ncbi.nlm.nih.gov/account/
NCBI_API_KEY = ""

# =============================================================================
# MANUAL ANNOTATIONS
# These values cannot be scraped from GEO and must be set by the data manager.
# =============================================================================

STUDY_KEY         = ""              # ELITE study key, e.g. "GEO_Gladyshev_RNAseq"
CONSORTIUM        = "ELITE"
RESOURCE_TYPE     = "experimentalData"
DATA_TYPE         = ""              # e.g. "geneExpression", "genomicVariants",
                                    # "epigenetics", "metabolomics", "proteomics"
IS_MODEL_SYSTEM   = ""              # "true" or "false"
MODEL_SYSTEM_TYPE = ""              # "animal", "cellLine", "organoid", etc.
                                    # leave blank if IS_MODEL_SYSTEM is "false"
FILE_FORMAT       = ""              # format of raw files, e.g. "FASTQ", "BAM"

# =============================================================================
# TERM MAPPINGS
# GEO stores organ/tissue/specimen as free text in sample characteristics.
# Map these to ELITE valid values. Review after template creation.
# Leave value as "" if no valid ELITE term exists (field will be blank).
#
# To find what terms appear in your study, run the script once and check
# the "raw_tissue" column in biospecimen_nonhuman.csv before finalizing.
# =============================================================================

ORGAN_MAPPING = {
    # "geo_free_text_term (lowercase)": "ELITE valid value"
    # Valid values include: adipose tissue, bone marrow, brain, breast,
    # colon, kidney, large intestine, liver, lung, lymph node, mammary gland,
    # nerve, nose, ovary, pancreas, prostate gland, skeletal muscle organ,
    # skin, spleen, Other, Unknown, Not applicable, Not collected, Not specified
    # e.g.:
    # "liver":  "liver",
    # "kidney": "kidney",
    # "brain":  "Other",
}

TISSUE_MAPPING = {
    # "geo_free_text_term (lowercase)": "ELITE valid value"
    # Valid values include brain subregions and other tissue types.
    # See ELITE data model for full list.
    # e.g.:
    # "liver":       "Other",
    # "kidney":      "Other",
    # "whole brain": "whole brain",
}

SPECIMEN_TYPE_MAPPING = {
    # "geo_free_text_term (lowercase)": "ELITE valid value"
    # Valid values: blood, brain, buffy coat, cell line, cells, nervous system,
    # organoid, plasma, saliva, serum, skin, stool, tissue, urine,
    # Not applicable, Not collected, Not specified, Other, Unknown
    # e.g.:
    # "liver":  "tissue",
    # "kidney": "tissue",
}

SPECIES_GROUP_MAPPING = {
    # Add species as needed. Common entries below.
    "Mus musculus":           "Mammal",
    "Rattus norvegicus":      "Mammal",
    "Homo sapiens":           "Human",
    "Papio anubis":           "Mammal",
    "Macaca fascicularis":    "Mammal",
    "Ursus americanus":       "Mammal",
    "Castor canadensis":      "Mammal",
    "Tamias sibiricus":       "Mammal",
    "Petaurus breviceps":     "Mammal",
    "Murina leucogaster":     "Mammal",
    "Peromyscus leucopus":    "Mammal",
}

COMMON_NAME_MAPPING = {
    "Mus musculus":           "House mouse",
    "Rattus norvegicus":      "Norway rat",
    "Homo sapiens":           "Human",
    "Papio anubis":           "Olive baboon",
    "Macaca fascicularis":    "Crab-eating macaque",
    "Ursus americanus":       "American black bear",
    "Castor canadensis":      "North American beaver",
    "Tamias sibiricus":       "Siberian chipmunk",
    "Petaurus breviceps":     "Sugar glider",
    "Murina leucogaster":     "Greater tube-nosed bat",
    "Peromyscus leucopus":    "White-footed mouse",
}

# =============================================================================
# ASSAY TEMPLATE FIELD DEFINITIONS
# Maps each ASSAY_TYPE to its GEO source fields and Component value.
# Extend this dict if new assay types are added to the ELITE data model.
#
# Each entry defines:
#   "component"   : the Component annotation value for the assay template
#   "geo_fields"  : fields extractable from GEO/SRA (mapped below in Step 6)
#   "manual_fields": fields that must be set manually (will appear blank)
# =============================================================================

ASSAY_TEMPLATE_CONFIG = {
    "rnaSeq": {
        "component":      "AssayRNAseqTemplate",
        "annotation_component": "assay_RNAseq_annotation_template",
        "sra_fields":     ["readLength", "readLengthUnits", "runType", "totalReads"],
        "geo_fields":     ["specimenID", "sampleType", "measurementTechnique",
                           "technologyPlatformVersion", "repositoryName",
                           "transcriptType", "libraryPreparationMethod"],
        "manual_fields":  ["platformLocation", "referenceTranscriptID",
                           "resultUnit", "valueReported", "libraryVersion",
                           "isStranded", "readStrandOrigin"],
    },
    "scrnaSeq": {
        "component":      "AssayscRNAseqTemplate",
        "annotation_component": "assay_scRNAseq_annotation_template",
        "sra_fields":     ["readLength", "readLengthUnits", "runType", "totalReads"],
        "geo_fields":     ["specimenID", "sampleType", "measurementTechnique",
                           "technologyPlatformVersion", "repositoryName",
                           "transcriptType", "libraryPreparationMethod"],
        "manual_fields":  ["platformLocation", "referenceTranscriptID",
                           "resultUnit", "valueReported", "libraryVersion",
                           "isStranded", "readStrandOrigin",
                           "rnaBatchID", "rnaBatchSize", "rnaBatchSizeUnit",
                           "libraryBatchID", "sequencingBatchID",
                           "sequencingBatchSize", "sequencingBatchSizeUnit",
                           "libraryPrep"],
    },
    "bisulfiteSeq": {
        "component":      "AssaybsSeqTemplate",
        "annotation_component": "assay_bsSeq_annotation_template",
        "sra_fields":     ["readLength", "readLengthUnits", "runType", "totalReads"],
        "geo_fields":     ["specimenID", "sampleType", "measurementTechnique",
                           "technologyPlatformVersion", "libraryPreparationMethod"],
        "manual_fields":  ["platformLocation", "referenceTranscriptID",
                           "libraryVersion", "isStranded", "readStrandOrigin",
                           "dnaBatchID", "dnaBatchSize", "dnaBatchSizeUnit",
                           "libraryBatchID", "libraryPrep",
                           "sequencingBatchID", "sequencingBatchSize",
                           "sequencingBatchSizeUnit", "directionalBSseqLibrary",
                           "gDNAconc", "lambdaDNAconc", "pcrCycles",
                           "meanCoverage", "conversionRatio",
                           "conversionRatioUnits", "enrichmentMethod"],
    },
    "wholeGenomeSeq": {
        "component":      "AssayWGSTemplate",
        "annotation_component": "assay_whole_genome_sequencing_annotation_template",
        "sra_fields":     ["readLength", "readLengthUnits", "runType", "totalReads"],
        "geo_fields":     ["specimenID", "sampleType", "measurementTechnique",
                           "technologyPlatformVersion", "repositoryName",
                           "libraryPreparationMethod"],
        "manual_fields":  ["platformLocation", "referenceTranscriptID",
                           "resultUnit", "valueReported", "libraryVersion",
                           "isStranded", "readStrandOrigin",
                           "rnaBatchID", "libraryBatchID", "sequencingBatchID",
                           "libraryPrep", "transcriptType"],
    },
    "metabolomics": {
        "component":      "AssayMetabolomicsTemplate",
        "annotation_component": "assay_metabolomics_annotation_template",
        "sra_fields":     [],
        "geo_fields":     ["specimenID", "sampleType", "measurementTechnique",
                           "technologyPlatformVersion"],
        "manual_fields":  ["platformLocation", "instrumentModel",
                           "samplePrepProtocol", "dataFile", "databaseSource",
                           "databaseWeblink", "databaseName", "msTarget",
                           "msAssayTechnique", "msAnalyteType",
                           "sampleIntroduction", "extractionMethod",
                           "acquisitionMode", "acquisitionSoftware",
                           "acquistionSoftwareVersion", "spectrometerFrequency",
                           "hasIonizationSource", "ionProperty"],
    },
    "metagenomics": {
        "component":      "AssayMetagenomicsTemplate",
        "annotation_component": "assay_metagenomics_annotation_template",
        "sra_fields":     [],
        "geo_fields":     ["specimenID", "sampleType", "measurementTechnique",
                           "technologyPlatformVersion"],
        "manual_fields":  ["experimentType", "platformLocation", "instrumentModel",
                           "samplePrepProtocol", "dataFile", "databaseSource",
                           "databaseWeblink", "databaseName", "databaseVersion",
                           "databaseLibrary", "libraryPrep", "libSize", "mid",
                           "assemblyName", "nucleAcidExt", "sourceMatID",
                           "libReadsSeqd", "numberContig", "libLayout",
                           "assemblyQual", "libVector", "adapters",
                           "assemblySoftware", "experimentalFactor",
                           "associatedResource", "sop", "targetGene",
                           "seqMethod", "seqPlatform", "DNAextraction"],
    },
    "microbiome": {
        "component":      "AssayMicrobiomeTemplate",
        "annotation_component": "assay_microbiome_annotation_template",
        "sra_fields":     ["readLength", "readLengthUnits", "runType", "totalReads"],
        "geo_fields":     ["specimenID", "sampleType", "measurementTechnique",
                           "technologyPlatformVersion", "libraryPreparationMethod"],
        "manual_fields":  ["platformLocation", "extractionMethod",
                           "libraryBatchID", "sequencingBatchID",
                           "sequencingBatchSize", "sequencingBatchSizeUnit",
                           "dnaBatchID", "dnaBatchSize", "dnaBatchSizeUnit",
                           "libraryPrep", "libraryVersion",
                           "isStranded", "readStrandOrigin"],
    },
    "proteomics": {
        "component":      "AssayProteomicsTemplate",
        "annotation_component": "assay_proteomics_annotation_template",
        "sra_fields":     [],
        "geo_fields":     ["specimenID", "sampleType", "measurementTechnique",
                           "technologyPlatformVersion"],
        "manual_fields":  ["experimentType", "platformLocation", "instrumentModel",
                           "samplePrepProtocol", "dataFile", "databaseSource",
                           "databaseWeblink", "databaseName",
                           "modificationParameters", "quantationStrategy",
                           "labelQuantitation", "labelFreeQuantitation",
                           "isobaricLabelingReagent", "msTarget",
                           "msAssayTechnique", "msAnalyteType",
                           "digestionMethod", "digestionReagent",
                           "fractionIdentifier", "enrichmentStrategy",
                           "enrichment"],
    },
}

# =============================================================================
# STEP 1: Validate config
# =============================================================================
print("=== Step 1: Validating config ===")
assert ASSAY_TYPE in ASSAY_TEMPLATE_CONFIG, \
    f"ASSAY_TYPE '{ASSAY_TYPE}' not recognized. Must be one of: {list(ASSAY_TEMPLATE_CONFIG.keys())}"
assert SUB_SERIES, "SUB_SERIES must contain at least one accession."
assert STUDY_KEY,  "STUDY_KEY must be set."
print(f"  Assay type   : {ASSAY_TYPE}")
print(f"  SuperSeries  : {SUPER_SERIES or '(none)'}")
print(f"  SubSeries    : {SUB_SERIES}")
print(f"  Study key    : {STUDY_KEY}")

assay_config = ASSAY_TEMPLATE_CONFIG[ASSAY_TYPE]

# =============================================================================
# STEP 2: Fetch GEO metadata
# =============================================================================
print("\n=== Step 2: Fetching GEO metadata ===")

all_gsms = {}
gsm_to_series = {}

for acc in SUB_SERIES:
    print(f"  Fetching {acc}...")
    gse = GEOparse.get_GEO(acc, destdir="/tmp", silent=True)
    for gsm_id, gsm in gse.gsms.items():
        all_gsms[gsm_id] = gsm
        gsm_to_series[gsm_id] = acc

print(f"  Total GSMs: {len(all_gsms)}")

# =============================================================================
# STEP 3: Fetch SRA run info (only for assay types that have SRA data)
# =============================================================================
print("\n=== Step 3: Fetching SRA run info ===")

def get_sra_info(gsm_id, api_key=""):
    """
    Fetches SRA run info for a given GSM accession via NCBI eutils.
    Returns dict with srr, readLength, runType, totalReads, or None if not found.

    NOTE: SRA runinfo CSV field positions can vary. Verify field indices against
    actual output for your study before finalizing. Known positions:
        0  = Run (SRR accession)
        5  = spots (total reads)
        7  = avgLength (read length)
        14 = LibraryLayout (SINGLE or PAIRED)
    """
    base      = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    key_param = f"&api_key={api_key}" if api_key else ""

    search    = requests.get(
        f"{base}esearch.fcgi?db=sra&term={gsm_id}&retmode=json{key_param}"
    ).json()
    ids = search["esearchresult"]["idlist"]
    if not ids:
        return None

    resp  = requests.get(
        f"{base}efetch.fcgi?db=sra&id={ids[0]}&rettype=runinfo&retmode=csv{key_param}"
    )
    if '{"error"' in resp.text:
        time.sleep(2)
        resp = requests.get(
            f"{base}efetch.fcgi?db=sra&id={ids[0]}&rettype=runinfo&retmode=csv{key_param}"
        )

    lines = [l for l in resp.text.strip().split("\n") if l.strip()]
    if not lines:
        return None

    fields = lines[0].split(",")
    return {
        "srr":        fields[0],
        "totalReads": fields[5],
        "readLength": fields[7],
        "runType":    "pairedEnd" if fields[14].upper() == "PAIRED" else "singleEnd",
    }

sra_info = {}
if assay_config["sra_fields"]:
    for i, gsm_id in enumerate(all_gsms.keys()):
        info = get_sra_info(gsm_id, api_key=NCBI_API_KEY)
        if info:
            sra_info[gsm_id] = info
            print(f"  [{i+1}/{len(all_gsms)}] {gsm_id}: {info['srr']}")
        else:
            print(f"  [{i+1}/{len(all_gsms)}] {gsm_id}: no SRA record found")
        time.sleep(0.35 if not NCBI_API_KEY else 0.11)
else:
    print(f"  Skipping SRA fetch (not applicable for {ASSAY_TYPE})")

# =============================================================================
# Helper functions
# =============================================================================

def get_char(gsm, key, default=""):
    """Extracts a value from GEO sample characteristics by key (case-insensitive)."""
    for char in gsm.metadata.get("characteristics_ch1", []):
        if ":" in char:
            k, v = char.split(":", 1)
            if k.strip().lower() == key.lower():
                return v.strip()
    return default

def get_meta(gsm, key, default=""):
    """Extracts a value from GEO sample-level metadata by key."""
    return gsm.metadata.get(key, [default])[0]

def get_tissue(gsm):
    """
    Attempts to extract tissue/organ from GEO characteristics.
    GEO studies use different field names — tries common variants in order.
    Modify this list if your study uses a different field name.
    """
    for key in ["tissue", "organ", "source name", "tissue type",
                "cell type", "body site"]:
        val = get_char(gsm, key)
        if val:
            return val
    return ""

# =============================================================================
# STEP 4: Build individual non-human template
# =============================================================================
print("\n=== Step 4: Building individual non-human template ===")

individual_rows = []
for gsm_id, gsm in all_gsms.items():
    organism = get_meta(gsm, "organism_ch1")
    individual_rows.append({
        "individualID":      gsm_id,
        "studyCode":         STUDY_KEY,
        "taxon":             organism,
        "speciesGroup":      SPECIES_GROUP_MAPPING.get(organism, ""),
        "speciesName":       organism,
        "commonName":        COMMON_NAME_MAPPING.get(organism, ""),
        "sex":               get_char(gsm, "sex"),
        "lifeStage":         get_char(gsm, "life stage"),
        "speciesAge":        get_char(gsm, "age"),
        "captivityStatus":   "",
        "captivityDuration": "",
        "strain":            get_char(gsm, "strain"),
        "genotype":          get_char(gsm, "genotype"),
        "treatment":         get_char(gsm, "treatment"),
        "dose":              get_char(gsm, "dose"),
        "Component":         "individualNonhumanTemplate",
    })

df_individual = pd.DataFrame(individual_rows)
df_individual.to_csv("individual_nonhuman.csv", index=False)
print(f"  Written {len(df_individual)} rows to individual_nonhuman.csv")

# =============================================================================
# STEP 5: Build biospecimen non-human template
# =============================================================================
print("\n=== Step 5: Building biospecimen non-human template ===")

biospecimen_rows = []
for gsm_id, gsm in all_gsms.items():
    raw_tissue = get_tissue(gsm)
    raw_lower  = raw_tissue.lower()

    biospecimen_rows.append({
        "individualID":    gsm_id,
        "specimenID":      gsm_id,
        "isMultiSpecimen": "false",
        "specimenType":    SPECIMEN_TYPE_MAPPING.get(raw_lower, ""),
        "assay":           ASSAY_TYPE,
        "specimenAge":     get_char(gsm, "age"),
        "samplingAge":     "",
        "organ":           ORGAN_MAPPING.get(raw_lower, ""),
        "tissue":          TISSUE_MAPPING.get(raw_lower, ""),
        "nucleicAcidSource": get_meta(gsm, "molecule_ch1"),
        "cellType":        get_char(gsm, "cell type"),
        "fastingState":    "",
        "isPostMortem":    "",
        "raw_tissue":      raw_tissue,   # helper column — remove before upload
        "Component":       "biospecimenNonhumanTemplate",
    })

df_biospecimen = pd.DataFrame(biospecimen_rows)
df_biospecimen.to_csv("biospecimen_nonhuman.csv", index=False)
print(f"  Written {len(df_biospecimen)} rows to biospecimen_nonhuman.csv")
print(f"  NOTE: Review 'raw_tissue' column and update ORGAN_MAPPING/TISSUE_MAPPING")
print(f"        then remove 'raw_tissue' column before uploading to Synapse.")

# =============================================================================
# STEP 6: Build assay-specific metadata template
# =============================================================================
print(f"\n=== Step 6: Building {ASSAY_TYPE} assay template ===")

assay_rows = []
for gsm_id, gsm in all_gsms.items():
    sra       = sra_info.get(gsm_id, {})
    raw_tissue = get_tissue(gsm)

    # Base fields common to most assay templates
    row = {
        "Filename":                 gsm_id,
        "specimenID":               gsm_id,
        "sampleType":               SPECIMEN_TYPE_MAPPING.get(raw_tissue.lower(), ""),
        "measurementTechnique":     get_meta(gsm, "library_strategy") or ASSAY_TYPE,
        "technologyPlatformVersion": get_meta(gsm, "instrument_model"),
        "libraryPreparationMethod": get_meta(gsm, "library_selection"),
        "repositoryName":           "GEO",
        "transcriptType":           get_meta(gsm, "molecule_ch1"),
        # SRA-derived fields (blank if not applicable for this assay type)
        "readLength":               sra.get("readLength", ""),
        "readLengthUnits":          "bp" if sra.get("readLength") else "",
        "runType":                  sra.get("runType", ""),
        "totalReads":               sra.get("totalReads", ""),
        # Manual fields — blank, to be filled in by data manager if available
        "platformLocation":         "",
        "referenceTranscriptID":    "",
        "resultUnit":               "",
        "valueReported":            "",
        "libraryVersion":           "",
        "isStranded":               "",
        "readStrandOrigin":         "",
        "Component":                assay_config["component"],
    }

    # Add any assay-specific manual fields not in the base set
    for field in assay_config["manual_fields"]:
        if field not in row:
            row[field] = ""

    assay_rows.append(row)

df_assay = pd.DataFrame(assay_rows)
output_assay = f"assay_{ASSAY_TYPE}.csv"
df_assay.to_csv(output_assay, index=False)
print(f"  Written {len(df_assay)} rows to {output_assay}")

# =============================================================================
# STEP 7: Create Synapse link entities for processed GEO files
# =============================================================================
print("\n=== Step 7: Creating Synapse link entities for processed files ===")

syn = synapseclient.login()

for filename, url, series in PROCESSED_FILES:
    try:
        f = File(path=url, name=filename, parent=FOLDER_PROCESSED, synapseStore=False)
        f.annotations = {
            "geoSuperSeries": SUPER_SERIES,
            "geoSubSeries":   series,
            "fileType":       "processed",
            "studyKey":       STUDY_KEY,
            "assay":          ASSAY_TYPE,
        }
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            stored = syn.store(f)
        print(f"  [OK] {filename} -> {stored.id}")
    except Exception as e:
        print(f"  [ERROR] {filename}: {e}")

# =============================================================================
# STEP 8: Create Synapse link entities for SRA raw files
# =============================================================================
print("\n=== Step 8: Creating Synapse link entities for SRA links ===")

sra_log = []
for gsm_id, info in sra_info.items():
    srr    = info["srr"]
    series = gsm_to_series[gsm_id]
    folder = FOLDER_RAW.get(series)
    url    = f"https://www.ncbi.nlm.nih.gov/sra/{srr}"

    if not folder:
        print(f"  [SKIP] {srr}: no folder configured for {series}")
        sra_log.append({"gsm": gsm_id, "srr": srr, "series": series,
                        "synapse_id": "", "status": "skipped"})
        continue

    try:
        f = File(path=url, name=srr, parent=folder, synapseStore=False)
        f.annotations = {
            "geoSuperSeries": SUPER_SERIES,
            "geoSubSeries":   series,
            "geoSample":      gsm_id,
            "sraRun":         srr,
            "fileType":       "raw",
            "assay":          ASSAY_TYPE,
            "studyKey":       STUDY_KEY,
        }
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            stored = syn.store(f)
        print(f"  [OK] {gsm_id} / {srr} -> {stored.id}")
        sra_log.append({"gsm": gsm_id, "srr": srr, "series": series,
                        "synapse_id": stored.id, "status": "created"})
    except Exception as e:
        print(f"  [ERROR] {srr}: {e}")
        sra_log.append({"gsm": gsm_id, "srr": srr, "series": series,
                        "synapse_id": "", "status": "error"})

pd.DataFrame(sra_log).to_csv("sra_links_log.csv", index=False)
print(f"  SRA log written to sra_links_log.csv")

# =============================================================================
# STEP 9: Build file annotation template for SRA entities
# Uses the assay-specific annotation template fields from the data model.
# =============================================================================
print("\n=== Step 9: Building file annotation template ===")

file_annot_rows = []
for entry in sra_log:
    if entry["status"] != "created":
        continue
    gsm_id   = entry["gsm"]
    gsm      = all_gsms[gsm_id]
    organism = get_meta(gsm, "organism_ch1")
    sra      = sra_info.get(gsm_id, {})
    raw_tissue = get_tissue(gsm)

    row = {
        "Filename":                  entry["srr"],
        "isMultiSpecimen":           "false",
        "speciesName":               organism,
        "speciesGroup":              SPECIES_GROUP_MAPPING.get(organism, ""),
        "familyStudyParticipant":    "",
        "assay":                     ASSAY_TYPE,
        "fileFormat":                FILE_FORMAT,
        "consortium":                CONSORTIUM,
        "studyKey":                  STUDY_KEY,
        "resourceType":              RESOURCE_TYPE,
        "dataType":                  DATA_TYPE,
        "dataSubtype":               "raw",
        "metadataType":              "",
        "analysisType":              "",
        "isModelSystem":             IS_MODEL_SYSTEM,
        "ModelSystemType":           MODEL_SYSTEM_TYPE,
        "organ":                     ORGAN_MAPPING.get(raw_tissue.lower(), ""),
        "tissue":                    TISSUE_MAPPING.get(raw_tissue.lower(), ""),
        "specimenType":              SPECIMEN_TYPE_MAPPING.get(raw_tissue.lower(), ""),
        "measurementTechnique":      get_meta(gsm, "library_strategy") or ASSAY_TYPE,
        "technologyPlatformVersion": get_meta(gsm, "instrument_model"),
        "libraryPreparationMethod":  get_meta(gsm, "library_selection"),
        "readLength":                sra.get("readLength", ""),
        "readLengthUnits":           "bp" if sra.get("readLength") else "",
        "runType":                   sra.get("runType", ""),
        "totalReads":                sra.get("totalReads", ""),
        "Component":                 assay_config["annotation_component"],
    }

    file_annot_rows.append(row)

df_file_annots = pd.DataFrame(file_annot_rows)
df_file_annots.to_csv("file_annotations.csv", index=False)
print(f"  Written {len(df_file_annots)} rows to file_annotations.csv")

# =============================================================================
# SUMMARY
# =============================================================================
print("\n=== Summary ===")
print(f"GSMs processed       : {len(all_gsms)}")
print(f"SRA records fetched  : {len(sra_info)}")
print(f"Individual rows      : {len(df_individual)}")
print(f"Biospecimen rows     : {len(df_biospecimen)}")
print(f"Assay rows           : {len(df_assay)}")
print(f"File annotation rows : {len(df_file_annots)}")
if sra_log:
    created = sum(1 for r in sra_log if r["status"] == "created")
    errors  = sum(1 for r in sra_log if r["status"] == "error")
    print(f"SRA links created    : {created}/{len(sra_log)}")
    if errors:
        print(f"SRA link errors      : {errors} — check sra_links_log.csv")

print("\nNext steps:")
print("  1. Review biospecimen_nonhuman.csv 'raw_tissue' column")
print("     Update ORGAN_MAPPING, TISSUE_MAPPING, SPECIMEN_TYPE_MAPPING as needed")
print("     Re-run to regenerate with correct mappings, then remove 'raw_tissue' column")
print("  2. Review all output CSVs for conformity to ELITE data model")
print("  3. Upload metadata files to Synapse study folder")
print("  4. Apply file_annotations.csv to SRA link entities")
