"""Import from a link: listing, resumable downloads, archives, the SSRF guard.

A local HTTP server stands in for the object stores. It can refuse Range
requests, drop the connection partway through a file, and redirect.
"""
import base64
import gzip
import hashlib
import io
import json
import os
import shutil
import tarfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

from src.data_import import job, net, sources
from src.data_import.download import download, part_path
from src.data_import.remote import Probe, list_tar, list_zip, probe


class Server:
    def __init__(self):
        self.files = {}  # path -> (bytes, content type)
        self.ranges = True
        self.cut_once = {}  # path -> bytes after which the first full response breaks
        self.etags = {}
        self.redirects = {}
        self.requests = []

    def add(self, path, data, content_type="application/octet-stream"):
        self.files[path] = (data, content_type)
        self.etags[path] = '"' + hashlib.md5(data).hexdigest() + '"'

    def start(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                server.requests.append((self.path, self.headers.get("Range")))
                path = self.path.split("?", 1)[0]
                if self.path in server.files:
                    path = self.path
                if path in server.redirects:
                    self.send_response(302)
                    self.send_header("Location", server.redirects[path])
                    self.end_headers()
                    return
                if path not in server.files:
                    self.send_response(404)
                    self.end_headers()
                    return
                data, ctype = server.files[path]
                start, end = 0, len(data) - 1
                status = 200
                rng = self.headers.get("Range")
                if_range = self.headers.get("If-Range")
                if rng and server.ranges and (not if_range or if_range == server.etags[path]):
                    spec = rng.split("=", 1)[1]
                    a, _, b = spec.partition("-")
                    start = int(a)
                    end = int(b) if b else len(data) - 1
                    if start >= len(data):
                        self.send_response(416)
                        self.end_headers()
                        return
                    end = min(end, len(data) - 1)
                    status = 206
                body = data[start:end + 1]
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", server.etags[path])
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.end_headers()
                cut = server.cut_once.pop(path, None)
                if cut is not None and cut < len(body):
                    self.wfile.write(body[:cut])
                    self.wfile.flush()
                    self.connection.shutdown(2)
                    return
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"


@pytest.fixture
def server():
    s = Server().start()
    yield s
    s.httpd.shutdown()


def tar_bytes(members, gz=False):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz" if gz else "w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def zip_bytes(members, compress=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compress) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


MZML_A = b"<mzML>a</mzML>" * 5000
MZML_B = os.urandom(1_000_000)
FASTA = b">P1\nPEPTIDE\n" * 100

TARGETS_TEMPLATE = {
    "mzML-files": {"name": "MS data", "file_types": ["mzML", "raw", "d"]},
    "fasta-file": {"name": "FASTA", "file_types": ["fasta"]},
}


def targets(tmp_path, fallback=None):
    out = {}
    for key, t in TARGETS_TEMPLATE.items():
        out[key] = {**t, "dir": str(Path(tmp_path, "input-files", key)),
                    "fallback": (fallback or {}).get(key, [])}
    return out


def plain():
    return net.make_session(guard=False)


def run(tmp_path, url, server_session=None, **kwargs):
    t = targets(tmp_path, kwargs.pop("fallback", None))
    listing = sources.resolve(server_session or plain(), url)
    items = job.build_items(listing.files, t)
    status = job.run_import(str(Path(tmp_path, "job")), items, t, guard=False, **kwargs)
    return listing, items, status, t


# ---------------------------------------------------------------------------
# Archives read in place
# ---------------------------------------------------------------------------

def test_tar_is_listed_in_place_and_members_download(tmp_path, server):
    server.add("/course/data.tar", tar_bytes({
        "data/run1.mzML": MZML_A, "data/run2.mzML": MZML_B, "data/db.fasta": FASTA,
        "data/readme.txt": b"hi", "../escape.mzML": b"x",
    }))
    listing, items, status, t = run(tmp_path, server.url("/course/data.tar"))
    assert [i["path"] for i in items] == [
        "data.tar/data/run1.mzML", "data.tar/data/run2.mzML", "data.tar/data/db.fasta",
        "data.tar/data/readme.txt"]
    assert [i["target"] for i in items] == ["mzML-files", "mzML-files", "fasta-file", ""]
    assert status["state"] == "done", status
    mzml = Path(t["mzML-files"]["dir"])
    assert Path(mzml, "run1.mzML").read_bytes() == MZML_A
    assert Path(mzml, "run2.mzML").read_bytes() == MZML_B
    assert Path(t["fasta-file"]["dir"], "db.fasta").read_bytes() == FASTA
    assert not Path(mzml, "escape.mzML").exists()
    # Only ranges were fetched, never the whole archive.
    assert all(r for p, r in server.requests if p == "/course/data.tar")


@pytest.mark.parametrize("compress", [zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED])
def test_zip_members_download_by_range(tmp_path, server, compress):
    server.add("/z.zip", zip_bytes({"a/run1.mzML": MZML_A, "b/run2.mzML.gz": gzip.compress(MZML_B)},
                                   compress))
    _, items, status, t = run(tmp_path, server.url("/z.zip"))
    assert status["state"] == "done", status
    assert {i["name"] for i in items} == {"run1.mzML", "run2.mzML.gz"}
    mzml = Path(t["mzML-files"]["dir"])
    assert Path(mzml, "run1.mzML").read_bytes() == MZML_A
    assert Path(mzml, "run2.mzML").read_bytes() == MZML_B  # .gz unpacked


def test_bruker_folder_in_archive_is_one_item(tmp_path, server):
    server.add("/b.tar", tar_bytes({"x/sample.d/analysis.tdf": b"tdf", "x/sample.d/analysis.tdf_bin": MZML_B}))
    _, items, status, t = run(tmp_path, server.url("/b.tar"))
    assert len(items) == 1 and items[0]["kind"] == "folder" and items[0]["target"] == "mzML-files"
    folder = Path(t["mzML-files"]["dir"], "sample.d")
    assert Path(folder, "analysis.tdf").read_bytes() == b"tdf"
    assert Path(folder, "analysis.tdf_bin").read_bytes() == MZML_B


def test_archive_without_range_support_is_unpacked_after_download(tmp_path, server):
    server.ranges = False
    server.add("/all.tar.gz", tar_bytes({"r1.mzML": MZML_A, "notes.txt": b"n", "s.d/a.tdf": b"t"}, gz=True))
    listing, items, status, t = run(tmp_path, server.url("/all.tar.gz"))
    assert [i["kind"] for i in items] == ["archive"] and items[0]["target"] == "*"
    assert status["state"] == "done", status
    mzml = Path(t["mzML-files"]["dir"])
    assert Path(mzml, "r1.mzML").read_bytes() == MZML_A
    assert Path(mzml, "s.d", "a.tdf").read_bytes() == b"t"
    assert status["skipped"] == ["all.tar.gz/notes.txt"]


def test_tar_on_server_without_ranges_is_offered_whole(tmp_path, server):
    server.ranges = False
    server.add("/t.tar", tar_bytes({"r1.mzML": MZML_A}))
    listing = sources.resolve(plain(), server.url("/t.tar"))
    assert [f.path for f in listing.files] == ["t.tar"]
    assert "downloaded whole" in listing.notes[0]


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------

def test_download_resumes_after_a_dropped_connection(tmp_path, server):
    server.add("/big.mzML", MZML_B)
    server.cut_once["/big.mzML"] = 600_000
    retries = []
    dest = download(plain(), server.url("/big.mzML"), Path(tmp_path, "big.mzML"),
                    on_retry=retries.append, sleep=lambda s: None)
    assert dest.read_bytes() == MZML_B
    assert retries and "retrying" in retries[0]
    assert server.requests[-1][1] == "bytes=524288-"  # two whole chunks were kept


def test_part_file_from_an_earlier_run_is_resumed(tmp_path, server):
    server.add("/f.mzML", MZML_B)
    dest = Path(tmp_path, "f.mzML")
    part_path(dest).write_bytes(MZML_B[:5000])
    download(plain(), server.url("/f.mzML"), dest, etag=server.etags["/f.mzML"])
    assert dest.read_bytes() == MZML_B
    assert server.requests[-1][1] == "bytes=5000-"


def test_changed_file_starts_over(tmp_path, server):
    server.add("/f.mzML", MZML_B)
    dest = Path(tmp_path, "f.mzML")
    part_path(dest).write_bytes(b"stale bytes from an older version")
    download(plain(), server.url("/f.mzML"), dest, etag='"old-etag"')
    assert dest.read_bytes() == MZML_B


def test_size_limit_is_enforced(tmp_path, server):
    server.add("/f.mzML", MZML_B)
    _, _, status, t = run(tmp_path, server.url("/f.mzML"), max_bytes=1000)
    assert status["state"] == "failed"
    assert "limit" in status["errors"][0]
    assert not Path(t["mzML-files"]["dir"], "f.mzML").exists()


def test_checksum_mismatch_is_an_error(tmp_path, server):
    server.add("/f.mzML", MZML_A)
    t = targets(tmp_path)
    items = [{"id": "x", "name": "f.mzML", "path": "f.mzML", "kind": "file", "size": len(MZML_A),
              "target": "mzML-files",
              "files": [{"path": "f.mzML", "size": len(MZML_A), "url": server.url("/f.mzML"),
                         "md5": "0" * 32}]}]
    status = job.run_import(str(Path(tmp_path, "job")), items, t, guard=False)
    assert status["state"] == "failed" and "checksum" in status["errors"][0]


def _file_item(server, name, data):
    server.add("/" + name, data)
    return {"id": name, "name": name, "path": name, "kind": "file", "size": len(data),
            "target": "mzML-files",
            "files": [{"path": name, "size": len(data), "url": server.url("/" + name)}]}


def _failing_fetch(monkeypatch, fails):
    """``fetch`` that raises for an item's first ``fails[name]`` attempts;
    returns the order in which items were attempted."""
    order, original = [], job._Job.fetch

    def fetch(self, item, f, dest, base=0):
        order.append(item["name"])
        if fails.get(item["name"], 0) > 0:
            fails[item["name"]] -= 1
            raise IOError("HTTP 503")
        return original(self, item, f, dest, base)

    monkeypatch.setattr(job._Job, "fetch", fetch)
    return order


def test_failed_file_is_tried_again_after_the_others(tmp_path, server, monkeypatch):
    t = targets(tmp_path)
    items = [_file_item(server, n, MZML_A) for n in ("a.mzML", "b.mzML", "c.mzML")]
    order = _failing_fetch(monkeypatch, {"a.mzML": 2})
    status = job.run_import(str(Path(tmp_path, "job")), items, t, guard=False, parallel=1)
    assert order == ["a.mzML", "b.mzML", "c.mzML", "a.mzML", "a.mzML"]
    assert status["state"] == "done" and not status["errors"] and not status["failed"]
    assert sorted(e["name"] for e in status["imported"]) == ["a.mzML", "b.mzML", "c.mzML"]
    assert status["done_items"] == 3 and not status["retrying"]
    assert "attempt 1 of 3, tried again" in Path(tmp_path, "job", "import.log").read_text()


def test_a_file_fails_after_three_attempts(tmp_path, server, monkeypatch):
    t = targets(tmp_path)
    items = [_file_item(server, n, MZML_A) for n in ("a.mzML", "b.mzML")]
    order = _failing_fetch(monkeypatch, {"a.mzML": 99})
    status = job.run_import(str(Path(tmp_path, "job")), items, t, guard=False, parallel=1)
    assert order == ["a.mzML", "b.mzML", "a.mzML", "a.mzML"]
    assert status["state"] == "done"
    assert status["failed"] == {"a.mzML": "HTTP 503"}
    assert status["errors"] == ["a.mzML: HTTP 503"]
    assert [e["name"] for e in status["imported"]] == ["b.mzML"]
    assert status["done_items"] == 2


def test_a_failed_archive_publishes_none_of_its_members(tmp_path, server, monkeypatch):
    t = targets(tmp_path)
    data = tar_bytes({"a.mzML": MZML_A, "b.mzML.gz": b"not gzip"})
    items = [{**_file_item(server, "set.tar", data), "kind": "archive", "target": "*"}]
    status = job.run_import(str(Path(tmp_path, "job")), items, t, guard=False, parallel=1)
    assert list(status["failed"]) == ["set.tar"]
    assert not status["imported"]
    # Three attempts, and no copy of the member that unpacked fine
    assert sorted(p.name for p in Path(t["mzML-files"]["dir"]).glob("a*")) == []


def test_an_unexpected_error_fails_the_item_and_ends_the_import(tmp_path, server, monkeypatch):
    t = targets(tmp_path)
    items = [_file_item(server, n, MZML_A) for n in ("a.mzML", "b.mzML")]

    def boom(self, item, attempt=1):
        if item["name"] == "a.mzML":
            raise OSError("import.log is read-only")
        return original(self, item, attempt)

    original = job._Job.run_item
    monkeypatch.setattr(job._Job, "run_item", boom)
    status = job.run_import(str(Path(tmp_path, "job")), items, t, guard=False, parallel=2)
    assert status["failed"] == {"a.mzML": "import.log is read-only"}
    assert [e["name"] for e in status["imported"]] == ["b.mzML"]


def test_a_folder_changed_while_a_file_downloads_is_kept(tmp_path, server):
    from src.workflow.InputFolders import load_folders, save_folders

    t = targets(tmp_path, None)
    for target in t.values():
        target["dir"] = str(Path(tmp_path, "wf", "input-files", Path(target["dir"]).name))
    items = [{**_file_item(server, "a.mzML", MZML_A), "dest_name": "a.mzML"}]
    save_folders(Path(tmp_path, "wf"), "mzML-files", {"a.mzML": "Control"})
    status = job.run_import(str(Path(tmp_path, "wf", "link-import")), items, t,
                            guard=False, folder="PXD000001")
    assert status["state"] == "done", status["errors"]
    assert load_folders(Path(tmp_path, "wf"), "mzML-files") == {"a.mzML": "Control"}


def test_imported_files_are_put_in_the_folder_of_the_dataset(tmp_path, server):
    from src.workflow.InputFolders import load_folders, save_folders

    t = targets(tmp_path, None)
    for target in t.values():
        target["dir"] = str(Path(tmp_path, "wf", "input-files", Path(target["dir"]).name))
    save_folders(Path(tmp_path, "wf"), "mzML-files", {"mine.mzML": "Own"})
    items = [_file_item(server, "a.mzML", MZML_A),
             {**_file_item(server, "set.tar", tar_bytes({"b.mzML": MZML_A})),
              "kind": "archive"}]
    job_dir = Path(tmp_path, "wf", "link-import")
    status = job.run_import(str(job_dir), items, t, guard=False, folder="PXD000001")
    assert status["state"] == "done", status["errors"]
    assert load_folders(Path(tmp_path, "wf"), "mzML-files") == {
        "a.mzML": "PXD000001", "b.mzML": "PXD000001", "mine.mzML": "Own"}


def test_start_import_files_the_named_files_before_they_arrive(tmp_path, monkeypatch):
    from src.workflow.InputFolders import load_folders

    monkeypatch.setattr(job.multiprocessing, "Process", lambda **kw: type(
        "P", (), {"start": lambda self: None})())
    t = targets(tmp_path)
    for target in t.values():
        target["dir"] = str(Path(tmp_path, "wf", "input-files", Path(target["dir"]).name))
    items = [{"id": "x", "name": "a.mzML", "path": "a.mzML", "kind": "file", "size": 1,
              "target": "mzML-files", "files": []}]
    job_dir = Path(tmp_path, "wf", "link-import")
    job.start_import(job_dir, items, t, guard=False, folder="PXD000001")
    assert load_folders(Path(tmp_path, "wf"), "mzML-files") == {"a.mzML": "PXD000001"}
    request = json.loads(Path(job_dir, "request.json").read_text())
    assert request["folder"] == "PXD000001"


def test_import_from_a_link_without_a_dataset_adds_no_folder(tmp_path, server):
    from src.workflow.InputFolders import folders_path

    t = targets(tmp_path)
    items = [_file_item(server, "a.mzML", MZML_A)]
    job.run_import(str(Path(tmp_path, "link-import")), items, t, guard=False)
    assert not folders_path(tmp_path).exists()


def example_files(tmp_path, *names):
    """Example files as the upload widget keeps them: sources plus copies in the folder."""
    source_dir = Path(tmp_path, "example-data")
    source_dir.mkdir(exist_ok=True)
    mzml = Path(tmp_path, "input-files", "mzML-files")
    mzml.mkdir(parents=True, exist_ok=True)
    sources_ = []
    for name in names:
        Path(source_dir, name).write_text(f"example {name}")
        sources_.append(str(Path(source_dir, name)))
    return mzml, sources_


def test_example_files_are_replaced_by_the_import(tmp_path, server):
    server.add("/f.mzML", MZML_A)
    mzml, examples = example_files(tmp_path, "example.mzML")
    shutil.copy(examples[0], mzml)
    run(tmp_path, server.url("/f.mzML"), fallback={"mzML-files": examples})
    assert sorted(p.name for p in mzml.iterdir()) == ["f.mzML"]


def test_some_of_the_example_files_are_replaced_too(tmp_path, server):
    # A demo workspace may hold only some of the widget's example files.
    server.add("/f.mzML", MZML_A)
    mzml, examples = example_files(tmp_path, "example1.mzML", "example2.mzML")
    shutil.copy(examples[0], mzml)
    run(tmp_path, server.url("/f.mzML"), fallback={"mzML-files": examples})
    assert sorted(p.name for p in mzml.iterdir()) == ["f.mzML"]


def test_own_files_are_kept(tmp_path, server):
    server.add("/f.mzML", MZML_A)
    mzml, examples = example_files(tmp_path, "example.mzML")
    shutil.copy(examples[0], mzml)
    Path(mzml, "mine.mzML").write_text("mine")
    run(tmp_path, server.url("/f.mzML"), fallback={"mzML-files": examples})
    assert sorted(p.name for p in mzml.iterdir()) == ["example.mzML", "f.mzML", "mine.mzML"]


def test_own_file_named_like_an_example_is_kept(tmp_path, server):
    # An earlier import may have brought a file that shares an example's name.
    server.add("/f.mzML", MZML_A)
    mzml, examples = example_files(tmp_path, "example1.mzML", "example2.mzML")
    Path(mzml, "example1.mzML").write_text("the user's own data")
    run(tmp_path, server.url("/f.mzML"), fallback={"mzML-files": examples})
    assert sorted(p.name for p in mzml.iterdir()) == ["example1.mzML", "f.mzML"]


def test_cancel_stops_the_job(tmp_path, server):
    server.add("/f.mzML", MZML_A)
    job_dir = Path(tmp_path, "job")
    t = targets(tmp_path)
    items = job.build_items(sources.resolve(plain(), server.url("/f.mzML")).files, t)

    original = job._Job.cancelled
    job._Job.cancelled = lambda self: True
    try:
        status = job.run_import(str(job_dir), items, t, guard=False)
    finally:
        job._Job.cancelled = original
    assert status["state"] == "cancelled"
    assert job.read_status(job_dir)["state"] == "cancelled"


def test_status_tells_a_live_job_from_an_interrupted_one():
    import time
    assert job.is_running({"state": "running", "heartbeat": time.time()})
    stale = {"state": "running", "heartbeat": time.time() - 120}
    assert not job.is_running(stale) and job.is_interrupted(stale)


# ---------------------------------------------------------------------------
# Unpacking safety
# ---------------------------------------------------------------------------

def test_unpack_skips_links_and_escaping_paths(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, kind in (("ok.mzML", tarfile.REGTYPE), ("../../evil.mzML", tarfile.REGTYPE),
                           ("/abs.mzML", tarfile.REGTYPE), ("link.mzML", tarfile.SYMTYPE)):
            info = tarfile.TarInfo(name)
            info.type = kind
            data = b"" if kind == tarfile.SYMTYPE else b"data"
            if kind == tarfile.SYMTYPE:
                info.linkname = "/etc/passwd"
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    archive = Path(tmp_path, "a.tar")
    archive.write_bytes(buf.getvalue())
    out = Path(tmp_path, "out")
    job._unpack(archive, out, None)
    assert sorted(str(p.relative_to(out)) for p in out.rglob("*")) == ["ok.mzML"]
    assert not Path(tmp_path, "evil.mzML").exists()


def test_unpack_refuses_a_zip_bomb(tmp_path):
    archive = Path(tmp_path, "bomb.zip")
    archive.write_bytes(zip_bytes({"zeros.mzML": b"\0" * 20_000_000}))
    with pytest.raises(IOError, match="allowed size"):
        job._unpack(archive, Path(tmp_path, "out"), 5_000_000)


def test_member_paths_are_confined():
    from src.data_import.remote import safe_member_path
    assert safe_member_path("a/./b.mzML") == "a/b.mzML"
    assert safe_member_path("../b") is None
    assert safe_member_path("/etc/passwd") is None
    assert safe_member_path("a\\..\\..\\b") is None


# ---------------------------------------------------------------------------
# SSRF guard
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.1/", "http://[::1]/", "http://100.64.0.1/", "http://[::ffff:127.0.0.1]/",
])
def test_private_addresses_are_refused(url):
    with pytest.raises(net.BlockedURL):
        net.check_url(url)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.org/x", "gopher://x/"])
def test_other_schemes_are_refused(url):
    with pytest.raises(net.BlockedURL):
        net.check_url(url, resolve=False)


def test_guarded_session_refuses_loopback(server):
    server.add("/f.mzML", MZML_A)
    with pytest.raises(net.BlockedURL):
        net.make_session(guard=True).get(server.url("/f.mzML"))


def test_redirect_to_a_private_address_is_refused(server, monkeypatch):
    # 127.0.0.1 plays the public server; the redirect goes to 127.0.0.2.
    monkeypatch.setattr(net, "is_public_address", lambda ip: ip != "127.0.0.2")
    server.add("/f.mzML", MZML_A)
    server.redirects["/go"] = f"http://127.0.0.2:{server.port}/f.mzML"
    session = net.make_session(guard=True)
    assert session.get(server.url("/f.mzML")).content == MZML_A
    with pytest.raises(net.BlockedURL):
        session.get(server.url("/go"))


def test_allowed_hosts():
    net.check_url("https://a3s.fi/x", ["a3s.fi"], resolve=False)
    net.check_url("https://sub.zenodo.org/x", ["zenodo.org"], resolve=False)
    with pytest.raises(net.BlockedURL):
        net.check_url("https://evil-a3s.fi/x", ["a3s.fi"], resolve=False)


def test_redact_drops_signatures():
    assert net.redact("https://user:pw@a3s.fi:443/b/o.tar?X-Amz-Signature=abc") == "https://a3s.fi:443/b/o.tar"


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

def test_web_page_is_not_a_file(server):
    server.add("/page", b"<html></html>", "text/html")
    with pytest.raises(LookupError, match="web page"):
        sources.resolve(plain(), server.url("/page"))


def test_swift_container_listing(server):
    listing_json = json.dumps([
        {"name": "course/run1.mzML", "bytes": 10, "hash": "a" * 32},
        {"subdir": "course/deeper/"},
        {"name": "course/db.fasta", "bytes": 5, "hash": "b" * 32},
    ]).encode()
    server.add("/swift/v1/bucket?format=json&limit=10000&prefix=course%2F", listing_json, "application/json")
    listing = sources.resolve(plain(), server.url("/swift/v1/bucket/course/"))
    assert [(f.path, f.size, f.md5) for f in listing.files] == [
        ("run1.mzML", 10, "a" * 32), ("db.fasta", 5, "b" * 32)]
    assert listing.files[0].url == server.url("/swift/v1/bucket/course/run1.mzML")


def test_s3_bucket_listing(server):
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>b</Name><IsTruncated>false</IsTruncated>
<Contents><Key>data/run1.mzML</Key><Size>12</Size><ETag>"0123456789abcdef0123456789abcdef"</ETag></Contents>
<Contents><Key>data/</Key><Size>0</Size></Contents>
</ListBucketResult>"""
    server.add("/b?list-type=2&prefix=data%2F&max-keys=1000", xml, "application/xml")
    listing = sources.resolve(plain(), server.url("/b/data"))
    assert [(f.path, f.size, f.md5) for f in listing.files] == [
        ("run1.mzML", 12, "0123456789abcdef0123456789abcdef")]
    assert listing.files[0].url == server.url("/b/data/run1.mzML")


def test_zenodo_record(monkeypatch):
    calls = []

    def fake_json(session, url, **kwargs):
        calls.append(url)
        return {"metadata": {"title": "Course data"}, "files": [
            {"key": "runs.tar", "size": 100, "checksum": "md5:" + "c" * 32,
             "links": {"self": "https://zenodo.org/api/records/123/files/runs.tar/content"}}]}

    monkeypatch.setattr(sources, "_json", fake_json)
    monkeypatch.setattr(sources, "_open_archives", lambda session, listing: None)
    for link in ("https://zenodo.org/records/123", "10.5281/zenodo.123", "https://doi.org/10.5281/zenodo.123"):
        listing = sources.resolve(plain(), link)
        assert listing.title == "Zenodo: Course data"
        assert [(f.path, f.size, f.md5) for f in listing.files] == [("runs.tar", 100, "c" * 32)]
    assert set(calls) == {"https://zenodo.org/api/records/123"}


def test_figshare_article(monkeypatch):
    monkeypatch.setattr(sources, "_json", lambda session, url, **kw: {
        "title": "Spectra", "url_public_html": "https://figshare.com/articles/dataset/x/456",
        "files": [{"name": "a.mzML", "size": 7, "computed_md5": "d" * 32,
                   "download_url": "https://ndownloader.figshare.com/files/1"}]})
    for link in ("https://figshare.com/articles/dataset/Spectra/456", "10.6084/m9.figshare.456.v2"):
        listing = sources.resolve(plain(), link)
        assert [(f.path, f.url) for f in listing.files] == [("a.mzML", "https://ndownloader.figshare.com/files/1")]


def test_probe_reads_size_and_range_support(server):
    server.add("/x.tar", b"0" * 2048)
    info = probe(plain(), server.url("/x.tar?X-Amz-Signature=abc"))
    assert (info.name, info.size, info.ranges) == ("x.tar", 2048, True)


def test_onedrive_personal_folder_is_walked(monkeypatch):
    api = sources.ONEDRIVE_API
    link = "https://1drv.ms/f/s!AbCdEf"
    pages = {
        f"{api}/shares/{sources.share_id(link)}/root?$expand=children": {
            "name": "Course", "folder": {"childCount": 3},
            "children": [
                {"name": "run1.mzML", "size": 5, "file": {"hashes": {"md5Hash": "AB" * 16}},
                 "@content.downloadUrl": "https://dl.example/run1"},
                {"name": "sample.d", "id": "D1", "folder": {"childCount": 1},
                 "parentReference": {"driveId": "drv"}},
                {"name": "..", "size": 1, "file": {}, "@content.downloadUrl": "https://dl.example/x"},
            ],
            "children@odata.nextLink": f"{api}/next",
        },
        f"{api}/next": {"value": [{"name": "db.fasta", "size": 3, "file": {},
                                   "@content.downloadUrl": "https://dl.example/db"}]},
        f"{api}/drives/drv/items/D1/children": {"value": [
            {"name": "analysis.tdf", "size": 2, "file": {}, "@content.downloadUrl": "https://dl.example/tdf"}]},
    }
    monkeypatch.setattr(sources, "_json", lambda session, url, **kw: pages[url])
    monkeypatch.setattr(sources, "_open_archives", lambda session, listing: None)
    listing = sources.resolve(plain(), link)
    assert listing.title == "OneDrive: Course"
    assert [(f.path, f.url, f.md5) for f in listing.files] == [
        ("run1.mzML", "https://dl.example/run1", "ab" * 16),
        ("sample.d/analysis.tdf", "https://dl.example/tdf", ""),
        ("db.fasta", "https://dl.example/db", ""),
    ]
    items = job.build_items(listing.files, targets(Path("/tmp")))
    assert [(i["name"], i["kind"]) for i in items] == [
        ("run1.mzML", "file"), ("sample.d", "folder"), ("db.fasta", "file")]


BROWSER_LINK = (
    "https://onedrive.live.com/?id=1D8EB194B8DEBA10%21sd26d79411a4f42da8b76ddbc5749bc14"
    "&cid=1D8EB194B8DEBA10&ithint=folder&redeem=aHR0cHM6Ly8xZHJ2Lm1zL2YvYy8xZDhlYjE5NGI4ZGViYTEw"
    "L0lnQkJlVzNTVHhyYVFvdDIzYnhYU2J3VUFmWWZ4SGxQY2pQZ1NtaUpCZjd6dlpNP2U9ZzNLcEIz&migratedtospo=true")
SHARE_LINK = "https://1drv.ms/f/c/1d8eb194b8deba10/IgBBeW3STxraQot23bxXSbwUAfYfxHlPcjPgSmiJBf7zvZM?e=g3KpB3"


def test_onedrive_browser_address_gives_the_sharing_link():
    assert sources.sharing_link(BROWSER_LINK) == SHARE_LINK
    assert sources.sharing_link(SHARE_LINK) == SHARE_LINK
    assert sources.sharing_link("https://onedrive.live.com/?id=A&cid=B") == "https://onedrive.live.com/?id=A&cid=B"
    # A redeem value that is not a OneDrive link is not followed
    bad = base64.b64encode(b"http://169.254.169.254/").decode()
    assert sources.sharing_link(f"https://onedrive.live.com/?redeem={bad}").startswith("https://onedrive.live.com/")


def test_onedrive_malformed_redeem_keeps_the_link():
    bad = base64.b64encode(b"http://[abc").decode()
    link = f"https://onedrive.live.com/?redeem={bad}"
    assert sources.sharing_link(link) == link


@pytest.mark.parametrize("body", [["TOK"], "TOK", {"token": 5}, {}])
def test_onedrive_token_reply_that_is_not_a_token(monkeypatch, body):
    monkeypatch.setattr(sources, "_badger", {})

    class S:
        def post(self, *a, **kw):
            class R:
                def raise_for_status(self):
                    pass

                def json(self):
                    return body
            return R()
    with pytest.raises(ValueError):
        sources._badger_headers(S())


def test_onedrive_listing_page_that_is_not_an_object():
    with pytest.raises(ValueError):
        sources._page_items(["x"])
    assert sources._page_items({"value": [1]}) == ([1], None)


def test_onedrive_children_falls_back_after_a_malformed_drive_page(monkeypatch):
    share = sources._Share(api=sources.ONEDRIVE_API, headers={}, id="s!1")
    item = {"id": "F1", "parentReference": {"driveId": "D1"}}

    def fake_json(session, url, headers=None, **kw):
        if "/drives/" in url:
            return ["not", "a", "page"]
        return {"value": [{"name": "a.mzML"}], "@odata.nextLink": None}
    monkeypatch.setattr(sources, "_json", fake_json)
    assert sources._onedrive_children(None, share, item) == ([{"name": "a.mzML"}], None)


class _TokenSession:
    def __init__(self):
        self.posts = []

    def post(self, url, json=None, headers=None, **kw):
        self.posts.append((url, json, headers))

        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return {"token": "TOK"}
        return R()


def test_onedrive_folder_shared_since_the_move_to_sharepoint(monkeypatch):
    """New personal shares answer only with the anonymous visitor token."""
    monkeypatch.setattr(sources, "_badger", {})
    api = sources.ONEDRIVE_API
    sid = sources.share_id(SHARE_LINK)
    seen = []

    def fake_json(session, url, headers=None, **kw):
        seen.append((url, dict(headers or {})))
        if not headers:
            raise requests.HTTPError("401 Unauthorized")
        assert headers == {"Authorization": "Badger TOK", "Prefer": "autoredeem"}
        pages = {
            f"{api}/shares/{sid}/root?$expand=children": {
                "name": "Spectra", "folder": {"childCount": 2},
                "children": [
                    {"name": "a.mzML", "size": 4, "file": {}, "@content.downloadUrl": "https://dl.example/a"},
                    {"name": "raw", "id": "R1", "folder": {"childCount": 1},
                     "parentReference": {"driveId": "1d8eb194b8deba10"}},
                ]},
            f"{api}/drives/1d8eb194b8deba10/items/R1/children": {"value": [
                {"name": "b.raw", "size": 9, "file": {}, "@content.downloadUrl": "https://dl.example/b"}]},
        }
        return pages[url]

    monkeypatch.setattr(sources, "_json", fake_json)
    monkeypatch.setattr(sources, "_open_archives", lambda session, listing: None)
    session = _TokenSession()
    listing = sources.resolve(session, BROWSER_LINK)
    assert listing.title == "OneDrive: Spectra"
    assert [(f.path, f.url) for f in listing.files] == [
        ("a.mzML", "https://dl.example/a"), ("raw/b.raw", "https://dl.example/b")]
    assert seen[0] == (f"{api}/shares/{sid}/root?$expand=children", {})
    assert session.posts == [(sources.BADGER_TOKEN_URL, {"appId": sources.BADGER_APP_UUID},
                              {"AppId": sources.BADGER_APP_ID, "Accept": "application/json"})]


def test_onedrive_personal_content_api_is_tried_last(monkeypatch):
    monkeypatch.setattr(sources, "_badger", {})
    sid = sources.share_id(SHARE_LINK)
    personal = sources.ONEDRIVE_PERSONAL_API

    def fake_json(session, url, headers=None, **kw):
        if not url.startswith(personal):
            raise requests.HTTPError("403")
        return {
            f"{personal}/shares/{sid}/driveitem?$expand=children": {
                "name": "Spectra", "folder": {}, "children": [
                    {"name": "sub", "id": "S", "folder": {}, "parentReference": {"driveId": "d"}}]},
            f"{personal}/shares/{sid}/items/S/children": {"value": [
                {"name": "c.mzML", "size": 1, "file": {}, "@content.downloadUrl": "https://dl.example/c"}]},
        }.get(url) or (_ for _ in ()).throw(requests.HTTPError("404"))

    monkeypatch.setattr(sources, "_json", fake_json)
    monkeypatch.setattr(sources, "_open_archives", lambda session, listing: None)
    listing = sources.resolve(_TokenSession(), SHARE_LINK)
    assert [(f.path, f.url) for f in listing.files] == [("sub/c.mzML", "https://dl.example/c")]


def test_sharepoint_file_link_is_fetched_with_download(monkeypatch):
    def no_api(session, url, **kw):
        raise AssertionError("SharePoint links must not go to the shares API")

    seen = []

    def fake_probe(session, url):
        seen.append(url)
        return Probe(name="run.mzML", size=10, ranges=True, etag='"e"')

    monkeypatch.setattr(sources, "_json", no_api)
    monkeypatch.setattr(sources, "probe", fake_probe)
    link = "https://uni-my.sharepoint.com/:u:/g/personal/x/EAbc?e=XyZ"
    listing = sources.resolve(plain(), link)
    assert seen == ["https://uni-my.sharepoint.com/:u:/g/personal/x/EAbc?e=XyZ&download=1"]
    assert listing.files[0].url == seen[0]


def test_onedrive_page_that_needs_sign_in_is_explained(monkeypatch):
    def denied(session, url, **kw):
        raise requests.HTTPError("401")

    monkeypatch.setattr(sources, "_json", denied)
    monkeypatch.setattr(sources, "probe", lambda session, url: Probe(
        name="x", size=None, ranges=False, etag="", content_type="text/html"))
    with pytest.raises(LookupError, match="Anyone with the link"):
        sources.resolve(plain(), "https://onedrive.live.com/?id=ABC&cid=DEF")


@pytest.mark.parametrize("link, accession", [
    ("PXD000001", "PXD000001"),
    ("pxd000001", "PXD000001"),
    ("https://www.ebi.ac.uk/pride/archive/projects/PXD000001", "PXD000001"),
    ("https://proteomecentral.proteomexchange.org/cgi/GetDataset?ID=PXD000001", "PXD000001"),
    ("https://ftp.pride.ebi.ac.uk/pride/data/archive/2012/03/PXD000001/", "PXD000001"),
    ("https://ftp.pride.ebi.ac.uk/pride/data/archive/2012/03/PXD000001/run1.raw", ""),
    ("https://doi.org/10.6019/PXD000001", "PXD000001"),
    ("https://example.org/PXD000001/", ""),
])
def test_pride_accession(link, accession):
    assert sources.pride_accession(sources.normalize(link)) == accession


def test_pride_dataset(monkeypatch):
    pages = {
        "https://www.ebi.ac.uk/pride/ws/archive/v3/projects/PXD000001": {
            "title": "Top-down test", "projectDescription": "Two runs.",
            "organisms": [{"name": "Escherichia coli"}], "instruments": [{"name": "Orbitrap Eclipse"}]},
        "https://www.ebi.ac.uk/pride/ws/archive/v3/projects/PXD000001/files/all": [
            {"fileName": name, "fileSizeBytes": 10, "checksum": "",
             "publicFileLocations": [
                 {"value": "prd_ascp@fasp.ebi.ac.uk:pride/data/archive/2012/03/PXD000001/" + name},
                 {"value": "ftp://ftp.pride.ebi.ac.uk/pride/data/archive/2012/03/PXD000001/" + name}]}
            for name in ("run1.raw", "run1.mzML.gz", "run2.raw", "ecoli.fasta", "run3.raw.gz", "run3.mzML")],
    }
    monkeypatch.setattr(sources, "_json", lambda session, url, **kw: pages[url])
    monkeypatch.setattr(sources, "_open_archives", lambda session, listing: None)
    for link in ("PXD000001", "10.6019/PXD000001"):
        listing = sources.resolve(plain(), link)
        assert listing.title == "PRIDE PXD000001: Top-down test"
        assert listing.url == "https://www.ebi.ac.uk/pride/archive/projects/PXD000001"
        assert "Organisms: Escherichia coli; Instruments: Orbitrap Eclipse" in listing.notes
        assert [(f.path, f.preselect) for f in listing.files] == [
            ("run1.raw", False), ("run1.mzML.gz", True), ("run2.raw", True), ("ecoli.fasta", True),
            ("run3.raw.gz", False), ("run3.mzML", True)]
        assert listing.files[0].url == \
            "https://ftp.pride.ebi.ac.uk/pride/data/archive/2012/03/PXD000001/run1.raw"
    targets = {"ms": {"name": "MS data", "file_types": ["mzML", "raw"], "dir": "x", "fallback": []},
               "db": {"name": "Database", "file_types": ["fasta"], "dir": "y", "fallback": []}}
    items = job.build_items(listing.files, targets)
    assert [(i["target"], i["preselect"]) for i in items] == [
        ("ms", False), ("ms", True), ("ms", True), ("db", True), ("ms", False), ("ms", True)]


def test_pride_files_fall_back_to_pages(monkeypatch):
    base = "https://www.ebi.ac.uk/pride/ws/archive/v3/projects/PXD000003"
    entries = [{"fileName": f"run{i}.mzML", "fileSizeBytes": 1,
                "publicFileLocations": [{"value": f"ftp://ftp.pride.ebi.ac.uk/x/run{i}.mzML"}]}
               for i in range(250)]
    calls = []

    def answer(session, url, params=None, **kw):
        calls.append(url)
        if url == base:
            return {"title": "Paged"}
        if url == base + "/files/all":
            raise LookupError("404")
        page = params["page"]
        return entries[page * 100:(page + 1) * 100]
    monkeypatch.setattr(sources, "_json", answer)
    monkeypatch.setattr(sources, "_open_archives", lambda session, listing: None)
    listing = sources.resolve(plain(), "PXD000003")
    assert len(listing.files) == 250
    assert calls.count(base + "/files") == 3


def test_unknown_pride_dataset_is_explained(monkeypatch):
    def missing(session, url, **kw):
        raise LookupError("404")
    monkeypatch.setattr(sources, "_json", missing)
    with pytest.raises(LookupError, match="PXD999999 was not found in PRIDE"):
        sources.resolve(plain(), "PXD999999")


def test_large_pride_dataset_starts_unticked(monkeypatch):
    base = "https://www.ebi.ac.uk/pride/ws/archive/v3/projects/PXD000002"
    pages = {base: {"title": "Big"}, base + "/files/all": [
        {"fileName": f"run{i}.raw", "fileSizeBytes": 2 * 10**9,
         "publicFileLocations": [{"value": f"ftp://ftp.pride.ebi.ac.uk/x/run{i}.raw"}]}
        for i in range(30)]}
    monkeypatch.setattr(sources, "_json", lambda session, url, **kw: pages[url])
    monkeypatch.setattr(sources, "_open_archives", lambda session, listing: None)
    listing = sources.resolve(plain(), "PXD000002")
    assert not any(f.preselect for f in listing.files)
    assert "60 GB" in listing.notes[0]


def test_unticked_archive_members_stay_unticked(server):
    server.add("/a.tar", tar_bytes({"r1.mzML": MZML_A, "r2.mzML": MZML_B}))
    f = sources.RemoteFile(path="a.tar", size=None, url=server.url("/a.tar"), preselect=False)
    listing = sources.Listing(title="t", url=f.url, files=[f])
    sources._open_archives(plain(), listing)
    assert [m.path for m in listing.files] == ["a.tar/r1.mzML", "a.tar/r2.mzML"]
    assert not any(m.preselect for m in listing.files)


def test_bruker_folder_is_ticked_like_its_files():
    t = {"ms": {"name": "MS data", "file_types": ["mzML", "d"], "dir": "x", "fallback": []}}
    def files(*ticks):
        return [sources.RemoteFile(path=f"s.d/f{i}", size=1, url="https://h/x", preselect=p)
                for i, p in enumerate(ticks)]
    assert job.build_items(files(False, False), t)[0]["preselect"] is False
    assert job.build_items(files(False, True), t)[0]["preselect"] is True


def test_pride_example_comes_from_settings(monkeypatch):
    from src.data_import import ui
    monkeypatch.setattr(ui, "settings", lambda: {})
    assert ui.pride_example() == "PXD000001"
    monkeypatch.setattr(ui, "settings", lambda: {"pride_example": "PXD078120"})
    assert ui.pride_example() == "PXD078120"


def test_pride_tab_opens_with_the_example_accession_filled_in(tmp_path):
    from streamlit.testing.v1 import AppTest

    def page(workflow_dir):
        import streamlit as st
        from src.data_import import ui
        st.session_state["settings"] = {"data_import": {"enabled": True,
                                                         "pride_example": "PXD078120"}}
        ui.link_import_section(workflow_dir, {"ms": {"name": "MS data", "file_types": ["mzML"],
                                                     "dir": workflow_dir, "fallback": []}},
                               source=ui.PRIDE)

    at = AppTest.from_function(page, args=(str(tmp_path),)).run()
    assert not at.exception
    assert at.text_input[0].value == "PXD078120"


def _items(*specs):
    return [{"id": str(n), "name": name, "path": name, "kind": kind, "size": 1, "files": []}
            for n, (name, kind) in enumerate(specs)]


def test_ticked_files_go_to_their_listed_upload(monkeypatch):
    from src.data_import import ui
    items = _items(("a.mzML", "file"), ("db.fasta", "file"), ("x.zip", "archive"), ("y.txt", "file"))
    goes = ["MS data", "Database", ui.UNPACK, ui.SKIP]
    names = {"ms": "MS data", "db": "Database"}
    monkeypatch.setattr(ui.st, "selectbox", lambda *a, **k: "As listed")
    chosen = ui._destination_override(items, [0, 1, 2, 3], goes, names,
                                      {v: k for k, v in names.items()}, "p", "l")
    assert [(c["name"], c["target"]) for c in chosen] == [
        ("a.mzML", "ms"), ("db.fasta", "db"), ("x.zip", "*")]


def test_ticked_files_can_all_go_to_another_upload(monkeypatch):
    from src.data_import import ui
    items = _items(("a.mzML", "file"), ("x.zip", "archive"))
    names = {"ms": "MS data", "db": "Database"}
    monkeypatch.setattr(ui.st, "selectbox", lambda *a, **k: "Database")
    chosen = ui._destination_override(items, [0, 1], ["MS data", ui.UNPACK], names,
                                      {v: k for k, v in names.items()}, "p", "l")
    assert [c["target"] for c in chosen] == ["db", "db"]
    monkeypatch.setattr(ui.st, "selectbox", lambda *a, **k: ui.UNPACK)
    chosen = ui._destination_override(items, [0, 1], ["MS data", ui.UNPACK], names,
                                      {v: k for k, v in names.items()}, "p", "l")
    assert [c["target"] for c in chosen] == ["ms", "*"]


# ---------------------------------------------------------------------------
# Large files over several connections
# ---------------------------------------------------------------------------

def test_segments_split_only_large_files(monkeypatch):
    from src.data_import import download as dl
    monkeypatch.setattr(dl, "SEGMENT_SIZE", 100)
    assert dl.segments(150, 4) == [(0, 150)]
    parts = dl.segments(1000, 2)
    assert len(parts) == 4 and parts[0] == (0, 250) and sum(n for _, n in parts) == 1000
    assert [s for s, _ in parts] == [0, 250, 500, 750]
    assert len(dl.segments(10_000, 4)) == 8  # twice the connections, each at least SEGMENT_SIZE


def test_large_file_is_fetched_in_ranges_over_several_connections(tmp_path, server, monkeypatch):
    from src.data_import import download as dl
    monkeypatch.setattr(dl, "SEGMENT_SIZE", 100_000)
    server.add("/big.mzML", MZML_B)
    t = targets(tmp_path)
    items = [{"id": "x", "name": "big.mzML", "path": "big.mzML", "kind": "file", "size": len(MZML_B),
              "target": "mzML-files",
              "files": [{"path": "big.mzML", "size": len(MZML_B), "url": server.url("/big.mzML"),
                         "md5": hashlib.md5(MZML_B).hexdigest()}]}]
    status = job.run_import(str(Path(tmp_path, "job")), items, t, guard=False, connections=4)
    assert status["state"] == "done", status["errors"]
    assert Path(t["mzML-files"]["dir"], "big.mzML").read_bytes() == MZML_B
    ranges = [r for p, r in server.requests if p == "/big.mzML" and r and r != "bytes=0-0"]
    assert len(ranges) == 8  # 1 MB in 8 ranges of 125 kB
    assert not list(Path(tmp_path, "job").rglob("*.seg*"))


def test_ranges_resume_and_retry_on_their_own(tmp_path, server, monkeypatch):
    from src.data_import import download as dl
    monkeypatch.setattr(dl, "SEGMENT_SIZE", 200_000)
    server.add("/big.mzML", MZML_B)
    dest = Path(tmp_path, "big.mzML")
    dl.segment_path(dest, 0).write_bytes(MZML_B[:250_000])  # finished in an earlier run
    server.cut_once["/big.mzML"] = 100_000  # the next range breaks once
    seen = []
    path, md5 = dl.download_parallel(plain(), server.url("/big.mzML"), dest, len(MZML_B),
                                     connections=2, etag=server.etags["/big.mzML"],
                                     on_progress=seen.append, sleep=lambda s: None)
    assert path.read_bytes() == MZML_B and md5 == hashlib.md5(MZML_B).hexdigest()
    assert not any(r and r.startswith("bytes=0-") and r != "bytes=0-0" for _, r in server.requests)
    assert seen[-1] == len(MZML_B)


def test_parallel_checksum_mismatch_is_an_error(tmp_path, server, monkeypatch):
    from src.data_import import download as dl
    monkeypatch.setattr(dl, "SEGMENT_SIZE", 100_000)
    server.add("/big.mzML", MZML_B)
    t = targets(tmp_path)
    items = [{"id": "x", "name": "big.mzML", "path": "big.mzML", "kind": "file", "size": len(MZML_B),
              "target": "mzML-files",
              "files": [{"path": "big.mzML", "size": len(MZML_B), "url": server.url("/big.mzML"),
                         "md5": "0" * 32}]}]
    status = job.run_import(str(Path(tmp_path, "job")), items, t, guard=False)
    assert status["state"] == "failed" and "checksum" in status["errors"][0]


def test_server_without_ranges_gets_one_connection(tmp_path, server, monkeypatch):
    from src.data_import import download as dl
    monkeypatch.setattr(dl, "SEGMENT_SIZE", 100_000)
    server.add("/big.mzML", MZML_B)
    server.ranges = False
    t = targets(tmp_path)
    items = [{"id": "x", "name": "big.mzML", "path": "big.mzML", "kind": "file", "size": len(MZML_B),
              "target": "mzML-files",
              "files": [{"path": "big.mzML", "size": len(MZML_B), "url": server.url("/big.mzML")}]}]
    status = job.run_import(str(Path(tmp_path, "job")), items, t, guard=False)
    assert status["state"] == "done"
    assert Path(t["mzML-files"]["dir"], "big.mzML").read_bytes() == MZML_B
