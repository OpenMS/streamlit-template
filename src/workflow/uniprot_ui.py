"""Widget: find a proteome on UniProt and add its FASTA to an upload folder.

Drawn by ``StreamlitUI.uniprot_proteome_download(key)`` below the
``upload_widget`` of a protein database, or as one of the two sources of
``StreamlitUI.select_protein_database(key)`` on a configure page. The file
lands in the upload folder (``<workflow_dir>/input-files/<key>/``) and becomes
the selected file of ``select_input_file(key)``. The UniProt calls are in
``uniprot.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import streamlit as st

from src.workflow import uniprot

YOUR_FILE = "Your file"
FROM_UNIPROT = "UniProt proteome"
REVIEWED = "Reviewed proteins only (Swiss-Prot)"
ALL = "All proteins of the proteome (Swiss-Prot and TrEMBL)"


@st.cache_data(ttl=3600, show_spinner=False)
def _search(text: str, reference_only: bool):
    return uniprot.search_proteomes(text, reference_only)


@st.cache_data(ttl=3600, show_spinner=False)
def _count(query: str):
    return uniprot.count_proteins(query)


def _format_size(n_bytes: int) -> str:
    return f"{n_bytes / 1e6:.1f} MB" if n_bytes >= 1e5 else f"{n_bytes / 1e3:.0f} kB"


def _select(ui, key: str, path: Path, target: dict) -> None:
    """Make the downloaded file the selection of ``select_input_file(key)``."""
    files_dir = path.parent
    # The example file only stands in while the folder has nothing else
    for fallback in target.get("fallback", []):
        copy = Path(files_dir, Path(fallback).name)
        if copy != path and copy.is_file():
            copy.unlink()
    current = ui.params.get(key)
    if isinstance(current, list):
        current = [f for f in current if Path(f).exists() and Path(f) != path]
        ui.params[key] = current + [str(path)]
    else:
        ui.params[key] = str(path)
    with open(ui.parameter_manager.params_file, "w", encoding="utf-8") as f:
        json.dump(ui.params, f, indent=4)
    # The widget takes the stored value only when it has none of its own
    st.session_state.pop(f"{ui.parameter_manager.param_prefix}{key}", None)


def _add_ups(extra_key: str) -> None:
    """Add the UPS1/UPS2 proteins to the accessions typed so far."""
    typed = st.session_state.get(extra_key, "").strip()
    known = set(typed.replace(",", " ").split())
    new = [a for a in uniprot.UPS_STANDARD if a not in known]
    st.session_state[extra_key] = " ".join(([typed] if typed else []) + new)


def is_uniprot_file(path) -> bool:
    """Whether a file was downloaded by this widget (named after its proteome)."""
    return bool(path) and isinstance(path, str) and re.match(r"UP\d{9,}_", Path(path).name) is not None


def database_choice(ui, key: str, name: str = "Protein database", reactive: bool = False) -> None:
    """Choose the database: one of the uploaded files, or a UniProt proteome."""
    state = f"uniprot-{key}"
    current = ui.params.get(key)
    if f"{state}-source" not in st.session_state:
        st.session_state[f"{state}-source"] = FROM_UNIPROT if is_uniprot_file(current) else YOUR_FILE
    source = st.radio(
        name, [YOUR_FILE, FROM_UNIPROT], key=f"{state}-source", horizontal=True,
        help="Use a FASTA file you uploaded, or download the proteome of your organism from UniProt.",
    )
    if source == YOUR_FILE:
        ui.select_input_file(key, name="Uploaded file", multiple=False, reactive=reactive)
        return
    if is_uniprot_file(current) and Path(current).exists():
        st.caption(f"Using `{Path(current).name}`. Search again to use another proteome.")
    proteome_download(ui, key, name, heading=False, button="⬇️ Download and use this proteome")


def proteome_download(ui, key: str, name: str = "", heading: bool = True, button: str = "") -> None:
    """Search UniProt proteomes by organism or taxon and download one as FASTA."""
    files_dir = Path(ui.workflow_dir, "input-files", key)
    target = ui.upload_targets.get(key, {})
    name = name or target.get("name") or key.replace("-", " ")
    state = f"uniprot-{key}"

    if heading:
        st.markdown("**🔎 Get a proteome from UniProt**")
        st.caption(
            f"Search the proteomes of [UniProt](https://www.uniprot.org/proteomes) by organism "
            f"name or NCBI taxonomy ID and add one as FASTA to the **{name}** files."
        )
    with st.form(f"{state}-form", border=False):
        c1, c2 = st.columns([4, 1])
        text = c1.text_input(
            "Organism or taxonomy ID", placeholder="e.g. E. coli, Escherichia, human or 9606",
            label_visibility="collapsed", key=f"{state}-text",
        )
        searched = c2.form_submit_button("Search", use_container_width=True)
        reference_only = st.checkbox(
            "Reference proteomes only", value=True, key=f"{state}-reference",
            help="Reference proteomes are the curated, representative proteome of an "
                 "organism. Switch this off for strains without one.",
        )
    if searched:
        try:
            proteomes, widened = _search(text, reference_only), False
            if not proteomes and reference_only:
                # No reference proteome: list the other proteomes of that name
                proteomes, widened = _search(text, False), True
            st.session_state[f"{state}-results"] = (text, proteomes, widened)
            # A new list starts at its best match, not at the last pick
            if proteomes:
                st.session_state[f"{state}-pick"] = proteomes[0].upid
            else:
                st.session_state.pop(f"{state}-pick", None)
        except (ValueError, uniprot.UniProtError) as e:
            st.session_state.pop(f"{state}-results", None)
            st.error(str(e))

    found = st.session_state.get(f"{state}-results")
    if not found:
        return
    text, proteomes, widened = found
    if not proteomes:
        st.warning(
            f"No proteome found for **{text}**. Try another spelling, the genus "
            "alone or the NCBI taxonomy ID."
        )
        return
    if widened:
        st.info(f"No reference proteome found for **{text}**; these are all its proteomes.")

    labels = {p.upid: p.label() for p in proteomes}
    upid = st.selectbox(
        f"{len(proteomes)} proteome{'s' if len(proteomes) != 1 else ''} found",
        list(labels), format_func=labels.get, key=f"{state}-pick",
    )
    proteome = next(p for p in proteomes if p.upid == upid)
    c1, c2 = st.columns([3, 1])
    scope = c1.radio("Proteins", [REVIEWED, ALL], key=f"{state}-scope", horizontal=True)
    reviewed_only = scope == REVIEWED
    isoforms = c2.checkbox(
        "Isoforms", value=False, key=f"{state}-isoforms",
        help="Add the alternative isoforms of reviewed entries as entries of their own.",
    )
    extra_key = f"{state}-extra"
    st.text_area(
        "Also add these proteins (UniProt accessions)", key=extra_key, height=68,
        placeholder="e.g. P02768 P00915, the spike-in or standard proteins of the samples",
        help="Proteins from another organism that are in the samples on purpose, such as a "
             "spike-in standard. Without them their peptides are not identified, or only as "
             "contaminants.",
    )
    st.button(
        f"➕ UPS1/UPS2 standard ({len(uniprot.UPS_STANDARD)} human proteins)",
        key=f"{state}-ups", on_click=_add_ups, args=(extra_key,),
        help="The proteins of the Sigma-Aldrich UPS1 and UPS2 standards, a common spike-in "
             "of benchmark datasets.",
    )
    try:
        extra = uniprot.parse_accessions(st.session_state.get(extra_key, ""))
    except ValueError as e:
        st.error(str(e))
        return
    query = uniprot.fasta_query(upid, reviewed_only)
    try:
        count = _count(query)
    except uniprot.UniProtError:
        count = None
    filename = uniprot.fasta_filename(proteome, reviewed_only, isoforms, len(extra))
    if count == 0:
        st.warning("This proteome has no reviewed entries. Choose all proteins instead.")
        return
    if count is not None:
        more = f" and {len(extra)} more" if extra else ""
        st.caption(
            f"{count:,} proteins{' plus isoforms' if isoforms else ''}{more} as `{filename}`."
        )

    if st.button(button or f"⬇️ Add to **{name}** files", type="primary", key=f"{state}-download"):
        files_dir.mkdir(parents=True, exist_ok=True)
        dest = Path(files_dir, filename)
        bar = st.progress(0.0, text="Asking UniProt for the proteins…")

        def progress(n_bytes, n_entries):
            fraction = min(n_entries / count, 1.0) if count else 0.0
            bar.progress(fraction, text=f"{n_entries:,} proteins, {_format_size(n_bytes)}")

        # Written beside the file and moved over it only once complete, so a
        # failed download never removes a database picked earlier
        staging = dest.with_name(f".{dest.name}.new")
        try:
            n_entries = uniprot.download_fasta(query, staging, isoforms=isoforms, progress=progress)
            missing = []
            if extra:
                bar.progress(1.0, text=f"Adding {len(extra)} more proteins…")
                added, missing = uniprot.add_entries(extra, staging)
                n_entries += added
        except uniprot.UniProtError as e:
            bar.empty()
            staging.unlink(missing_ok=True)
            st.error(str(e))
            return
        staging.replace(dest)
        bar.empty()
        _select(ui, key, dest, target)
        done = f"Added `{filename}` with {n_entries:,} proteins."
        if missing:
            done += f" UniProt has no entry {', '.join(missing)}."
        st.session_state[f"{state}-done"] = done
        st.rerun()

    done = st.session_state.pop(f"{state}-done", None)
    if done:
        st.success(done)
