"""
UniProt proteome search and FASTA download (src/workflow/uniprot.py) and its
widget (src/workflow/uniprot_ui.py), against a local stand-in for the UniProt
REST API that answers in UniProt's response format.
"""
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(PROJECT_ROOT)

from streamlit.testing.v1 import AppTest  # noqa: E402

from src.workflow import uniprot  # noqa: E402

PROTEOMES = [
    {"id": "UP000000625", "proteomeType": "Reference and representative proteome",
     "taxonomy": {"scientificName": "Escherichia coli (strain K12)", "taxonId": 83333},
     "proteinCount": 4402},
    {"id": "UP000001410", "proteomeType": "Other proteome",
     "taxonomy": {"scientificName": "Escherichia coli O6:H1", "taxonId": 199310},
     "proteinCount": 5336},
]
YEAST = {"id": "UP000002311", "proteomeType": "Reference proteome",
         "taxonomy": {"scientificName": "Saccharomyces cerevisiae (strain ATCC 204508 / S288c)",
                      "taxonId": 559292, "commonName": "Baker's yeast"},
         "proteinCount": 6067}
YEAST_OTHER = {"id": "UP000032948", "proteomeType": "Other proteome",
               "taxonomy": {"scientificName": "Saccharomyces cerevisiae YJM456", "taxonId": 1294312},
               "proteinCount": 5475}
# What UniProt's proteome_type query values match (the numbers match nothing)
PROTEOME_TYPES = {
    "REFERENCE": lambda label: label.lower().startswith("reference"),
    "NON_REFERENCE": lambda label: not label.lower().startswith("reference"),
}
HUMAN = {"id": "UP000005640", "proteomeType": "Reference and representative proteome",
         "taxonomy": {"scientificName": "Homo sapiens", "taxonId": 9606, "commonName": "Human"},
         "proteinCount": 82485}
FASTA = {
    False: "".join(f">tr|A{i:05d}|A{i}_ECOLI Protein {i}\nMKTAYIAKQR\n" for i in range(7)),
    True: ">sp|P0A7V8|RS4_ECOLI 30S ribosomal protein S4\nMARYLGPKLK\n"
          ">sp|P0A7W1|RS5_ECOLI 30S ribosomal protein S5\nMAHIEKQAGE\n",
}

ENTRIES = {
    "P02768": ">sp|P02768|ALBU_HUMAN Albumin\nMKWVTFISLL\n",
    "P00915": ">sp|P00915|CAH1_HUMAN Carbonic anhydrase 1\nMASPDWGYDD\n",
    "P0A7V8": ">sp|P0A7V8|RS4_ECOLI 30S ribosomal protein S4\nMARYLGPKLK\n",
    "P10636": ">sp|P10636|TAU_HUMAN Microtubule-associated protein tau\nMAEPRQEFEV\n",
}
ISOFORM = ">sp|P10636-8|TAU_HUMAN Isoform Tau-F of Microtubule-associated protein tau\nMAEPRQEF\n"


@pytest.fixture
def server(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body, content_type, headers=None):
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            seen.append((url.path, q))
            query = q.get("query", "")
            reviewed = "reviewed:true" in query
            if url.path == "/proteomes/search":
                found = list(PROTEOMES)
                if "Saccharomyces" in query or "559292" in query:
                    found = [YEAST_OTHER, YEAST]
                types = re.findall(r"proteome_type:(\w+)", query)
                if types:
                    found = [p for p in found
                             if any(PROTEOME_TYPES.get(t, lambda _: False)(p["proteomeType"])
                                    for t in types)]
                if query == "(human*)":  # a common name is matched in every field
                    found = [HUMAN]
                if "noth" in query or ("hum" in query and "organism_name" in query):
                    found = []
                if "O6" in query:  # a strain with no reference proteome
                    found = [p for p in found if "O6" in p["taxonomy"]["scientificName"]]
                if "Eschericha" in query:  # a typo: only the shortened prefix finds it
                    found = []
                self._send(json.dumps({"results": found}), "application/json")
            elif url.path == "/uniprotkb/search":
                n = FASTA[reviewed].count(">")
                self._send(json.dumps({"results": []}), "application/json",
                           {"x-total-results": str(n)})
            elif url.path == "/uniprotkb/P0A7V8.fasta":
                self._send(FASTA[True].split(">sp|P0A7W1")[0], "text/plain")
            elif url.path == "/uniprotkb/P10636-8.fasta":
                self._send(ISOFORM, "text/plain")
            elif url.path == "/uniprotkb/stream" and "accession:" in query:
                # Entries by accession: the known ones, in UniProt's order
                asked = [a for a in query.strip("()").replace("accession:", "").split(" OR ")]
                self._send("".join(ENTRIES[a] for a in sorted(asked) if a in ENTRIES),
                           "text/plain")
            elif url.path == "/uniprotkb/stream":
                self._send(FASTA[reviewed], "text/plain")
            elif url.path == "/busy" and sum(p == "/busy" for p, _ in seen) < 3:
                self.send_response(429)
                self.send_header("Retry-After", "0")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif url.path == "/busy":
                self._send("{}", "application/json")
            else:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"messages": ["bad request"]}).encode())

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(uniprot, "BASE_URL", f"http://127.0.0.1:{httpd.server_port}")
    monkeypatch.setattr(uniprot, "MIN_INTERVAL", 0.0)
    monkeypatch.setattr(uniprot, "_sleep", lambda s: None)
    yield SimpleNamespace(seen=seen, url=uniprot.BASE_URL)
    httpd.shutdown()


def test_queries():
    assert uniprot.proteome_query("9606") == \
        "(organism_id:9606 OR taxonomy_id:9606) AND (proteome_type:REFERENCE)"
    assert uniprot.proteome_query(' Homo "sapiens" ', reference_only=False) == \
        "(organism_name:Homo AND organism_name:sapiens)"
    assert uniprot.proteome_query("E. coli", reference_only=False) == \
        "(organism_name:E* AND organism_name:coli)"
    assert uniprot.proteome_query("Eschericha", reference_only=False, step="prefix") == \
        "(organism_name:Eschericha*)"
    assert uniprot.proteome_query("Eschericha", reference_only=False, step="stem") == \
        "(organism_name:Escheri*)"
    assert uniprot.proteome_query("E coli K-12", reference_only=False, step="free") == \
        "(E* AND coli* AND K* AND 12)"
    with pytest.raises(ValueError):
        uniprot.proteome_query(' "() ')
    with pytest.raises(ValueError):
        uniprot.proteome_query("  ")
    assert uniprot.fasta_query("UP000005640", True) == "(proteome:UP000005640) AND (reviewed:true)"
    assert uniprot.fasta_query("UP000005640", False) == "(proteome:UP000005640)"
    with pytest.raises(ValueError):
        uniprot.fasta_query("UP1) OR (reviewed:false", True)


def test_search_puts_reference_proteomes_first(server):
    found = uniprot.search_proteomes("Escherichia coli", reference_only=False)
    assert [p.upid for p in found] == ["UP000000625", "UP000001410"]
    assert found[0].is_reference and not found[1].is_reference
    assert found[0].label() == ("Escherichia coli (strain K12) · UP000000625 · taxon 83333 · "
                                "4,402 proteins · Reference and representative proteome")
    assert [p.upid for p in uniprot.search_proteomes("Escherichia coli")] == ["UP000000625"]


def test_reference_proteome_that_is_not_representative(server):
    """A reference proteome that is not also representative (baker's yeast S288c)
    is found by the reference search, by name and by taxonomy ID."""
    for text in ("Saccharomyces cerevisiae", "559292"):
        found = uniprot.search_proteomes(text)
        assert [p.upid for p in found] == ["UP000002311"]
        assert found[0].is_reference


def test_search_finds_abbreviations_and_common_names(server):
    assert [p.upid for p in uniprot.search_proteomes("E. coli", reference_only=False)] == \
        ["UP000000625", "UP000001410"]
    assert server.seen[-1][1]["query"] == "(organism_name:E* AND organism_name:coli)"
    # No organism is named "human": the same words are searched in every field
    server.seen.clear()
    assert [p.upid for p in uniprot.search_proteomes("human", reference_only=False)] == ["UP000005640"]
    assert [q["query"] for _, q in server.seen] == [
        "(organism_name:human)", "(organism_name:human*)", "(organism_name:hum*)", "(human*)"]
    server.seen.clear()
    assert uniprot.search_proteomes("Eschericha", reference_only=False)
    assert server.seen[-1][1]["query"] == "(organism_name:Escheri*)"
    server.seen.clear()
    assert uniprot.search_proteomes("nothing") == []
    assert len(server.seen) == 4
    server.seen.clear()
    uniprot.search_proteomes("9606")
    assert len(server.seen) == 1


def test_download(server, tmp_path):
    query = uniprot.fasta_query("UP000000625", True)
    assert uniprot.count_proteins(query) == 2
    dest = tmp_path / "db.fasta"
    calls = []
    assert uniprot.download_fasta(query, dest, isoforms=True,
                                  progress=lambda b, n: calls.append(n)) == 2
    assert dest.read_text() == FASTA[True]
    assert calls[-1] == 2
    assert not list(tmp_path.glob(".*.part"))
    assert server.seen[-1][1]["includeIsoform"] == "true"


def test_entry_fasta(server):
    record = uniprot.entry_fasta("P0A7V8")
    assert record.startswith(">sp|P0A7V8|RS4_ECOLI")
    assert record.splitlines()[1] == "MARYLGPKLK"
    # An unknown entry is UniProt's 400/404, not a record
    with pytest.raises(uniprot.UniProtError):
        uniprot.entry_fasta("Q99999")
    # Not an accession: refused before any request
    asked = len(server.seen)
    for text in ("", "P0A7V", "sp|P0A7V8|RS4_ECOLI", "P0A7V8/../x"):
        with pytest.raises(ValueError):
            uniprot.entry_fasta(text)
    assert len(server.seen) == asked


def test_parse_accessions():
    assert uniprot.parse_accessions(" P02768, P00915;\nP02768  P10636-8 ") == [
        "P02768", "P00915", "P10636-8"]
    assert uniprot.parse_accessions("") == []
    with pytest.raises(ValueError, match="ALBU_HUMAN"):
        uniprot.parse_accessions("P02768 ALBU_HUMAN")
    assert len(set(uniprot.UPS_STANDARD)) == 48
    assert all(uniprot.ACCESSION.fullmatch(a) for a in uniprot.UPS_STANDARD)
    assert uniprot.entries_query(["P02768", "P00915"]) == "(accession:P02768 OR accession:P00915)"
    with pytest.raises(ValueError):
        uniprot.entries_query([])


def test_add_entries(server, tmp_path):
    dest = tmp_path / "db.fasta"
    dest.write_text(FASTA[True])
    # P0A7V8 is in the proteome already, Q99999 is unknown
    added, missing = uniprot.add_entries(["P02768", "P0A7V8", "Q99999", "P00915"], dest)
    assert (added, missing) == (2, ["Q99999"])
    text = dest.read_text()
    assert text.startswith(FASTA[True])
    assert text.count(">sp|P0A7V8|") == 1
    assert ">sp|P02768|ALBU_HUMAN" in text and ">sp|P00915|CAH1_HUMAN" in text
    assert text.count(">") == 4
    # Adding them again changes nothing
    assert uniprot.add_entries(["P02768"], dest) == (0, [])
    assert dest.read_text() == text


def test_add_entries_fetches_an_isoform_as_itself(server, tmp_path):
    dest = tmp_path / "db.fasta"
    added, missing = uniprot.add_entries(["P10636", "P10636-8", "P10636-99"], dest)
    assert (added, missing) == (2, ["P10636-99"])
    text = dest.read_text()
    assert ">sp|P10636|TAU_HUMAN" in text and ">sp|P10636-8|TAU_HUMAN" in text
    # The isoform alone: the canonical entry is not added in its place
    other = tmp_path / "iso.fasta"
    assert uniprot.add_entries(["P10636-8"], other) == (1, [])
    assert other.read_text() == ISOFORM


def test_busy_server_is_retried(server, monkeypatch):
    assert uniprot._get("/busy", {}).status_code == 200
    assert sum(p == "/busy" for p, _ in server.seen) == 3
    monkeypatch.setattr(uniprot, "MAX_TRIES", 2)
    server.seen.clear()
    with pytest.raises(uniprot.UniProtError, match="429"):
        uniprot._get("/busy", {})


def test_requests_are_spaced(monkeypatch):
    waits = []
    monkeypatch.setattr(uniprot, "MIN_INTERVAL", 0.2)
    monkeypatch.setattr(uniprot, "_sleep", waits.append)
    uniprot._last_request[0] = uniprot.time.monotonic()
    uniprot._wait_turn()
    # The wait is MIN_INTERVAL minus the time since the last request; on a
    # coarse clock (Windows) that difference can be 0.2 plus rounding error
    assert waits and 0 < waits[0] <= 0.2 + 1e-6


def test_errors_leave_no_file(server, tmp_path, monkeypatch):
    with pytest.raises(uniprot.UniProtError, match="400: bad request"):
        uniprot._get("/elsewhere", {})
    monkeypatch.setitem(FASTA, True, "")
    with pytest.raises(uniprot.UniProtError, match="no proteins"):
        uniprot.download_fasta(uniprot.fasta_query("UP000000625", True), tmp_path / "db.fasta")
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(uniprot, "BASE_URL", "http://127.0.0.1:9")
    with pytest.raises(uniprot.UniProtError, match="could not be reached"):
        uniprot.search_proteomes("9606")


def _widget_app(workflow_dir, base_url, fallback):
    def app(workflow_dir, base_url, fallback):
        import shutil
        from pathlib import Path
        from types import SimpleNamespace

        from src.workflow import uniprot
        from src.workflow.uniprot_ui import proteome_download

        uniprot.BASE_URL = base_url
        files_dir = Path(workflow_dir, "input-files", "fasta-file")
        files_dir.mkdir(parents=True, exist_ok=True)
        if not any(files_dir.iterdir()):
            shutil.copy(fallback, files_dir)
        params_file = Path(workflow_dir, "params.json")
        ui = SimpleNamespace(
            workflow_dir=Path(workflow_dir), params={},
            upload_targets={"fasta-file": {"name": "Database", "fallback": [fallback]}},
            parameter_manager=SimpleNamespace(params_file=params_file, param_prefix="wf-param-"),
        )
        proteome_download(ui, "fasta-file")

    return AppTest.from_function(app, args=(str(workflow_dir), base_url, str(fallback)))


def test_widget_downloads_and_selects(server, tmp_path):
    fallback = tmp_path / "example.fasta"
    fallback.write_text(">x\nM\n")
    wf = tmp_path / "wf"
    at = _widget_app(wf, server.url, fallback).run()
    assert not at.exception

    at.text_input(key="uniprot-fasta-file-text").input("nothing here")
    at.button[0].click().run()
    assert "No proteome found for **nothing here**" in at.warning[0].value

    at.text_input(key="uniprot-fasta-file-text").input("E. coli O6")
    at.button[0].click().run()
    assert "No reference proteome found" in at.info[0].value
    assert at.selectbox(key="uniprot-fasta-file-pick").value == "UP000001410"

    at.text_input(key="uniprot-fasta-file-text").input("Escherichia coli")
    at.checkbox(key="uniprot-fasta-file-reference").uncheck()
    at.button[0].click().run()
    assert at.selectbox(key="uniprot-fasta-file-pick").value == "UP000000625"
    assert "2 proteins" in at.caption[-1].value

    at.radio(key="uniprot-fasta-file-scope").set_value(at.radio[0].options[1]).run()
    assert "7 proteins" in at.caption[-1].value
    at.button(key="uniprot-fasta-file-download").click().run()
    assert not at.exception
    name = "UP000000625_Escherichia_coli_strain_K12_all.fasta"
    assert sorted(p.name for p in (wf / "input-files" / "fasta-file").iterdir()) == [name]
    assert "with 7 proteins" in at.success[0].value
    params = json.loads((wf / "params.json").read_text())
    assert params["fasta-file"] == str(wf / "input-files" / "fasta-file" / name)

    # A spike-in: the UPS button fills the field, typed accessions are kept
    at.text_area(key="uniprot-fasta-file-extra").input("P02768 nonsense").run()
    assert "nonsense" in at.error[0].value
    at.text_area(key="uniprot-fasta-file-extra").input("P02768").run()
    at.button(key="uniprot-fasta-file-ups").click().run()
    typed = at.text_area(key="uniprot-fasta-file-extra").value.split()
    assert typed[0] == "P02768" and len(typed) == 48  # P02768 is in UPS too
    at.text_area(key="uniprot-fasta-file-extra").input("P02768 P00915 Q99999").run()
    assert "and 3 more" in at.caption[-1].value
    at.button(key="uniprot-fasta-file-download").click().run()
    assert not at.exception
    name = "UP000000625_Escherichia_coli_strain_K12_all_plus3.fasta"
    text = (wf / "input-files" / "fasta-file" / name).read_text()
    assert text.count(">") == 9 and "ALBU_HUMAN" in text
    assert "with 9 proteins" in at.success[0].value
    assert "no entry Q99999" in at.success[0].value


def _choice_app(workflow_dir, base_url, selected):
    def app(workflow_dir, base_url, selected):
        from pathlib import Path
        from types import SimpleNamespace

        import streamlit as st

        from src.workflow import uniprot
        from src.workflow.uniprot_ui import database_choice

        uniprot.BASE_URL = base_url
        ui = SimpleNamespace(
            workflow_dir=Path(workflow_dir), params={"fasta-file": selected} if selected else {},
            upload_targets={},
            parameter_manager=SimpleNamespace(params_file=Path(workflow_dir, "params.json"),
                                              param_prefix="wf-param-"),
            select_input_file=lambda key, **kw: st.write(f"file picker for {key}"),
        )
        database_choice(ui, "fasta-file")

    return AppTest.from_function(app, args=(str(workflow_dir), base_url, selected))


def test_database_choice(server, tmp_path):
    at = _choice_app(tmp_path, server.url, None).run()
    assert at.radio[0].value == "Your file"
    assert at.markdown[0].value == "file picker for fasta-file"

    at.radio[0].set_value("UniProt proteome").run()
    assert not at.markdown
    at.text_input(key="uniprot-fasta-file-text").input("Escherichia coli")
    at.button[0].click().run()
    at.button(key="uniprot-fasta-file-download").click().run()
    assert not at.exception
    downloaded = tmp_path / "input-files" / "fasta-file" / "UP000000625_Escherichia_coli_strain_K12_swissprot.fasta"
    assert downloaded.is_file()

    # A workspace whose database came from UniProt opens on that source
    at = _choice_app(tmp_path, server.url, str(downloaded)).run()
    assert at.radio[0].value == "UniProt proteome"
    assert "Using `UP000000625_Escherichia_coli_strain_K12_swissprot.fasta`" in at.caption[0].value
