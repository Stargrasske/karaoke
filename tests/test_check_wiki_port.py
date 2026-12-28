"""scripts/check_wiki_port.py: the CI check that docs/ ports cleanly into the Quartz wiki."""
import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("check_wiki_port", ROOT / "scripts" / "check_wiki_port.py")
cwp = importlib.util.module_from_spec(spec)
sys.modules["check_wiki_port"] = cwp
spec.loader.exec_module(cwp)


def make(tmp_path, docs: dict, content: dict):
    d, c = tmp_path / "docs", tmp_path / "content"
    for base, files in ((d, docs), (c, content)):
        for rel, text in files.items():
            p = base / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    return d, c


def test_clean_port_has_no_problems(tmp_path):
    d, c = make(tmp_path, {"a.md": "x", "sub/b.md": "y"}, {"a.md": "x", "sub/b.md": "y", "tools-karaoke.md": "t"})
    assert [p for p in cwp.problems_for(d, c) if "tools-karaoke" not in p] == []


def test_a_page_missing_from_the_wiki_is_reported(tmp_path):
    d, c = make(tmp_path, {"a.md": "x", "concepts/new.md": "y"}, {"a.md": "x"})
    assert any(p.startswith("concepts/new.md") and "missing" in p for p in cwp.problems_for(d, c))


def test_stylesheets_are_not_expected_in_the_wiki(tmp_path):
    d, c = make(tmp_path, {"a.md": "x", "stylesheets/extra.md": "css"}, {"a.md": "x"})
    assert not any("stylesheets" in p for p in cwp.problems_for(d, c))


def test_unconverted_mkdocs_syntax_is_reported_with_its_line(tmp_path):
    body = "# t\n\n!!! note\n    text\n\n::: karaoke.api\n\n--8<-- \"x.md\"\n"
    d, c = make(tmp_path, {"a.md": "x"}, {"a.md": body})
    found = [p for p in cwp.problems_for(d, c) if p.startswith("a.md")]
    assert "a.md:3: unconverted admonition" in found
    assert "a.md:6: unexpanded mkdocstrings directive" in found
    assert "a.md:8: unresolved snippet include" in found


def test_syntax_inside_fenced_code_is_ignored(tmp_path):
    body = "```md\n!!! note\n::: karaoke.api\n```\n\n~~~\n??? tip x\n~~~\n"
    d, c = make(tmp_path, {"a.md": "x"}, {"a.md": body})
    assert [p for p in cwp.problems_for(d, c) if p.startswith("a.md")] == []


def test_an_unexpanded_api_page_is_reported(tmp_path):
    d, c = make(tmp_path, {"api.md": "# API\n::: karaoke.x\n"}, {"api.md": "# API\n"})
    assert any(p.startswith("api.md") and "not expanded" in p for p in cwp.problems_for(d, c))


def test_the_real_docs_port_cleanly():
    assert cwp.main() == 0
