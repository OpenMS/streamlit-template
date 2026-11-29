"""Find a proteome on UniProt and download its proteins as FASTA.

Streamlit-free (the widget is ``uniprot_ui.py``), so it can be tested and used
from scripts. It talks to the UniProt REST API
(https://www.uniprot.org/help/api_queries) only:

- ``search_proteomes(text)`` looks proteomes up by organism name or NCBI
  taxonomy ID in ``/proteomes/search``;
- ``fasta_query(upid, reviewed_only)`` is the UniProtKB query for the proteins
  of one proteome, all of them or the reviewed (Swiss-Prot) entries only;
- ``count_proteins(query)`` asks ``/uniprotkb/search`` how many entries the
  query has;
- ``download_fasta(query, dest)`` streams ``/uniprotkb/stream`` into a file,
  through a ``.part`` file so a cut-off download never looks finished.
- ``entry_fasta(accession)`` fetches the FASTA record of one UniProtKB
  entry (an isoform such as ``P0ACF0-2`` too) from ``/uniprotkb/<accession>.fasta``.
- ``add_entries(accessions, dest)`` appends more entries (a spike-in such as
  ``UPS_STANDARD``) to a downloaded proteome in one ``/uniprotkb/stream`` request;
  ``parse_accessions(text)`` reads them from what a user typed.

Requests are throttled: one process sends at most one every ``MIN_INTERVAL``
seconds, and a 429 or server error is retried (``MAX_TRIES``) after UniProt's
``Retry-After``, else with exponential back-off. biotite's
``biotite.database.uniprot`` covers only UniProtKB search and per-accession
fetch, with neither throttling nor the proteome endpoints, so it is not used.

``UNIPROT_REST_URL`` in the environment points it at another server (a mirror,
or a stand-in for tests).
"""

from __future__ import annotations

import difflib
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import requests

BASE_URL = os.environ.get("UNIPROT_REST_URL", "https://rest.uniprot.org").rstrip("/")
TIMEOUT = (15, 300)  # connect, read (UniProt starts streaming large proteomes slowly)
HEADERS = {"User-Agent": "OpenMS-WebApp (https://github.com/OpenMS/streamlit-template)"}

# proteome_type query value of reference proteomes, representative or not
# (UniProt's search field takes REFERENCE, NON_REFERENCE and EXCLUDED; the
# numbers its responses use match nothing in a query)
REFERENCE = "REFERENCE"


class UniProtError(RuntimeError):
    """UniProt could not be reached or answered with an error."""


@dataclass
class Proteome:
    upid: str
    organism: str
    common_name: str
    taxon_id: Optional[int]
    proteome_type: str
    protein_count: Optional[int]

    @property
    def is_reference(self) -> bool:
        return "reference" in self.proteome_type.lower()

    def label(self) -> str:
        name = self.organism
        if self.common_name and self.common_name.lower() not in name.lower():
            name += f" ({self.common_name})"
        parts = [name, self.upid]
        if self.taxon_id is not None:
            parts.append(f"taxon {self.taxon_id}")
        if self.protein_count is not None:
            parts.append(f"{self.protein_count:,} proteins")
        if self.proteome_type:
            parts.append(self.proteome_type)
        return " · ".join(parts)


MAX_TRIES = 4
MIN_INTERVAL = 0.2  # seconds between two requests of this process
_RETRY_STATUS = {429, 500, 502, 503, 504}
_last_request = [0.0]
_lock = threading.Lock()
_sleep = time.sleep


def _wait_turn() -> None:
    """Space requests out so one app never sends UniProt bursts."""
    with _lock:
        wait = _last_request[0] + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            _sleep(wait)
        _last_request[0] = time.monotonic()


def _retry_after(response: requests.Response, attempt: int) -> float:
    """Seconds to wait before the next try: UniProt's Retry-After, else back-off."""
    value = response.headers.get("Retry-After", "")
    if value.strip().isdigit():
        return min(float(value), 60.0)
    return min(2.0 ** attempt, 30.0)


def _get(path: str, params: dict, stream: bool = False) -> requests.Response:
    """GET with request spacing and retries on 429 and server errors."""
    for attempt in range(MAX_TRIES):
        _wait_turn()
        try:
            response = requests.get(
                f"{BASE_URL}{path}", params=params, headers=HEADERS, timeout=TIMEOUT, stream=stream
            )
        except requests.RequestException as e:
            if attempt + 1 < MAX_TRIES:
                _sleep(min(2.0 ** attempt, 30.0))
                continue
            raise UniProtError(f"UniProt could not be reached: {e}") from e
        if response.status_code in _RETRY_STATUS and attempt + 1 < MAX_TRIES:
            delay = _retry_after(response, attempt)
            response.close()
            _sleep(delay)
            continue
        break
    if response.status_code != 200:
        message = ""
        try:
            message = "; ".join(response.json().get("messages", []))
        except ValueError:
            pass
        error = UniProtError(
            f"UniProt answered {response.status_code}" + (f": {message}" if message else "")
        )
        error.status = response.status_code
        raise error
    return response


#: How a name search widens when nothing is found: whole words, then each word
#: as a prefix ("Escher" finds Escherichia), then shortened prefixes, which
#: also catch a typo near the end ("Eschericha"), then every field (common
#: names such as "human").
SEARCH_STEPS = ("words", "prefix", "stem", "free")


def _name_terms(text: str, step: str = "words") -> List[str]:
    """The words of an organism name as query terms for one ``SEARCH_STEPS``
    step. An abbreviated word ("E." in "E. coli", or a single letter) always
    matches as a prefix."""
    terms = []
    for token in re.findall(r"[A-Za-z0-9]+\.?", text):
        word = token.rstrip(".")
        if token.endswith(".") or len(word) == 1:
            terms.append(f"{word}*")
        elif step == "prefix" and not word.isdigit():
            terms.append(f"{word}*")
        elif step == "stem" and not word.isdigit():
            terms.append(f"{word[:max(3, min(len(word) - 2, (len(word) * 2 + 2) // 3))]}*")
        else:
            terms.append(word)
    if not terms:
        raise ValueError("Enter an organism name or a taxonomy ID.")
    return terms


def proteome_query(text: str, reference_only: bool = True, step: str = "words") -> str:
    """The /proteomes query for an organism name or taxonomy ID.

    A name matches when every word is in the organism name, in any order, so
    "E. coli", "coli K12" and "Homo sapiens" each find their proteomes;
    ``step`` (one of ``SEARCH_STEPS``) widens the match.
    """
    text = text.strip()
    if not text:
        raise ValueError("Enter an organism name or a taxonomy ID.")
    if text.isdigit():
        query = f"(organism_id:{text} OR taxonomy_id:{text})"
    elif step == "free":
        query = "(" + " AND ".join(_name_terms(text, "prefix")) + ")"
    else:
        query = "(" + " AND ".join(f"organism_name:{t}" for t in _name_terms(text, step)) + ")"
    if reference_only:
        query += f" AND (proteome_type:{REFERENCE})"
    return query


def _proteome(entry: dict) -> Proteome:
    taxonomy = entry.get("taxonomy") or {}
    taxon_id = taxonomy.get("taxonId")
    count = entry.get("proteinCount")
    return Proteome(
        upid=entry.get("id") or entry.get("upid") or "",
        organism=taxonomy.get("scientificName") or entry.get("organism") or "",
        common_name=taxonomy.get("commonName") or "",
        taxon_id=int(taxon_id) if isinstance(taxon_id, (int, str)) and str(taxon_id).isdigit() else None,
        proteome_type=entry.get("proteomeType") or "",
        protein_count=int(count) if isinstance(count, int) else None,
    )


def search_proteomes(text: str, reference_only: bool = True, size: int = 50) -> List[Proteome]:
    """Proteomes of the organisms that match an organism name or taxonomy ID:
    reference proteomes first, representative ones among them before the rest,
    then the names closest to ``text``, larger proteomes before smaller ones.
    A name that finds nothing is searched again more loosely (``SEARCH_STEPS``)."""
    proteomes: List[Proteome] = []
    steps = SEARCH_STEPS[:1] if text.strip().isdigit() else SEARCH_STEPS
    for step in steps:
        query = proteome_query(text, reference_only, step)
        results = _get("/proteomes/search", {"query": query, "format": "json", "size": size}).json()
        proteomes = [p for p in map(_proteome, results.get("results", [])) if p.upid]
        if proteomes:
            break
    typed = text.strip().lower()
    proteomes.sort(key=lambda p: (
        not p.is_reference,
        "representative" not in p.proteome_type.lower(),
        -round(difflib.SequenceMatcher(None, typed, p.organism.lower()).ratio(), 1),
        -(p.protein_count or 0),
    ))
    return proteomes


def fasta_query(upid: str, reviewed_only: bool) -> str:
    """The UniProtKB query for the proteins of one proteome."""
    if not re.fullmatch(r"UP\d{9,}", upid):
        raise ValueError(f"Not a UniProt proteome ID: {upid}")
    query = f"(proteome:{upid})"
    if reviewed_only:
        query += " AND (reviewed:true)"
    return query


def count_proteins(query: str) -> Optional[int]:
    """How many UniProtKB entries the query has (None if UniProt does not say)."""
    response = _get("/uniprotkb/search", {"query": query, "format": "json", "size": 1})
    total = response.headers.get("x-total-results")
    return int(total) if total and total.isdigit() else None


#: A UniProtKB accession, optionally with an isoform number (P0ACF0, A0A023GPI8, P0ACF0-2)
ACCESSION = re.compile(
    r"(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})(?:-\d+)?"
)


def entry_fasta(accession: str) -> str:
    """The FASTA record (header line and sequence) of one UniProtKB entry.

    ``accession`` is an accession such as ``P0ACF0``, or an isoform such as
    ``P0ACF0-2``. Raises ``ValueError`` for anything else and ``UniProtError``
    when UniProt has no such entry or cannot be reached.
    """
    accession = (accession or "").strip()
    if not ACCESSION.fullmatch(accession):
        raise ValueError(f"'{accession}' is not a UniProt accession (e.g. P0ACF0 or P0ACF0-2)")
    text = _get(f"/uniprotkb/{accession}.fasta", {}).text
    if not text.startswith(">"):
        raise UniProtError(f"UniProt has no entry {accession}")
    return text


#: The 48 human proteins of the UPS1 and UPS2 standards (Sigma-Aldrich), the
#: usual spike-in of benchmark datasets, so they can be added to a proteome
UPS_STANDARD = (
    "O00762", "O76070", "P00167", "P00441", "P00709", "P00915", "P00918", "P01008",
    "P01031", "P01112", "P01127", "P01133", "P01344", "P01375", "P01579", "P02144",
    "P02741", "P02753", "P02768", "P02787", "P02788", "P04040", "P05413", "P06396",
    "P06732", "P08263", "P08758", "P09211", "P0CG47", "P10145", "P10599", "P10636",
    "P12081", "P15559", "P16083", "P41159", "P51965", "P55957", "P61626", "P61769",
    "P62937", "P63165", "P63279", "P68871", "P69905", "P99999", "Q06830", "Q15843",
)


def parse_accessions(text: str) -> List[str]:
    """The UniProtKB accessions in ``text`` (separated by spaces, commas, semicolons
    or lines), in order and without repeats. Raises ``ValueError`` naming any
    word that is not an accession."""
    words = [w for w in re.split(r"[\s,;]+", text or "") if w]
    bad = [w for w in words if not ACCESSION.fullmatch(w)]
    if bad:
        raise ValueError(
            "Not UniProt accessions: " + ", ".join(bad[:5]) + (" …" if len(bad) > 5 else "")
        )
    return list(dict.fromkeys(words))


def entries_query(accessions) -> str:
    """The UniProtKB query for a list of entries (``accession:A OR accession:B``)."""
    accessions = list(accessions)
    if not accessions or not all(ACCESSION.fullmatch(a) for a in accessions):
        raise ValueError("Give one or more UniProt accessions")
    return "(" + " OR ".join(f"accession:{a}" for a in accessions) + ")"


def add_entries(accessions, dest: Path) -> Tuple[int, List[str]]:
    """Append the FASTA records of ``accessions`` to the file ``dest``.

    Entries are fetched in one request, an isoform (``P10636-8``) on its own,
    since a search by accession answers with the canonical entry; a record
    counts for the accession it was asked for only when its header names
    exactly that accession. Entries the file already holds are not added
    twice. Returns the number of records appended and the accessions UniProt
    has no entry for (unknown or obsolete). Raises ``UniProtError`` when
    UniProt cannot be reached, leaving ``dest`` unchanged.
    """
    dest = Path(dest)
    accessions = list(accessions)
    entries = [a for a in accessions if "-" not in a]
    isoforms = [a for a in accessions if "-" in a]
    records = []
    try:
        if entries:
            text = _get(
                "/uniprotkb/stream", {"query": entries_query(entries), "format": "fasta"}
            ).text
            records += [r for r in re.split(r"(?m)^(?=>)", text) if r.startswith(">")]
        for accession in isoforms:
            try:
                text = _get(f"/uniprotkb/{accession}.fasta", {}).text
            except UniProtError as e:
                if getattr(e, "status", None) in (400, 404):
                    continue  # no such isoform
                raise
            records += [r for r in re.split(r"(?m)^(?=>)", text) if r.startswith(">")]
    except requests.RequestException as e:
        raise UniProtError(f"The download from UniProt broke off: {e}") from e
    asked = set(accessions)
    existing = dest.read_text(encoding="utf-8") if dest.exists() else ""
    present = set(_RECORD_ACCESSION.findall(existing))
    found, keep = set(), []
    for record in records:
        m = _RECORD_ACCESSION.match(record)
        acc = m.group(1) if m else ""
        if acc not in asked:
            continue
        found.add(acc)
        if acc not in present:
            present.add(acc)
            keep.append(record if record.endswith("\n") else record + "\n")
    if keep:
        with open(dest, "a", encoding="utf-8") as f:
            if existing and not existing.endswith("\n"):
                f.write("\n")
            f.writelines(keep)
    return len(keep), [a for a in accessions if a not in found]


#: The accession of a FASTA record header (``>sp|P02768|ALBU_HUMAN ...``)
_RECORD_ACCESSION = re.compile(r"(?m)^>\w+\|([^|\s]+)\|")


def fasta_filename(proteome: Proteome, reviewed_only: bool, isoforms: bool, extra: int = 0) -> str:
    organism = re.sub(r"[^A-Za-z0-9]+", "_", proteome.organism).strip("_") or "proteome"
    name = f"{proteome.upid}_{organism}_{'swissprot' if reviewed_only else 'all'}"
    if isoforms:
        name += "_isoforms"
    if extra:
        name += f"_plus{extra}"
    return name + ".fasta"


def download_fasta(
    query: str,
    dest: Path,
    isoforms: bool = False,
    progress: Optional[Callable[[int, int], None]] = None,
) -> int:
    """Stream the proteins of ``query`` as FASTA into ``dest``.

    ``progress(bytes, entries)`` is called while the file arrives. Returns the
    number of entries; raises ``UniProtError`` (and leaves no file) when the
    download fails or is empty.
    """
    dest = Path(dest)
    part = dest.with_name(f".{dest.name}.part")
    params = {"query": query, "format": "fasta"}
    if isoforms:
        params["includeIsoform"] = "true"
    response = _get("/uniprotkb/stream", params, stream=True)
    n_bytes = n_entries = 0
    first = last = b""
    try:
        with open(part, "wb") as f:
            # requests undoes the gzip transfer encoding UniProt applies
            for chunk in response.iter_content(chunk_size=1 << 20):
                if not chunk:
                    continue
                if not first:
                    first = chunk[:1]
                f.write(chunk)
                n_bytes += len(chunk)
                # Headers start a line; one may straddle two chunks
                n_entries += chunk.count(b"\n>") + (last == b"\n" and chunk[:1] == b">")
                last = chunk[-1:]
                if progress is not None:
                    progress(n_bytes, n_entries + (first == b">"))
    except (requests.RequestException, OSError) as e:
        part.unlink(missing_ok=True)
        raise UniProtError(f"The download from UniProt broke off: {e}") from e
    finally:
        response.close()
    n_entries += first == b">"
    if not n_entries:
        part.unlink(missing_ok=True)
        raise UniProtError("UniProt returned no proteins for this proteome.")
    os.replace(part, dest)
    return n_entries
