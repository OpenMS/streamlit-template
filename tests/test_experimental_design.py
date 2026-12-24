"""Tests for src/workflow/ExperimentalDesign.py (Streamlit-free)."""
import pandas as pd
import pyopenms as poms

from src.workflow.ExperimentalDesign import (
    COLUMNS,
    align_design,
    apply_design,
    match_files,
    check_design,
    default_design,
    load_design,
    read_design,
    save_design,
    to_openms_design,
)

FILES = ["/data/ctrl_1.mzML", "/data/ctrl_2.mzML", "/data/treat_1.mzML", "/data/treat_2.mzML"]


def _design():
    return pd.DataFrame({
        "file": ["ctrl_1.mzML", "ctrl_2.mzML", "treat_1.mzML", "treat_2.mzML"],
        "condition": ["ctrl", "ctrl", "treat", "treat"],
        "replicate": [1, 2, 1, 2],
        "fraction": [1, 1, 1, 1],
    })


def test_default_design_does_not_guess_conditions():
    design = default_design(FILES)
    assert list(design.columns) == COLUMNS
    assert list(design["file"]) == ["ctrl_1.mzML", "ctrl_2.mzML", "treat_1.mzML", "treat_2.mzML"]
    assert set(design["condition"]) == {""}
    assert list(design["replicate"]) == [1, 2, 3, 4]


def test_openms_design_round_trip_and_loads_in_pyopenms(tmp_path):
    text = to_openms_design(_design(), FILES)
    path = tmp_path / "design.tsv"
    path.write_text(text)
    ed = poms.ExperimentalDesignFile.load(str(path), False)
    assert ed.getNumberOfMSFiles() == 4
    assert ed.getNumberOfSamples() == 4
    assert "/data/ctrl_1.mzML" in text
    pd.testing.assert_frame_equal(read_design(path), _design())


def test_fractions_and_technical_replicates_map_to_fraction_groups(tmp_path):
    design = pd.DataFrame({
        "file": ["a_f1.mzML", "a_f2.mzML", "a_f1_tech.mzML", "a_f2_tech.mzML"],
        "condition": ["A"] * 4,
        "replicate": [1, 1, 1, 1],
        "fraction": [1, 2, 1, 2],
    })
    path = tmp_path / "design.tsv"
    path.write_text(to_openms_design(design))
    ed = poms.ExperimentalDesignFile.load(str(path), False)
    assert ed.isFractionated()
    assert ed.getNumberOfFractionGroups() == 2  # two technical replicates
    assert ed.getNumberOfSamples() == 1


def test_read_one_table_openms_design():
    text = (
        "Fraction_Group\tFraction\tSpectra_Filepath\tLabel\tSample\tMSstats_Condition\tMSstats_BioReplicate\n"
        "1\t1\t/x/ctrl_1.mzML\t1\t1\tctrl\t1\n"
        "2\t1\t/x/treat_1.mzML\t1\t2\ttreat\t1\n"
    )
    design = read_design(text)
    assert list(design["file"]) == ["ctrl_1.mzML", "treat_1.mzML"]
    assert list(design["condition"]) == ["ctrl", "treat"]


def test_read_sdrf_uses_factor_values_and_dedups_labels():
    text = (
        "source name\tcharacteristics[biological replicate]\tcomment[label]\tcomment[data file]"
        "\tcomment[fraction identifier]\tfactor value[treatment]\n"
        "s1\t1\tlabel free sample\tctrl_1.raw\t1\tcontrol\n"
        "s2\t2\tlabel free sample\tctrl_2.raw\t2\tcontrol\n"
        "s2\t2\tlabel free sample\tctrl_2.raw\t2\tcontrol\n"
    )
    design = read_design(text.encode())
    assert list(design["file"]) == ["ctrl_1.raw", "ctrl_2.raw"]
    assert list(design["condition"]) == ["control", "control"]
    assert list(design["replicate"]) == [1, 2]
    assert list(design["fraction"]) == [1, 2]


def test_align_design_matches_by_name_and_fills_defaults():
    imported = _design().iloc[:2].assign(file=lambda d: "/elsewhere/" + d["file"])
    aligned = align_design(imported, FILES[:3])
    assert list(aligned["file"]) == ["ctrl_1.mzML", "ctrl_2.mzML", "treat_1.mzML"]
    assert list(aligned["condition"]) == ["ctrl", "ctrl", ""]


def test_check_design_notices():
    assert check_design(_design()) == []
    notices = check_design(default_design(FILES))
    assert any("no condition" in n for n in notices)
    gaps = _design().assign(fraction=[1, 3, 1, 1], replicate=[1, 1, 1, 2])
    notices = check_design(gaps)
    assert any("missing fraction(s) 2" in n for n in notices)
    assert any("different numbers of fractions" in n for n in notices)


def test_save_and_load_design(tmp_path):
    save_design(tmp_path, _design(), FILES)
    loaded = load_design(tmp_path, FILES[::-1])
    assert list(loaded["file"]) == ["treat_2.mzML", "treat_1.mzML", "ctrl_2.mzML", "ctrl_1.mzML"]
    assert list(loaded["condition"]) == ["treat", "treat", "ctrl", "ctrl"]
    assert load_design(tmp_path / "missing", FILES)["condition"].eq("").all()


def test_windows_paths_match_by_file_name():
    text = (
        "Fraction_Group\tFraction\tSpectra_Filepath\tLabel\tSample\tMSstats_Condition\tMSstats_BioReplicate\n"
        "1\t1\tC:\\data\\ctrl_1.mzML\t1\t1\tctrl\t1\n"
    )
    assert list(align_design(read_design(text), FILES[:1])["condition"]) == ["ctrl"]


def test_empty_file_raises_value_error():
    for content in (b"", b"  \n\n "):
        try:
            read_design(content)
        except ValueError:
            continue
        raise AssertionError("expected ValueError")


def test_duplicate_file_names_keep_their_own_paths():
    files = ["/run1/a.mzML", "/run2/a.mzML", "/run1/b.mzML"]
    design = align_design(pd.DataFrame(columns=COLUMNS), files)
    assert list(design["file"]) == ["a.mzML", "a.mzML", "b.mzML"]
    text = to_openms_design(design, files)
    assert "/run1/a.mzML" in text and "/run2/a.mzML" in text
    assert any("more than once" in n for n in check_design(design))


def test_non_ascii_conditions_round_trip(tmp_path):
    save_design(tmp_path, _design().assign(condition=["5 µM", "5 µM", "10 µM", "10 µM"]), FILES)
    assert list(load_design(tmp_path, FILES)["condition"]) == ["5 µM", "5 µM", "10 µM", "10 µM"]


def test_a_design_naming_raw_files_applies_to_their_mzml():
    design = _design()
    design["file"] = ["CTRL_1.raw", "ctrl_2.raw", "treat_1.d", "treat_2"]
    aligned = align_design(design, FILES)
    assert list(aligned["file"]) == [f.split("/")[-1] for f in FILES]
    assert list(aligned["condition"]) == ["ctrl", "ctrl", "treat", "treat"]


def test_match_files_prefers_the_same_name_and_takes_each_file_once():
    files = ["/x/a.raw", "/x/a.mzML", "/x/b.mzML"]
    assert match_files(["a.mzML", "a.raw", "a", "B.RAW", "c.mzML"], files) == [1, 0, -1, 2, -1]


def test_read_maxquant_design_template_splits_replicates():
    text = "Name\tFraction\tExperiment\tPTM\nctrl_1\t1\tctrl_1\tFalse\nctrl_2\t1\tctrl_2\tFalse\n" \
           "treat_1\t\ttreat_1\tFalse\ntreat_2\t\ttreat_2\tFalse\n"
    design = read_design(text)
    assert list(design["file"]) == ["ctrl_1", "ctrl_2", "treat_1", "treat_2"]
    assert list(design["condition"]) == ["ctrl", "ctrl", "treat", "treat"]
    assert list(design["replicate"]) == [1, 2, 1, 2]
    assert list(design["fraction"]) == [1, 1, 1, 1]
    assert list(align_design(design, FILES)["condition"]) == ["ctrl", "ctrl", "treat", "treat"]


def test_trailing_replicate_numbers_in_several_spellings():
    text = "Name\tExperiment\n" + "".join(
        f"f{i}\t{e}\n" for i, e in enumerate(["ratio01_1", "ratio01_2", "ctrl_rep_1", "ctrl_rep_2", "A1", "A2"])
    )
    design = read_design(text)
    assert list(design["condition"]) == ["ratio01", "ratio01", "ctrl", "ctrl", "A", "A"]
    assert list(design["replicate"]) == [1, 2, 1, 2, 1, 2]


def test_maxquant_experiments_without_replicate_numbers_stay_conditions():
    text = "Name\tFraction\tExperiment\nA\t1\tliver\nB\t2\tliver\nC\t1\tbrain\n"
    design = read_design(text)
    assert list(design["condition"]) == ["liver", "liver", "brain"]
    assert list(design["fraction"]) == [1, 2, 1]


def test_numbered_experiments_of_one_replicate_each_are_not_split():
    # liver1 and brain1 are two samples; nothing says the numbers are replicates
    text = "Name\tExperiment\nr1\tliver1\nr2\tbrain1\n"
    assert list(read_design(text)["condition"]) == ["liver1", "brain1"]


def test_read_csv_table_with_file_condition_and_replicate():
    text = "File,Condition,Replicate,Fraction\nctrl_1.raw,control,1,1\ntreat_1.raw,treated,1,1\n"
    design = read_design(text.encode("utf-8-sig"))
    assert list(design["condition"]) == ["control", "treated"]
    assert list(design["replicate"]) == [1, 1]


def test_table_without_condition_column_is_refused():
    try:
        read_design("File\tSomething\na.mzML\tx\n")
    except ValueError as e:
        assert "Condition" in str(e)
    else:
        raise AssertionError("expected ValueError")


def test_apply_design_keeps_unlisted_files_and_reports_unknown_names():
    current = align_design(_design(), FILES)
    imported = pd.DataFrame({
        "file": ["ctrl_1.raw", "other.raw"], "condition": ["base", "x"], "replicate": [3, 1], "fraction": [1, 1],
    })
    design, matched, unknown = apply_design(current, imported, FILES)
    assert matched == 1
    assert unknown == ["other.raw"]
    assert list(design["condition"]) == ["base", "ctrl", "treat", "treat"]
    assert design.loc[0, "replicate"] == 3


def test_condition_letters_are_not_taken_for_a_replicate_marker():
    text = "Name\tExperiment\na\tliver1\nb\tliver2\nc\tlive1\nd\tlive2\n"
    design = read_design(text)
    assert list(design["condition"]) == ["liver", "liver", "live", "live"]
    assert list(design["replicate"]) == [1, 2, 1, 2]


def test_a_condition_column_is_kept_as_written():
    # only MaxQuant's Experiment names a sample; a Condition column is taken as it is
    text = "File\tCondition\nf1\tA1\nf2\tA2\n"
    design = read_design(text)
    assert list(design["condition"]) == ["A1", "A2"]
    assert list(design["replicate"]) == [1, 1]


def test_plain_table_with_a_spectra_filepath_column_keeps_its_values():
    text = "Spectra_Filepath\tCondition\tReplicate\nf1.mzML\tctrl\t1\nf2.mzML\tctrl\t2\n"
    design = read_design(text)
    assert list(design["condition"]) == ["ctrl", "ctrl"]
    assert list(design["replicate"]) == [1, 2]


def test_table_without_replicate_column_keeps_each_file_a_sample():
    # two files per condition and no Replicate column: four samples, not two technical replicates
    text = "File\tCondition\na.raw\tControl\nb.raw\tControl\nc.raw\tTreated\nd.raw\tTreated\n"
    design = read_design(text)
    assert list(design["replicate"]) == [1, 2, 1, 2]
    assert sorted(set(zip(design["condition"], design["replicate"]))) == [
        ("Control", 1), ("Control", 2), ("Treated", 1), ("Treated", 2),
    ]


def test_table_with_fractions_of_one_sample_per_condition_needs_no_replicate_column():
    text = "File\tCondition\tFraction\na1\tctrl\t1\na2\tctrl\t2\nb1\ttreat\t1\nb2\ttreat\t2\n"
    design = read_design(text)
    assert list(design["replicate"]) == [1, 1, 1, 1]
    assert list(design["fraction"]) == [1, 2, 1, 2]


def test_table_with_fractions_of_several_samples_needs_a_replicate_column():
    # rows in any order: which fractions form a sample cannot be guessed
    for rows in ("a1\tctrl\t1\na2\tctrl\t2\nb1\tctrl\t1\nb2\tctrl\t2\n",
                 "a1\tctrl\t1\nb2\tctrl\t2\nb1\tctrl\t1\na2\tctrl\t2\n"):
        try:
            read_design("File\tCondition\tFraction\n" + rows)
        except ValueError as e:
            assert "Replicate" in str(e)
        else:
            raise AssertionError("expected ValueError")
    text = "File\tCondition\tFraction\tReplicate\na1\tctrl\t1\t1\nb2\tctrl\t2\t2\nb1\tctrl\t1\t2\na2\tctrl\t2\t1\n"
    assert list(read_design(text)["replicate"]) == [1, 2, 2, 1]
