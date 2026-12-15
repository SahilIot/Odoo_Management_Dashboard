"""Tests for the two fixes from the second security review. Offline: fake XML-RPC objects, sockets blocked.

N1  the final hard link goes into the folder resolved at prepare time, never follows symbolic links, and is
    only made if the temporary file is still the one this run created
N2  the JSON pre-check uses exactly the options of the real write (sort_keys=True included)
"""
import json
import os

import pytest

from tests.test_l3_l6_changes import listing, symlink_or_skip
from tests.test_verify_script import SCRIPT, Session, script


def temp_files(folder):
    return [p for p in folder.iterdir() if p.name.endswith(".tmp")]


# =====================================================================================================
# N1 - destination folder and link flags
# =====================================================================================================
def test_the_link_uses_follow_symlinks_false_and_the_resolved_folder(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    via_link = tmp_path / "linkdir"
    symlink_or_skip(real, via_link)
    seen, real_link = [], os.link

    def spy(src, dst, **kw):
        seen.append((str(src), str(dst), kw))
        return real_link(src, dst, **kw)
    monkeypatch.setattr(os, "link", spy)
    assert Session().run(["--json-out", str(via_link / "r.json")]) == 0
    assert len(seen) == 1
    src, dst, kw = seen[0]
    assert kw == {"follow_symlinks": False}
    assert dst == str(real.resolve() / "r.json")                 # resolved folder, not the path as typed
    assert os.path.dirname(src) == str(real.resolve())          # same folder as the temporary file
    assert listing(real) == ["r.json"]


def test_a_parent_symlink_retargeted_after_preparation_cannot_redirect_the_report(tmp_path):
    real, other = tmp_path / "real", tmp_path / "other"
    real.mkdir()
    other.mkdir()
    via_link = tmp_path / "linkdir"
    symlink_or_skip(real, via_link)
    s = Session()
    original = s.getpass_fn

    def retarget(prompt):                                         # simulated attack, after the temp file exists
        assert len(temp_files(real)) == 1
        os.remove(via_link)
        symlink_or_skip(other, via_link)
        return original(prompt)
    s.getpass_fn = retarget
    assert s.run(["--json-out", str(via_link / "r.json")]) == 0
    assert listing(real) == ["r.json"] and listing(other) == []
    assert set(json.loads((real / "r.json").read_text())["models"])


def test_a_relative_path_is_fixed_at_preparation_even_if_the_working_folder_changes(tmp_path, monkeypatch):
    here, elsewhere = tmp_path / "here", tmp_path / "elsewhere"
    here.mkdir()
    elsewhere.mkdir()
    monkeypatch.chdir(here)
    s = Session()
    original = s.getpass_fn

    def move(prompt):
        monkeypatch.chdir(elsewhere)
        return original(prompt)
    s.getpass_fn = move
    assert s.run(["--json-out", "r.json"]) == 0
    assert listing(here) == ["r.json"] and listing(elsewhere) == []


@pytest.mark.parametrize("replacement", ["symlink", "other_regular_file"])
def test_a_temporary_file_swapped_during_the_run_is_detected_and_nothing_is_saved(tmp_path, replacement):
    victim = tmp_path / "victim.txt"
    victim.write_text("original")
    work = tmp_path / "work"
    work.mkdir()
    s = Session()
    original = s.getpass_fn

    def swap(prompt):                                             # simulated attack on the temporary file
        tmp = temp_files(work)[0]
        os.remove(tmp)
        if replacement == "symlink":
            symlink_or_skip(victim, tmp)
        else:
            tmp.write_text("forged report")
        return original(prompt)
    s.getpass_fn = swap
    assert s.run(["--json-out", str(work / "r.json")]) == 1
    err = s.err.getvalue()
    assert "NOT saved" in err and "was replaced" in err and "Traceback" not in err
    assert victim.read_text() == "original"                       # nothing was written through the link
    assert listing(work) == []                                    # no report, and the swapped file is cleaned up
    assert "=== Results ===" in s.out.getvalue()


def test_the_temporary_file_that_was_not_swapped_is_accepted(tmp_path):
    assert Session().run(["--json-out", str(tmp_path / "r.json")]) == 0
    assert listing(tmp_path) == ["r.json"]


def test_when_follow_symlinks_false_is_not_supported_the_exclusive_fallback_is_used(tmp_path, monkeypatch):
    def unsupported(*a, **k):
        raise NotImplementedError("link: follow_symlinks unavailable on this platform")
    monkeypatch.setattr(os, "link", unsupported)
    assert Session().run(["--json-out", str(tmp_path / "r.json")]) == 0
    assert listing(tmp_path) == ["r.json"]
    assert set(json.loads((tmp_path / "r.json").read_text())["models"])


def test_exclusive_no_overwrite_still_holds_with_the_new_destination_handling(tmp_path):
    target = tmp_path / "r.json"
    s = Session()
    original = s.getpass_fn

    def appears(prompt):
        target.write_text("someone else's file")
        return original(prompt)
    s.getpass_fn = appears
    assert s.run(["--json-out", str(target)]) == 1
    assert target.read_text() == "someone else's file" and listing(tmp_path) == ["r.json"]


def test_temporary_file_protections_and_cleanup_are_unchanged(tmp_path):
    seen = {}
    s = Session()
    original = s.getpass_fn

    def spy(prompt):
        files = temp_files(tmp_path)
        seen["mode"] = files[0].stat().st_mode & 0o777
        return original(prompt)
    s.getpass_fn = spy
    assert s.run(["--json-out", str(tmp_path / "r.json")]) == 0
    if os.name != "nt":
        assert seen["mode"] == 0o600
    assert listing(tmp_path) == ["r.json"]


def test_pending_report_unit_state_is_cleared_by_discard(tmp_path):
    r = script.PendingReport(str(tmp_path / "r.json"))
    r.prepare()
    assert r._dest == tmp_path.resolve() / "r.json" and r._ident is not None
    r.discard()
    assert r._dest is None and r._ident is None and listing(tmp_path) == []
    with pytest.raises(script.ReportError, match="not prepared"):
        r.save({"a": 1})


def test_a_failure_while_reading_the_new_file_identity_cleans_up(tmp_path, monkeypatch):
    armed, real_fstat = {"on": False}, os.fstat

    def boom(fd, *a, **k):
        if armed["on"]:                                          # only while prepare() runs: pytest uses fstat too
            raise OSError(5, "I/O error")
        return real_fstat(fd, *a, **k)
    monkeypatch.setattr(os, "fstat", boom)
    r = script.PendingReport(str(tmp_path / "r.json"))
    armed["on"] = True
    try:
        with pytest.raises(script.ReportError, match="could not be prepared"):
            r.prepare()
    finally:
        armed["on"] = False
    assert listing(tmp_path) == []


# =====================================================================================================
# N2 - the pre-check and the real write use the same JSON options
# =====================================================================================================
def test_pre_check_and_real_write_receive_identical_options(tmp_path, monkeypatch):
    seen = {}
    real_dumps, real_dump = json.dumps, json.dump

    def dumps(obj, **kw):
        seen["dumps"] = kw
        return real_dumps(obj, **kw)

    def dump(obj, fh, **kw):
        seen["dump"] = kw
        return real_dump(obj, fh, **kw)
    monkeypatch.setattr(script.json, "dumps", dumps)
    monkeypatch.setattr(script.json, "dump", dump)
    assert Session().run(["--json-out", str(tmp_path / "r.json")]) == 0
    assert seen["dumps"] == seen["dump"] == {"indent": 2, "sort_keys": True}
    assert script._JSON_OPTIONS == {"indent": 2, "sort_keys": True}


def test_mixed_type_keys_fail_in_the_pre_check_without_a_traceback_or_a_file(tmp_path, monkeypatch):
    real_collect = script.collect

    def odd(connector, *a, **k):
        result = real_collect(connector, *a, **k)
        result["mixed"] = {1: "a", "b": 2}                       # json.dumps accepts this; sort_keys=True does not
        return result
    monkeypatch.setattr(script, "collect", odd)
    s = Session()
    assert s.run(["--json-out", str(tmp_path / "r.json")]) == 1
    err = s.err.getvalue()
    assert "NOT saved" in err and "could not be converted to JSON" in err and "Traceback" not in err
    assert listing(tmp_path) == []


def test_pending_report_rejects_mixed_keys_in_save_and_leaves_nothing(tmp_path):
    r = script.PendingReport(str(tmp_path / "r.json"))
    r.prepare()
    with pytest.raises(script.ReportError, match="could not be converted"):
        r.save({1: "a", "b": 2})
    r.discard()
    assert listing(tmp_path) == []


def test_the_written_report_is_sorted_and_indented_as_before(tmp_path):
    target = tmp_path / "r.json"
    assert Session().run(["--json-out", str(target)]) == 0
    text = target.read_text()
    data = json.loads(text)
    assert text == json.dumps(data, indent=2, sort_keys=True)


def test_source_has_one_options_constant_and_no_second_hard_coded_set():
    code = SCRIPT.read_text()
    assert code.count('"sort_keys": True') == 1 and code.count("**_JSON_OPTIONS") == 2
    assert "sort_keys=True" not in code
    assert "follow_symlinks=False" in code and "self._dest" in code
