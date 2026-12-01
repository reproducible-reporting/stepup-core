# SPDX-FileCopyrightText: 2024 Toon Verstraelen <Toon.Verstraelen@UGent.be>
# SPDX-License-Identifier: LGPL-3.0-or-later
"""Unit tests for stepup.core.nglob2"""

import contextlib
import random
import re
import sqlite3
from collections.abc import Collection

import attrs
import pytest

from stepup.core.exceptions import StepUpError
from stepup.core.nglob import (
    RE_ANY_WILD,
    NamedGlob,
    NamedGlobMatch,
    convert_nglob_to_glob,
    convert_nglob_to_regex,
    convert_nglob_to_sqlite_glob,
    glob_base_dir,
    has_anonymous_wildcards,
    has_any_wildcards,
    has_trailing_recursive_wildcard,
    iter_wildcard_names,
)
from stepup.core.path import Path


@pytest.mark.parametrize(
    "pattern",
    [
        "bar_${*foo}",
        "foo*",
        "*",
        "?",
        "**",
        "ls/ff**f/",
        "**/*.txt",
        "data/**",
        "data/**/*",
        "data/**/out.txt",
        "num[0-9]",
    ],
)
def test_has_any_wildcards_true(pattern):
    assert has_any_wildcards(pattern)


@pytest.mark.parametrize("pattern", ["[aaa", "blub"])
def test_has_any_wildcards_false(pattern):
    assert not has_any_wildcards(pattern)


@pytest.mark.parametrize(
    "pattern", ["foo*", "*", "?", "**", "ls/ff**f/", "./**/help.txt", "num[0-9]"]
)
def test_has_anonymous_wildcards_true(pattern):
    assert has_anonymous_wildcards(pattern)


@pytest.mark.parametrize("pattern", ["bar_${*foo}", "[aaa", "blub"])
def test_has_anonymous_wildcards_false(pattern):
    assert not has_anonymous_wildcards(pattern)


@pytest.mark.parametrize("pattern", ["**", "a/**", "${*i}/**"])
def test_has_trailing_recursive_wildcard_true(pattern):
    assert has_trailing_recursive_wildcard(pattern)


@pytest.mark.parametrize("pattern", ["a**b", "*", "a/*/b", "${*i}", "a/b", "**/x", "a/**/b"])
def test_has_trailing_recursive_wildcard_false(pattern):
    assert not has_trailing_recursive_wildcard(pattern)


@pytest.mark.parametrize(
    ("pattern", "names"),
    [
        ("bar_${*foo}", ["foo"]),
        ("bar_*foo", []),
        ("{*bar}_$*foo", []),
        ("${*bar}_${*foo}", ["bar", "foo"]),
    ],
)
def test_iter_wildcard_names(pattern, names):
    assert list(iter_wildcard_names(pattern)) == names


@pytest.mark.parametrize(
    "call",
    [
        lambda pattern: list(iter_wildcard_names(pattern)),
        convert_nglob_to_regex,
        convert_nglob_to_glob,
        NamedGlob,
    ],
)
def test_empty_wildcard_name(call):
    with pytest.raises(StepUpError, match="must have a name"):
        call("bar_${*}.txt")


def test_empty_pattern_to_regex():
    with pytest.raises(StepUpError, match="must not be empty"):
        convert_nglob_to_regex("")


def test_invalid_bracket_range_to_regex():
    with pytest.raises(
        StepUpError, match=r"must have valid ranges, got \[z-a\] in x\[z-a\]\.txt\."
    ):
        convert_nglob_to_regex("x[z-a].txt")


def test_named_glob_simple(tmpdir):
    pattern = "path/${*prefix}/foo*/${*prefix}-main.txt"
    ng = NamedGlob(pattern, {})
    assert ng.pattern == pattern
    assert ng.subs == {}
    ng.extend(
        [
            "path/some/foo1/some-main.txt",
            "path/other/foo1/other-main.txt",
            "path/other/foo2/other-main.txt",
            "path/other/foo1/some-main.txt",
        ]
    )
    assert ng.results == {
        ("other",): {
            "path/other/foo1/other-main.txt",
            "path/other/foo2/other-main.txt",
        },
        ("some",): {"path/some/foo1/some-main.txt"},
    }
    ng.reduce(["path/some/foo1/some-main.txt"])
    assert ng.results == {
        ("other",): {
            "path/other/foo1/other-main.txt",
            "path/other/foo2/other-main.txt",
        },
    }
    with contextlib.chdir(tmpdir):
        _make_files(
            [
                "path/blub/foo1/blub-main.txt",
                "path/blub/foo1/other-main.txt",
                "path/blub/foo2/blub-main.txt",
                "path/blub/foo3/other-main.txt",
            ]
        )
        ng.glob()
    assert ng.results == {
        ("other",): {
            "path/other/foo1/other-main.txt",
            "path/other/foo2/other-main.txt",
        },
        ("blub",): {"path/blub/foo1/blub-main.txt", "path/blub/foo2/blub-main.txt"},
    }


def test_named_glob_simple_subs():
    pattern = "path/${*prefix}/foo${*num}/${*prefix}-main.txt"
    subs = {"num": "[0-9]"}
    ng = NamedGlob(pattern, subs)
    ng.extend(
        [
            "path/some/foo1/some-main.txt",
            "path/other/foo1/other-main.txt",
            "path/other/foo2/other-main.txt",
            "path/other/foo_/other-main.txt",
            "path/other/foo1/some-main.txt",
        ]
    )
    assert ng.results == {
        ("1", "some"): {"path/some/foo1/some-main.txt"},
        ("1", "other"): {"path/other/foo1/other-main.txt"},
        ("2", "other"): {"path/other/foo2/other-main.txt"},
    }


def test_named_glob_anonymous():
    paths = [
        "path/some/foo1/some-main.txt",
        "path/other/foo1/other-main.txt",
        "path/other/foo2/other-main.txt",
        "path/other/foo1/some-main.txt",
    ]
    pattern = "path/*/foo*/*-main.txt"
    subs = {}
    ng = NamedGlob(pattern, {})
    assert ng.pattern == pattern
    assert ng.subs == subs
    ng.extend(paths)
    assert ng.results == {(): set(paths)}


def test_named_glob_iterators_anonymous():
    ng = NamedGlob("pre_*.txt")

    # Add a few things and test
    ng.extend(["pre_fir.txt", "pre_sec.txt", "other.log"])
    for files in ng.files(), list(ng):
        assert files == ["pre_fir.txt", "pre_sec.txt"]
    matches = list(ng.matches())
    assert len(matches) == 1
    match = matches[0]
    assert match.mapping == {}
    assert match.files == ["pre_fir.txt", "pre_sec.txt"]
    with pytest.raises(AttributeError):
        _ = match.anything

    ng.reduce(["pre_sec.txt"])
    for files in ng.files(), list(ng):
        assert files == ["pre_fir.txt"]
    matches = list(ng.matches())
    assert len(matches) == 1
    match = matches[0]
    assert match.mapping == {}
    assert match.files == ["pre_fir.txt"]

    assert ng.will_change({"pre_fir.txt"}, set()) is not None
    assert ng.will_change(set(), {"pre_foo.txt"}) is not None
    assert ng.will_change({"other.log"}, set()) is None
    assert ng.will_change(set(), {"pre_fir.txt"}) is None


def test_named_glob_single_named():
    subs = {"inp": "prefix_*"}
    ng = NamedGlob("${*inp}.txt", subs)
    assert ng.subs is subs
    ng.extend(["prefix_a.pdf", "prefix_b.txt"])
    assert ng.files() == ["prefix_b.txt"]
    assert next(iter(ng.matches())).single == "prefix_b.txt"
    assert ng.single() == "prefix_b.txt"


def test_named_glob_single_anonymous():
    ng = NamedGlob("*.txt")
    ng.extend(["prefix_a.pdf", "prefix_b.txt"])
    assert ng.files() == ["prefix_b.txt"]
    assert next(iter(ng.matches())).single == "prefix_b.txt"
    assert ng.single() == "prefix_b.txt"


@pytest.mark.parametrize("paths", [[], ["prefix_a.txt", "prefix_b.txt"]])
def test_named_glob_single_not_one(paths: list[str]):
    ng = NamedGlob("*.txt")
    ng.extend(paths)
    with pytest.raises(StepUpError, match=r"matches of \*\.txt, not just one"):
        ng.single()


def test_named_glob_match_single_multiple():
    ng = NamedGlob("${*inp}_*.txt", {"inp": "prefix"})
    ng.extend(["prefix_a.txt", "prefix_b.txt"])
    with pytest.raises(StepUpError, match=r"instead of one: prefix_a\.txt, prefix_b\.txt"):
        _ = next(iter(ng.matches())).single


def test_named_glob_names_not_allowed():
    with pytest.raises(StepUpError, match="must not contain named wildcards"):
        convert_nglob_to_regex("${*a}", allow_names=False)


@pytest.mark.parametrize(
    ("string", "matches"),
    [
        ("foo*", ["*"]),
        ("foo**", ["*", "*"]),
        ("foo${*bar}", ["${*bar}"]),
        ("*foo${*bar}", ["*", "${*bar}"]),
        ("***foo${*bar}", ["*", "*", "*", "${*bar}"]),
        ("**spam*foo${*bar}", ["*", "*", "*", "${*bar}"]),
        ("*spam**foo${*bar}", ["*", "*", "*", "${*bar}"]),
        ("*${*spam}**foo${*bar}", ["*", "${*spam}", "*", "*", "${*bar}"]),
        ("*foo?", ["*", "?"]),
        ("?foo??", ["?", "?", "?"]),
        ("?foo[ab]?", ["?", "[ab]", "?"]),
        ("?foo[a-z][0-9][^?][?]?", ["?", "[a-z]", "[0-9]", "[^?]", "[?]", "?"]),
        ("foo[?]", ["[?]"]),
        ("foo[*]", ["[*]"]),
        ("foo[${*ab}]", ["[${*ab}]"]),
        ("foo[[]a]", ["[[]"]),
        ("**/", ["**/"]),
        ("/**", ["**"]),
        ("**", ["**"]),
        ("./**/*.txt", ["**/", "*"]),
        ("data/**/*.txt", ["**/", "*"]),
    ],
)
def test_nglob_wild(string, matches):
    assert re.findall(RE_ANY_WILD, string) == matches


@pytest.mark.parametrize(
    ("pattern", "normal"),
    [
        ("generic/${*ch}/*.md", "generic/*/*.md"),
        ("generic/*${*ch}/*.md", "generic/*/*.md"),
        ("generic/${*ch}*/*.md", "generic/*/*.md"),
        ("generic/*${*ch}*/*.md", "generic/*/*.md"),
        ("generic/*${*ch}**/*.md", "generic/*/*.md"),
        ("generic/**${*ch}*/*.md", "generic/*/*.md"),
        ("generic/**${*ch}**/*.md", "generic/*/*.md"),
        ("generic/${*ch}${*foo}/*.md", "generic/*/*.md"),
        ("generic/${*ch}-${*foo}/*.md", "generic/*-*/*.md"),
        ("generic/${*ch}/${*foo}/*.md", "generic/*/*/*.md"),
        ("${*generic}/ch${*foo}/*.md", "*/ch*/*.md"),
        ("generic/ch${*foo}/${*md}", "generic/ch*/*"),
        ("generic/${*md}${*ch}/${*md}", "generic/*/*"),
        ("generic/${*md}?/${*md}", "generic/*?/*"),
        ("generic/**?/?${*md}", "generic/*?/?*"),
        ("generic/?**/*?", "generic/?*/*?"),
        ("generic/**/*?", "generic/**/*?"),
        ("generic/${*md}[a[b]/?[*]", "generic/*[a[b]/?[*]"),
        ("**/${*name}.txt", "**/*.txt"),
        ("foo/**/${*name}.txt", "foo/**/*.txt"),
        ("${*sub}/**", "*/**"),
        ("${*sub}/**/", "*/**/"),
        ("data**", "data*"),
        ("data/**/", "data/**/"),
        ("data/**/*.txt", "data/**/*.txt"),
    ],
)
def test_nglob_to_glob(pattern, normal):
    assert convert_nglob_to_glob(pattern) == normal


@pytest.mark.parametrize(
    ("pattern", "subs", "normal"),
    [
        (
            "${*generic}/${*ch}/*.md",
            {"generic": "?[ab]*", "ch": "s_*_*"},
            "?[ab]*/s_*_*/*.md",
        ),
        ("${*a}${*b}/ab", {"a": "a*"}, "a*/ab"),
        ("${*a}${*b}/ab", {"a": "a*", "b": "?b"}, "a*?b/ab"),
        ("${*a}${*b}${*a}/ab", {"a": "?a*", "b": "**b*"}, "?a*b*?a*/ab"),
        ("${*a}/ab", {"a": "**/*a"}, "**/*a/ab"),
    ],
)
def test_nglob_to_glob_subs(pattern, subs, normal):
    assert convert_nglob_to_glob(pattern, subs) == normal


@attrs.define(frozen=True)
class ConversionCase:
    """A named glob pattern with its expected conversions and examples of paths."""

    pattern: str = attrs.field()
    """The named glob pattern."""

    regex: str = attrs.field()
    """The expected result of `convert_nglob_to_regex(pattern, subs)`."""

    sqlite_glob: str = attrs.field()
    """The expected result of `convert_nglob_to_sqlite_glob(pattern)`."""

    glob: str = attrs.field()
    """The expected result of `convert_nglob_to_glob(pattern, subs)`."""

    matches: tuple[str, ...] = attrs.field(converter=tuple, validator=attrs.validators.min_len(1))
    """Paths matched by the pattern, which both conversions must match."""

    rejects: tuple[str, ...] = attrs.field(converter=tuple, default=())
    """Paths not matched by the pattern, which the regex must reject."""

    subs: dict[str, str] = attrs.field(factory=dict, kw_only=True)
    """The substitutions of the named wildcards."""


# Every case lists the expected result of all conversions,
# so that a feature added to one conversion cannot go unnoticed in the others.
# The regex decides which paths match.
# The SQLite pattern and the glob pattern only select candidates, which may be more,
# so the rejected paths are only tested against the regex.
CONVERSION_CASES = [
    # Literal text
    ConversionCase(
        "data.txt", r"data\.txt", "data.txt", "data.txt", ["data.txt"], ["data.txt/", "dataxtxt"]
    ),
    ConversionCase(
        "odd[name/x*.txt",
        r"odd\[name/x[^/]*\.txt",
        "odd[[]name/x*.txt",
        "odd[[]name/x*.txt",
        ["odd[name/x.txt", "odd[name/xy.txt"],
        ["oddname/x.txt"],
    ),
    ConversionCase(
        "odd[name/*",
        r"odd\[name/[^/]+/?",
        "odd[[]name/*",
        "odd[[]name/*",
        ["odd[name/x", "odd[name/x/"],
        ["odd[name/", "odd[name/x/y"],
    ),
    ConversionCase(
        "odd]name/x.txt",
        r"odd\]name/x\.txt",
        "odd]name/x.txt",
        "odd]name/x.txt",
        ["odd]name/x.txt"],
    ),
    # Anonymous single-component wildcards
    ConversionCase("*", r"[^/]*/?", "*", "*", ["x", "x/"], ["x/y"]),
    ConversionCase("*.txt", r"[^/]*\.txt", "*.txt", "*.txt", ["a.txt", ".txt"], ["sub/a.txt"]),
    ConversionCase(
        "sub/*", r"sub/[^/]+/?", "sub/*", "sub/*", ["sub/x", "sub/x/"], ["sub/", "sub/x/y"]
    ),
    ConversionCase("sub/*/", r"sub/[^/]+/", "sub/*/", "sub/*/", ["sub/x/"], ["sub/x", "sub//"]),
    ConversionCase(
        "data**", r"data[^/]*/?", "data*", "data*", ["data", "dataxy", "dataxy/"], ["data/x"]
    ),
    ConversionCase(
        "ch??.md", r"ch[^/][^/]\.md", "ch??.md", "ch??.md", ["chab.md"], ["cha.md", "cha/.md"]
    ),
    ConversionCase(
        "sub/?/*.txt",
        r"sub/[^/]/[^/]*\.txt",
        "sub/?/*.txt",
        "sub/?/*.txt",
        ["sub/a/x.txt"],
        ["sub/ab/x.txt", "sub/a/b/x.txt"],
    ),
    # Bracket wildcards
    ConversionCase(
        "ch[abc]/[!abc].md",
        r"ch[abc]/[^/abc]\.md",
        "ch?/?.md",
        "ch[abc]/[!abc].md",
        ["cha/z.md"],
        ["chz/z.md", "cha/a.md"],
    ),
    ConversionCase(
        "sub/[abd]/a.txt",
        r"sub/[abd]/a\.txt",
        "sub/?/a.txt",
        "sub/[abd]/a.txt",
        ["sub/d/a.txt"],
        ["sub/c/a.txt"],
    ),
    ConversionCase(
        "sub/[!c]/*.txt",
        r"sub/[^/c]/[^/]*\.txt",
        "sub/?/*.txt",
        "sub/[!c]/*.txt",
        ["sub/a/x.txt"],
        ["sub/c/x.txt"],
    ),
    ConversionCase("sub[!a]x", r"sub[^/a]x", "sub?x", "sub[!a]x", ["subbx"], ["sub/x", "subax"]),
    ConversionCase("x[+-0]y", r"x(?!/)[+-0]y", "x?y", "x[+-0]y", ["x-y", "x0y"], ["x/y"]),
    ConversionCase("[!!].txt", r"[^/!]\.txt", "?.txt", "[!!].txt", ["a.txt"], ["!.txt"]),
    ConversionCase("[^a].txt", r"[\^a]\.txt", "?.txt", "[^a].txt", ["^.txt", "a.txt"], ["b.txt"]),
    ConversionCase(
        "[a[b].txt", r"[a\[b]\.txt", "?.txt", "[a[b].txt", ["[.txt", "b.txt"], ["c.txt"]
    ),
    ConversionCase("[a&&b].txt", r"[a\&\&b]\.txt", "?.txt", "[a&&b].txt", ["&.txt"], ["c.txt"]),
    ConversionCase("a[\\]b", r"a[\\]b", "a?b", "a[\\]b", ["a\\b"], ["a/b"]),
    # Text that looks like a bracket wildcard, but is literal
    ConversionCase("odd[]", r"odd\[\]", "odd[[]]", "odd[[]]", ["odd[]"], ["odd"]),
    ConversionCase("[!]x", r"\[!\]x", "[[]!]x", "[[]!]x", ["[!]x"], ["!x"]),
    ConversionCase("[]]", r"\[\]\]", "[[]]]", "[[]]]", ["[]]"], ["]"]),
    ConversionCase("a[b/c]d", r"a\[b/c\]d", "a[[]b/c]d", "a[[]b/c]d", ["a[b/c]d"], ["abd", "a/d"]),
    # Recursive wildcards
    ConversionCase("**", r".*", "*", "**", ["x", "x/y", "x/y/"]),
    ConversionCase(
        "**/*.py",
        r"(?:.*/|)[^/]*\.py",
        "*.py",
        "**/*.py",
        ["x.py", "a/b/x.py"],
        ["x.pyc"],
    ),
    ConversionCase(
        "**/*.txt", r"(?:.*/|)[^/]*\.txt", "*.txt", "**/*.txt", ["a.txt", "x/y/a.txt"], ["a.txt/"]
    ),
    ConversionCase(
        "**/a.txt",
        r"(?:.*/|)a\.txt",
        "*a.txt",
        "**/a.txt",
        ["a.txt", "x/y/a.txt"],
        ["ba.txt", "x/ba.txt"],
    ),
    ConversionCase("src/**", r"src/.*", "src/*", "src/**", ["src/", "src/x", "src/x/y/"], ["src"]),
    ConversionCase("sub/**", r"sub/.*", "sub/*", "sub/**", ["sub/x", "sub/x/y"], ["subx"]),
    ConversionCase("src/**/", r"src/(?:.*/|)", "src/*", "src/**/", ["src/", "src/x/y/"], ["src/x"]),
    ConversionCase("sub/**/", r"sub/(?:.*/|)", "sub/*", "sub/**/", ["sub/", "sub/x/"], ["sub/x"]),
    ConversionCase(
        "data/**/", r"data/(?:.*/|)", "data/*", "data/**/", ["data/", "data/x/y/"], ["data/x"]
    ),
    ConversionCase(
        "src/**/x.py",
        r"src/(?:.*/|)x\.py",
        "src/*x.py",
        "src/**/x.py",
        ["src/x.py", "src/a/b/x.py"],
        ["src/ax.py"],
    ),
    ConversionCase(
        "sub/**/*.txt",
        r"sub/(?:.*/|)[^/]*\.txt",
        "sub/*.txt",
        "sub/**/*.txt",
        ["sub/a.txt", "sub/x/y/a.txt"],
        ["sub.txt"],
    ),
    ConversionCase(
        "data/**/*.txt",
        r"data/(?:.*/|)[^/]*\.txt",
        "data/*.txt",
        "data/**/*.txt",
        ["data/a.txt", "data/x/a.txt"],
        ["data/a.csv"],
    ),
    ConversionCase(
        "sub/**/deep/a.txt",
        r"sub/(?:.*/|)deep/a\.txt",
        "sub/*deep/a.txt",
        "sub/**/deep/a.txt",
        ["sub/deep/a.txt", "sub/x/y/deep/a.txt"],
        ["sub/xdeep/a.txt"],
    ),
    # Named wildcards
    ConversionCase(
        "data/${*name}.txt",
        r"data/(?P<name>[^/]*)\.txt",
        "data/*.txt",
        "data/*.txt",
        ["data/x.txt"],
        ["data/x/y.txt"],
    ),
    ConversionCase(
        "sub/${*x}",
        r"sub/(?P<x>[^/]+)/?",
        "sub/*",
        "sub/*",
        ["sub/a", "sub/a/"],
        ["sub/", "sub/a/b"],
    ),
    ConversionCase("sub/${*x}/", r"sub/(?P<x>[^/]+)/", "sub/*/", "sub/*/", ["sub/a/"], ["sub/a"]),
    ConversionCase(
        "generic/${*ch}/*.md",
        r"generic/(?P<ch>[^/]+)/[^/]*\.md",
        "generic/*/*.md",
        "generic/*/*.md",
        ["generic/ch1/a.md"],
        ["generic//a.md", "generic/a.md"],
    ),
    ConversionCase(
        "generic/${*ch}/?.md",
        r"generic/(?P<ch>[^/]+)/[^/]\.md",
        "generic/*/?.md",
        "generic/*/?.md",
        ["generic/ch1/a.md"],
        ["generic/ch1/ab.md"],
    ),
    ConversionCase(
        "generic/${*ch}/[abc].md",
        r"generic/(?P<ch>[^/]+)/[abc]\.md",
        "generic/*/?.md",
        "generic/*/[abc].md",
        ["generic/ch1/c.md"],
        ["generic/ch1/d.md"],
    ),
    ConversionCase(
        "generic/${*ch}/[!abc].md",
        r"generic/(?P<ch>[^/]+)/[^/abc]\.md",
        "generic/*/?.md",
        "generic/*/[!abc].md",
        ["generic/ch1/d.md"],
        ["generic/ch1/c.md"],
    ),
    ConversionCase(
        "generic/${*ch}${*foo}/*.md",
        r"generic/(?P<ch>[^/]*)(?P<foo>[^/]*)/[^/]*\.md",
        "generic/*/*.md",
        "generic/*/*.md",
        ["generic/ab/x.md"],
        ["generic/a/b/x.md"],
    ),
    ConversionCase(
        "generic/${*ch}-${*foo}/*.md",
        r"generic/(?P<ch>[^/]*)\-(?P<foo>[^/]*)/[^/]*\.md",
        "generic/*-*/*.md",
        "generic/*-*/*.md",
        ["generic/a-b/x.md", "generic/-/x.md"],
        ["generic/ab/x.md"],
    ),
    ConversionCase(
        "generic/${*ch}/${*foo}/*.md",
        r"generic/(?P<ch>[^/]+)/(?P<foo>[^/]+)/[^/]*\.md",
        "generic/*/*/*.md",
        "generic/*/*/*.md",
        ["generic/a/b/x.md"],
        ["generic/a/x.md"],
    ),
    ConversionCase(
        "generic/${*ch}**${*foo}/*.md",
        r"generic/(?P<ch>[^/]*)[^/]*(?P<foo>[^/]*)/[^/]*\.md",
        "generic/*/*.md",
        "generic/*/*.md",
        ["generic/abc/x.md"],
        ["generic/a/b/x.md"],
    ),
    ConversionCase(
        "generic/${*ch}**/${*foo}/*.md",
        r"generic/(?P<ch>[^/]*)[^/]*/(?P<foo>[^/]+)/[^/]*\.md",
        "generic/*/*/*.md",
        "generic/*/*/*.md",
        ["generic/a/b/x.md"],
        ["generic/a/b/c/x.md"],
    ),
    ConversionCase(
        "${*generic}/ch${*foo}/*.md",
        r"(?P<generic>[^/]*)/ch(?P<foo>[^/]*)/[^/]*\.md",
        "*/ch*/*.md",
        "*/ch*/*.md",
        ["g/ch1/x.md"],
        ["g/xch1/x.md"],
    ),
    ConversionCase(
        "generic/ch${*foo}/${*md}",
        r"generic/ch(?P<foo>[^/]*)/(?P<md>[^/]+)/?",
        "generic/ch*/*",
        "generic/ch*/*",
        ["generic/ch1/x.md", "generic/ch1/x/"],
        ["generic/ch1/"],
    ),
    ConversionCase(
        "data/*${*name}**/*.txt",
        r"data/[^/]*(?P<name>[^/]*)[^/]*/[^/]*\.txt",
        "data/*/*.txt",
        "data/*/*.txt",
        ["data/x/a.txt", "data//a.txt"],
        ["data/x/y/a.txt"],
    ),
    # Named wildcards with back-references
    ConversionCase(
        "generic/${*md}${*ch}/${*md}",
        r"generic/(?P<md>[^/]*)(?P<ch>[^/]*)/(?P=md)",
        "generic/*/*",
        "generic/*/*",
        ["generic/ab/a", "generic/ab/ab"],
        ["generic/ab/b"],
    ),
    ConversionCase(
        "${*a}${*b}-${*a}/*",
        r"(?P<a>[^/]*)(?P<b>[^/]*)\-(?P=a)/[^/]+/?",
        "*-*/*",
        "*-*/*",
        ["ab-a/x", "ab-a/x/"],
        ["ab-b/x"],
    ),
    ConversionCase(
        "${*x}/${*x}.txt",
        r"(?P<x>[^/]*)/(?P=x)\.txt",
        "*/*.txt",
        "*/*.txt",
        ["a/a.txt"],
        ["a/b.txt"],
    ),
    # Named wildcards with substitutions
    ConversionCase(
        "prefix_${*year}",
        r"prefix_(?P<year>[0-9][0-9][0-9][0-9])",
        "prefix_*",
        "prefix_[0-9][0-9][0-9][0-9]",
        ["prefix_2024"],
        ["prefix_24", "prefix_2024/"],
        subs={"year": "[0-9][0-9][0-9][0-9]"},
    ),
    ConversionCase(
        "latex-${*name}/${*name}.tex",
        r"latex\-(?P<name>[^/][^/]*)/(?P=name)\.tex",
        "latex-*/*.tex",
        "latex-?*/?*.tex",
        ["latex-a/a.tex"],
        ["latex-/.tex", "latex-a/b.tex"],
        subs={"name": "?*"},
    ),
    ConversionCase(
        "sub/${*x}.txt",
        r"sub/(?P<x>(?:.*/|)[^/]*)\.txt",
        "sub/*.txt",
        "sub/**/*.txt",
        ["sub/a.txt", "sub/x/y/a.txt"],
        ["sub/a.csv"],
        subs={"x": "**/*"},
    ),
    ConversionCase(
        "sub/${*x}a.txt",
        r"sub/(?P<x>(?:.*/|))a\.txt",
        "sub/*a.txt",
        "sub/**/a.txt",
        ["sub/a.txt", "sub/x/y/a.txt"],
        ["sub/ba.txt"],
        subs={"x": "**/"},
    ),
    ConversionCase(
        "sub/${*x}/a.txt",
        r"sub/(?P<x>[^/a][^/]*)/a\.txt",
        "sub/*/a.txt",
        "sub/[!a]*/a.txt",
        ["sub/b/a.txt", "sub/bc/a.txt"],
        ["sub/ab/a.txt"],
        subs={"x": "[!a]*"},
    ),
]


def _conversion_case_id(case: ConversionCase) -> str:
    return f"{case.pattern} {case.subs}" if case.subs else case.pattern


@pytest.mark.parametrize("case", CONVERSION_CASES, ids=_conversion_case_id)
def test_nglob_to_regex(case: ConversionCase):
    assert convert_nglob_to_regex(case.pattern, case.subs) == case.regex


@pytest.mark.parametrize("case", CONVERSION_CASES, ids=_conversion_case_id)
def test_nglob_to_sqlite_glob(case: ConversionCase):
    assert convert_nglob_to_sqlite_glob(case.pattern) == case.sqlite_glob


@pytest.mark.parametrize("case", CONVERSION_CASES, ids=_conversion_case_id)
def test_nglob_to_glob_cases(case: ConversionCase):
    assert convert_nglob_to_glob(case.pattern, case.subs) == case.glob


@pytest.mark.parametrize("case", CONVERSION_CASES, ids=_conversion_case_id)
def test_nglob_conversion_examples(case: ConversionCase):
    regex = re.compile(case.regex)
    with contextlib.closing(sqlite3.connect(":memory:")) as con:
        for path in case.matches:
            assert regex.fullmatch(path) is not None, path
            (glob_match,) = con.execute("SELECT ? GLOB ?", (path, case.sqlite_glob)).fetchone()
            assert glob_match, path
    for path in case.rejects:
        assert regex.fullmatch(path) is None, path


# Building blocks of the random patterns in `test_nglob_to_sqlite_glob_superset`.
# A literal `[` may form a bracket wildcard with the text that follows it.
RANDOM_LITERALS = ["a", "b", "ab", ".txt", "x.y", "[", "]", "[]", "[!]", "-", "_"]
RANDOM_WILDCARDS = ["*", "**", "?", "[ab]", "[!a]", "[a-c]", "[+-0]", "[^a]", "${*n}", "${*m}"]
RANDOM_SUBS = ["*", "?", "?*", "a*", "[ab]", "**", "**/", "**/*", "*/*", "[!a]*"]
RANDOM_CHARS = "abcx.[]-_"


def _random_pattern(rng: random.Random) -> str:
    """Join a few random components of literals and wildcards into a pattern."""
    components = [
        "".join(rng.choice(RANDOM_LITERALS + RANDOM_WILDCARDS) for _ in range(rng.randint(1, 3)))
        for _ in range(rng.randint(1, 4))
    ]
    pattern = rng.choice(["", "", "**/", "./"]) + "/".join(components)
    return pattern + rng.choice(["", "", "/"])


def _random_text(rng: random.Random, alphabet: str) -> str:
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 3)))


def _random_path(
    rng: random.Random, pattern: str, subs: dict[str, str], values: dict[str, str]
) -> str:
    """Fill in every wildcard of `pattern` with random text that it may match.

    The text may still violate a rule that the regex imposes,
    such as a component that may not be empty,
    so the caller tests the result against the regex.
    """
    parts = []
    for i, part in enumerate(RE_ANY_WILD.split(pattern)):
        if i % 2 == 0:
            parts.append(part)
        elif part in ("?", "*", "**"):
            alphabet = RANDOM_CHARS if part == "*" else RANDOM_CHARS + "/"
            parts.append(rng.choice(RANDOM_CHARS) if part == "?" else _random_text(rng, alphabet))
        elif part == "**/":
            parts.append(rng.choice(["", "a/", "a/b/", "x.y/c/"]))
        elif part.startswith("["):
            parts.append(rng.choice(RANDOM_CHARS))
        else:
            name = part[3:-1]
            if name not in values:
                values[name] = _random_path(rng, subs.get(name, "*"), {}, {})
            parts.append(values[name])
    return "".join(parts)


@pytest.mark.parametrize("seed", range(3))
def test_nglob_to_sqlite_glob_superset(seed: int):
    """Every path matched by the regex must also be matched by SQLite's GLOB, for any `subs`.

    The regex must also be valid,
    and only a recursive wildcard may match a separator.
    """
    rng = random.Random(seed)
    nmatch = 0
    errors = []
    with contextlib.closing(sqlite3.connect(":memory:")) as con:
        for _ in range(1000):
            pattern = _random_pattern(rng)
            subs = {name: rng.choice(RANDOM_SUBS) for name in "nm" if rng.random() < 0.5}
            try:
                regex = re.compile(convert_nglob_to_regex(pattern, subs))
            except StepUpError as exc:
                errors.append(str(exc))
                continue
            sqlite_glob = convert_nglob_to_sqlite_glob(pattern)
            recursive = "**" in pattern or any("**" in sub or "/" in sub for sub in subs.values())
            nsep = pattern.removesuffix("/").count("/")
            for _ in range(5):
                path = _random_path(rng, pattern, subs, {})
                for variant in path, path + "/", path.removesuffix("/"):
                    if regex.fullmatch(variant) is not None:
                        nmatch += 1
                        (glob_match,) = con.execute(
                            "SELECT ? GLOB ?", (variant, sqlite_glob)
                        ).fetchone()
                        assert glob_match, (pattern, subs, sqlite_glob, variant)
                        if not recursive:
                            assert variant.removesuffix("/").count("/") == nsep, (pattern, variant)
    # A literal `[` can form a bracket wildcard with an invalid range, e.g. `[a-.]`.
    assert all(error.startswith("A bracket wildcard must have valid ranges") for error in errors)
    # Make sure the test is not vacuous.
    assert nmatch > 3000


def test_nglob_to_regex_groups():
    regex = re.compile(convert_nglob_to_regex("generic/${*ch}/**/${*foo}/*.md"))
    match_ = regex.fullmatch("generic/ch1/some/some/name/file.md")
    assert match_.groups() == ("ch1", "name")


@pytest.mark.parametrize(
    ("anonymous", "named"),
    [
        ("*", "${*x}"),
        ("*/", "${*x}/"),
        ("sub/*", "sub/${*x}"),
        ("sub/*/", "sub/${*x}/"),
        ("sub/*/deep", "sub/${*x}/deep"),
    ],
)
def test_named_wildcard_matches_like_anonymous(tmpdir, anonymous, named):
    """Replacing an anonymous `*` by a named wildcard must not change which paths match.

    Without this, a named wildcard silently drops directory matches,
    because only the anonymous `*` allowed a trailing separator.
    """
    paths = ["sub/", "sub/file", "sub/other/", "sub/other/deep"]
    # Take the matches from a list of paths.
    ng_list_anonymous = NamedGlob(anonymous)
    ng_list_anonymous.extend(paths)
    ng_list_named = NamedGlob(named)
    ng_list_named.extend(paths)
    # Take the matches from the file system.
    with contextlib.chdir(tmpdir):
        _make_files(paths)
        ng_glob_anonymous = NamedGlob(anonymous)
        ng_glob_anonymous.glob()
        ng_glob_named = NamedGlob(named)
        ng_glob_named.glob()
    # The named wildcard must agree with the anonymous one,
    # and both ways of collecting matches must agree with each other.
    expected = ng_list_anonymous.files()
    assert len(expected) > 0
    assert ng_list_named.files() == expected
    assert ng_glob_anonymous.files() == expected
    assert ng_glob_named.files() == expected


def test_named_wildcard_excludes_trailing_separator(tmpdir):
    """A named wildcard matches a directory without capturing its trailing separator."""
    with contextlib.chdir(tmpdir):
        _make_files(["sub/file", "sub/other/"])
        ng = NamedGlob("sub/${*x}")
        ng.glob()
    assert ng.results == {("file",): {"sub/file"}, ("other",): {"sub/other/"}}
    assert [(match.x, match.single) for match in ng.matches()] == [
        ("file", Path("sub/file")),
        ("other", Path("sub/other/")),
    ]


def _make_files(paths: Collection[str]):
    for path in paths:
        path = Path(path)
        if path.endswith("/"):
            path.makedirs_p()
        else:
            if len(path.parent) > 0:
                path.parent.makedirs_p()
            with open(path, "w", encoding="utf-8", newline="\n"):
                pass


def _check_named_glob(tmpdir, pattern, subs, paths, results):
    with contextlib.chdir(tmpdir):
        _make_files(paths)
        ng1 = NamedGlob(pattern, subs)
        ng1.glob()
        assert ng1.results == results
    ng2 = NamedGlob(pattern, subs)
    assert ng2.subs == subs
    ng2.extend(paths)
    assert ng2.results == results
    assert bool(ng2) == (len(results) > 0)
    return ng2


@pytest.mark.parametrize(
    ("pattern", "subs", "paths", "results"),
    [
        ("[]]", {}, ["[]]", "]"], {(): {"[]]"}}),
        ("odd[]", {}, ["odd[]", "odd"], {(): {"odd[]"}}),
        ("[!]x", {}, ["[!]x", "!x"], {(): {"[!]x"}}),
        ("a[b/c]d", {}, ["a[b/c]d", "abd"], {(): {"a[b/c]d"}}),
        ("sub[!a]x", {}, ["sub/x", "subax", "subbx"], {(): {"subbx"}}),
        ("${*n}.txt", {"n": "[]]"}, ["[]].txt", "].txt"], {("[]]",): {"[]].txt"}}),
    ],
)
def test_named_glob_brackets(tmpdir, pattern, subs, paths, results):
    """The file system scan and the regex agree on what is a bracket wildcard."""
    _check_named_glob(tmpdir, pattern, subs, paths, results)


def test_named_glob_nowildcards():
    ng = NamedGlob("inp1.txt")
    ng.extend(["inp1.txt", "foo.bar"])
    assert ng.results == {(): {"inp1.txt"}}
    items = list(ng)
    assert len(items) == 1
    assert isinstance(items[0], str)


def test_named_glob_nonames():
    ng = NamedGlob("*.log")
    ng.extend(["inp.txt", "foo.bar", "worker.log", "director.log"])
    assert ng.results == {(): {"director.log", "worker.log"}}
    assert list(ng) == ["director.log", "worker.log"]


def test_named_glob_subdirs():
    ng = NamedGlob("sub/*")
    ng.extend(["not", "nono/", "sub/", "sub/file", "sub/other/"])
    assert ng.results == {(): {"sub/file", "sub/other/"}}
    assert list(ng) == ["sub/file", "sub/other/"]


def test_named_glob_repeated_name():
    ng = NamedGlob("prefix_${*f}_${*f}.txt")
    ng.extend(["prefix_a_b.txt", "prefix_b_a.txt", "prefix_b_b.txt", "prefix_a_a.txt"])
    assert ng.results == {("a",): {"prefix_a_a.txt"}, ("b",): {"prefix_b_b.txt"}}
    assert list(ng) == [
        NamedGlobMatch({"f": "a"}, Path("prefix_a_a.txt")),
        NamedGlobMatch({"f": "b"}, Path("prefix_b_b.txt")),
    ]


def test_named_glob_named_empty():
    ng = NamedGlob("prefix_${*f}.txt")
    ng.extend(["prefix_.txt", "prefix_a.txt", "prefix_b.txt"])
    assert ng.results == {
        ("",): {"prefix_.txt"},
        ("a",): {"prefix_a.txt"},
        ("b",): {"prefix_b.txt"},
    }
    assert list(ng) == [
        NamedGlobMatch({"f": ""}, Path("prefix_.txt")),
        NamedGlobMatch({"f": "a"}, Path("prefix_a.txt")),
        NamedGlobMatch({"f": "b"}, Path("prefix_b.txt")),
    ]


def test_named_glob_named_not_empty():
    ng = NamedGlob("prefix_${*f}.txt", subs={"f": "?*"})
    ng.extend(["prefix_.txt", "prefix_a.txt", "prefix_b.txt"])
    assert ng.results == {("a",): {"prefix_a.txt"}, ("b",): {"prefix_b.txt"}}
    assert list(ng) == [
        NamedGlobMatch({"f": "a"}, Path("prefix_a.txt")),
        NamedGlobMatch({"f": "b"}, Path("prefix_b.txt")),
    ]


def test_named_glob_named_ext(tmpdir):
    pattern = "../../general/${*name}-public${*ext}"
    paths = ["../../general/.gitignore-public", "../../general/.pre-commit-config-public.yaml"]
    subs = {}
    results = {
        ("", ".gitignore"): {"../../general/.gitignore-public"},
        (".yaml", ".pre-commit-config"): {"../../general/.pre-commit-config-public.yaml"},
    }
    _check_named_glob(tmpdir, pattern, subs, paths, results)


def test_recursive1(tmpdir):
    _check_named_glob(
        tmpdir,
        pattern="data/**",
        subs={},
        paths=["data/", "data/sub/", "data/sub/part1.txt", "data/part2.txt"],
        results={(): {"data/", "data/sub/", "data/sub/part1.txt", "data/part2.txt"}},
    )


def test_recursive2(tmpdir):
    _check_named_glob(
        tmpdir,
        pattern="data**",
        subs={},
        paths=["data/", "data/sub/", "data/sub/part1.txt", "data/part2.txt"],
        results={(): {"data/"}},
    )


def test_recursive3(tmpdir):
    _check_named_glob(
        tmpdir,
        pattern="data**/",
        subs={},
        paths=["data/", "data/sub/", "data/sub/part1.txt", "data/part2.txt"],
        results={(): {"data/"}},
    )


def test_recursive4(tmpdir):
    _check_named_glob(
        tmpdir,
        pattern="**.txt",
        subs={},
        paths=["data/", "data/sub/", "data/sub/part1.txt", "data/part2.txt"],
        results={},
    )


def test_recursive5(tmpdir):
    _check_named_glob(
        tmpdir,
        pattern="**/*.txt",
        subs={},
        paths=["data/", "data/sub/", "data/sub/part1.txt", "data/part2.txt"],
        results={(): {"data/sub/part1.txt", "data/part2.txt"}},
    )


def test_recursive6(tmpdir):
    _check_named_glob(
        tmpdir,
        pattern="**/",
        subs={},
        paths=["data/", "data/sub/", "data/sub/part1.txt", "data/part2.txt"],
        results={(): {"data/", "data/sub/"}},
    )


def test_recursive7(tmpdir):
    _check_named_glob(
        tmpdir,
        pattern="data/**/*.txt",
        subs={},
        paths=["data.txt", "data/sub/part1.txt", "data/part2.txt"],
        results={(): {"data/sub/part1.txt", "data/part2.txt"}},
    )


def test_hidden(tmpdir):
    _check_named_glob(
        tmpdir,
        pattern="*.txt",
        subs={},
        paths=["visible.txt", ".hidden.txt"],
        results={(): {"visible.txt", ".hidden.txt"}},
    )


def test_named_glob_will_change():
    ng = NamedGlob("subdir*/")
    assert ng.will_change(set(), {"subdir/foo.txt"}) is None
    assert ng.will_change(set(), {"foo.log"}) is None
    assert ng.will_change(set(), {"subdir1/"}) is not None


@pytest.mark.parametrize(
    ("pattern", "base_dir"),
    [
        ("src/*.txt", "src"),
        ("src/*/", "src"),
        ("a/b/c*/d.txt", "a/b"),
        ("ch-*/sec-*.txt", "."),
        ("**/*.py", "."),
        ("data.txt", "."),
        ("${*name}/x.txt", "."),
        ("data/${*name}.txt", "data"),
    ],
)
def test_glob_base_dir(pattern, base_dir):
    assert glob_base_dir(pattern) == base_dir
